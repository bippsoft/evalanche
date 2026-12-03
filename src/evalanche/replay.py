"""Replay of corpus entries and the corpus writes of a run, following #20,
#24 and #45.

`Replayer` evaluates the stored definitions of a target's entries with the
fuzz loop of the property that found them, cross-checked on Lix, and
classifies each entry with the current hints. `fuzz` replays its target's
entries after the baseline, and `evalanche replay` replays any entries.

- `failing`: a new signature has the stored digest, so its components are
  equal.
- `fixed`: no failure, with the class of the case. The line names it.
- `expected`: no failure, through an `expect` hint, or a differential case
  that a known divergence now matches.
- `changed`: the definitions give a different failure signature.
- `target-error`: the target fails to load or its baseline fails.

An entry signed under an older signature scheme whose new signature has
the stored components is `failing` and moves to the new digest (#58).

An entry with `foundBy` is a cross-check signature. Its new signature is
the cross-check of the case when there is one, and otherwise the ordinary
signature of the case, so a Lix class that now agrees with CppNix is
`changed`.

`Recorder` turns a failure into an entry and writes it. Stored definitions
replace the fixture root with `<fixture>`, beside the exact JSON of the
value tree, and the `.nix` reproducer is rendered from the stored
definitions with the corpus fixture. A definition that still names a run's
fixture root after the rewrite is refused.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from evalanche import __version__, differential, fuzz, merge, report, targets
from evalanche.corpus import FORMAT, PLACEHOLDER, Corpus, CorpusError, Entry
from evalanche.fixture import FixtureDir
from evalanche.fuzz import Failure, Fuzzer
from evalanche.outcome import Outcome
from evalanche.signature import DIFFERENTIAL, MERGE, SCHEME, VALID_INPUT, Placeholders
from evalanche.values import Module, map_tree_text, to_nix, tree_from_json, tree_to_json

FAILING = "failing"
FIXED = "fixed"
EXPECTED = "expected"
CHANGED = "changed"
TARGET_ERROR = "target-error"
# An entry that `fuzz` did not reach before its deadline. It is left as it
# is, and `evalanche replay`, which has no budget, never gives it.
NOT_REPLAYED = "not-replayed"
RESULTS = (FAILING, FIXED, EXPECTED, CHANGED, TARGET_ERROR, NOT_REPLAYED)
# Results that `--retire` deletes.
RETIRED = (FIXED, EXPECTED, CHANGED)

FUZZERS: dict[str, type[Fuzzer]] = {
    VALID_INPUT: Fuzzer,
    MERGE: merge.MergeFuzzer,
    DIFFERENTIAL: differential.DifferentialFuzzer,
}


def now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def relation_of(label: str) -> str:
    """The merge relation whose transformed side has `label`."""
    for relation in merge.RELATIONS:
        if merge.label(relation) == label:
            return relation
    raise CorpusError(f"no merge relation labels its side `{label}`")


def decode(value: dict, fixture_root: str):
    """A stored value tree with the fixture placeholder replaced."""
    return tree_from_json(map_tree_text(value, lambda t: t.replace(PLACEHOLDER, fixture_root)))


def stored_modules(side: dict, fixture_root: str) -> tuple[Module, ...]:
    return tuple(Module(d["file"], decode(d["value"], fixture_root)) for d in side["definitions"])


# Results.


@dataclass
class Result:
    """The replay of one entry."""

    entry: Entry
    result: str
    # The class of a `fixed` result, or what made the result `expected`.
    detail: str | None = None
    # The failure with the stored digest for `failing`, the new signature
    # for `changed`.
    failure: Failure | None = None
    # Shrink keys whose own failure is the stored signature, which a fuzz
    # run does not shrink again.
    known: dict[tuple, Failure] = field(default_factory=dict)
    display: str | None = None
    # The display id of the entry a `changed` result wrote.
    new_display: str | None = None
    retired: bool = False
    # The stored digest of an entry signed under an older scheme, which
    # moves to the digest of `failure`.
    moved: str | None = None

    @property
    def digest(self) -> str:
        if self.moved is not None and self.failure is not None:
            return self.failure.digest
        return self.entry.digest

    def summary(self) -> str:
        return describe(self.entry.signature)

    def to_json(self) -> dict:
        new = None
        if self.result == CHANGED and self.failure is not None:
            new = {
                "id": self.new_display or self.failure.signature.id,
                "digest": self.failure.digest,
                "components": self.failure.signature.stored(),
            }
        return {
            "id": self.display or self.entry.digest[:8],
            "digest": self.digest,
            "target": self.entry.key,
            "result": self.result,
            "detail": self.detail,
            "components": self.entry.data["components"],
            "foundBy": self.entry.found_by,
            "movedFrom": self.moved,
            "new": new,
            "retired": self.retired,
        }


def describe(signature) -> str:
    """The signature line of a replay result, as in the report."""
    label = signature.property
    if signature.relation is not None:
        label += f".{signature.relation}"
    if signature.grouping is not None:
        text = signature.message or signature.option or ", ".join(signature.paths or ()) or ""
        return f"{label} {signature.outcome} for {signature.grouping}: {text}".rstrip(": ")
    if signature.paths is not None:
        text = ", ".join(signature.paths) or "no options defined"
    elif signature.relation is not None:
        text = f"at {signature.option or 'no option'}"
    else:
        text = signature.message or "no message"
        if signature.option:
            text += f" at {signature.option}"
    return f"{label} {signature.outcome}: {text}"


# Replay.


class Replayer:
    """Replays the entries of one loaded target. Each property's fuzz loop
    is created on first use, with the corpus fixture."""

    def __init__(
        self,
        loaded: targets.LoadedTarget,
        schema: dict,
        entries,
        evaluators,
        settings: fuzz.Settings,
        *,
        stores,
        workdir: Path,
        table,
        fixture: FixtureDir,
        progress: Callable[[str], None] | None = None,
    ):
        self.args = (loaded, schema, entries, tuple(evaluators), settings)
        self.kwargs = dict(stores=stores, workdir=workdir, table=table, fixture=fixture)
        if progress is not None:
            self.kwargs["progress"] = progress
        self.fixture = fixture
        self.fuzzers: dict[str, Fuzzer] = {}

    def fuzzer(self, kind: str) -> Fuzzer:
        known = self.fuzzers.get(kind)
        if known is None:
            cls = FUZZERS.get(kind)
            if cls is None:
                raise CorpusError(f"no property `{kind}` replays stored definitions")
            known = self.fuzzers[kind] = cls(*self.args, **self.kwargs)
            known.marking = True
        return known

    @property
    def signer(self):
        return next(iter(self.fuzzers.values())).signer if self.fuzzers else None

    def candidate(self, fuzzer: Fuzzer, entry: Entry):
        root = str(self.fixture.root)
        sides = entry.data.get("sides")
        if sides:
            if len(sides) != 2:
                raise CorpusError(f"entry {entry.digest} has {len(sides)} sides, expected 2")
            relation = relation_of(sides[1]["side"])
            case = merge.MergeCase(
                relation, stored_modules(sides[0], root), stored_modules(sides[1], root)
            )
            return fuzzer.candidate(case)
        definitions = entry.data.get("definitions") or []
        if len(definitions) != 1:
            raise CorpusError(f"entry {entry.digest} has {len(definitions)} definitions, expected 1")
        return fuzzer.candidate(decode(definitions[0]["value"], root))

    def replay(self, entry: Entry) -> Result:
        """The result of one entry. With a deadline, an entry whose
        evaluations the deadline cuts, the cross-check included, is
        `not-replayed`."""
        kind = entry.found_by or entry.signature.property
        fuzzer = self.fuzzer(kind)
        if fuzzer.expired:
            return Result(entry, NOT_REPLAYED)
        candidate = self.candidate(fuzzer, entry)
        done = fuzzer.replay_case(candidate)
        if done is None or fuzzer.expired:
            return Result(entry, NOT_REPLAYED)
        cases, evaluated = done
        return classify(entry, fuzzer, candidate, cases, evaluated)

    @property
    def expired(self) -> bool:
        return any(f.expired for f in self.fuzzers.values())


def replay_order(entries: Iterable[Entry]) -> list[Entry]:
    """Oldest `last` record first, so the entries a deadline cut in one
    run replay first in the next."""
    return sorted(entries, key=lambda e: ((e.data.get("last") or {}).get("time") or "", e.digest))


def resigned(entry: Entry, failure: Failure) -> bool:
    """Whether `failure` is the signature of an entry signed under an older
    scheme: its components and `foundBy` equal the stored ones."""
    scheme = entry.data.get("signatureScheme")
    return (
        isinstance(scheme, int)
        and scheme < SCHEME
        and failure.found_by == entry.found_by
        and failure.signature.stored() == entry.data["components"]
    )


def classify(entry: Entry, fuzzer: Fuzzer, candidate, cases, evaluated) -> Result:
    failures: list[Failure] = []
    known: dict[tuple, Failure] = {}

    def same(failure: Failure) -> bool:
        return failure.digest == entry.digest or resigned(entry, failure)

    for key, found in cases:
        own = next((f for f in found if f.found_by is None), found[0] if found else None)
        if own is not None and same(own):
            known[key] = own
        for failure in found:
            if all(f.digest != failure.digest for f in failures):
                failures.append(failure)
    match = next((f for f in failures if f.digest == entry.digest), None)
    if match is not None:
        return Result(entry, FAILING, failure=match, known=known)
    match = next((f for f in failures if resigned(entry, f)), None)
    if match is not None:
        return Result(entry, FAILING, failure=match, known=known, moved=entry.digest)
    if failures:
        if entry.found_by is not None:
            new = next((f for f in failures if f.found_by is not None), failures[0])
        else:
            new = next((f for f in failures if f.found_by is None), failures[0])
        return Result(entry, CHANGED, failure=new)
    outcome = evaluated.outcome
    if outcome is Outcome.EXPECTED_ERROR:
        return Result(entry, EXPECTED, detail=str(outcome))
    if isinstance(fuzzer, differential.DifferentialFuzzer):
        verdict = fuzzer.verdict(candidate, evaluated)
        if verdict.matched:
            return Result(entry, EXPECTED, detail=f"known divergence {verdict.divergence.id}")
    return Result(entry, FIXED, detail=str(outcome))


# Records.


def hints_record(files: Iterable[str], no_hints: bool, hint_set) -> dict:
    """The hint sources and digest of a run. `files` are the canonical
    paths of the `--hints` files, which replay reads again."""
    return {
        "files": list(files),
        "noHints": no_hints,
        "sources": [] if hint_set is None else hint_set.source_labels(),
        "digest": None if hint_set is None else hint_set.digest,
        "python": None if hint_set is None else hint_set.python,
    }


def lib_record(context: report.Context) -> dict:
    loaded = context.loaded
    return {
        "version": loaded.lib_version,
        "source": loaded.lib_source,
        "rev": context.lib_rev(),
        "root": loaded.lib_root,
        "rootSource": loaded.lib_root_source,
    }


def locked_ref(loaded: targets.LoadedTarget) -> str | None:
    """The locked ref of a flake target, which replay prints beside the
    stored one."""
    locked = loaded.locked
    return locked.ref if isinstance(locked, targets.FlakeTarget) else None


@dataclass
class Recorder:
    """Writes the failures of one target run into the corpus."""

    corpus: Corpus
    key: str
    target: dict
    options: tuple[tuple[str, str], ...]
    hints: dict
    command: str
    seed: int | None
    # The fixture roots of the run's loops, which stored definitions name
    # as `<fixture>`.
    roots: tuple[str, ...]
    # The report context the `.nix` file is rendered with.
    context: Callable[[], report.Context]
    placeholders: Placeholders | None
    # The evaluators of the run, in order.
    evaluators: tuple = ()
    # Digests this run has counted, and those whose entry this run created.
    counted: set[str] = field(default_factory=set)
    created: set[str] = field(default_factory=set)
    # The latest provisional digest of each shrink key, by loop.
    provisional: dict[tuple, str] = field(default_factory=dict)

    @property
    def fixture_root(self) -> str:
        return str(self.corpus.fixture_path.resolve())

    def placeholder(self, text: str) -> str:
        for root in self.roots:
            text = text.replace(root, PLACEHOLDER)
        return text

    def definition(self, config, file: int | None = None) -> dict:
        value = map_tree_text(tree_to_json(config), self.placeholder)
        out = {"text": self.placeholder(to_nix(config)), "value": value}
        if file is not None:
            out["file"] = file
        stored = json.dumps(out, ensure_ascii=False)
        for root in self.roots:
            if root in stored:
                raise CorpusError(
                    f"a stored definition still names the fixture root {root} after the "
                    "`<fixture>` rewrite"
                )
        return out

    def observation(self, failure: Failure, context: report.Context) -> dict:
        """One observation record. `evaluators` holds one object per
        evaluator of the run, with a null outcome for one the failure did
        not run on."""
        results = report.json_evaluators(context, failure)
        evaluators = []
        for evaluator in self.evaluators:
            data = results.get(evaluator.name)
            evaluators.append(
                {
                    "name": evaluator.name,
                    "kin": evaluator.kin,
                    "version": context.versions.get(evaluator.name),
                    "outcome": None if data is None else data["outcome"],
                    "message": None if data is None else data["message"],
                    "position": None if data is None else data["position"],
                }
            )
        return {
            "time": now(),
            "command": self.command,
            "seed": self.seed,
            "evalanche": __version__,
            "target": {"root": context.loaded.root},
            "lib": lib_record(context),
            "host": report.host(),
            "ref": locked_ref(context.loaded),
            "evaluators": evaluators,
        }

    def entry(self, failure: Failure, context: report.Context) -> dict:
        definitions = sides = None
        if failure.merge is not None:
            sides = [
                {
                    "side": side.side,
                    "definitions": [self.definition(m.config, m.file) for m in side.modules],
                }
                for side in failure.merge.sides
            ]
        else:
            definitions = [self.definition(failure.config)]
        record = self.observation(failure, context)
        return {
            "format": FORMAT,
            "signatureScheme": SCHEME,
            "digest": failure.digest,
            "components": failure.signature.stored(),
            "foundBy": failure.found_by,
            "definitions": definitions,
            "sides": sides,
            "shrunk": failure.shrunk,
            "target": self.target,
            "options": [{"name": n, "value": v} for n, v in self.options],
            "hints": self.hints,
            "first": record,
            "last": record,
            "count": 1,
        }

    def stored_failure(self, failure: Failure, entry: dict) -> Failure:
        """`failure` with the definitions an entry keeps, pointing at the
        corpus fixture, for the `.nix` file."""
        root = self.fixture_root
        if entry.get("sides") is not None and failure.merge is not None:
            by_side = {s["side"]: stored_modules(s, root) for s in entry["sides"]}
            detail = failure.merge
            index = next(
                (i for i, o in enumerate(detail.sides) if o.modules == detail.reproduce), 0
            )
            sides = [
                dataclasses.replace(o, modules=by_side.get(o.side, o.modules)) for o in detail.sides
            ]
            detail = dataclasses.replace(detail, sides=sides, reproduce=sides[index].modules)
            return dataclasses.replace(failure, merge=detail, config=merge.flatten(detail.reproduce))
        config = decode(entry["definitions"][0]["value"], root)
        mark = failure.mark
        if mark is not None:
            marks = self.placeholders.marks(config)
            mark = marks[0] if marks else mark
        return dataclasses.replace(failure, config=config, mark=mark)

    def write(self, failure: Failure) -> dict:
        """Record one failure. A digest this run already counted gets its
        `last` record and keeps its count."""
        context = self.context()
        new = self.entry(failure, context)
        observed = failure.digest in self.counted
        self.counted.add(failure.digest)

        def render(entry: dict) -> str:
            return report.reproducer_text(context, self.stored_failure(failure, entry))

        written = self.corpus.write(
            self.key,
            self.target,
            new,
            render,
            observed=observed,
            created=failure.digest in self.created,
        )
        if written["first"] == new["first"]:
            self.created.add(failure.digest)
        failure.repro = str(self.corpus.nix_path(self.key, failure.digest))
        failure.repro_text = render(written)
        return written

    def move(self, result: Result) -> None:
        """Move an entry signed under an older scheme to its new digest,
        before the failure is written."""
        if result.moved is not None and result.failure is not None:
            self.corpus.move(self.key, self.target, result.moved, result.failure.digest, SCHEME)

    def keep_current(self, loop: str, key: tuple, failure: Failure) -> None:
        """A provisional save while shrinking. An earlier provisional entry
        of the same shrink key that this run created and that now has
        another digest, as a class without a message does when the
        defined paths shrink, is removed."""
        previous = self.provisional.get((loop, key))
        self.write(failure)
        self.provisional[(loop, key)] = failure.digest
        if previous is not None and previous != failure.digest:
            self.drop(previous)

    def settle(self, finals: Iterable[str]) -> None:
        """After a shrink pass that ended, remove each provisional entry
        this run created whose digest no final signature has."""
        stale = set(self.provisional.values()) - set(finals)
        self.provisional.clear()
        for digest in stale:
            self.drop(digest)

    def drop(self, digest: str) -> None:
        if digest in self.created and digest not in self.provisional.values():
            self.corpus.retire(self.key, self.target, [digest])
            self.created.discard(digest)
            self.counted.discard(digest)
