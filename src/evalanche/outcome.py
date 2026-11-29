"""Assign one outcome class to each raw harness result.

`classify` checks the classes in a fixed order and the first match wins.
The order and the recognised shapes were measured on CppNix 2.36.0 and Lix
2.95.4 at nixpkgs `2786a2a`.

`expected-error` is the class of an error that an `expect` hint entry
matches. It is checked in place of `eval-error`, so a match never forms a
signature, and the fuzz loop treats it like `rejected`.
"""

from __future__ import annotations

import enum
import re
import signal
from collections.abc import Callable, Collection

from evalanche.harness import STACK_OVERFLOW_LINE, Message, RawResult, strip_ansi

GENERATED_FILE = re.compile(r"<evalanche-generated-\d+>")


class Kind(enum.Enum):
    EXPECTED = "expected"
    BUG_CANDIDATE = "bug-candidate"
    INTERNAL = "internal"


class Outcome(enum.Enum):
    """The outcome classes, in the order `classify` checks them."""

    INTERNAL_ERROR = "internal-error"
    OUTPUT_LIMIT = "output-limit"
    TIMEOUT = "timeout"
    OUT_OF_MEMORY = "out-of-memory"
    STACK_OVERFLOW = "stack-overflow"
    SUCCESS = "success"
    REJECTED = "rejected"
    ASSERTION_FAILED = "assertion-failed"
    COVERAGE_GAP = "coverage-gap"
    EXPECTED_ERROR = "expected-error"
    EVAL_ERROR = "eval-error"
    CRASH = "crash"

    def __str__(self) -> str:
        return self.value

    @property
    def kind(self) -> Kind:
        if self is Outcome.INTERNAL_ERROR:
            return Kind.INTERNAL
        if self in EXPECTED:
            return Kind.EXPECTED
        return Kind.BUG_CANDIDATE

    @property
    def has_message(self) -> bool:
        """False for the classes that sign without an error line."""
        return self not in (
            Outcome.TIMEOUT,
            Outcome.OUT_OF_MEMORY,
            Outcome.OUTPUT_LIMIT,
            Outcome.CRASH,
        )


EXPECTED = frozenset(
    {
        Outcome.SUCCESS,
        Outcome.REJECTED,
        Outcome.ASSERTION_FAILED,
        Outcome.COVERAGE_GAP,
        Outcome.EXPECTED_ERROR,
    }
)

UNKNOWN_OPTION = re.compile(r"The option `.*' does not exist\. Definition values:", re.S)
# A type with a `v2` merge, such as `listOf`, `attrsOf`, `nullOr`, `either`
# or `addCheck` in the pinned lib, puts `TypeError: ` and the head error of
# its check before the definitions.
TYPE_CHECK = re.compile(
    r"A definition for option `.*' is not of type `.*'\. (?:TypeError: .*)?Definition values:",
    re.S,
)
READ_ONLY = re.compile(r"The option `.*' is read-only, but it's set multiple times\.", re.S)
CONFLICT = re.compile(r"The option `.*' has conflicting definition values:", re.S)
UNIQUE = re.compile(
    r"The option `.*' is defined multiple times while it's expected to be unique\.", re.S
)
DEFINITION_FILE = re.compile(r"^- In `(.*?)'", re.M)
COVERAGE_GAP = re.compile(r"The option `(.*)' was accessed but has no value defined")


def error_text(result: RawResult) -> str | None:
    """The error line with ANSI codes removed, from `raw_msg` when it has one."""
    error = result.error
    if error is None:
        return None
    return strip_ansi(error.raw_msg or error.msg)


def definition_files(text: str) -> list[str]:
    """The files listed in a `Definition values` block."""
    return DEFINITION_FILE.findall(text)


def is_generated(file: str) -> bool:
    return GENERATED_FILE.fullmatch(file) is not None


