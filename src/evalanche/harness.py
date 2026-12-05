"""Run one evaluation per evaluator process and report what happened.

Each evaluation is a `nix-instantiate --eval --strict` process in its own
session, so the process and every child it starts share one process group.
The Boehm heap is capped with `GC_MAXIMUM_HEAP_SIZE`, and a wall-clock timeout
kills the whole group. The result is raw. It records the exit status or
signal, the error line from `--log-format internal-json`, the elapsed time and
the peak RSS, and leaves classifying them to `evalanche.outcome`.

Every evaluation is isolated from the host Nix configuration. The evaluator
reads no `nix.conf`, `NIX_CONFIG` or registry. It runs with the evaluator
defaults, the fixed settings in `FIXED_SETTINGS`, and then
`Evaluation.options`, which win.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from evalanche.evaluators import Evaluator

DEFAULT_TIMEOUT = 10.0
DEFAULT_HEAP = "256M"
# Total bytes of stdout and stderr before the harness kills the evaluator.
DEFAULT_OUTPUT_LIMIT = 256 * 2**20
# Bytes in one stderr line. A `max-call-depth` error with `--show-trace` is
# one line of about 2.5 MB on CppNix 2.36.0.
DEFAULT_LINE_LIMIT = 64 * 2**20
# Bytes of plain text stderr kept in `RawResult.stderr`. `@nix` lines are
# parsed as they arrive and never kept.
PLAIN_STDERR_LIMIT = 2**20

# Settings passed as `--option` ahead of `Evaluation.options` on every
# evaluation, so that the argv and the evaluator versions describe the
# configuration completely. Each value is given even where it equals the
# default. Both evaluators know every name.
FIXED_SETTINGS: tuple[tuple[str, str], ...] = (
    ("experimental-features", "flakes"),
    ("max-call-depth", "10000"),
    ("nix-path", ""),
    ("pure-eval", "false"),
    ("restrict-eval", "false"),
    ("abort-on-warn", "false"),
    ("allow-unsafe-native-code-during-evaluation", "false"),
    ("allow-import-from-derivation", "false"),
    ("warn-dirty", "false"),
)

# The only host variables an evaluation receives. `HOME` holds the fetcher
# and tarball cache, and the rest locate the store.
PASSTHROUGH_ENV = (
    "HOME",
    "NIX_STORE_DIR",
    "NIX_STATE_DIR",
    "NIX_LOG_DIR",
    "NIX_REMOTE",
    "NIX_DAEMON_SOCKET_PATH",
)

# The line both evaluators print on x86_64 when their SIGSEGV handler
# recognises a native stack overflow. It is plain text on stderr, not an
# `@nix` line, since the handler bypasses the logger. They then exit 1.
STACK_OVERFLOW_LINE = "error: stack overflow (possible infinite recursion)"

# The start of the `msg` of a `builtins.trace` line on both evaluators.
TRACE_PREFIX = "trace: "

# Seconds to wait for a killed process group to disappear.
GROUP_EXIT_GRACE = 5.0


@dataclass(frozen=True)
class Expression:
    """Nix source text, passed with `-E`. Relative paths resolve against `cwd`."""

    text: str


@dataclass(frozen=True)
class File:
    """A Nix file, passed as a path argument after `os.path.realpath`."""

    path: Path


Source = Expression | File


@dataclass(frozen=True)
class ReadOnlyStore:
    """A store opened read-only. Store paths are computed and not written.

    `url` is passed as `--store` when it is set. Target loading reads it
    from the caller configuration, so that loading and evaluation use the
    same store.
    """

    url: str | None = None


@dataclass(frozen=True)
class LocalStore:
    """A private local store under `root`, opened read-write.

    The store root must contain no symlink, so the harness passes it after
    `os.path.realpath`. Both evaluators keep the store directory of
    `NIX_STORE_DIR`, or `/nix/store`, in the names of its paths and write
    them under `root/nix/store`. Lix 2.95.4 reports a position in a file it
    read from the store at that location, and CppNix 2.36.0 under the store
    directory. The harness rewrites the first form to the second, so that
    positions and messages name store paths the same way on both.
    """

    root: Path


Store = ReadOnlyStore | LocalStore


@dataclass(frozen=True)
class Limits:
    """Resource limits for one evaluation.

    `timeout` is in seconds, or `None` for no timeout. `heap` is the value of
    `GC_MAXIMUM_HEAP_SIZE`, or `None` for no cap. It bounds only the Boehm
    heap. `wrapper` is an argv prefix that runs the evaluator under a further
    limit, such as `address_space_wrapper` or `cgroup_wrapper` on Linux. The
    wrapper must exec the evaluator in place so that the process it starts
    stays the group leader. `idle` is in seconds, or `None`. When it is set,
    the harness kills the group once no stderr line has arrived for that
    long, and the result shows it as a timeout.
    """

    timeout: float | None = DEFAULT_TIMEOUT
    heap: str | None = DEFAULT_HEAP
    wrapper: tuple[str, ...] = ()
    idle: float | None = None


def address_space_wrapper(limit_bytes: int) -> tuple[str, ...]:
    """An argv prefix that sets `ulimit -v` before exec. Linux only, since macOS rejects it."""
    kib = max(1, limit_bytes // 1024)
    return ("/bin/sh", "-c", 'ulimit -v "$0" && exec "$@"', str(kib))


def cgroup_wrapper(memory_max: str) -> tuple[str, ...]:
    """An argv prefix that runs the evaluator in a transient systemd user scope.

    The scope has `MemoryMax=memory_max` and no swap. The kernel kills the
    scope with SIGKILL and no message when it exceeds the limit. This needs a
    systemd user manager with the `memory` controller delegated.
    """
    return (
        "systemd-run",
        "--user",
        "--scope",
        "--quiet",
        "-p",
        f"MemoryMax={memory_max}",
        "-p",
        "MemorySwapMax=0",
        "--",
    )


@dataclass(frozen=True)
class Evaluation:
    """One evaluation of `source` under `evaluator`.

    With `json` the evaluator prints the value with `--json`. `options`
    follow `FIXED_SETTINGS`, and `env` applies over the isolated
    environment. When stdout and stderr together pass `output_limit` bytes
    the harness kills the process group. A stderr line longer than
    `line_limit` bytes is skipped and recorded in the result. `on_trace`
    receives the text of each `builtins.trace` line as it arrives, without
    its `trace: ` prefix.
    """

    evaluator: Evaluator
    source: Source
    limits: Limits = Limits()
    store: Store = ReadOnlyStore()
    options: tuple[tuple[str, str], ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    cwd: Path | None = None
    output_limit: int = DEFAULT_OUTPUT_LIMIT
    line_limit: int = DEFAULT_LINE_LIMIT
    json: bool = False
    on_trace: Callable[[str], None] | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Frame:
    """One entry of a message's `trace` array."""

    raw_msg: str
    file: str | None
    line: int | None
    column: int | None


