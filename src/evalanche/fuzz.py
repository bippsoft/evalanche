"""The fuzz loop and the `valid-input` property.

The loop follows #9. Hypothesis stops generating soon after the first
failure, so the loop drives `fuzz_one_input` with random buffers itself.
Each buffer is first drawn without evaluation, the drawn candidates are
evaluated `jobs` at a time under CppNix, and a buffer whose candidate is a
bug candidate is run once more through `fuzz_one_input`, which raises and
saves its choice sequence. A second pass with `Phase.reuse` and
`Phase.shrink` then shrinks one case per signature, one evaluation at a
time. Hypothesis groups failures by exception class and raise site, so each
signature raises its own cached class from the one line in `_fail`.

The run seed seeds the `random.Random` that makes the buffers, and results
are consumed in buffer order whatever order evaluations finish in, so a
seed with `--max-examples` and no `--time-budget` gives the same findings
on every run. The example database is in memory, so `.hypothesis/` is never
written.

Results are cached by generated text, so a case Hypothesis replays never
runs twice and a replay always fails the same way. The limits follow #16.
The time budget runs from the end of the baseline. When it expires,
generation stops, an evaluation it cut short is discarded, and every
signature reports its smallest example so far. Each shrunk example then runs
once under Lix, and the cross-check compares the classes with the core in
`evalanche.comparison`. A different class records a `differential`
signature, unless one side hit a resource limit or a known divergence
matches, which is counted instead.

With a hint set, the generator reads the resolved `HintTable`, and an error
that an `expect` entry matches is `expected-error`. Each entry counts its
matches alone, and one above the rejection threshold gets a
`high-rejection` coverage entry.

In invalid mode (#17) the generator draws near misses at `Settings.invalid`.
A rejection stays `rejected`, and one that names a near miss is counted as
an expected refusal and left out of the rejection rates. A candidate with a
near miss whose class is `success` is the verdict `invalid-accepted`, which
signs and shrinks like a bug candidate. Only `valid-input` draws near
misses, so `invalid_rate` gives 0 for every other property (#18).
"""

from __future__ import annotations

import dataclasses
import math
import os
import random
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, Phase, Verbosity, given, settings
from hypothesis.database import InMemoryExampleDatabase

from evalanche import comparison, coverage, derived, divergences, harness, hints, targets
from evalanche.budget import DEFAULT_MAX_EXAMPLES
from evalanche.evaluators import CPPNIX, LIX, Evaluator, pinned_lib
from evalanche.fixture import FixtureDir
from evalanche.hypothesis_internals import fixed_integer_draws, without_local_constants
from evalanche.stores import PrivateStores
from evalanche.outcome import (
    CONFLICT,
    READ_ONLY,
    TYPE_CHECK,
    UNIQUE,
    Kind,
    Outcome,
    classify,
    error_text,
)
from evalanche.signature import (
    VALID_INPUT,
    Mark,
    Placeholders,
    Roots,
    Signature,
    Signer,
    parse_option,
)
from evalanche.strategies import (
    Analysis,
    Generator,
    confirm_pattern_misses,
    existing_store_path,
    patterns,
    read_store_dir,
)
from evalanche.values import Attrs, Value, module_text, to_nix, write_modules

MIN_TIMEOUT = 10.0
TIMEOUT_FACTOR = 10
MIN_HEAP_MIB = 256
HEAP_FACTOR = 2
HEAP_STEP_MIB = 64

DEFAULT_REJECTION_THRESHOLD = 10.0
# Candidates that must define a path, or reach an assertion, before its
# rejection rate counts.
REJECTION_MINIMUM = 20

# Bytes per buffer. A draw that needs more is invalid and is skipped.
BUFFER_SIZE = 8192
# Invalid draws allowed per drawn candidate before the run gives up.
INVALID_LIMIT = 50
PROGRESS_SECONDS = 10.0
# The shortest time between two provisional corpus saves of one signature.
PROVISIONAL_SECONDS = 1.0

REFUSED = (Outcome.REJECTED, Outcome.EXPECTED_ERROR)
CHECK_INPUTS = (["assertions"], ["warnings"])
REFUSAL_OPTION = (TYPE_CHECK, READ_ONLY, CONFLICT, UNIQUE)

# The rate of `--invalid` given without a value.
DEFAULT_INVALID_RATE = 0.05


def invalid_rate(property_name: str, rate: float) -> float:
    """The invalid-mode rate a property draws with. Only `valid-input`
    draws near misses, and the `merge` loop always draws at 0 (#18)."""
    return rate if property_name == VALID_INPUT else 0.0


def new_seed() -> int:
    """A run seed from `os.urandom`."""
    return int.from_bytes(os.urandom(8))


class InternalError(Exception):
    """A result that blames evalanche, which stops the run."""


