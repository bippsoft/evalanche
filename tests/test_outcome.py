"""Outcome class tests against the pinned evaluators.

Each class is produced by a real evaluation under both evaluators where the
host can produce it. Shapes this host cannot produce, such as the x86_64
stack overflow message or a cgroup kill, are built from the measured fields.
"""

import os
import signal
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from evalanche.evaluators import CPPNIX, LIX, pinned_lib
from evalanche.harness import Evaluation, Expression, File, Limits, Message, RawResult, evaluate
from evalanche.outcome import InternalCause, Kind, Outcome, classify, error_text, internal_cause

UNSAFE_EXEC = (("allow-unsafe-native-code-during-evaluation", "true"),)
HOST_PATH = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}

OPTIONS_MODULE = """{ lib, ... }: {
  options = {
    port = lib.mkOption { type = lib.types.port; };
    derived = lib.mkOption { type = lib.types.ints.positive; };
    a = lib.mkOption { type = lib.types.int; };
    name = lib.mkOption { type = lib.types.str; };
    count = lib.mkOption { type = lib.types.uniq lib.types.int; };
    fixed = lib.mkOption { type = lib.types.int; readOnly = true; };
    missing = lib.mkOption { type = lib.types.int; };
    tags = lib.mkOption { type = lib.types.listOf lib.types.int; };
    either = lib.mkOption { type = lib.types.either lib.types.int lib.types.str; };
  };
}
"""

DEEP_CALLS = 'let f = n: if n == 0 then [ ] else [ "a" ] ++ f (n - 1); in f 10000000'


def generated(n, body):
    return f'{{ _file = "<evalanche-generated-{n}>"; {body} }}'


def synthetic(**fields):
    """A result with the measured fields of a shape this host cannot run."""
    base = RawResult(
        evaluator="cppnix",
        argv=(),
        exit_code=None,
        signal=None,
        timed_out=False,
        output_limited=False,
        elapsed=0.1,
        peak_rss=0,
        stdout="",
        stderr="",
        stdout_truncated=False,
        stderr_truncated=False,
        error=None,
        messages=0,
        line_limit_exceeded=False,
        strays=False,
        pgid=0,
    )
    return replace(base, **fields)


def message(raw_msg, msg="\x1b[31;1merror:\x1b[0m"):
    return Message(msg=msg, raw_msg=raw_msg, file=None, line=None, column=None, trace=())