@dataclass(frozen=True)
class Message:
    """One level 0 `msg` line from `--log-format internal-json`.

    `raw_msg` and `msg` keep the ANSI codes the evaluator writes.
    """

    msg: str
    raw_msg: str | None
    file: str | None
    line: int | None
    column: int | None
    trace: tuple[Frame, ...]


@dataclass(frozen=True)
class RawResult:
    """What one evaluator process did.

    Exactly one of `exit_code` and `signal` is set. A harness timeout shows
    as `timed_out` with `signal` set to SIGKILL. `output_limited` is true
    when stdout and stderr passed the output limit, and the harness then
    killed the group in the same way. `peak_rss` is in bytes and covers the
    evaluator process and any children it waited for. `strays` is true when
    processes were still in the group after the evaluator exited. The
    harness kills them before it returns.

    `error` is the error line, chosen by the rule in `ErrorLine`. `messages` counts every level 0 `msg` line, including
    the error line. `stderr` holds the plain text lines only, up to
    `PLAIN_STDERR_LIMIT` bytes. `line_limit_exceeded` is true when a stderr
    line was longer than the line limit.
    """

    evaluator: str
    argv: tuple[str, ...]
    exit_code: int | None
    signal: int | None
    timed_out: bool
    output_limited: bool
    elapsed: float
    peak_rss: int
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    error: Message | None
    messages: int
    line_limit_exceeded: bool
    strays: bool
    pgid: int

    @property
    def raw_msg(self) -> str | None:
        return self.error.raw_msg if self.error else None

    @property
    def trace(self) -> tuple[Frame, ...]:
        return self.error.trace if self.error else ()


def real_path(path: Path | str) -> str:
    """`path` with every symlink resolved.

    CppNix 2.36.0 reports every position in a file reached through a
    symlink as line 1, with the byte offset plus 1 as the column. Lix 2.95.4
    reports the true line either way. macOS puts `/var` and `/tmp` behind
    symlinks.
    """
    return os.path.realpath(path)


def local_store_url(root: Path) -> str:
    """The `--store` value that opens `LocalStore(root)`."""
    return f"local?root={real_path(root)}"