class SignatureFailure(Exception):
    """The base of the cached exception class of each signature."""


def derive_limits(
    baseline: targets.Baseline,
    eval_timeout: float | None = None,
    heap: str | None = None,
) -> harness.Limits:
    """The fuzzing limits from #16.

    The timeout is the larger of 10 s and 10 times the slower baseline. The
    heap is the larger of `256M` and twice the larger baseline peak RSS,
    rounded up to 64 MiB. `eval_timeout` and `heap` replace them, and a
    `heap` of `none` drops the cap.
    """
    results = [entry.result for entry in baseline.results]
    if eval_timeout is None:
        eval_timeout = max(MIN_TIMEOUT, TIMEOUT_FACTOR * max(r.elapsed for r in results))
    if heap is None:
        peak = max(r.peak_rss for r in results) * HEAP_FACTOR
        step = HEAP_STEP_MIB * 2**20
        heap = f"{max(MIN_HEAP_MIB, math.ceil(peak / step) * HEAP_STEP_MIB)}M"
    elif heap == "none":
        heap = None
    return harness.Limits(timeout=eval_timeout, heap=heap)


@dataclass(frozen=True)
class Settings:
    limits: harness.Limits
    options: tuple[tuple[str, str], ...] = ()
    jobs: int = 1
    max_examples: int | None = DEFAULT_MAX_EXAMPLES
    # A `time.monotonic` value, or None for no budget.
    deadline: float | None = None
    rejection_threshold: float = DEFAULT_REJECTION_THRESHOLD
    seed: int | None = None
    # The invalid-mode rate, 0 outside invalid mode.
    invalid: float = 0.0


@dataclass(frozen=True)
class Candidate:
    config: Attrs
    text: str
    path: str
    marks: tuple[Mark, ...] = ()

    @property
    def sources(self) -> tuple[str, ...]:
        return (self.path,)

    @property
    def shown(self) -> str:
        return self.text


@dataclass(frozen=True)
class Evaluated:
    result: harness.RawResult
    outcome: Outcome


@dataclass
class Failure:
    """One signature with its example and the result on each evaluator."""

    signature: Signature
    found_by: str | None
    examples: int
    config: Attrs
    cppnix: Evaluated
    lix: Evaluated | None
    shrunk: bool
    # The accepted near miss of an `invalid-accepted` verdict.
    mark: Mark | None = None
    # The sides of a `merge` failure, an `evalanche.merge.MergeDetail`.
    merge: Any = None
    # The sides of a `differential` signature, a `Differential`.
    differential: Any = None
    # The id of the cross-check signature this failure split off, or the
    # known divergence its cross-check matched.
    cross: str | None = None
    divergence: str | None = None
    # With a corpus (#45): `new` or `known`, the display id, and the path
    # and text of the stored reproducer.
    status: str | None = None
    display: str | None = None
    repro: str | None = None
    repro_text: str | None = None

    @property
    def id(self) -> str:
        return self.display or self.signature.id

    @property
    def digest(self) -> str:
        return self.signature.digest


@dataclass
class Differential:
    """What a `differential` signature adds to `Failure`: every side of the
    case and what the signature rules chose."""

    sides: tuple[comparison.Side, ...]
    groups: tuple[tuple[str, ...], ...]
    choice: comparison.Choice


@dataclass(frozen=True)
class Matched:
    """The cases that matched one known divergence, and the property that
    found them."""

    id: str
    count: int
    found_by: str

    def to_json(self) -> dict:
        return {"id": self.id, "count": self.count, "foundBy": self.found_by}


@dataclass
class InvalidCounts:
    """Invalid mode in one run: the rate, the candidates that held a near
    miss, and the rejections that named one."""

    rate: float
    candidates: int = 0
    refused: int = 0

    def to_json(self) -> dict:
        return {"rate": self.rate, "candidates": self.candidates, "refused": self.refused}


@dataclass
class RunResult:
    examples: int
    seconds: float
    stopped: str
    failures: list[Failure]
    high_rejection: list[coverage.Entry]
    seed: int
    unused_expect: list[hints.Expect] = field(default_factory=list)
    invalid: InvalidCounts = field(default_factory=lambda: InvalidCounts(0.0))
    # Results per outcome class for each evaluator. CppNix counts the
    # examples and Lix counts the cross-check evaluations.
    outcomes: dict[str, dict[str, int]] = field(default_factory=dict)
    # Cases that matched a known divergence, in order of first match.
    divergences: list[Matched] = field(default_factory=list)


@dataclass
class _Rates:
    """Defined and refused counts for one option path or assertion."""

    reached: int = 0
    refused: int = 0
    value: str | None = None


