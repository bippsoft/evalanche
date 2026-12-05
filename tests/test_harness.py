"""Harness tests against the pinned evaluators.

Run inside `nix develop` with `python3 -m unittest discover -s tests`, or
through `nix flake check`. Every test runs once per evaluator.
"""

import io
import json
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from evalanche.evaluators import CPPNIX, LIX
from evalanche.harness import (
    _Budget,
    _Stderr,
    FIXED_SETTINGS,
    Evaluation,
    Expression,
    File,
    Limits,
    LocalStore,
    ReadOnlyStore,
    address_space_wrapper,
    build_argv,
    build_env,
    cgroup_wrapper,
    evaluate,
    evaluate_many,
)

MiB = 2**20
UNSAFE_EXEC = (("allow-unsafe-native-code-during-evaluation", "true"),)
# `builtins.exec` cases run `sleep`, which a build sandbox has only on PATH.
HOST_PATH = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}

# A native stack overflow with the call depth limit raised out of the way.
DEEP_CALLS = 'let f = n: if n == 0 then [ ] else [ "a" ] ++ f (n - 1); in f 10000000'
CHAINED_ATTRSETS = (
    "builtins.seq (builtins.foldl' (acc: i: { inherit acc i; }) { }"
    " (builtins.genList (x: x) 10000000)) null"
)

# A timeout well above `DEFAULT_TIMEOUT` for cases that wait on a resource
# limit, which a loaded runner can slow past the default.
LIMIT_TIMEOUT = 60.0

# Both evaluators recognise a stack overflow only on x86_64, where they read
# the stack pointer in their SIGSEGV handler.
RECOGNISES_STACK_OVERFLOW = platform.machine() in ("x86_64", "AMD64")