def store_location(evaluation: Evaluation) -> tuple[str, str] | None:
    """The prefix under which a `LocalStore` keeps its paths on disk, and
    the store directory prefix that names them, or None for another store."""
    if not isinstance(evaluation.store, LocalStore):
        return None
    store_dir = evaluation.env.get("NIX_STORE_DIR") or os.environ.get("NIX_STORE_DIR")
    logical = (store_dir or "/nix/store").rstrip("/") + "/"
    return f"{real_path(evaluation.store.root)}/nix/store/", logical


def _named_in_store(message: Message | None, location: tuple[str, str]) -> Message | None:
    """`message` with every on-disk store location replaced by the store
    directory."""
    if message is None:
        return None
    disk, logical = location

    def text(value):
        return value.replace(disk, logical) if isinstance(value, str) else value

    return Message(
        msg=text(message.msg),
        raw_msg=text(message.raw_msg),
        file=text(message.file),
        line=message.line,
        column=message.column,
        trace=tuple(
            Frame(text(f.raw_msg), text(f.file), f.line, f.column) for f in message.trace
        ),
    )


def build_argv(evaluation: Evaluation) -> list[str]:
    argv = [
        *evaluation.limits.wrapper,
        str(evaluation.evaluator.bin_dir() / "nix-instantiate"),
        "--eval",
        "--strict",
        "--log-format",
        "internal-json",
        "--show-trace",
    ]
    if evaluation.json:
        argv.append("--json")
    match evaluation.store:
        case ReadOnlyStore(None):
            pass
        case ReadOnlyStore(url):
            argv += ["--store", url]
        case LocalStore(root):
            argv += ["--read-write-mode", "--store", local_store_url(root)]
    for name, value in (*FIXED_SETTINGS, *evaluation.options):
        argv += ["--option", name, value]
    match evaluation.source:
        case Expression(text):
            argv += ["-E", text]
        case File(path):
            argv += ["--", real_path(path)]
    return argv


_config_dir: str | None = None
_config_lock = threading.Lock()


def config_dir() -> str:
    """An empty directory the harness owns, removed at exit.

    `NIX_CONF_DIR`, `NIX_USER_CONF_FILES` and `XDG_CONFIG_HOME` point at it,
    so the evaluator finds no `nix.conf` and no `registry.json`.
    """
    global _config_dir
    with _config_lock:
        if _config_dir is None:
            _config_dir = real_path(tempfile.mkdtemp(prefix="evalanche-config-"))
            atexit.register(shutil.rmtree, _config_dir, ignore_errors=True)
        return _config_dir


def build_env(evaluation: Evaluation) -> dict[str, str]:
    """The evaluator environment, built from nothing but `PASSTHROUGH_ENV`."""
    empty = config_dir()
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/homeless-shelter",
        "NIX_PATH": "",
        "NIX_CONF_DIR": empty,
        "NIX_USER_CONF_FILES": empty,
        "XDG_CONFIG_HOME": empty,
        "NO_COLOR": "1",
        "TERM": "dumb",
    }
    env.update((name, os.environ[name]) for name in PASSTHROUGH_ENV if name in os.environ)
    if evaluation.limits.heap is not None:
        env["GC_MAXIMUM_HEAP_SIZE"] = evaluation.limits.heap
    env.update(evaluation.env)
    return env


# SGR colour codes, and OSC 8 hyperlinks ended by ST or BEL. Lix 2.95.4
# wraps attribute names in printed values in OSC 8 links to
# `file://<hostname>/<path>#<line>`, even under `NO_COLOR=1`.
ANSI = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;[^\x07\x1b]*(?:\x07|\x1b\\)")


def strip_ansi(text: str) -> str:
    """`text` without colour codes and hyperlinks."""
    return ANSI.sub("", text)


def parse_message(line: bytes) -> Message | None:
    """The level 0 `msg` line in `line`, or None for any other line."""
    if not line.startswith(b"@nix "):
        return None
    try:
        obj = json.loads(line[5:])
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("action") != "msg" or obj.get("level") != 0:
        return None
    frames = tuple(
        Frame(
            raw_msg=str(f.get("raw_msg", "")),
            file=f.get("file"),
            line=f.get("line"),
            column=f.get("column"),
        )
        for f in obj.get("trace") or ()
        if isinstance(f, dict)
    )
    return Message(
        msg=str(obj.get("msg", "")),
        raw_msg=obj.get("raw_msg"),
        file=obj.get("file"),
        line=obj.get("line"),
        column=obj.get("column"),
        trace=frames,
    )


def plain_message(line: bytes) -> Message | None:
    """The message for a plain text stderr line that is an error line."""
    text = strip_ansi(line.decode(errors="replace")).strip()
    if text != STACK_OVERFLOW_LINE:
        return None
    return Message(msg=text, raw_msg=None, file=None, line=None, column=None, trace=())