class _Signatures:
    """Exception classes per signature key, created once each."""

    def __init__(self) -> None:
        self.classes: dict[tuple, type[SignatureFailure]] = {}

    def cls(self, key: tuple) -> type[SignatureFailure]:
        cls = self.classes.get(key)
        if cls is None:
            cls = type(f"Signature{len(self.classes)}", (SignatureFailure,), {})
            self.classes[key] = cls
        return cls


def _fail(cls: type[SignatureFailure], key: tuple) -> None:
    # Every signature raises from this line, outside any `except`, so that
    # Hypothesis keys the failure on the class alone.
    raise cls(key)


class Fuzzer:
    """One run of `valid-input` against a loaded target. `MergeFuzzer` in
    `evalanche.merge` runs `merge` with the same loop."""

    property = VALID_INPUT

    def __init__(
        self,
        loaded: targets.LoadedTarget,
        schema: dict,
        entries: list[coverage.Entry],
        evaluators: tuple[Evaluator, ...],
        run: Settings,
        *,
        stores: PrivateStores,
        workdir: Path,
        progress: Callable[[str], None] | None = None,
        table: hints.HintTable | None = None,
        fixture: FixtureDir | None = None,
        known: dict[tuple, Failure] | None = None,
        unreplayed: set[str] | frozenset[str] = frozenset(),
    ):
        self.loaded = loaded
        self.stores = stores
        self.run = run
        self.cppnix = next(e for e in evaluators if e.name == CPPNIX.name)
        self.lix = next(e for e in evaluators if e.name == LIX.name)
        self.progress = progress or (lambda line: print(line, file=sys.stderr))
        # With `options.assertions` declared, the evaluation checks the
        # assertions, so `assertions` and `warnings` are the check's inputs
        # and are never generated. Loading reads the declaration, since an
        # option selection can leave `assertions` out of the schema.
        self.assertions = loaded.declares_assertions(schema)
        if self.assertions:
            schema = dict(
                schema,
                options=[o for o in schema["options"] if o["path"] not in CHECK_INPUTS],
            )
        self.analysis = Analysis(schema)
        self.table = table
        self.placeholders = Placeholders(self.analysis)
        # The loop's candidates and fixture live in a directory of their own
        # under the run workdir, which also holds the private stores.
        self.workdir = Path(harness.real_path(tempfile.mkdtemp(prefix="loop-", dir=workdir)))
        # Replay passes the corpus fixture, which stored definitions name.
        self.fixture = fixture if fixture is not None else FixtureDir.create(self.workdir)
        # Near misses are found in candidates in invalid mode, and always
        # in replay, where a stored example can hold one.
        self.marking = run.invalid > 0
        # Shrink keys of known signatures whose corpus entry replayed as
        # `failing`, with the replayed failure. They are not shrunk again.
        self.known: dict[tuple, Failure] = dict(known or {})
        self.known_seen: Counter[tuple] = Counter()
        # Digests of corpus entries the deadline kept from replaying. A
        # signature found with one of them joins `known` with the failure
        # of the example that found it.
        self.unreplayed = frozenset(unreplayed)
        # Called with a shrink key and its provisional failure whenever
        # shrinking finds a smaller example, to keep the corpus current.
        self.save: Callable[[tuple, Failure], None] | None = None
        self.saved_at: dict[tuple, float] = {}
        self.saves = 0
        self.save_seconds = 0.0
        self.store_dir = read_store_dir(self.cppnix)
        store_path = existing_store_path(self.store_dir, pinned_lib())
        # Nix decides which strings a `strMatching` pattern refuses, once
        # per distinct pattern, since POSIX and Python `re` differ.
        pattern_misses = (
            confirm_pattern_misses(self.cppnix, patterns(self.analysis)) if run.invalid else None
        )
        self.generator = Generator(
            schema,
            self.fixture,
            store_dir=self.store_dir,
            existing_store_paths=() if store_path is None else (store_path,),
            analysis=self.analysis if table is None else None,
            hints=table,
            invalid=run.invalid,
            pattern_misses=pattern_misses,
        )
        # A `package` option can draw the pinned lib store path, and
        # `builtins.storePath` would copy it into an empty private store in
        # every evaluation until one finishes. The stores get it first.
        seed = self.generator.package_store_paths
        if seed and not all(stores.holds(e, seed) for e in (self.cppnix, self.lix)):
            self.progress(f"store seed: the pinned lib source for `package` options")
            stores.seed((self.cppnix, self.lix), seed)
            times = ", ".join(f"{n} {t:.1f} s" for n, t in stores.seconds.items())
            self.progress(f"store seed: copied in {times}")
        self.signer = Signer(
            Roots(loaded.root, loaded.lib_root),
            self.placeholders,
            str(self.fixture.root),
        )
        self.gaps = _GapPaths(entries, self.placeholders)
        self.expect = hints.ExpectMatcher(
            table.hints.expect if table is not None else (), self.signer, self.placeholders
        )
        # A `.drv` reader for each evaluator's private store, for the walk
        # of a derived mismatch (#63).
        self.comparer = comparison.Comparer(
            self.signer,
            divergences.load(),
            {name: derived.reader(root) for name, root in stores.roots.items()},
        )
        # Cases per known divergence id, in order of first match.
        self.matched: Counter[str] = Counter()

        self.cache: dict[str, Evaluated] = {}
        self.candidates: dict[str, Candidate] = {}
        self.examples = 0
        self.counts: Counter[tuple] = Counter()
        self.outcomes: dict[str, Counter[Outcome]] = {CPPNIX.name: Counter(), LIX.name: Counter()}
        self.order: list[tuple] = []
        self.smallest: dict[tuple, Candidate] = {}
        self.shrunk: dict[tuple, Candidate] = {}
        self.path_rates: dict[str, _Rates] = {}
        self.assertion_rates: dict[str, _Rates] = {}
        self.reached_assertions = 0
        self.invalid = InvalidCounts(run.invalid)
        self.signatures = _Signatures()
        self.mode = "draw"
        self.drawn: list[Attrs] = []
        self.halted = False
        self.expired = False
        self.internal: tuple[Candidate, Evaluated] | None = None
        self.last_progress = 0.0

    # Candidates and evaluations.

    def candidate(self, config: Attrs) -> Candidate:
        text = module_text(config, 0)
        known = self.candidates.get(text)
        if known is not None:
            return known
        directory = self.workdir / "candidates" / str(len(self.candidates))
        (path,) = write_modules(directory, [config])
        marks = self.placeholders.marks(config) if self.marking else ()
        known = self.candidates[text] = Candidate(config, text, path, marks)
        return known

    def finding(self, candidate: Candidate, evaluated: Evaluated) -> tuple | None:
        """The shrink key of a bug candidate or an `invalid-accepted`
        verdict, or None for an expected outcome."""
        outcome = evaluated.outcome
        if outcome.kind is Kind.BUG_CANDIDATE:
            return self.signer.shrink_key(outcome, evaluated.result)
        if outcome is Outcome.SUCCESS and candidate.marks:
            return self.signer.invalid_key(candidate.marks[0])
        return None

    def sign(self, candidate: Candidate, evaluated: Evaluated) -> tuple[Signature, Mark | None]:
        if evaluated.outcome is Outcome.SUCCESS and candidate.marks:
            mark = candidate.marks[0]
            return self.signer.invalid_accepted(mark), mark
        return self.signer.sign(evaluated.outcome, evaluated.result, candidate.config), None

    def evaluation(self, evaluator: Evaluator, candidate: Candidate, timeout: float):
        expression = targets.evaluation_expression(self.loaded.locked, (candidate.path,))
        return harness.Evaluation(
            evaluator,
            harness.Expression(expression),
            limits=harness.Limits(timeout=timeout, heap=self.run.limits.heap),
            store=self.stores.store(evaluator),
            options=self.run.options,
        )

    def timeout(self) -> tuple[float | None, bool]:
        """The timeout for the next evaluation and whether the budget cut
        it. None means the budget is spent."""
        limit = self.run.limits.timeout
        if self.run.deadline is None:
            return limit, False
        remaining = self.run.deadline - time.monotonic()
        if remaining <= 0:
            return None, True
        if limit is None or remaining < limit:
            return remaining, True
        return limit, False

    def classify(self, candidate: Candidate, result: harness.RawResult) -> Outcome:
        return classify(
            result,
            coverage=self.gaps,
            generated_sources=(candidate.path,),
            expect=self.expect if self.expect.entries else None,
        )

    def evaluate_one(self, evaluator: Evaluator, candidate: Candidate) -> Evaluated | None:
        """One evaluation alone, or None when the budget is spent or cut it
        short."""
        timeout, cut = self.timeout()
        if timeout is None:
            self.expired = True
            return None
        result = harness.evaluate(self.evaluation(evaluator, candidate, timeout))
        if cut and result.timed_out:
            self.expired = True
            return None
        return Evaluated(result, self.classify(candidate, result))

    def evaluate_batch(self, todo: list[Candidate]) -> None:
        timeout, cut = self.timeout()
        if timeout is None:
            self.expired = True
            return
        evaluations = (self.evaluation(self.cppnix, c, timeout) for c in todo)
        results = harness.evaluate_many(evaluations, self.run.jobs)
        for candidate, result in zip(todo, results, strict=True):
            if cut and result.timed_out:
                self.expired = True
                continue
            outcome = self.classify(candidate, result)
            if outcome is Outcome.TIMEOUT:
                # A timeout from a parallel batch is kept only when it
                # times out again alone.
                confirmed = self.evaluate_one(self.cppnix, candidate)
                if confirmed is None:
                    continue
                result, outcome = confirmed.result, confirmed.outcome
            self.cache[candidate.text] = Evaluated(result, outcome)

    # The Hypothesis test body.

    def body(self, config: Attrs) -> None:
        if self.mode == "draw":
            self.drawn.append(config)
            return
        candidate = self.candidate(config)
        evaluated = self.cache.get(candidate.text)
        if evaluated is None:
            if self.mode != "shrink" or self.halted:
                return
            evaluated = self.evaluate_one(self.cppnix, candidate)
            if evaluated is None:
                self.halted = True
                return
            self.cache[candidate.text] = evaluated
        if evaluated.outcome is Outcome.INTERNAL_ERROR:
            self.internal = (candidate, evaluated)
            self.halted = True
            return
        key = self.finding(candidate, evaluated)
        if key is None or key in self.known:
            return
        if self.mode == "shrink":
            previous = self.shrunk.get(key)
            self.shrunk[key] = candidate
            if previous is not candidate:
                self.keep_current(key, candidate)
        _fail(self.signatures.cls(key), key)

    # Exploration.

    def stop_reason(self) -> str | None:
        if self.run.max_examples is not None and self.examples >= self.run.max_examples:
            return "max-examples"
        if self.expired or (
            self.run.deadline is not None and time.monotonic() >= self.run.deadline
        ):
            return "time-budget"
        return None

    def draws(self, test, rng: random.Random) -> Iterator[tuple[bytes, Candidate]]:
        # The limit counts drawn candidates, since a batch draws all of its
        # candidates before any of them is evaluated.
        invalid = valid = 0
        while True:
            buffer = rng.randbytes(BUFFER_SIZE)
            self.mode = "draw"
            self.drawn.clear()
            test.hypothesis.fuzz_one_input(buffer)
            if not self.drawn:
                invalid += 1
                if invalid > INVALID_LIMIT * max(valid, 1):
                    raise RuntimeError(self.no_example())
                continue
            valid += 1
            yield buffer, self.candidate(self.drawn[0])

    def no_example(self) -> str:
        return "the strategy drew no valid example"

    def strategy(self):
        """The Hypothesis strategy of one example."""
        return self.generator.config()

    def explore(self, test, rng: random.Random) -> str:
        draws = self.draws(test, rng)
        while True:
            stop = self.stop_reason()
            if stop is not None:
                return stop
            size = self.run.jobs * 2
            if self.run.max_examples is not None:
                size = min(size, self.run.max_examples - self.examples)
            batch = [next(draws) for _ in range(size)]
            todo = list({c.text: c for _, c in batch if c.text not in self.cache}.values())
            self.evaluate_batch(todo)
            for buffer, candidate in batch:
                evaluated = self.cache.get(candidate.text)
                if evaluated is None:
                    continue
                self.examples += 1
                self.record(candidate, evaluated)
                if evaluated.outcome is Outcome.INTERNAL_ERROR:
                    self.internal = (candidate, evaluated)
                    self.progress(f"fuzz: internal error at example {self.examples}")
                    raise InternalError()
                key = self.finding(candidate, evaluated)
                if self.unreplayed and key is not None and key not in self.known:
                    self.check_unreplayed(key, candidate)
                if key in self.known:
                    self.known_seen[key] += 1
                elif key is not None:
                    self.found(buffer, candidate, evaluated, test, key)
            self.report_progress()

    def found(
        self, buffer: bytes, candidate: Candidate, evaluated: Evaluated, test, key: tuple
    ) -> None:
        if key not in self.counts:
            self.order.append(key)
            if evaluated.outcome is Outcome.SUCCESS:
                verdict = self.signer.invalid_accepted(candidate.marks[0])
                self.progress(
                    f"fuzz: new signature at example {self.examples}, "
                    f"{verdict.outcome}: {verdict.message} at {verdict.option}"
                )
            else:
                message = self.signer.message(evaluated.result) or "no message"
                self.progress(
                    f"fuzz: new signature at example {self.examples}, "
                    f"{evaluated.outcome}: {message.splitlines()[0]}"
                )
        self.counts[key] += 1
        smallest = self.smallest.get(key)
        if smallest is None or len(candidate.text) < len(smallest.text):
            self.smallest[key] = candidate
        self.mode = "check"
        try:
            test.hypothesis.fuzz_one_input(buffer)
        except SignatureFailure:
            pass

    def record(self, candidate: Candidate, evaluated: Evaluated) -> None:
        """Count the candidate toward the outcome counts and the rejection
        rates."""
        outcome = evaluated.outcome
        self.outcomes[CPPNIX.name][outcome] += 1
        if outcome is Outcome.EXPECTED_ERROR:
            self.expect.count(evaluated.result)
        defined = self.placeholders.defined(candidate.config)
        concrete = _refused_option(evaluated.result) if outcome in REFUSED else None
        refused = self.placeholders.option(concrete)
        marked = {m.path for m in candidate.marks}
        if candidate.marks:
            self.invalid.candidates += 1
            segments = self.placeholders.path(parse_option(concrete)) if concrete else None
            if segments is not None and any(m.names(segments) for m in candidate.marks):
                # The expected outcome of a near miss, which says nothing
                # about the rejection rate of the valid strategy.
                self.invalid.refused += 1
                refused = None
        for path in defined:
            if path in marked:
                continue
            rate = self.path_rates.setdefault(path, _Rates())
            rate.reached += 1
            if path == refused:
                rate.refused += 1
                if rate.value is None:
                    rate.value = _value_at(candidate.config, parse_option(concrete))
        if not self.assertions or outcome not in (Outcome.SUCCESS, Outcome.ASSERTION_FAILED):
            return
        self.reached_assertions += 1
        if outcome is Outcome.ASSERTION_FAILED:
            for message in _failed_assertions(error_text(evaluated.result) or ""):
                self.assertion_rates.setdefault(message, _Rates()).refused += 1

    def report_progress(self) -> None:
        now = time.monotonic()
        if now - self.last_progress < PROGRESS_SECONDS:
            return
        self.last_progress = now
        noun = "signature" if len(self.order) == 1 else "signatures"
        self.progress(f"fuzz: {self.examples} examples, {len(self.order)} {noun}")

    # Shrinking and the cross-check.

    def shrink(self, test) -> None:
        if not self.order or self.halted:
            return
        self.mode = "shrink"
        self.progress(f"fuzz: shrinking {len(self.order)} signatures")
        try:
            test()
        except SignatureFailure:
            pass
        except ExceptionGroup as group:
            _, rest = group.split(SignatureFailure)
            if rest is not None:
                raise rest
        if self.internal is not None:
            raise InternalError()

    def failures(self) -> list[Failure]:
        out: list[Failure] = []
        differential: list[Failure] = []
        keys = self.order + [k for k in self.shrunk if k not in self.counts]
        for key in keys:
            candidate = self.shrunk.get(key) or self.smallest.get(key)
            if candidate is None:
                continue
            cppnix = self.cache[candidate.text]
            signature, mark = self.sign(candidate, cppnix)
            lix = self.evaluate_one(self.lix, candidate)
            if lix is not None:
                self.outcomes[LIX.name][lix.outcome] += 1
            failure = Failure(
                signature=signature,
                found_by=None,
                examples=self.counts.get(key, 0),
                config=candidate.config,
                cppnix=cppnix,
                lix=lix,
                shrunk=key in self.shrunk,
                mark=mark,
            )
            out.append(failure)
            if lix is not None:
                cross = self.cross_check(failure, cppnix, lix, candidate.config)
                if cross is not None:
                    cross.mark = mark
                    differential.append(cross)
        # Two shrink keys can give one signature, so the first one stays.
        seen: set[str] = set()
        unique = []
        for failure in out + differential:
            if failure.id not in seen:
                seen.add(failure.id)
                unique.append(failure)
        return unique

    def cross_check(
        self, failure: Failure, cppnix: Evaluated, lix: Evaluated, config: Attrs
    ) -> Failure | None:
        """The cross-check of one shrunk example, which compares classes
        alone. A resource class on either side and a matched divergence
        record nothing. A matched divergence is counted and named on
        `failure`, and a differential is returned and linked from it."""
        sides = (
            comparison.Side(self.cppnix.name, self.cppnix.kin, cppnix.outcome, cppnix.result),
            comparison.Side(self.lix.name, self.lix.kin, lix.outcome, lix.result),
        )
        verdict = self.comparer.verdict(sides, class_only=True)
        if verdict.matched:
            self.matched[verdict.divergence.id] += 1
            failure.divergence = verdict.divergence.id
            return None
        if not verdict.differs:
            return None
        signature, choice = self.comparer.signature(verdict, config)
        failure.cross = signature.id
        return Failure(
            signature=signature,
            found_by=self.property,
            examples=failure.examples,
            config=failure.config,
            cppnix=cppnix,
            lix=lix,
            shrunk=failure.shrunk,
            differential=Differential(
                sides, tuple(tuple(s.name for s in g) for g in verdict.groups), choice
            ),
        )

    def matched_divergences(self) -> list[Matched]:
        return [Matched(i, n, self.property) for i, n in self.matched.items()]

    def high_rejection(self) -> list[coverage.Entry]:
        threshold = self.run.rejection_threshold / 100
        entries = []
        for path, rate in self.path_rates.items():
            if rate.reached >= REJECTION_MINIMUM and rate.refused / rate.reached > threshold:
                node = self.placeholders.type_node(path)
                entries.append(
                    coverage.Entry(
                        path=path,
                        name=node.get("name", ""),
                        functor=node.get("functor"),
                        description=node.get("description"),
                        reason=coverage.HIGH_REJECTION,
                        consequence=_rate(rate.refused, rate.reached),
                        note=None if rate.value is None else f"refused {rate.value}",
                    )
                )
        if self.examples >= REJECTION_MINIMUM:
            for entry, count in zip(self.expect.entries, self.expect.counts, strict=True):
                if count / self.examples > threshold:
                    entries.append(
                        coverage.Entry(
                            path=entry.option or "expect",
                            name="expect",
                            functor=None,
                            description=None,
                            reason=coverage.HIGH_REJECTION,
                            consequence=_rate(count, self.examples),
                            note=f"expect {entry.label()}",
                        )
                    )
        if self.reached_assertions >= REJECTION_MINIMUM:
            for message, rate in self.assertion_rates.items():
                if rate.refused / self.reached_assertions > threshold:
                    entries.append(
                        coverage.Entry(
                            path="assertions",
                            name="assertion",
                            functor=None,
                            description=None,
                            reason=coverage.HIGH_REJECTION,
                            consequence=_rate(rate.refused, self.reached_assertions),
                            note=message,
                        )
                    )
        return entries

    def execute(self) -> RunResult:
        seed = self.run.seed if self.run.seed is not None else new_seed()
        rng = random.Random(seed)
        self.progress(f"fuzz: {self.property}, seed {seed}")
        database = InMemoryExampleDatabase()
        common = dict(
            database=database,
            deadline=None,
            suppress_health_check=list(HealthCheck),
            verbosity=Verbosity.quiet,
            report_multiple_bugs=True,
        )
        strategy = self.strategy()

        def body(config):
            self.body(config)

        explore = settings(**common)(given(strategy)(body))
        shrink = settings(**common, phases=[Phase.reuse, Phase.shrink])(given(strategy)(body))
        # The shrinker draws from a random generator. `@seed` and
        # `derandomize` both drop the database, so the run seed is set where
        # `get_random_for_wrapped_test` in Hypothesis 6.168.1 reads it.
        shrink._hypothesis_internal_use_seed = seed
        start = time.monotonic()
        try:
            try:
                with fixed_integer_draws():
                    stopped = self.explore(explore, rng)
            except KeyboardInterrupt:
                stopped = "interrupted"
                self.halted = True
            self.progress(f"fuzz: {self.examples} examples, stopped by {stopped}")
            if stopped != "interrupted":
                try:
                    with without_local_constants():
                        self.shrink(shrink)
                except KeyboardInterrupt:
                    stopped = "interrupted"
                    self.halted = True
                    self.progress("fuzz: shrinking interrupted")
            failures = self.unchecked() if stopped == "interrupted" else self.failures()
            failures += self.known_found()
        finally:
            shutil.rmtree(self.workdir, ignore_errors=True)
        return RunResult(
            examples=self.examples,
            seconds=time.monotonic() - start,
            stopped=stopped,
            failures=failures,
            high_rejection=self.high_rejection(),
            seed=seed,
            unused_expect=self.expect.unused(),
            invalid=self.invalid,
            outcomes={
                name: {str(o): counts[o] for o in Outcome if counts[o]}
                for name, counts in self.outcomes.items()
            },
            divergences=self.matched_divergences(),
        )

    def check_unreplayed(self, key: tuple, candidate) -> None:
        """Make a new shrink key known when its signature has a corpus
        entry that was not replayed."""
        if key in self.counts:
            return
        failure = self.provisional(key, candidate)
        if failure.digest in self.unreplayed:
            self.known[key] = failure

    def known_found(self) -> list[Failure]:
        """The replayed failure of each known signature that exploring
        found again, with the examples that found it."""
        return [
            dataclasses.replace(self.known[key], examples=count)
            for key, count in self.known_seen.items()
        ]

    # Replay of a stored example (#45).

    def case_keys(self, candidate, evaluated) -> list[tuple]:
        """Every shrink key one case gives, the first being `finding`."""
        key = self.finding(candidate, evaluated)
        findings = getattr(self, "findings", None)
        if findings is not None:
            return list(findings.get(candidate.text, []))
        return [] if key is None else [key]

    def replay_case(self, candidate) -> tuple[list[tuple[tuple, list[Failure]]], Any] | None:
        """Evaluate one stored example as exploring does, and give each of
        its shrink keys with the failures that key reports, cross-check
        included, and the evaluated case. None when the budget is spent."""
        evaluated = self.cache.get(candidate.text)
        if evaluated is None:
            evaluated = self.evaluate_one(self.cppnix, candidate)
            if evaluated is None:
                return None
            self.cache[candidate.text] = evaluated
        if evaluated.outcome is Outcome.INTERNAL_ERROR:
            self.internal = (candidate, evaluated)
            raise InternalError()
        out = []
        for key in self.case_keys(candidate, evaluated):
            saved = (self.order, self.smallest, self.shrunk, self.counts)
            self.order, self.smallest, self.shrunk = [key], {key: candidate}, {key: candidate}
            self.counts = Counter({key: 1})
            try:
                out.append((key, self.failures()))
            finally:
                self.order, self.smallest, self.shrunk, self.counts = saved
        return out, evaluated

    def unchecked(self) -> list[Failure]:
        """The signatures of an interrupted run, each with its smallest
        example so far, unshrunk and without the cross-check."""
        out = []
        for key in self.order:
            failure = self.provisional(key, self.shrunk.get(key) or self.smallest[key])
            failure.examples = self.counts[key]
            out.append(failure)
        return out

    def provisional(self, key: tuple, candidate) -> Failure:
        """The failure of one shrink key from the primary evaluator's
        result alone, marked unshrunk."""
        cppnix = self.cache[candidate.text]
        signature, mark = self.sign(candidate, cppnix)
        return Failure(
            signature=signature,
            found_by=None,
            examples=self.counts.get(key, 0),
            config=candidate.config,
            cppnix=cppnix,
            lix=None,
            shrunk=False,
            mark=mark,
        )

    def keep_current(self, key: tuple, candidate) -> None:
        """Save a signature whose smallest example changed while shrinking,
        at most once per `PROVISIONAL_SECONDS` for each signature."""
        if self.save is None:
            return
        start = time.monotonic()
        if start - self.saved_at.get(key, -math.inf) < PROVISIONAL_SECONDS:
            return
        self.saved_at[key] = start
        self.save(key, self.provisional(key, candidate))
        self.saves += 1
        self.save_seconds += time.monotonic() - start


