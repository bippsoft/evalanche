"""The `differential` property, decided in #21 and built in #46.

Each case is one draw of generated modules, evaluated once under every
evaluator of the run. The evaluations of a batch run concurrently under
`--jobs`. Each side prints the success value of `success.nix` with
`--json`, and `evalanche.comparison` groups the sides.

- A side with a resource class is recorded under that class's own
  signature, filed under `differential`.
- When the other sides form one group with a bug-candidate class, the case
  is recorded under that class's ordinary signature.
- When they form more than one group, a matched known divergence is
  counted, and any other case records a differential signature.

Shrinking keeps a candidate that gives the same shrink key, which for a
differential is its signature without the defined paths.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from evalanche import comparison, derived, harness, success, targets
from evalanche.fuzz import Candidate, Differential, Evaluated, Failure, Fuzzer, SignatureFailure
from evalanche.outcome import Outcome
from evalanche.signature import DIFFERENTIAL


@dataclass(frozen=True)
class CaseResult:
    """Every side of one case, in evaluator order."""

    sides: tuple[comparison.Side, ...]

    @property
    def outcome(self) -> Outcome:
        for side in self.sides:
            if side.outcome is Outcome.INTERNAL_ERROR:
                return Outcome.INTERNAL_ERROR
        return self.sides[0].outcome

    @property
    def result(self) -> harness.RawResult:
        for side in self.sides:
            if side.outcome is Outcome.INTERNAL_ERROR:
                return side.result
        return self.sides[0].result

    def evaluated(self, side: comparison.Side) -> Evaluated:
        return Evaluated(side.result, side.outcome)


class DifferentialFuzzer(Fuzzer):
    """One run of `differential` over every evaluator of the run."""

    property = DIFFERENTIAL

    def __init__(self, loaded, schema, entries, evaluators, run, **kwargs):
        super().__init__(loaded, schema, entries, evaluators, run, **kwargs)
        self.evaluators = tuple(evaluators)
        for evaluator in self.evaluators:
            self.outcomes.setdefault(evaluator.name, Counter())
        self.verdicts: dict[str, comparison.Verdict] = {}
        self.findings: dict[str, list[tuple]] = {}

    # Evaluation.

    def evaluation(self, evaluator, candidate: Candidate, timeout: float):
        expression = success.expression(
            targets.evaluation_expression(
                self.loaded.locked, (candidate.path,), self.loaded.removed
            )
        )
        return harness.Evaluation(
            evaluator,
            harness.Expression(expression),
            limits=harness.Limits(timeout=timeout, heap=self.run.limits.heap),
            store=self.stores.store(evaluator),
            options=self.run.options,
            json=True,
        )

    def side(self, evaluator, candidate: Candidate, result: harness.RawResult) -> comparison.Side:
        outcome = self.classify(candidate, result)
        value, has_value, values = None, False, None
        if outcome is Outcome.SUCCESS:
            value, values = derived.split(success.parse(result), bool(self.loaded.derived))
            has_value = True
        return comparison.Side(
            evaluator.name, evaluator.kin, outcome, result, value, has_value, values
        )

    def evaluate_one(self, evaluator, candidate: Candidate) -> CaseResult | None:
        """Every side of one case, one evaluation at a time. `evaluator`
        is ignored, since a case always runs under every evaluator."""
        sides = []
        for each in self.evaluators:
            timeout, cut = self.timeout()
            if timeout is None:
                self.expired = True
                return None
            result = harness.evaluate(self.evaluation(each, candidate, timeout))
            if cut and result.timed_out:
                self.expired = True
                return None
            sides.append(self.side(each, candidate, result))
        return CaseResult(tuple(sides))

    def evaluate_batch(self, todo: list[Candidate]) -> None:
        timeout, cut = self.timeout()
        if timeout is None:
            self.expired = True
            return
        pairs = [(c, e) for c in todo for e in self.evaluators]
        evaluations = (self.evaluation(e, c, timeout) for c, e in pairs)
        results = harness.evaluate_many(evaluations, self.run.jobs)
        sides: dict[str, list[comparison.Side | None]] = {c.text: [] for c in todo}
        for (candidate, evaluator), result in zip(pairs, results, strict=True):
            if cut and result.timed_out:
                self.expired = True
                sides[candidate.text].append(None)
                continue
            side = self.side(evaluator, candidate, result)
            if side.outcome is Outcome.TIMEOUT:
                # A timeout from a parallel batch is kept only when it
                # times out again alone.
                timeout_alone, cut_alone = self.timeout()
                if timeout_alone is None:
                    self.expired = True
                    sides[candidate.text].append(None)
                    continue
                again = harness.evaluate(self.evaluation(evaluator, candidate, timeout_alone))
                if cut_alone and again.timed_out:
                    self.expired = True
                    sides[candidate.text].append(None)
                    continue
                side = self.side(evaluator, candidate, again)
            sides[candidate.text].append(side)
        for candidate in todo:
            got = sides[candidate.text]
            if all(s is not None for s in got):
                self.cache[candidate.text] = CaseResult(tuple(got))

    # Verdicts.

    def verdict(self, candidate: Candidate, evaluated: CaseResult) -> comparison.Verdict:
        known = self.verdicts.get(candidate.text)
        if known is None:
            known = self.verdicts[candidate.text] = self.comparer.verdict(evaluated.sides)
        return known

    def finding(self, candidate, evaluated) -> tuple | None:
        keys = self.comparer.keys(self.verdict(candidate, evaluated), candidate.config)
        self.findings[candidate.text] = keys
        return keys[0] if keys else None

    def found(self, buffer, candidate, evaluated, test, key) -> None:
        for extra in self.findings.get(candidate.text, [])[1:]:
            self.note(extra, candidate)
        self.note(key, candidate)
        self.mode = "check"
        try:
            test.hypothesis.fuzz_one_input(buffer)
        except SignatureFailure:
            pass

    def note(self, key: tuple, candidate: Candidate) -> None:
        if key not in self.counts:
            self.order.append(key)
            text = " ".join(str(part) for part in key[1:3])
            self.progress(f"fuzz: new signature at example {self.examples}, {text}")
        self.counts[key] += 1
        smallest = self.smallest.get(key)
        if smallest is None or len(candidate.text) < len(smallest.text):
            self.smallest[key] = candidate

    def record(self, candidate, evaluated: CaseResult) -> None:
        """Count every side under its evaluator and a matched divergence
        under its id."""
        for side in evaluated.sides:
            self.outcomes[side.name][side.outcome] += 1
        first = evaluated.sides[0]
        if first.outcome is Outcome.EXPECTED_ERROR:
            self.expect.count(first.result)
        if evaluated.outcome is Outcome.INTERNAL_ERROR:
            return
        verdict = self.verdict(candidate, evaluated)
        if verdict.matched:
            id = verdict.divergence.id
            if id not in self.matched:
                self.progress(f"fuzz: known divergence {id} at example {self.examples}")
            self.matched[id] += 1

    # Signatures.

    def failure(self, key: tuple, candidate: Candidate, shrunk: bool) -> Failure:
        evaluated: CaseResult = self.cache[candidate.text]
        verdict = self.verdict(candidate, evaluated)
        groups = tuple(tuple(s.name for s in g) for g in verdict.groups)
        if verdict.differs and key == self.comparer.key_of(
            self.comparer.signature(verdict, candidate.config)[0]
        ):
            signature, choice = self.comparer.signature(verdict, candidate.config)
            detail = Differential(evaluated.sides, groups, choice)
            shown = [g[0] for g in verdict.groups]
        else:
            side = next(
                (s for s in evaluated.sides if self.comparer.class_key(s) == key),
                evaluated.sides[0],
            )
            signature = self.comparer.class_signature(side, candidate.config)
            detail = None
            group = next((g for g in verdict.groups if side in g), (side,))
            shown = [side] + [s for s in group if s is not side]
            if len(shown) < 2:
                shown.append(next(s for s in evaluated.sides if s is not side))
        failure = Failure(
            signature=signature,
            found_by=None,
            examples=self.counts.get(key, 0),
            config=candidate.config,
            cppnix=evaluated.evaluated(shown[0]),
            lix=evaluated.evaluated(shown[1]) if len(shown) > 1 else None,
            shrunk=shrunk,
        )
        failure.differential = detail
        return failure

    def failures(self) -> list[Failure]:
        out: list[Failure] = []
        seen: set[str] = set()
        keys = self.order + [k for k in self.shrunk if k not in self.counts]
        for key in keys:
            candidate = self.shrunk.get(key) or self.smallest.get(key)
            if candidate is None:
                continue
            failure = self.failure(key, candidate, key in self.shrunk)
            if failure.id not in seen:
                seen.add(failure.id)
                out.append(failure)
        return out

    def provisional(self, key, candidate: Candidate) -> Failure:
        """Every evaluator already ran on a differential case, so the
        provisional failure is the full one, unshrunk."""
        failure = self.failure(key, candidate, False)
        failure.examples = self.counts.get(key, 0)
        return failure