class ErrorLine:
    """Picks the error line from level 0 messages as they arrive.

    The error line is the last message with a non-empty `raw_msg`. If there
    is none, it is the last message whose `msg`, with ANSI codes removed,
    starts with `error:`. `builtins.trace` output is a level 0 message with
    an empty `raw_msg` and a `msg` that starts with `trace:`, so it never
    counts. Out of memory under a heap cap is `error: out of memory` with no
    `raw_msg`. The plain text `STACK_OVERFLOW_LINE` counts as a message
    with that `msg` and no `raw_msg`.
    """

    def __init__(self) -> None:
        self.with_raw: Message | None = None
        self.with_prefix: Message | None = None
        self.count = 0

    def add(self, message: Message) -> None:
        self.count += 1
        if message.raw_msg:
            self.with_raw = message
        elif strip_ansi(message.msg).startswith("error:"):
            self.with_prefix = message

    @property
    def error(self) -> Message | None:
        return self.with_raw or self.with_prefix


class _Budget:
    """The output limit shared by the stdout and stderr readers."""

    def __init__(self, limit: int, on_exceeded) -> None:
        self.limit = limit
        self.used = 0
        self.exceeded = False
        self.lock = threading.Lock()
        self.on_exceeded = on_exceeded

    def take(self, size: int) -> bool:
        """Count `size` bytes, and return False once the limit is passed."""
        with self.lock:
            self.used += size
            if self.used <= self.limit:
                return True
            first = not self.exceeded
            self.exceeded = True
        if first:
            self.on_exceeded()
        return False


class _Stdout:
    """Drains stdout on a thread and keeps it while the budget lasts."""

    def __init__(self, stream, budget: _Budget):
        self.chunks: list[bytes] = []
        self.truncated = False
        self.budget = budget
        self.thread = threading.Thread(target=self._drain, args=(stream,), daemon=True)
        self.thread.start()

    def _drain(self, stream) -> None:
        with stream:
            for data in iter(lambda: stream.read(65536), b""):
                if self.truncated or not self.budget.take(len(data)):
                    self.truncated = True
                    continue
                self.chunks.append(data)

    def text(self) -> str:
        self.thread.join()
        return b"".join(self.chunks).decode(errors="replace")


class _Stderr:
    """Reads stderr line by line on a thread.

    Each `@nix` line is parsed as it arrives and only the error line is
    kept. Plain text lines are kept up to `PLAIN_STDERR_LIMIT` bytes. A line
    longer than `line_limit` is skipped to its end.
    """

    def __init__(self, stream, budget: _Budget, line_limit: int, on_trace=None):
        self.on_trace = on_trace
        # The monotonic time of the last line, read by the idle watchdog.
        self.last_line = time.monotonic()
        self.plain: list[bytes] = []
        self.plain_size = 0
        self.truncated = False
        self.line_limit_exceeded = False
        self.errors = ErrorLine()
        self.budget = budget
        self.line_limit = line_limit
        self.thread = threading.Thread(target=self._drain, args=(stream,), daemon=True)
        self.thread.start()

    def _drain(self, stream) -> None:
        with stream:
            while True:
                line = stream.readline(self.line_limit + 1)
                if not line:
                    return
                self.last_line = time.monotonic()
                within = self.budget.take(len(line))
                if len(line) > self.line_limit and not line.endswith(b"\n"):
                    self.line_limit_exceeded = True
                    self._skip_line(stream)
                    continue
                if not within:
                    self.truncated = True
                    continue
                message = parse_message(line)
                if message is not None:
                    self.errors.add(message)
                    if self.on_trace is not None and message.msg.startswith(TRACE_PREFIX):
                        self.on_trace(message.msg[len(TRACE_PREFIX) :])
                elif not line.startswith(b"@nix "):
                    self._keep(line)
                    plain = plain_message(line)
                    if plain is not None:
                        self.errors.add(plain)

    def _skip_line(self, stream) -> None:
        while True:
            rest = stream.readline(65536)
            self.budget.take(len(rest))
            if not rest or rest.endswith(b"\n"):
                return

    def _keep(self, line: bytes) -> None:
        room = PLAIN_STDERR_LIMIT - self.plain_size
        if len(line) > room:
            self.truncated = True
            line = line[:room]
        if line:
            self.plain.append(line)
            self.plain_size += len(line)

    def text(self) -> str:
        self.thread.join()
        return b"".join(self.plain).decode(errors="replace")