class OutcomeCases:
    evaluator = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="evalanche-test-")).resolve()
        self.module = self.tmp / "options.nix"
        self.module.write_text(OPTIONS_MODULE)

    def run_expr(self, text, **kwargs):
        return evaluate(Evaluation(self.evaluator, Expression(text), **kwargs))

    def modules(self, *definitions, attr):
        """Evaluate `config.<attr>` of the options module and `definitions`."""
        return self.run_expr(
            f"let lib = import {pinned_lib()}; config = (lib.evalModules {{ modules = "
            f"[ {self.module} {' '.join(definitions)} ]; }}).config; in config.{attr}"
        )

    def assertClass(self, result, expected, **kwargs):
        self.assertEqual(classify(result, **kwargs), expected, result.stderr[-500:])

    def test_success(self):
        self.assertClass(self.run_expr("{ a = 1; }"), Outcome.SUCCESS)

    def test_eval_error_from_throw(self):
        self.assertClass(self.run_expr('throw "planted"'), Outcome.EVAL_ERROR)

    def test_eval_error_from_abort(self):
        self.assertClass(self.run_expr('abort "planted"'), Outcome.EVAL_ERROR)

    def test_eval_error_from_infinite_recursion(self):
        self.assertClass(self.run_expr("let x = x; in x"), Outcome.EVAL_ERROR)

    def test_eval_error_after_trace_lines(self):
        result = self.run_expr(
            "builtins.seq (builtins.foldl' (acc: i: builtins.trace"
            ' "line ${toString i}" acc) null (builtins.genList (x: x) 3000))'
            ' (throw "after the traces")'
        )
        self.assertEqual(result.raw_msg, "after the traces")
        self.assertClass(result, Outcome.EVAL_ERROR)

    def test_stack_overflow_from_max_call_depth(self):
        result = self.run_expr(
            'let f = n: if n == 0 then [ ] else [ "a" ] ++ f (n - 1); in f 100000'
        )
        self.assertClass(result, Outcome.STACK_OVERFLOW)

    def test_stack_overflow_native(self):
        # SIGSEGV with no message on aarch64, and a message on x86_64.
        result = self.run_expr(DEEP_CALLS, options=(("max-call-depth", "100000000"),))
        self.assertClass(result, Outcome.STACK_OVERFLOW)

    def test_out_of_memory_without_raw_msg(self):
        result = self.run_expr(
            "builtins.length (builtins.genList (x: x) 200000000)", limits=Limits(heap="64M")
        )
        self.assertIsNone(result.raw_msg)
        self.assertClass(result, Outcome.OUT_OF_MEMORY)

    def test_out_of_memory_after_trace_lines(self):
        result = self.run_expr(
            'builtins.trace "before" (builtins.length (builtins.genList (x: x) 200000000))',
            limits=Limits(heap="64M"),
        )
        self.assertClass(result, Outcome.OUT_OF_MEMORY)

    def test_out_of_memory_incremental_growth(self):
        # SIGABRT with a plain text `std::bad_alloc` on CppNix, a message on Lix.
        result = self.run_expr(
            "builtins.seq (builtins.foldl' (acc: i: { inherit acc i; }) { }"
            " (builtins.genList (x: x) 10000000)) null",
            limits=Limits(heap="128M"),
        )
        self.assertClass(result, Outcome.OUT_OF_MEMORY)

    def test_timeout(self):
        result = self.run_expr(
            'builtins.exec [ "/bin/sh" "-c" "sleep 600" ]',
            limits=Limits(timeout=1.0),
            options=UNSAFE_EXEC,
            env=HOST_PATH,
        )
        self.assertClass(result, Outcome.TIMEOUT)

    def test_output_limit(self):
        result = self.run_expr(
            "builtins.foldl' (acc: i: builtins.trace \"line ${toString i}\" acc) null"
            " (builtins.genList (x: x) 5000000)",
            limits=Limits(heap=None),
            output_limit=2**20,
        )
        self.assertClass(result, Outcome.OUTPUT_LIMIT)

    def test_internal_error_from_line_limit(self):
        result = self.run_expr(
            'throw (builtins.concatStringsSep "" (builtins.genList (x: "a") 5000))',
            line_limit=1000,
        )
        self.assertClass(result, Outcome.INTERNAL_ERROR)
        self.assertIs(internal_cause(result, error_text(result), ()), InternalCause.LINE_LIMIT)

    def test_thrown_interrupt_text_is_an_eval_error(self):
        """Target code can throw the text an interrupt prints. The trace
        shows the throw, so the result is not an internal error."""
        result = self.run_expr('if true then throw "interrupted by the user" else 1')
        self.assertEqual(result.raw_msg, "interrupted by the user")
        self.assertClass(result, Outcome.EVAL_ERROR)

    def test_internal_error_from_unknown_generated_option(self):
        result = self.modules(generated(1, "nope = 1;"), attr="port")
        self.assertClass(result, Outcome.INTERNAL_ERROR)

    def test_internal_error_from_generated_parse_error(self):
        source = self.tmp / "generated.nix"
        source.write_text("{ port = 1 +; }\n")
        result = self.run_expr(f"import {source}")
        self.assertClass(result, Outcome.INTERNAL_ERROR, generated_sources={str(source)})
        self.assertClass(result, Outcome.EVAL_ERROR)

    def test_rejected_type_check(self):
        result = self.modules(generated(1, "port = -1;"), attr="port")
        self.assertClass(result, Outcome.REJECTED)

    def test_rejected_type_check_with_a_v2_merge(self):
        # `listOf` and `either` check through `merge.v2`, which words the
        # rejection with `TypeError: ` before the definitions.
        for definition, attr in (('tags = "a";', "tags"), ("either = null;", "either")):
            result = self.modules(generated(1, definition), attr=attr)
            self.assertIn("TypeError: ", error_text(result))
            self.assertClass(result, Outcome.REJECTED)

    def test_v2_type_check_on_a_target_definition_is_an_eval_error(self):
        target = self.tmp / "tags.nix"
        target.write_text('{ tags = "a"; }\n')
        result = self.modules(str(target), attr="tags")
        self.assertClass(result, Outcome.EVAL_ERROR)

    def test_type_check_on_a_target_definition_is_an_eval_error(self):
        # The target derives `derived` from a generated value, so the
        # rejection names the target file and blames the target.
        target = self.tmp / "derived.nix"
        target.write_text("{ config, ... }: { derived = config.a; }\n")
        result = self.modules(str(target), generated(1, "a = -1;"), attr="derived")
        self.assertIn(f"- In `{target}'", result.raw_msg)
        self.assertClass(result, Outcome.EVAL_ERROR)

    def test_rejected_conflict(self):
        target = self.tmp / "name.nix"
        target.write_text('{ name = "target"; }\n')
        result = self.modules(str(target), generated(1, 'name = "a";'), attr="name")
        self.assertClass(result, Outcome.REJECTED)

    def test_conflict_between_target_files_is_an_eval_error(self):
        first = self.tmp / "first.nix"
        second = self.tmp / "second.nix"
        first.write_text('{ name = "a"; }\n')
        second.write_text('{ name = "b"; }\n')
        result = self.modules(str(first), str(second), attr="name")
        self.assertClass(result, Outcome.EVAL_ERROR)

    def test_rejected_unique(self):
        result = self.modules(
            generated(1, "count = 1;"), generated(2, "count = 2;"), attr="count"
        )
        self.assertClass(result, Outcome.REJECTED)

    def test_rejected_read_only(self):
        result = self.modules(
            generated(1, "fixed = 1;"), generated(2, "fixed = 2;"), attr="fixed"
        )
        self.assertClass(result, Outcome.REJECTED)

    def test_assertion_failed(self):
        result = self.run_expr(
            f"(import {pinned_lib()}).asserts.checkAssertWarn"
            ' [ { assertion = false; message = "bad thing"; } ] [ ] 1'
        )
        self.assertClass(result, Outcome.ASSERTION_FAILED)

    def test_coverage_gap(self):
        result = self.modules(attr="missing")
        self.assertClass(result, Outcome.COVERAGE_GAP, coverage={"missing"})
        self.assertClass(result, Outcome.EVAL_ERROR, coverage={"port"})