def plain(text):
    """Text with ANSI colour codes removed, for assertions only."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


def group_exists(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def pid_exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class HarnessCases:
    evaluator = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="evalanche-test-")).resolve()

    def run_expr(self, text, **kwargs):
        result = evaluate(Evaluation(self.evaluator, Expression(text), **kwargs))
        self.assertFalse(group_exists(result.pgid), "process group outlived the result")
        return result

    def assertNotTimedOut(self, result):
        self.assertFalse(result.timed_out, f"timed out after {result.elapsed:.1f} s")

    def assertError(self, result, needle):
        self.assertEqual(result.exit_code, 1, result.stderr[-500:])
        self.assertIsNone(result.signal)
        self.assertFalse(result.timed_out)
        self.assertIsNotNone(result.error, result.stderr[-500:])
        self.assertIn(needle, plain(result.raw_msg or result.error.msg))

    def test_success(self):
        result = self.run_expr("{ a = 1 + 1; }")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout.strip(), "{ a = 2; }")
        self.assertEqual(result.messages, 0)
        self.assertGreater(result.peak_rss, MiB)
        self.assertGreater(result.elapsed, 0)

    def test_json_output(self):
        result = self.run_expr('{ b = [ 1 "x" ]; a = null; }', json=True)
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertIn("--json", result.argv)
        self.assertEqual(json.loads(result.stdout), {"a": None, "b": [1, "x"]})

    def test_no_timeout(self):
        result = self.run_expr("1 + 1", limits=Limits(timeout=None))
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertFalse(result.timed_out)

    def test_file_source(self):
        path = self.tmp / "target.nix"
        path.write_text("let x = import ./value.nix; in x * 2\n")
        (self.tmp / "value.nix").write_text("21\n")
        result = evaluate(Evaluation(self.evaluator, File(path)))
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "42")

    def test_symlinked_file_reports_true_line(self):
        real = self.tmp / "real"
        real.mkdir()
        (real / "target.nix").write_text('let\n  a = 1;\n  b = 2;\nin\nthrow "five"\n')
        link = self.tmp / "link"
        link.symlink_to(real)
        result = evaluate(Evaluation(self.evaluator, File(link / "target.nix")))
        self.assertEqual(result.raw_msg, "five")
        self.assertEqual(result.argv[-1], str(real / "target.nix"))
        self.assertEqual([(f.line, f.column) for f in result.trace], [(5, 1)])

    def test_symlinked_cwd_is_resolved(self):
        real = self.tmp / "real"
        real.mkdir()
        (real / "target.nix").write_text('let\n  a = 1;\nin\nthrow "four"\n')
        link = self.tmp / "link"
        link.symlink_to(real)
        result = evaluate(
            Evaluation(self.evaluator, Expression("import ./target.nix"), cwd=link)
        )
        self.assertEqual(result.raw_msg, "four")
        self.assertIn((4, 1), [(f.line, f.column) for f in result.trace])

    def test_throw(self):
        result = self.run_expr('let f = x: throw "planted"; in f 1')
        self.assertError(result, "planted")
        self.assertEqual(result.raw_msg, "planted")
        self.assertGreaterEqual(len(result.trace), 2)
        self.assertTrue(all(frame.line == 1 for frame in result.trace))

    def test_abort(self):
        result = self.run_expr('abort "planted"')
        self.assertError(result, "evaluation aborted with the following error message: 'planted'")

    def test_infinite_recursion(self):
        result = self.run_expr("let x = x; in x")
        self.assertError(result, "infinite recursion encountered")

    def test_max_call_depth(self):
        result = self.run_expr(
            'let f = n: if n == 0 then [ ] else [ "a" ] ++ f (n - 1); in f 100000'
        )
        self.assertError(result, "max-call-depth exceeded")

    def test_native_stack_overflow(self):
        result = self.run_expr(
            DEEP_CALLS,
            options=(("max-call-depth", "100000000"),),
            limits=Limits(timeout=LIMIT_TIMEOUT),
        )
        self.assertNotTimedOut(result)
        if RECOGNISES_STACK_OVERFLOW:
            self.assertError(result, "stack overflow (possible infinite recursion)")
        else:
            self.assertIsNone(result.exit_code)
            self.assertEqual(result.signal, signal.SIGSEGV)
            self.assertEqual(result.messages, 0)

    def test_heap_cap_one_allocation(self):
        result = self.run_expr(
            "builtins.length (builtins.genList (x: x) 200000000)",
            limits=Limits(heap="64M"),
        )
        self.assertError(result, "out of memory")
        # The out of memory message carries `msg` and no `raw_msg`.
        self.assertIsNone(result.raw_msg)

    def test_heap_cap_incremental_growth(self):
        result = self.run_expr(
            CHAINED_ATTRSETS, limits=Limits(timeout=LIMIT_TIMEOUT, heap="128M")
        )
        self.assertNotTimedOut(result)
        if self.evaluator is CPPNIX:
            self.assertEqual(result.signal, signal.SIGABRT)
            self.assertIn("std::bad_alloc", result.stderr)
        else:
            self.assertError(result, "out of memory")
        self.assertLess(result.peak_rss, 128 * MiB + 200 * MiB)

    @unittest.skipUnless(sys.platform == "linux", "macOS rejects ulimit -v")
    def test_address_space_limit(self):
        result = self.run_expr(
            CHAINED_ATTRSETS,
            limits=Limits(
                timeout=LIMIT_TIMEOUT, heap=None, wrapper=address_space_wrapper(2**30)
            ),
        )
        self.assertNotTimedOut(result)
        if self.evaluator is CPPNIX:
            self.assertEqual(result.signal, signal.SIGABRT)
            self.assertIn("std::bad_alloc", result.stderr)
        else:
            self.assertError(result, "out of memory")
        self.assertLess(result.peak_rss, 2**30)

    def test_no_heap_cap(self):
        evaluation = Evaluation(self.evaluator, Expression("1"), limits=Limits(heap=None))
        self.assertNotIn("GC_MAXIMUM_HEAP_SIZE", build_env(evaluation))
        self.assertEqual(evaluate(evaluation).exit_code, 0)

    def test_timeout_kills_children(self):
        script = (
            f"echo $$ > {self.tmp}/sh.pid; "
            f"sleep 600 & echo $! > {self.tmp}/sleep.pid; wait"
        )
        start = time.monotonic()
        result = self.run_expr(
            f'builtins.exec [ "/bin/sh" "-c" "{script}" ]',
            limits=Limits(timeout=2.0),
            options=UNSAFE_EXEC,
            env=HOST_PATH,
        )
        self.assertTrue(result.timed_out)
        self.assertEqual(result.signal, signal.SIGKILL)
        self.assertIsNone(result.exit_code)
        self.assertGreaterEqual(result.elapsed, 2.0)
        self.assertLess(time.monotonic() - start, 10.0)
        for name in ("sh", "sleep"):
            pid = int((self.tmp / f"{name}.pid").read_text())
            self.assertFalse(pid_exists(pid), f"{name} {pid} survived the timeout")

    def test_idle_timeout_kills_a_silent_evaluation(self):
        traces = []
        start = time.monotonic()
        result = self.run_expr(
            'builtins.trace "before" (builtins.exec [ "/bin/sh" "-c" "sleep 600" ])',
            limits=Limits(timeout=None, idle=1.0),
            options=UNSAFE_EXEC,
            env=HOST_PATH,
            on_trace=traces.append,
        )
        self.assertTrue(result.timed_out)
        self.assertEqual(result.signal, signal.SIGKILL)
        # The watchdog checks once a second, so the kill lands between 1 s
        # and 2 s. With 16 copies on 12 busy cores it took 2.2 s at most.
        self.assertLess(time.monotonic() - start, 10.0)
        self.assertEqual(traces, ["before"])

    def test_idle_timeout_restarts_on_each_line(self):
        # The run outlasts the idle timeout while no gap comes near it. With
        # 16 copies on 12 busy cores the first line came after 0.15 s at
        # most and the longest gap was 0.66 s, against 0.5 s of sleep.
        script = "for i in 1 2 3 4; do echo line >&2; sleep 1; done; echo 1"
        result = self.run_expr(
            f'builtins.exec [ "/bin/sh" "-c" "{script}" ]',
            limits=Limits(timeout=None, idle=3.0),
            options=UNSAFE_EXEC,
            env=HOST_PATH,
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertFalse(result.timed_out)
        self.assertGreaterEqual(result.elapsed, 4.0)

    def test_stray_child_after_exit(self):
        result = self.run_expr(
            'builtins.exec [ "/bin/sh" "-c" "sleep 600 >/dev/null 2>&1 & echo 1" ]',
            options=UNSAFE_EXEC,
            env=HOST_PATH,
        )
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "1")
        self.assertTrue(result.strays)
        self.assertFalse(result.timed_out)

    def test_read_only_store_writes_nothing(self):
        fixture = self.tmp / f"fixture-{uuid.uuid4().hex}.txt"
        fixture.write_text(f"{uuid.uuid4()}\n")
        result = self.run_expr(f'"${{{fixture}}}"')
        self.assertEqual(result.exit_code, 0, result.stderr)
        store_path = result.stdout.strip().strip('"')
        self.assertTrue(store_path.startswith("/nix/store/"))
        self.assertFalse(os.path.exists(store_path))
        self.assertNotIn("--read-write-mode", result.argv)

        result = self.run_expr(f'builtins.readFile "${{{fixture}}}"')
        self.assertEqual(result.exit_code, 1)

    def test_local_store_writes_under_root(self):
        fixture = self.tmp / f"fixture-{uuid.uuid4().hex}.txt"
        content = str(uuid.uuid4())
        fixture.write_text(content)
        root = self.tmp / "store"
        store = LocalStore(root)
        result = self.run_expr(f'"${{{fixture}}}"', store=store)
        self.assertEqual(result.exit_code, 0, result.stderr)
        store_path = result.stdout.strip().strip('"')
        self.assertFalse(os.path.exists(store_path))
        self.assertTrue((root / store_path.lstrip("/")).exists())

        result = self.run_expr(f'builtins.readFile "${{{fixture}}}"', store=store)
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f'"{content}"')

    def test_local_store_positions_name_the_store_dir(self):
        # Lix 2.95.4 reports a file read from a private store under the
        # store root, and the harness names it under the store directory.
        fixture = self.tmp / f"fixture-{uuid.uuid4().hex}.nix"
        fixture.write_text('\n  builtins.throw "boom"\n')
        root = self.tmp / "positions"
        result = self.run_expr(f'import "${{{fixture}}}"', store=LocalStore(root))
        self.assertError(result, "boom")
        store_dir = os.environ.get("NIX_STORE_DIR", "/nix/store")
        files = [f.file for f in result.trace if f.file and fixture.name in f.file]
        self.assertTrue(files, result.trace)
        for file in files:
            self.assertTrue(file.startswith(f"{store_dir}/"), file)
        self.assertNotIn(os.path.realpath(root), result.stderr)

    def test_output_limit_truncates_stdout(self):
        result = self.run_expr(
            'builtins.concatStringsSep "" (builtins.genList (x: "a") 100000)',
            output_limit=1000,
        )
        self.assertTrue(result.output_limited)
        self.assertTrue(result.stdout_truncated)
        self.assertLessEqual(len(result.stdout), 1000)
        self.assertFalse(result.timed_out)

    def test_output_limit_kills_the_evaluator(self):
        # Five million trace lines are more than 200 MB. The limit stops them at 1 MiB.
        result = self.run_expr(
            "builtins.foldl' (acc: i: builtins.trace \"line ${toString i}\" acc) null"
            " (builtins.genList (x: x) 5000000)",
            output_limit=MiB,
            limits=Limits(timeout=60, heap=None),
        )
        self.assertTrue(result.output_limited)
        self.assertEqual(result.signal, signal.SIGKILL)
        self.assertFalse(result.timed_out)
        self.assertLess(result.elapsed, 30)

    def test_trace_lines_before_throw(self):
        result = self.run_expr(
            "builtins.seq (builtins.foldl' (acc: i: builtins.trace"
            " \"line ${toString i}\" acc) null (builtins.genList (x: x) 3000))"
            ' (throw "after the traces")'
        )
        self.assertError(result, "after the traces")
        self.assertEqual(result.raw_msg, "after the traces")
        self.assertGreater(len(result.trace), 0)
        self.assertEqual(result.messages, 3001)

    def test_trace_lines_before_out_of_memory(self):
        # Neither the trace lines nor the out of memory line has a `raw_msg`.
        result = self.run_expr(
            'builtins.trace "before" (builtins.length (builtins.genList (x: x) 200000000))',
            limits=Limits(heap="64M"),
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIsNone(result.raw_msg)
        self.assertEqual(plain(result.error.msg).strip(), "error: out of memory")
        self.assertEqual(result.messages, 2)

    def test_line_limit(self):
        result = self.run_expr(
            'throw (builtins.concatStringsSep "" (builtins.genList (x: "a") 5000))',
            line_limit=1000,
        )
        self.assertEqual(result.exit_code, 1)
        self.assertTrue(result.line_limit_exceeded)
        self.assertIsNone(result.error)

    def test_long_error_line_is_parsed(self):
        # A `max-call-depth` error with `--show-trace` is one line of over
        # 1.5 MB on both evaluators.
        result = self.run_expr(
            'let f = n: if n == 0 then [ ] else [ "a" ] ++ f (n - 1); in f 100000'
        )
        self.assertFalse(result.line_limit_exceeded)
        self.assertGreater(len(result.trace), 1000)

    def test_evaluate_many_keeps_order(self):
        jobs = [
            Evaluation(self.evaluator, Expression(f"{i} * 3"), limits=Limits(timeout=30))
            for i in range(24)
        ]
        jobs[5] = Evaluation(self.evaluator, Expression('throw "five"'))
        results = list(evaluate_many(iter(jobs), jobs=4))
        self.assertEqual(len(results), 24)
        for i, result in enumerate(results):
            if i == 5:
                self.assertEqual(result.raw_msg, "five")
            else:
                self.assertEqual(result.stdout.strip(), str(i * 3))

    def test_evaluate_many_runs_concurrently(self):
        jobs = [
            Evaluation(
                self.evaluator,
                Expression('builtins.exec [ "/bin/sh" "-c" "sleep 1; echo 1" ]'),
                options=UNSAFE_EXEC,
                env=HOST_PATH,
            )
            for _ in range(4)
        ]
        start = time.monotonic()
        results = list(evaluate_many(jobs, jobs=4))
        self.assertTrue(all(r.exit_code == 0 for r in results))
        self.assertLess(time.monotonic() - start, 3.0)


HOST_SETTINGS = (
    "max-call-depth = 1000\n"
    "pure-eval = true\n"
    "restrict-eval = true\n"
    "abort-on-warn = true\n"
    "allow-unsafe-native-code-during-evaluation = true\n"
)

class IsolationCases:
    """A host config file and `NIX_CONFIG` change no outcome."""

    evaluator = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="evalanche-test-")).resolve()
        (self.tmp / "value.nix").write_text("7\n")
        # Each expression gives this value under the fixed settings, and
        # fails or gives another value under HOST_SETTINGS.
        self.cases = {
            "depth": (
                'let f = n: if n == 0 then [ ] else [ "a" ] ++ f (n - 1);'
                " in builtins.length (f 5000)",
                "5000",
            ),
            "warn": ('builtins.warn "careful" 1', "1"),
            "exec": ("builtins ? exec", "false"),
            "system": ("builtins ? currentSystem", "true"),
            "import": (f"import {self.tmp}/value.nix", "7"),
        }

    def host_env(self, files: bool, nix_config: bool) -> dict[str, str]:
        env = {}
        if files:
            system = self.tmp / "etc"
            user = self.tmp / "home" / ".config" / "nix"
            xdg = self.tmp / "xdg" / "nix"
            for directory in (system, user, xdg):
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "nix.conf").write_text(HOST_SETTINGS)
            env |= {
                "NIX_CONF_DIR": str(system),
                "NIX_USER_CONF_FILES": str(user / "nix.conf"),
                "XDG_CONFIG_DIRS": str(self.tmp / "xdg"),
            }
        if nix_config:
            env["NIX_CONFIG"] = HOST_SETTINGS
        return env

    def plain_run(self, text, env):
        """`nix-instantiate` with the host environment and no harness."""
        return subprocess.run(
            [str(self.evaluator.bin_dir() / "nix-instantiate"), "--eval", "--strict", "-E", text],
            env={**os.environ, "NIX_PATH": "", **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def check_isolated(self, env):
        for name, (text, expected) in self.cases.items():
            with self.subTest(name):
                # The host settings take effect without the harness.
                plain_result = self.plain_run(text, env)
                self.assertNotEqual(
                    (plain_result.returncode, plain_result.stdout.strip()), (0, expected)
                )
                with mock.patch.dict(os.environ, env):
                    result = evaluate(Evaluation(self.evaluator, Expression(text)))
                self.assertEqual(result.exit_code, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)

    def test_host_config_files(self):
        self.check_isolated(self.host_env(files=True, nix_config=False))

    def test_nix_config(self):
        self.check_isolated(self.host_env(files=False, nix_config=True))


class CppNixIsolation(IsolationCases, unittest.TestCase):
    evaluator = CPPNIX


class LixIsolation(IsolationCases, unittest.TestCase):
    evaluator = LIX


class CppNixHarness(HarnessCases, unittest.TestCase):
    evaluator = CPPNIX


class LixHarness(HarnessCases, unittest.TestCase):
    evaluator = LIX


class PlainErrorLineTests(unittest.TestCase):
    def read(self, data: bytes):
        stderr = _Stderr(io.BytesIO(data), _Budget(2**20, lambda: None), 2**20)
        text = stderr.text()
        return stderr, text

    def test_plain_stack_overflow_line_is_the_error_line(self):
        # The stderr of both evaluators on x86_64, as measured in #28.
        stderr, text = self.read(b"error: stack overflow (possible infinite recursion)\n")
        self.assertEqual(text, "error: stack overflow (possible infinite recursion)\n")
        self.assertEqual(stderr.errors.count, 1)
        error = stderr.errors.error
        self.assertIsNone(error.raw_msg)
        self.assertEqual(error.msg, "error: stack overflow (possible infinite recursion)")

    def test_nix_line_wins_over_the_plain_line(self):
        nix = json.dumps({"action": "msg", "level": 0, "msg": "error: x", "raw_msg": "x"})
        data = b"error: stack overflow (possible infinite recursion)\n@nix " + nix.encode() + b"\n"
        stderr, _ = self.read(data)
        self.assertEqual(stderr.errors.error.raw_msg, "x")

    def test_other_plain_lines_are_not_error_lines(self):
        stderr, _ = self.read(b"error: something else\nwarning: stack overflow\n")
        self.assertIsNone(stderr.errors.error)
        self.assertEqual(stderr.errors.count, 0)


class ArgvTests(unittest.TestCase):
    def test_argv_and_wrappers(self):
        argv = build_argv(
            Evaluation(
                CPPNIX,
                File(Path("/x.nix")),
                limits=Limits(wrapper=address_space_wrapper(2**30)),
                store=ReadOnlyStore(),
            )
        )
        self.assertEqual(argv[:4], ["/bin/sh", "-c", 'ulimit -v "$0" && exec "$@"', "1048576"])
        fixed = [arg for name, value in FIXED_SETTINGS for arg in ("--option", name, value)]
        self.assertEqual(
            argv[5:],
            [
                "--eval",
                "--strict",
                "--log-format",
                "internal-json",
                "--show-trace",
                *fixed,
                "--",
                "/x.nix",
            ],
        )
        self.assertEqual(cgroup_wrapper("512M")[-1], "--")
        self.assertIn("MemoryMax=512M", cgroup_wrapper("512M"))

    def test_options_follow_fixed_settings(self):
        argv = build_argv(
            Evaluation(
                CPPNIX,
                Expression("1"),
                store=ReadOnlyStore("local?root=/x"),
                options=(("max-call-depth", "5"),),
            )
        )
        self.assertEqual(len(FIXED_SETTINGS), 9)
        options = [argv[i + 1 : i + 3] for i, arg in enumerate(argv) if arg == "--option"]
        self.assertEqual(options[:9], [list(setting) for setting in FIXED_SETTINGS])
        self.assertEqual(options[9:], [["max-call-depth", "5"]])
        self.assertEqual(argv[argv.index("--store") + 1], "local?root=/x")
        self.assertNotIn("--read-write-mode", argv)

    def test_env_keeps_only_store_variables(self):
        host = {
            "HOME": "/home/someone",
            "NIX_CONFIG": "pure-eval = true",
            "NIX_CONF_DIR": "/etc/elsewhere",
            "NIX_USER_CONF_FILES": "/u/nix.conf",
            "NIX_ABORT_ON_WARN": "1",
            "NIX_STORE_DIR": "/s/store",
            "NIX_STATE_DIR": "/s/state",
            "NIX_REMOTE": "daemon",
            "XDG_CONFIG_DIRS": "/xdg",
        }
        with mock.patch.dict(os.environ, host):
            env = build_env(Evaluation(CPPNIX, Expression("1"), env={"EXTRA": "1"}))
        self.assertNotIn("NIX_CONFIG", env)
        self.assertNotIn("NIX_ABORT_ON_WARN", env)
        self.assertNotIn("XDG_CONFIG_DIRS", env)
        self.assertEqual(env["HOME"], "/home/someone")
        self.assertEqual(env["NIX_STORE_DIR"], "/s/store")
        self.assertEqual(env["NIX_STATE_DIR"], "/s/state")
        self.assertEqual(env["NIX_REMOTE"], "daemon")
        self.assertEqual(env["EXTRA"], "1")
        empty = env["NIX_CONF_DIR"]
        self.assertEqual(env["NIX_USER_CONF_FILES"], empty)
        self.assertEqual(env["XDG_CONFIG_HOME"], empty)
        self.assertEqual(os.listdir(empty), [])

    def test_jobs_must_be_positive(self):
        with self.assertRaises(ValueError):
            list(evaluate_many([], jobs=0))


if __name__ == "__main__":
    sys.exit(unittest.main())
