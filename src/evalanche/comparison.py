"""The comparison core of the `differential` property, from #21 and #46.

The core takes one outcome per evaluator and names no evaluator. Each side
carries its evaluator's name and family.

1. **Resource rule**: a side with `timeout`, `out-of-memory` or
   `output-limit` is taken out first. It is recorded under its own class
   signature and is never part of a differential.
2. **Grouping**: the other sides are grouped by their agreement key. The
   key is the class, plus the JSON value on `success` and the wording key
   of the normalised message on a class with a message. `stack-overflow`
   and the classes without a message compare by class alone. Equal keys are
   an equivalence relation, so the groups are its classes. Names are sorted
   within a group, and groups are sorted by their first name.
3. **Divergence list**: a case with more than one group is a matched
   divergence when every remaining side matches the side of its family in
   one entry, the first in file order.
4. **Signature**: a differential that no entry matches signs with the
   grouping, the class of each group and the components of one side, chosen
   by the four rules of #21.

With fewer than two sides left after the resource rule there is no
differential. The cross-check of `valid-input` and `merge` uses the same
core with classes alone.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from evalanche import derived, divergences, harness, success, wording
from evalanche.outcome import Kind, Outcome
from evalanche.signature import DIFFERENTIAL, Signature, Signer, has_message
from evalanche.values import Attrs

RESOURCE = (Outcome.TIMEOUT, Outcome.OUT_OF_MEMORY, Outcome.OUTPUT_LIMIT)


@dataclass(frozen=True)
class Side:
    """One evaluator's outcome for a case."""

    name: str
    family: str
    outcome: Outcome
    result: harness.RawResult
    # The parsed success value of a `--json` evaluation, or None.
    value: Any = None
    has_value: bool = False
    # The derived values of a target with derived paths (#63), or None.
    derived: Any = None


@dataclass(frozen=True)
class Verdict:
    resource: tuple[Side, ...]
    groups: tuple[tuple[Side, ...], ...]
    divergence: divergences.Entry | None = None

    @property
    def agreed(self) -> bool:
        return len(self.groups) == 1

    @property
    def matched(self) -> bool:
        return len(self.groups) > 1 and self.divergence is not None

    @property
    def differs(self) -> bool:
        return len(self.groups) > 1 and self.divergence is None

    @property
    def grouping(self) -> str:
        return " | ".join(", ".join(s.name for s in g) for g in self.groups)

    @property
    def outcomes(self) -> str:
        return " | ".join(str(g[0].outcome) for g in self.groups)


@dataclass
class Choice:
    """What the signature rules chose, which the report shows."""

    # The side whose components sign, or None for rules 1 and 4.
    side: Side | None = None
    # Rule 1: the concrete path of the option and the other options.
    path: tuple[str, ...] = ()
    others: list[str] = field(default_factory=list)
    # Rule 1 on a derived mismatch: the derived key and the value path
    # below it.
    derived: tuple[str, tuple] | None = None