class CppNixOutcome(OutcomeCases, unittest.TestCase):
    evaluator = CPPNIX


class LixOutcome(OutcomeCases, unittest.TestCase):
    evaluator = LIX

    def test_hyperlinks_are_stripped(self):
        # Lix 2.95.4 wraps attribute names in printed values in OSC 8 links
        # that name the host, even under `NO_COLOR=1`.
        source = self.tmp / "coerce.nix"
        source.write_text("let x = { alpha = 1; }; in x + 1\n")
        result = evaluate(Evaluation(LIX, File(source)))
        self.assertIn("\x1b]8;;file://", result.raw_msg)
        self.assertEqual(
            error_text(result), "cannot coerce a set to a string: { alpha = 1; }"
        )


class SyntheticShapes(unittest.TestCase):
    """Shapes measured on hosts or limits these tests do not run."""

    def test_x86_64_stack_overflow_message(self):
        result = synthetic(
            exit_code=1,
            error=message("stack overflow (possible infinite recursion)"),
            messages=1,
        )
        self.assertEqual(classify(result), Outcome.STACK_OVERFLOW)

    def test_cgroup_kill_is_out_of_memory(self):
        self.assertEqual(classify(synthetic(signal=signal.SIGKILL)), Outcome.OUT_OF_MEMORY)

    def test_timeout_is_not_out_of_memory(self):
        result = synthetic(signal=signal.SIGKILL, timed_out=True)
        self.assertEqual(classify(result), Outcome.TIMEOUT)

    def test_output_limit_comes_before_timeout(self):
        result = synthetic(signal=signal.SIGKILL, timed_out=True, output_limited=True)
        self.assertEqual(classify(result), Outcome.OUTPUT_LIMIT)

    def test_segfault_with_an_error_line_is_a_crash(self):
        result = synthetic(signal=signal.SIGSEGV, error=message("boom"), messages=1)
        self.assertEqual(classify(result), Outcome.CRASH)

    def test_other_signal_is_a_crash(self):
        self.assertEqual(classify(synthetic(signal=signal.SIGBUS)), Outcome.CRASH)

    def test_other_exit_code_is_a_crash(self):
        self.assertEqual(classify(synthetic(exit_code=2)), Outcome.CRASH)

    def test_plain_stack_overflow_line_is_a_stack_overflow(self):
        # Both evaluators on x86_64, as measured in #28.
        line = "error: stack overflow (possible infinite recursion)"
        self.assertEqual(
            classify(synthetic(exit_code=1, stderr=line + "\n")), Outcome.STACK_OVERFLOW
        )
        error = Message(msg=line, raw_msg=None, file=None, line=None, column=None, trace=())
        result = synthetic(exit_code=1, stderr=line + "\n", error=error, messages=1)
        self.assertEqual(classify(result), Outcome.STACK_OVERFLOW)

    def test_exit_1_without_an_error_line_is_a_crash(self):
        self.assertEqual(classify(synthetic(exit_code=1)), Outcome.CRASH)

    def test_interrupted_is_an_internal_error(self):
        result = synthetic(exit_code=1, error=message("interrupted by the user"), messages=1)
        self.assertEqual(classify(result), Outcome.INTERNAL_ERROR)
        self.assertIs(internal_cause(result, error_text(result), ()), InternalCause.INTERRUPTED)

    def test_kinds(self):
        self.assertEqual(Outcome.INTERNAL_ERROR.kind, Kind.INTERNAL)
        expected = {o for o in Outcome if o.kind is Kind.EXPECTED}
        self.assertEqual(
            {str(o) for o in expected},
            {"success", "rejected", "assertion-failed", "coverage-gap", "expected-error"},
        )
        self.assertEqual(len(Outcome), 12)


if __name__ == "__main__":
    unittest.main()