def _group_alive(pgid: int) -> bool | None:
    """True if the group has a member we can signal, False if it is gone.

    None means signalling the group fails with EPERM. Darwin returns that
    for a group whose members are all zombies waiting to be reaped.
    """
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    return True


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _peak_rss_bytes(ru_maxrss: int) -> int:
    # Darwin reports bytes and Linux reports KiB.
    return ru_maxrss if sys.platform == "darwin" else ru_maxrss * 1024


def evaluate(evaluation: Evaluation) -> RawResult:
    """Run one evaluation and wait for its process group to be gone."""
    argv = build_argv(evaluation)
    start = time.monotonic()
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=build_env(evaluation),
        cwd=None if evaluation.cwd is None else real_path(evaluation.cwd),
        start_new_session=True,
    )
    pgid = proc.pid
    timed_out = threading.Event()
    reaped = threading.Lock()
    leader_alive = True

    def kill(reason: threading.Event | None) -> None:
        # The leader is not reaped while this holds the lock, so its pid is
        # still the group id and the signal cannot reach a reused pid.
        # A leader that has exited and waits to be reaped was not killed.
        with reaped:
            if not leader_alive:
                return
            exited = os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if exited is None and reason is not None:
                reason.set()
            _kill_group(pgid)

    def on_timeout() -> None:
        kill(timed_out)

    budget = _Budget(evaluation.output_limit, lambda: kill(None))
    stdout = _Stdout(proc.stdout, budget)
    stderr = _Stderr(proc.stderr, budget, evaluation.line_limit, evaluation.on_trace)

    timer = None
    if evaluation.limits.timeout is not None:
        timer = threading.Timer(evaluation.limits.timeout, on_timeout)
        timer.daemon = True
        timer.start()
    finished = threading.Event()
    idle = evaluation.limits.idle
    if idle is not None:

        def watch() -> None:
            while not finished.wait(min(idle, 1.0)):
                if time.monotonic() - stderr.last_line > idle:
                    kill(timed_out)
                    return

        threading.Thread(target=watch, daemon=True).start()
    try:
        # Wait without reaping, then reap under the lock.
        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        with reaped:
            _, status, rusage = os.wait4(proc.pid, 0)
            leader_alive = False
    finally:
        finished.set()
        if timer is not None:
            timer.cancel()
    elapsed = time.monotonic() - start
    proc.returncode = os.waitstatus_to_exitcode(status)
    # A leader already inside exit when SIGKILL arrives keeps its own status,
    # and the result reports that status rather than a timeout.
    killed = (
        timed_out.is_set()
        and os.WIFSIGNALED(status)
        and os.WTERMSIG(status) == signal.SIGKILL
    )

    # Children can outlive the evaluator. They keep the group id, and the
    # kernel does not hand out a pid that is still a group id, so killpg is
    # safe after the leader is reaped.
    state = _group_alive(pgid)
    strays = state is True
    deadline = time.monotonic() + GROUP_EXIT_GRACE
    while state is not False:
        if state:
            _kill_group(pgid)
        if time.monotonic() > deadline:
            if state:
                raise RuntimeError(f"process group {pgid} survived SIGKILL")
            break
        time.sleep(0.01)
        state = _group_alive(pgid)

    out = stdout.text()
    err = stderr.text()
    error = stderr.errors.error
    location = store_location(evaluation)
    if location is not None:
        error = _named_in_store(error, location)
        err = err.replace(*location)
    return RawResult(
        evaluator=evaluation.evaluator.name,
        argv=tuple(argv),
        exit_code=os.WEXITSTATUS(status) if os.WIFEXITED(status) else None,
        signal=os.WTERMSIG(status) if os.WIFSIGNALED(status) else None,
        timed_out=killed,
        output_limited=budget.exceeded,
        elapsed=elapsed,
        peak_rss=_peak_rss_bytes(rusage.ru_maxrss),
        stdout=out,
        stderr=err,
        stdout_truncated=stdout.truncated,
        stderr_truncated=stderr.truncated,
        error=error,
        messages=stderr.errors.count,
        line_limit_exceeded=stderr.line_limit_exceeded,
        strays=strays,
        pgid=pgid,
    )


def evaluate_many(evaluations: Iterable[Evaluation], jobs: int) -> Iterator[RawResult]:
    """Run evaluations `jobs` at a time and yield results in input order.

    At most `2 * jobs` evaluations are taken from the iterable ahead of the
    results consumed, so a generator of candidates is not drained up front.
    """
    if jobs < 1:
        raise ValueError("jobs must be at least 1")
    pending: deque[Future[RawResult]] = deque()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for evaluation in evaluations:
            pending.append(pool.submit(evaluate, evaluation))
            if len(pending) >= 2 * jobs:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()

