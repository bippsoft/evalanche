"""The fixture catalogue from #29.

Each row names a fixture target in `tests/fixtures/fuzz`, the arguments it
runs with, its seed and `--max-examples`, and the result the run must give.
`tests/test_catalogue_merge.py` runs the rows with a `merge` property in
the `catalogue-merge` flake check, `tests/test_catalogue.py` runs every other
row in the `catalogue` check, and `tests/seed_catalogue.py` measures the
rows outside them. The split keeps each check within its budget (#96).

- **Planted rows** exit 1 with exactly the listed signatures. Each signature
  has its exact components, its shrunk definitions, and the exit code of its
  reproducer on each evaluator.
- **Clean rows** exit 0 with no signature, the listed coverage entries, and
  the listed classes in `run.outcomes`.
- **Stopping rows** exit 2 with the listed text on stderr.
- **Matched rows** exit 0 with no signature and the listed known
  divergences in the JSON `divergences` array.

A merge row that needs a lib regression carries a lib patch, an exact old
line and new line. The row copies `merge/` into its working directory,
writes the pinned `lib/modules.nix` there with the line replaced, and fails
unless the old line occurs exactly once, so a lib bump that moves a line
fails by name. `merge/lib.nix` loads the patched copy.

`first_find` is the worst first-find count over seeds 1 to 20, and
`max_examples` is 4 times it, kept between 50 and 500. The first-find limit
from #30 holds every planted row to a worst count of 250, a quarter of the
default run length. Clean rows run 200 examples and have no first-find
count. A generator change that makes a bug
harder to reach shows as a diff of these two numbers.

A row's expectation checks the run itself, so a later property adds rows and
expectation classes here without changing the test.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from evalanche.evaluators import EVALUATORS, pinned_lib
from evalanche.signature import Signature

import reproduce

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fuzz"

MIN_EXAMPLES = 50
MAX_EXAMPLES = 500
CLEAN_EXAMPLES = 200
CAP_FACTOR = 4
FIRST_FIND_LIMIT = 250

# A reproducer expected to run longer than the run's evaluation timeout is
# recorded as this instead of an exit code.
TIMEOUT = "timeout"
# The timeout of every other reproducer. Its `run` line carries no output
# limit, so an output-limit reproducer prints all its trace lines, hundreds
# of megabytes, and runs far longer than one evaluation in the run (#107).
REPRODUCER_TIMEOUT = 120


def cap(first_find: int) -> int:
    """The `--max-examples` of a planted row from its worst first-find count."""
    return min(MAX_EXAMPLES, max(MIN_EXAMPLES, CAP_FACTOR * first_find))


@dataclass(frozen=True)
class Run:
    """One finished `evalanche fuzz` process."""

    code: int
    stdout: str
    stderr: str

    def report(self) -> dict:
        return json.loads(self.stdout)


# Expectations.


@dataclass(frozen=True)
class Expected:
    """What a planted row must report for one signature.

    `position` is `file:line` relative to the target root, or None when no
    frame lies in the target. `paths` replaces the message, option and
    position for a class without a message. `grouping` is set for a
    `differential` signature, and `type` names the refusing type of an
    `invalid-accepted` verdict. `definitions` are the shrunk definitions as
    the human report prints them. `reproducer` maps each evaluator to the
    exit code of the reproducer run with its `run` line, minus the signal
    number for a signal, or `TIMEOUT`. `expected` is text that the
    reproducer's `expected` header line holds.
    """

    property: str
    outcome: str
    definitions: tuple[str, ...]
    reproducer: dict[str, int | str]
    message: str | None = None
    option: str | None = None
    position: str | None = None
    paths: tuple[str, ...] | None = None
    found_by: str | None = None
    grouping: str | None = None
    type: str | None = None
    expected: str | None = None
    relation: str | None = None

    def signature(self) -> Signature:
        return Signature(
            self.property,
            self.outcome,
            self.message,
            self.option,
            self.position,
            self.paths,
            grouping=self.grouping,
            type=self.type,
            relation=self.relation,
        )


@dataclass(frozen=True)
class Records:
    """The report records every row checks.

    `coverage` is the exact coverage list as `(path, reason)` pairs. The
    classes in `outcomes` must appear in `run.outcomes` for CppNix. The
    hint records are the paths covered by a hint and the messages of the
    `expect` entries listed as unused.
    """

    coverage: tuple[tuple[str, str], ...] = ()
    outcomes: frozenset[str] = frozenset()
    covered_by_hint: tuple[str, ...] = ()
    unused_expect: tuple[str, ...] = ()

    def check(self, report: dict) -> None:
        coverage = tuple((c["path"], c["reason"]) for c in report["coverage"])
        assert coverage == self.coverage
        counts = report["run"]["outcomes"]
        assert sum(counts["cppnix"].values()) == report["run"]["examples"]
        assert "internal-error" not in counts["cppnix"]
        assert self.outcomes <= counts["cppnix"].keys(), counts
        hints = report["hints"]
        covered = tuple(c["path"] for c in hints["coveredByHint"]) if hints else ()
        unused = tuple(e["message"] for e in hints["unusedExpect"]) if hints else ()
        assert covered == self.covered_by_hint
        assert unused == self.unused_expect


@dataclass(frozen=True)
class Planted:
    """Exit 1 with exactly `signatures`, in report order.

    `layout` holds, for each signature block of the human report, its lines
    from the class line to the `lix` line. One row per class carries it, so
    the human layout is checked once per class.
    """

    signatures: tuple[Expected, ...]
    records: Records = Records()
    layout: tuple[tuple[str, ...], ...] | None = None

    def check(self, row: Row, run: Run, tmp_path: Path) -> None:
        assert run.code == 1, run.stderr
        report = run.report()
        assert report["exit"] == 1
        self.records.check(report)
        failures = report["failures"]
        got = [(f["property"], f["outcome"], f["signature"]) for f in failures]
        want = [(e.property, e.outcome, signature_json(e)) for e in self.signatures]
        assert got == want
        for expected, failure in zip(self.signatures, failures, strict=True):
            assert failure["id"] == expected.signature().id
            assert failure["relation"] == expected.relation
            assert failure["foundBy"] == expected.found_by
            assert failure["shrunk"]
            assert definitions(failure["definitions"]) == expected.definitions
            text = failure["reproducer"]["text"]
            if expected.expected is not None:
                assert f"# expected  {expected.expected}" in text
            codes = reproducer_codes(text, report, tmp_path, expected.reproducer)
            assert codes == expected.reproducer, codes
        if self.layout is not None:
            human = row.execute(json=False, workdir=tmp_path / "work")
            assert human.code == 1, human.stderr
            check_layout(human.stdout, self.layout)


@dataclass(frozen=True)
class Clean:
    """Exit 0 with no signature."""

    records: Records = Records()

    def check(self, row: Row, run: Run, tmp_path: Path) -> None:
        assert run.code == 0, run.stderr
        report = run.report()
        assert report["exit"] == 0
        assert report["failures"] == []
        self.records.check(report)


@dataclass(frozen=True)
class Matched:
    """Exit 0 with no signature, and each id in `divergences` counted at
    least once with its `foundBy`."""

    divergences: tuple[tuple[str, str], ...]
    records: Records = Records()

    def check(self, row: Row, run: Run, tmp_path: Path) -> None:
        assert run.code == 0, run.stderr
        report = run.report()
        assert report["exit"] == 0
        assert report["failures"] == []
        self.records.check(report)
        got = tuple((d["id"], d["foundBy"]) for d in report["divergences"])
        assert got == self.divergences
        assert all(d["count"] >= 1 for d in report["divergences"])


@dataclass(frozen=True)
class Stops:
    """Exit 2 with every text in `stderr` and none in `absent`."""

    stderr: tuple[str, ...]
    absent: tuple[str, ...] = ()

    def check(self, row: Row, run: Run, tmp_path: Path) -> None:
        assert run.code == 2, run.stderr
        assert run.stdout == ""
        for text in self.stderr:
            assert text in run.stderr
        for text in self.absent:
            assert text not in run.stderr


@dataclass(frozen=True)
class Row:
    """One catalogue row.

    `target` is the target arguments, relative to `tests/fixtures/fuzz`.
    `args` are further `fuzz` arguments, which `--json`, `--seed` and
    `--max-examples` follow.
    """

    case: str
    target: tuple[str, ...]
    expect: Planted | Clean | Stops | Matched
    seed: int = 1
    max_examples: int = CLEAN_EXAMPLES
    first_find: int | None = None
    args: tuple[str, ...] = ()
    # An exact old line and new line for the pinned `lib/modules.nix`.
    lib_patch: tuple[str, str] | None = None

    @property
    def merge(self) -> bool:
        """Whether the row runs `merge` or one of its relations, which puts it
        in the `catalogue-merge` check."""
        properties = [b for a, b in zip(self.args, self.args[1:]) if a == "--property"]
        return any(p == "merge" or p.startswith("merge.") for p in properties)

    def argv(
        self, *, json: bool = True, seed: int | None = None, max_examples: int | None = None
    ) -> list[str]:
        return [
            "evalanche",
            "fuzz",
            *self.args,
            *(["--json"] if json else []),
            "--seed",
            str(self.seed if seed is None else seed),
            "--max-examples",
            str(self.max_examples if max_examples is None else max_examples),
            *self.target,
        ]

    def execute(
        self,
        *,
        json: bool = True,
        extra: tuple[str, ...] = (),
        workdir: Path | None = None,
        **kw,
    ) -> Run:
        argv = self.argv(json=json, **kw)
        # Rows run without a corpus unless `extra` names one, so a row
        # never replays what another row stored.
        argv[2:2] = extra if "--corpus" in extra else ("--no-corpus", *extra)
        cwd = self.prepare(workdir)
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
        return Run(done.returncode, done.stdout, done.stderr)

    def prepare(self, workdir: Path | None) -> Path:
        """The directory the row runs in. A row with a lib patch runs in a
        copy of `merge/` with the patched lib, and the others in the
        fixture directory."""
        if self.lib_patch is None:
            return FIXTURES
        if workdir is None:
            workdir = Path(tempfile.mkdtemp(prefix="evalanche-catalogue-"))
        root = Path(os.path.realpath(workdir))
        root.mkdir(parents=True, exist_ok=True)
        merge = root / "merge"
        shutil.copytree(FIXTURES / "merge", merge, dirs_exist_ok=True)
        (merge / "lib").mkdir(exist_ok=True)
        (merge / "lib" / "modules.nix").write_text(patched_modules(self.case, *self.lib_patch))
        lib = os.path.realpath(pinned_lib())
        (merge / "pinned.nix").write_text(f'import (/. + "{lib}")\n')
        return root


def patched_modules(case: str, old: str, new: str) -> str:
    """The pinned `lib/modules.nix` with the line `old` replaced by `new`."""
    lines = (pinned_lib() / "modules.nix").read_text().split("\n")
    count = lines.count(old)
    assert count == 1, (
        f"{case}: the patch line occurs {count} times in the pinned lib/modules.nix: {old!r}"
    )
    return "\n".join(new if line == old else line for line in lines)


def signature_json(expected: Expected) -> dict:
    return {
        "message": expected.message,
        "option": expected.option,
        "position": expected.position if expected.paths is None else None,
        "paths": None if expected.paths is None else list(expected.paths),
        "type": expected.type,
        "grouping": expected.grouping,
        "derived": None,
        "derivation": None,
    }


def definitions(texts: list[str]) -> tuple[str, ...]:
    """The definition lines of the report's modules, without the braces and
    the indent, as the human report prints them."""
    out = []
    for text in texts:
        out += [line.removeprefix("  ") for line in text.splitlines()[1:-1]]
    return tuple(out)


def reproducer_codes(
    text: str, report: dict, tmp_path: Path, expected: dict[str, int | str] | None = None
) -> dict[str, int | str]:
    """The exit code of the reproducer on each evaluator, run with the
    command on its `run` line as a user would paste it. Stderr goes to a
    file, since an output-limit reproducer prints hundreds of megabytes.

    A reproducer that `expected` records as `TIMEOUT` runs with the run's
    evaluation timeout and is `TIMEOUT` when it reaches it. Every other
    reproducer runs with `REPRODUCER_TIMEOUT`, and reaching it fails with
    the elapsed time and the timeout, so a slow runner reads differently
    from a wrong exit code.
    """
    path = tmp_path / "repro.nix"
    path.write_text(text)
    codes: dict[str, int | str] = {}
    for evaluator in EVALUATORS:
        expect_timeout = expected is not None and expected.get(evaluator.name) == TIMEOUT
        timeout = report["limits"]["timeout"] if expect_timeout else REPRODUCER_TIMEOUT
        words = reproduce.command(text, path, evaluator)
        log = tmp_path / f"repro-{evaluator.name}.log"
        start = time.monotonic()
        try:
            with log.open("wb") as stderr:
                done = subprocess.run(
                    words, stdout=subprocess.DEVNULL, stderr=stderr, timeout=timeout, check=False
                )
            codes[evaluator.name] = done.returncode
        except subprocess.TimeoutExpired:
            elapsed = time.monotonic() - start
            assert expect_timeout, (
                f"the {evaluator.name} reproducer timed out after {elapsed:.1f} s "
                f"against a timeout of {timeout:g} s"
            )
            codes[evaluator.name] = TIMEOUT
        finally:
            log.unlink(missing_ok=True)
    return codes


def check_layout(stdout: str, layout: tuple[tuple[str, ...], ...]) -> None:
    lines = stdout.splitlines()
    starts = [
        i
        for i, line in enumerate(lines)
        if re.fullmatch(r"\d+ +\S+ +\S+(?: \| \S+)* +[0-9a-f]{8}", line)
    ]
    assert len(starts) == len(layout)
    for start, want in zip(starts, layout, strict=True):
        # The class line is the number, the property, the outcome, which
        # holds ` | ` for a differential, and the id.
        header = lines[start].split()
        shown = f"{header[1]}  {' '.join(header[2:-1])}"
        end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("   lix "))
        assert tuple([shown, *lines[start + 1 : end + 1]]) == want


# The rows.

BOTH_1 = {"cppnix": 1, "lix": 1}
BOTH_0 = {"cppnix": 0, "lix": 0}
BOTH_TIMEOUT = {"cppnix": TIMEOUT, "lix": TIMEOUT}
HINTS = ("-f", "planted/targets.nix")
NO_HINTS = ("--no-hints",)


def eval_error(message, option, position, definitions, reproducer=BOTH_1, **kw) -> Expected:
    return Expected(
        "valid-input",
        "eval-error",
        definitions,
        reproducer,
        message=message,
        option=option,
        position=position,
        **kw,
    )


def by_paths(outcome, paths, definitions, reproducer, **kw) -> Expected:
    return Expected("valid-input", outcome, definitions, reproducer, paths=paths, **kw)


# A module of the pinned nixpkgs tree, as path shorthand. Its root lies
# inside the nixpkgs tree and outside the lib root, so its frames stay target
# frames while the frames in `lib` are left out (#50).
SERVICE_RUNNER = pinned_lib().parent / "nixos" / "modules" / "testing" / "service-runner.nix"
# The cross-check signature of `differs`, which its CppNix signature
# names in the `lix` line.
DIFFERS_CROSS_CHECK = Expected(
    "differential",
    "eval-error | success",
    ("differs.enable = true;",),
    {"cppnix": 1, "lix": 0},
    message="planted failure outside Lix",
    option="differs.result",
    position="differs.nix:16",
    found_by="valid-input",
    grouping="cppnix | lix",
)

VALID_INPUT_ROWS = (
    Row(
        "head-empty-list",
        ("planted/head-empty-list.nix",),
        Planted(
            (
                eval_error(
                    "'builtins.head' called on an empty list",
                    "greeter.banner",
                    "head-empty-list.nix:20",
                    ("greeter.enable = true;", "greeter.hosts = [ ];"),
                ),
            ),
            layout=(
                (
                    "valid-input  eval-error",
                    "   'builtins.head' called on an empty list",
                    "   option    greeter.banner",
                    "   at        head-empty-list.nix:20:55",
                    "   cppnix    exit 1",
                    "   lix       same",
                ),
            ),
        ),
        first_find=47,
        max_examples=188,
),
    Row(
        "int-overflow",
        ("planted/int-overflow.nix",),
        Planted(
            (
                eval_error(
                    "integer overflow in multiplying <int> * <int>",
                    "server.rendered",
                    "int-overflow.nix:19",
                    ("server.timeout = 9223372036854775807;",),
                ),
            )
        ),
        first_find=18,
        max_examples=72,
),
    Row(
        "target-rejection",
        ("planted/target-rejection.nix",),
        Planted(
            (
                eval_error(
                    "A definition for option `derived' is not of type "
                    "`positive integer, meaning >0'. Definition values:\n"
                    "- In `<root>/target-rejection.nix': <int>",
                    "derived",
                    None,
                    ("a = 0;",),
                ),
            )
        ),
        first_find=11,
        max_examples=50,
),
    Row(
        "missing-attr",
        ("planted/missing-attr.nix",),
        Planted(
            (
                eval_error(
                    "attribute <name> missing",
                    "accounts.summary",
                    "missing-attr.nix:26",
                    ('accounts.users."" = { };',),
                ),
            )
        ),
        first_find=4,
        max_examples=50,
),
    Row(
        "timeout",
        ("planted/timeout.nix",),
        Planted(
            (
                by_paths(
                    "timeout",
                    ("spin.enable",),
                    ("spin.enable = true;",),
                    BOTH_TIMEOUT,
                    expected="timeout after 1 s on CppNix",
                ),
            ),
            layout=(
                (
                    "valid-input  timeout",
                    "   paths     spin.enable",
                    "   cppnix    timed out after 1 s",
                    "   lix       same",
                ),
            ),
        ),
        args=("--eval-timeout", "1"),
        first_find=12,
        max_examples=50,
),
    Row(
        "stack-overflow",
        ("planted/stack-overflow.nix",),
        Planted(
            (
                Expected(
                    "valid-input",
                    "stack-overflow",
                    ("recurse.enable = true;",),
                    BOTH_1,
                    message="stack overflow; max-call-depth exceeded",
                    option="recurse.result",
                    position="stack-overflow.nix:5",
                ),
            ),
            layout=(
                (
                    "valid-input  stack-overflow",
                    "   stack overflow; max-call-depth exceeded",
                    "   option    recurse.result",
                    "   at        stack-overflow.nix:5:14",
                    "   cppnix    exit 1",
                    "   lix       same",
                ),
            ),
        ),
        first_find=12,
        max_examples=50,
),
    # The `run` line carries the heap cap, so CppNix aborts with SIGABRT
    # and Lix exits 1.
    Row(
        "out-of-memory",
        ("planted/out-of-memory.nix",),
        Planted(
            (
                by_paths(
                    "out-of-memory",
                    ("memory.enable",),
                    ("memory.enable = true;",),
                    {"cppnix": -signal.SIGABRT, "lix": 1},
                ),
            ),
            layout=(
                (
                    "valid-input  out-of-memory",
                    "   paths     memory.enable",
                    "   cppnix    signal 6",
                    "   lix       same",
                ),
            ),
        ),
        first_find=12,
        max_examples=50,
),
    # The output limit has no form on the `run` line, so the reproducer
    # succeeds on both evaluators and its header names the limit.
    Row(
        "output-limit",
        ("planted/output-limit.nix",),
        Planted(
            (
                by_paths(
                    "output-limit",
                    ("chatty.enable",),
                    ("chatty.enable = true;",),
                    BOTH_0,
                    expected="output-limit at 256 MiB on CppNix",
                ),
            ),
            layout=(
                (
                    "valid-input  output-limit",
                    "   paths     chatty.enable",
                    "   cppnix    killed at the output limit",
                    "   lix       same",
                ),
            ),
        ),
        first_find=12,
        max_examples=50,
),
    Row(
        "differs",
        ("planted/differs.nix",),
        Planted(
            (
                eval_error(
                    "planted failure outside Lix",
                    "differs.result",
                    "differs.nix:16",
                    ("differs.enable = true;",),
                    {"cppnix": 1, "lix": 0},
                ),
                DIFFERS_CROSS_CHECK,
            ),
            layout=(
                (
                    "valid-input  eval-error",
                    "   planted failure outside Lix",
                    "   option    differs.result",
                    "   at        differs.nix:16:7",
                    "   cppnix    exit 1",
                    "   lix       different outcome, see differential "
                    + DIFFERS_CROSS_CHECK.signature().id,
                ),
                (
                    "differential  eval-error | success",
                    "   found by valid-input",
                    "   groups    cppnix | lix",
                    "   planted failure outside Lix",
                    "   option    differs.result",
                    "   at        differs.nix:16:7",
                    "   cppnix    exit 1, eval-error",
                    "   lix       exit 0, success",
                ),
            ),
        ),
        first_find=12,
        max_examples=50,
),
    Row(
        "interrupt-throw",
        ("planted/interrupt-throw.nix",),
        Planted(
            (
                eval_error(
                    "interrupted by the user",
                    "interrupt.result",
                    "interrupt-throw.nix:14",
                    ("interrupt.enable = true;",),
                ),
            )
        ),
        first_find=12,
        max_examples=50,
),
    Row(
        "nixpkgs-module",
        (str(SERVICE_RUNNER),),
        Planted(
            (
                eval_error(
                    "evalanche target error: module `<root>/service-runner.nix` needs the argument "
                    "`pkgs`, which the path shorthand does not provide. Write a target "
                    "file that sets `specialArgs.pkgs` and run it with `-f FILE NAME`.",
                    "systemd.services.<name>.runner",
                    "service-runner.nix:9",
                    ('systemd.services."".runner = null;',),
                ),
            )
        ),
        first_find=4,
        max_examples=50,
),
    Row(
        "internal-error",
        ("planted/internal-error.nix",),
        Stops(
            (
                "evalanche: internal error: cppnix printed a stderr line over the "
                "64 MiB line limit",
                "noisy.enable = true;",
            ),
            absent=("blamed the generated module",),
        ),
        first_find=12,
        max_examples=50,
),
)

CLEAN_ROWS = (
    Row("valid-input", ("clean/valid-input.nix",), Clean(Records(outcomes=frozenset({"success"})))),
    Row(
        "coverage-gap",
        ("clean/coverage-gap.nix",),
        Clean(
            Records(
                coverage=(("sites.hosts.<name>.kind", "unknown-type"),),
                outcomes=frozenset({"success", "coverage-gap"}),
            )
        ),
    ),
    Row(
        "assertion",
        ("clean/assertion.nix",),
        Clean(
            Records(
                coverage=(("assertions", "high-rejection"),),
                outcomes=frozenset({"success", "assertion-failed"}),
            )
        ),
    ),
)

# Each hints case runs as it is and with `--no-hints`, at the same seed.
HINT_ROWS = (
    Row(
        "hint-reaches-bug",
        (*HINTS, "hint-reaches-bug"),
        Planted(
            (
                eval_error(
                    "attribute <name> missing",
                    "site.port",
                    "hint-reaches-bug.nix:29",
                    ('site.kind = "redirect";',),
                ),
            ),
            Records(covered_by_hint=("site.kind",)),
        ),
        first_find=15,
        max_examples=60,
),
    Row(
        "hint-reaches-bug/no-hints",
        (*HINTS, "hint-reaches-bug"),
        Clean(Records(coverage=(("site.kind", "unknown-type"),))),
        args=NO_HINTS,
    ),
    Row(
        "expect-silences",
        (*HINTS, "expect-silences"),
        Clean(Records(outcomes=frozenset({"success", "expected-error"}))),
    ),
    Row(
        "expect-silences/no-hints",
        (*HINTS, "expect-silences"),
        Planted(
            (
                eval_error(
                    "greeter: hosts must not be empty",
                    "greeter.banner",
                    "expect-silences.nix:22",
                    ("greeter.enable = true;", "greeter.hosts = [ ];"),
                ),
            )
        ),
        args=NO_HINTS,
        first_find=47,
        max_examples=188,
),
    Row(
        "unused-expect",
        (*HINTS, "unused-expect"),
        Clean(Records(outcomes=frozenset({"success"}), unused_expect=("clean: never thrown",))),
    ),
    Row(
        "unused-expect/no-hints",
        (*HINTS, "unused-expect"),
        Clean(Records(outcomes=frozenset({"success"}))),
        args=NO_HINTS,
    ),
    Row(
        "python-pair",
        (*HINTS, "python-pair"),
        Planted(
            (
                eval_error(
                    "'builtins.head' called on an empty list",
                    "range.first",
                    "python-pair.nix:32",
                    ("range.low = 1025;", "range.high = 1024;"),
                ),
            ),
            Records(covered_by_hint=("range.high", "range.low")),
        ),
        first_find=15,
        max_examples=60,
),
    Row(
        "python-pair/no-hints",
        (*HINTS, "python-pair"),
        Clean(
            Records(
                coverage=(("range.high", "unknown-type"), ("range.low", "unknown-type")),
            )
        ),
        args=NO_HINTS,
    ),
)

# The merge rows from #29 and #42. Each runs one relation with
# `--property merge.<relation>`.
MERGE_LIB = ("-f", "merge/targets.nix")


def violated(relation, option, definitions, reproducer=BOTH_1, **kw) -> Expected:
    return Expected(
        "merge",
        "property-violated",
        definitions,
        reproducer,
        option=option,
        relation=relation,
        expected="throws on CppNix 2.36.0 and Lix 2.95.4",
        **kw,
    )


def merge_args(relation: str) -> tuple[str, ...]:
    return ("--property", f"merge.{relation}")


# The exact-line lib patches. Each old line occurs once in the pinned
# `lib/modules.nix`.
KEEP_LOSERS = (
    "        values = concatMap (def: if getPrio def == highestPrio then [ (strip def) ] else [ ]) defs;",
    "        values = concatMap (def: if getPrio def == highestPrio || getPrio def < 1500 then [ (strip def) ] else [ ]) defs;",
)
LEAK_IF = (
    "        if def.condition == true then",
    "        if def.condition == true || def.condition == false then",
)
NO_SUBMODULE_FLIP = (
    "      merged = mergeModules prefix (reverseList (doCollect { }).modules);",
    "      merged = mergeModules prefix ((if prefix == [ ] then reverseList else (modules: modules)) (doCollect { }).modules);",
)
FIRST_OPTION_OVERRIDE = (
    "        pushDownContent (_: mkOverride cfg.priority) cfg.content",
    "        pushDownContent (name: if name == builtins.head (builtins.attrNames cfg.content) then mkOverride cfg.priority else (value: value)) cfg.content",
)

MERGE_ROWS = (
    Row(
        "permute-reads-definitions",
        ("planted/permute-reads-definitions.nix",),
        Planted(
            (
                violated(
                    "permute",
                    "tally.firstKeys",
                    ('tally.counts."" = 0;', "tally.counts = { };"),
                ),
            ),
            layout=(
                (
                    "merge.permute  property-violated",
                    "   tally.firstKeys differs between base and permuted",
                    "   option    tally.firstKeys",
                    "   observed  base gives []",
                    '   observed  permuted gives [""]',
                    "   lix       same",
                ),
            ),
        ),
        args=merge_args("permute"),
        first_find=141,
        max_examples=500,
    ),
    Row(
        "drop-losers-keep-losers",
        (*MERGE_LIB, "drop-losers-keep-losers"),
        Planted(
            (
                violated(
                    "drop-losers",
                    "service.hosts",
                    ("service.hosts = lib.mkMerge [", "  [ ]", '  (lib.mkOverride 101 [ "" ])', "];"),
                ),
            )
        ),
        args=merge_args("drop-losers"),
        lib_patch=KEEP_LOSERS,
        first_find=24,
        max_examples=96,
    ),
    Row(
        "unwrap-if-leak-if",
        (*MERGE_LIB, "unwrap-if-leak-if"),
        Planted(
            (violated("unwrap-if", "service.hosts", ('service.hosts = lib.mkIf false [ "" ];',)),)
        ),
        args=merge_args("unwrap-if"),
        lib_patch=LEAK_IF,
        first_find=10,
        max_examples=50,
    ),
    Row(
        "split-merge-order",
        (*MERGE_LIB, "split-merge-order"),
        Planted(
            (
                violated(
                    "split-merge",
                    "site.paths",
                    ("site.paths = lib.mkMerge [", '  [ "" "" ]', '  [ " " ]', "];"),
                ),
            )
        ),
        args=merge_args("split-merge"),
        lib_patch=NO_SUBMODULE_FLIP,
        first_find=190,
        max_examples=500,
    ),
    Row(
        "push-down-prio",
        (*MERGE_LIB, "push-down-prio"),
        # The pushed `mkDefault` conflicts with the target's own, so the
        # option comes from the frame of the rejected side.
        Planted(
            (
                violated(
                    "push-down",
                    "server.port",
                    ("server = lib.mkDefault {", '  host = "";', "  port = 0;", "};"),
                ),
            )
        ),
        args=merge_args("push-down"),
        lib_patch=FIRST_OPTION_OVERRIDE,
        first_find=123,
        max_examples=492,
    ),
) + tuple(
    # `clean/merge` stays clean under each relation, with element-level
    # `mkIf false`, `mkForce` and `mkDefault` on `attrsOf (submodule ...)`.
    Row(
        f"merge/{relation}",
        ("clean/merge.nix",),
        Clean(Records(outcomes=frozenset({"success"}))),
        args=merge_args(relation),
    )
    for relation in ("drop-losers", "permute", "split-merge", "unwrap-if", "push-down")
)

# The differential rows from #29 and #46, each with `--property differential`.
DIFFERENTIAL_ARGS = ("--property", "differential")


def under_differential(message, option, position, definitions) -> Expected:
    """An ordinary `eval-error` signature that both evaluators agree on,
    filed under `differential`."""
    return Expected(
        "differential",
        "eval-error",
        definitions,
        BOTH_1,
        message=message,
        option=option,
        position=position,
        expected="eval-error on CppNix 2.36.0 and Lix 2.95.4",
    )


UNLISTED = Expected(
    "differential",
    "success | success",
    ("same.enable = true;",),
    BOTH_0,
    option="same.result",
    grouping="cppnix | lix",
    expected="success on CppNix 2.36.0, success on Lix 2.95.4",
)

DIFFERENTIAL_ROWS = (
    Row(
        "listed-divergence",
        ("planted/listed-divergence.nix",),
        Matched(
            (("fromjson-int-range", "differential"),),
            Records(outcomes=frozenset({"success", "eval-error"})),
        ),
        args=DIFFERENTIAL_ARGS,
        first_find=12,
        max_examples=50,
    ),
    Row(
        "unlisted-divergence",
        ("planted/unlisted-divergence.nix",),
        Planted(
            (UNLISTED,),
            layout=(
                (
                    "differential  success | success",
                    "   groups    cppnix | lix",
                    "   same.result differs between groups",
                    "   option    same.result",
                    "   cppnix    exit 0, success, false",
                    "   lix       exit 0, success, true",
                ),
            ),
        ),
        args=DIFFERENTIAL_ARGS,
        first_find=12,
        max_examples=50,
    ),
    Row(
        "wording",
        ("clean/wording.nix",),
        # Both failures agree under the `assert` and `list-bounds` pairs,
        # so each is filed under `differential` with its ordinary
        # signature, and no differential signature appears.
        Planted(
            (
                under_differential(
                    "assertion <name> failed", "wording.checked", None, ("wording.strict = true;",)
                ),
                under_differential(
                    "'builtins.head' called on an empty list",
                    "wording.first",
                    "wording.nix:28",
                    ("wording.hosts = [ ];",),
                ),
            ),
            layout=(
                (
                    "differential  eval-error",
                    "   assertion <name> failed",
                    "   option    wording.checked",
                    "   at        <none>",
                    "   cppnix    exit 1",
                    "   lix       same",
                ),
                (
                    "differential  eval-error",
                    "   'builtins.head' called on an empty list",
                    "   option    wording.first",
                    "   at        wording.nix:28:13",
                    "   cppnix    exit 1",
                    "   lix       same",
                ),
            ),
        ),
        args=DIFFERENTIAL_ARGS,
        first_find=6,
        max_examples=50,
    ),
    Row(
        "differential",
        ("clean/valid-input.nix",),
        Clean(Records(outcomes=frozenset({"success"}))),
        args=DIFFERENTIAL_ARGS,
    ),
)

ROWS: tuple[Row, ...] = (
    VALID_INPUT_ROWS + CLEAN_ROWS + HINT_ROWS + MERGE_ROWS + DIFFERENTIAL_ROWS
)