def classify(
    result: RawResult,
    *,
    coverage: Collection[str] = (),
    generated_sources: Collection[str] = (),
    expect: Callable[[RawResult], bool] | None = None,
) -> Outcome:
    """The outcome class of `result`.

    `coverage` holds the option paths, as the module system prints them,
    whose missing value is a coverage gap. `generated_sources` holds the
    file names that carry generated Nix text, so that a parse error in one
    is an internal error. `expect` tells whether an `expect` entry matches
    an error that would otherwise be `eval-error`.
    """
    text = error_text(result)

    if internal_error(result, text, generated_sources):
        return Outcome.INTERNAL_ERROR
    if result.output_limited:
        return Outcome.OUTPUT_LIMIT
    if result.timed_out:
        return Outcome.TIMEOUT
    if out_of_memory(result, text):
        return Outcome.OUT_OF_MEMORY
    if stack_overflow(result, text):
        return Outcome.STACK_OVERFLOW
    if result.exit_code == 0:
        return Outcome.SUCCESS
    if result.exit_code == 1 and text is not None:
        if rejected(text):
            return Outcome.REJECTED
        if text.startswith("\nFailed assertions:"):
            return Outcome.ASSERTION_FAILED
        gap = COVERAGE_GAP.match(text)
        if gap is not None and gap.group(1) in coverage:
            return Outcome.COVERAGE_GAP
        if expect is not None and expect(result):
            return Outcome.EXPECTED_ERROR
        return Outcome.EVAL_ERROR
    return Outcome.CRASH


class InternalCause(enum.Enum):
    """Why a result is an `internal-error`. Only `LINE_LIMIT` comes from
    the target, and the others blame evalanche or the user."""

    LINE_LIMIT = "line-limit"
    INTERRUPTED = "interrupted"
    UNKNOWN_OPTION = "unknown-option"
    SYNTAX_ERROR = "syntax-error"


# The frame each evaluator puts on a `throw` from Nix code: CppNix 2.36.0
# names the builtin and Lix 2.95.4 names an explicit throw.
THROW_FRAMES = ("while calling the 'throw' builtin", "caused by explicit throw")


def internal_error(
    result: RawResult, text: str | None, generated_sources: Collection[str]
) -> bool:
    return internal_cause(result, text, generated_sources) is not None


def internal_cause(
    result: RawResult, text: str | None, generated_sources: Collection[str]
) -> InternalCause | None:
    """The cause of an `internal-error`, or None for any other class."""
    if result.line_limit_exceeded:
        return InternalCause.LINE_LIMIT
    if text is None:
        return None
    # Target code can throw this text. The trace then shows the throw, and
    # the result is an ordinary `eval-error`.
    if "interrupted by the user" in text and not thrown(result):
        return InternalCause.INTERRUPTED
    # A freeform submodule accepts an unknown name, so this message means
    # the generator defined an option that is not there.
    if UNKNOWN_OPTION.match(text) and any(map(is_generated, definition_files(text))):
        return InternalCause.UNKNOWN_OPTION
    error = result.error
    if (
        text.startswith("syntax error")
        and error is not None
        and error_file(error) in generated_sources
    ):
        return InternalCause.SYNTAX_ERROR
    return None


def thrown(result: RawResult) -> bool:
    """Whether the innermost trace frame is a `throw` in Nix code."""
    trace = result.trace
    return bool(trace) and strip_ansi(trace[0].raw_msg).strip() in THROW_FRAMES


def error_file(error: Message) -> str | None:
    """The file of a message without the `:LINE:COLUMN` both evaluators append."""
    if error.file is None:
        return None
    suffix = f":{error.line}:{error.column}"
    return error.file.removesuffix(suffix)


def out_of_memory(result: RawResult, text: str | None) -> bool:
    if text is not None and (text == "out of memory" or text.startswith("error: out of memory")):
        return True
    # CppNix under a heap cap aborts with a plain text `std::bad_alloc`.
    if result.signal == signal.SIGABRT and "std::bad_alloc" in result.stderr:
        return True
    # A SIGKILL that is not a harness kill comes from a memory limit, such
    # as a cgroup.
    return result.signal == signal.SIGKILL


def stack_overflow(result: RawResult, text: str | None) -> bool:
    if text is not None and (
        "max-call-depth exceeded" in text
        or "stack overflow (possible infinite recursion)" in text
    ):
        return True
    # On x86_64 both evaluators print a plain text line and exit 1.
    if result.exit_code == 1 and STACK_OVERFLOW_LINE in result.stderr:
        return True
    # On aarch64 both evaluators die with SIGSEGV and print nothing.
    return result.signal == signal.SIGSEGV and text is None


def rejected(text: str) -> bool:
    """A module-system rejection that blames a generated definition."""
    files = definition_files(text)
    if not files:
        return False
    if TYPE_CHECK.match(text) or READ_ONLY.match(text):
        return all(map(is_generated, files))
    if CONFLICT.match(text) or UNIQUE.match(text):
        return any(map(is_generated, files))
    return False