def combine(runs: list[RunResult]) -> RunResult:
    """One result for the loops of one run, in `--property` order."""
    if len(runs) == 1:
        return runs[0]
    outcomes: dict[str, dict[str, int]] = {}
    for run in runs:
        for name, counts in run.outcomes.items():
            into = outcomes.setdefault(name, {})
            for outcome, count in counts.items():
                into[outcome] = into.get(outcome, 0) + count
    invalid = next((r.invalid for r in runs if r.invalid.rate), runs[0].invalid)
    return RunResult(
        examples=sum(r.examples for r in runs),
        seconds=sum(r.seconds for r in runs),
        stopped=runs[-1].stopped,
        failures=[f for r in runs for f in r.failures],
        high_rejection=[e for r in runs for e in r.high_rejection],
        seed=runs[0].seed,
        unused_expect=[e for e in runs[0].unused_expect if all(e in r.unused_expect for r in runs)],
        invalid=invalid,
        outcomes=outcomes,
        divergences=[m for r in runs for m in r.divergences],
    )


class _GapPaths:
    """The option paths whose missing value is a coverage gap, matched in
    placeholder form. `outcome.classify` takes this as `coverage`."""

    def __init__(self, entries: list[coverage.Entry], placeholders: Placeholders):
        self.paths = [e.path for e in entries if e.consequence == coverage.NO_DEFAULT]
        self.placeholders = placeholders

    def __contains__(self, path: object) -> bool:
        if not isinstance(path, str) or not self.paths:
            return False
        shown = self.placeholders.option(path)
        return any(p == shown or p.startswith(f"{shown}.") for p in self.paths)

    def __iter__(self):
        return iter(self.paths)

    def __len__(self) -> int:
        return len(self.paths)


def _refused_option(result: harness.RawResult) -> str | None:
    text = error_text(result)
    if text is None:
        return None
    for pattern in REFUSAL_OPTION:
        if pattern.match(text):
            return text.split("`", 1)[1].split("'", 1)[0]
    return None


def _value_at(config: Attrs, path: tuple[str, ...]) -> str | None:
    """The printed value at `path` in `config`, kept as the example refused
    value."""
    node: Value | None = config
    for name in path:
        node = node.get(name) if isinstance(node, Attrs) else None
    return None if node is None else to_nix(node)


def _failed_assertions(text: str) -> list[str]:
    """The messages of a `checkAssertWarn` failure."""
    body = text.strip().removeprefix("Failed assertions:").strip()
    return [part.strip() for part in re.split(r"(?:^|\n)- ", body) if part.strip()]


def _rate(refused: int, reached: int) -> str:
    return f"{100 * refused / reached:.0f} percent of {reached} candidates refused"