class Comparer:
    """Compares the sides of one case for one run."""

    def __init__(
        self,
        signer: Signer,
        entries: tuple[divergences.Entry, ...] = (),
        readers: dict[str, derived.Reader] | None = None,
    ):
        self.signer = signer
        self.entries = entries
        # The `.drv` reader of each evaluator's store, by name, for the
        # walk of a derived mismatch. An evaluator without one reads the
        # host store.
        self.readers = readers or {}
        self.walks: dict[tuple, tuple] = {}

    def reader(self, name: str) -> derived.Reader:
        return self.readers.get(name) or derived.reader(None)

    def message(self, side: Side) -> str:
        return self.signer.message(side.result) or ""

    def key(self, side: Side, class_only: bool = False) -> tuple:
        """The agreement key of a side."""
        outcome = side.outcome
        if class_only or outcome is Outcome.STACK_OVERFLOW:
            return (outcome,)
        if outcome is Outcome.SUCCESS:
            if not side.has_value:
                return (outcome,)
            return (
                outcome,
                json.dumps(side.value, sort_keys=True),
                json.dumps(side.derived, sort_keys=True),
            )
        if not has_message(outcome, side.result):
            return (outcome,)
        return (outcome, wording.key(self.message(side)))

    def grouping(self, sides, class_only: bool = False) -> tuple[tuple[Side, ...], ...]:
        """The groups of agreeing sides. Every grouping goes through here."""
        groups: dict[tuple, list[Side]] = {}
        for side in sorted(sides, key=lambda s: s.name):
            groups.setdefault(self.key(side, class_only), []).append(side)
        return tuple(sorted((tuple(g) for g in groups.values()), key=lambda g: g[0].name))

    def verdict(self, sides, class_only: bool = False) -> Verdict:
        resource = tuple(s for s in sides if s.outcome in RESOURCE)
        rest = [s for s in sides if s.outcome not in RESOURCE]
        if len(rest) < 2:
            return Verdict(resource, ())
        groups = self.grouping(rest, class_only)
        entry = None
        if len(groups) > 1:
            entry = divergences.first_match(
                self.entries,
                [(s.family, str(s.outcome), divergences.message(s.result)) for s in rest],
            )
        return Verdict(resource, groups, entry)

    # Signatures.

    def signature(self, verdict: Verdict, config: Attrs) -> tuple[Signature, Choice]:
        """The differential signature of `verdict`, by the rules of #21.

        1. Every group succeeds: the deepest declared option that holds the
           first differing value path. When the values agree, the first
           differing derived path and the derivations it walks to (#63).
        2. and 3. The first group, in group order, whose class has a
           message: the components of its first side.
        4. No group has a message: the declared paths the example defines.
        """
        groups = verdict.groups
        common = dict(grouping=verdict.grouping)
        firsts = [g[0] for g in groups]
        if all(s.outcome is Outcome.SUCCESS and s.has_value for s in firsts):
            paths: list = []
            for other in firsts[1:]:
                for path in success.differences(firsts[0].value, other.value):
                    if path not in paths:
                        paths.append(path)
            if not paths:
                found = self.derived_difference(firsts)
                if found is not None:
                    key, below, names = found
                    signature = Signature(
                        DIFFERENTIAL,
                        verdict.outcomes,
                        derived=derived.shown(key, below),
                        derivation=names,
                        **common,
                    )
                    return signature, Choice(derived=(key, below))
            placeholders = self.signer.placeholders
            option, concrete = placeholders.declared(paths[0]) if paths else (None, ())
            others: list[str] = []
            for path in paths[1:]:
                shown, _ = placeholders.declared(path)
                if shown is not None and shown != option and shown not in others:
                    others.append(shown)
            signature = Signature(DIFFERENTIAL, verdict.outcomes, option=option, **common)
            return signature, Choice(path=concrete, others=others)
        for side in firsts:
            if has_message(side.outcome, side.result):
                found = self.signer.sign(side.outcome, side.result, config)
                signature = Signature(
                    DIFFERENTIAL,
                    verdict.outcomes,
                    found.message or "",
                    found.option,
                    found.position,
                    **common,
                )
                return signature, Choice(side=side)
        paths = tuple(self.signer.placeholders.defined(config))
        return Signature(DIFFERENTIAL, verdict.outcomes, paths=paths, **common), Choice()

    def derived_difference(self, firsts) -> tuple | None:
        """The first derived difference between the first side and any
        other, with the walked derivation names, cached per pair of
        values."""
        first = firsts[0]
        for other in firsts[1:]:
            if first.derived is None or other.derived is None:
                return None
            cache = (
                first.name,
                other.name,
                json.dumps(first.derived, sort_keys=True),
                json.dumps(other.derived, sort_keys=True),
            )
            if cache not in self.walks:
                self.walks[cache] = derived.localise(
                    first.derived,
                    other.derived,
                    self.reader(first.name),
                    self.reader(other.name),
                )
            if self.walks[cache] is not None:
                return self.walks[cache]
        return None

    def key_of(self, signature: Signature) -> tuple:
        """The shrink key of a differential signature, its components
        without the defined paths, which come from the shrunk example."""
        return (DIFFERENTIAL, *(v for n, v in signature.components() if n not in ("property", "paths")))

    def class_key(self, side: Side) -> tuple:
        """The shrink key of a side's ordinary class signature, filed under
        `differential`."""
        return (DIFFERENTIAL, *self.signer.shrink_key(side.outcome, side.result)[1:])

    def class_signature(self, side: Side, config: Attrs) -> Signature:
        return self.signer.under(self.signer.sign(side.outcome, side.result, config), DIFFERENTIAL)

    def keys(self, verdict: Verdict, config: Attrs) -> list[tuple]:
        """The shrink keys a case records: each resource side under its
        class, the ordinary signature of an agreeing bug candidate, and the
        differential signature of groups no entry matches."""
        keys = [self.class_key(s) for s in verdict.resource]
        if verdict.agreed:
            first = verdict.groups[0][0]
            if first.outcome.kind is Kind.BUG_CANDIDATE:
                keys.append(self.class_key(first))
        elif verdict.differs:
            keys.append(self.key_of(self.signature(verdict, config)[0]))
        return list(dict.fromkeys(keys))
