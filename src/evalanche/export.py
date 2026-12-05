"""Export the option schema under every evaluator and skip aborting root options.

`schema.nix` walks the root options in path order. Before each walk it
writes a trace line naming the option, and after it a trace line holding the
option's entry and the types new to that pass. Reading a type's metadata can
fail with an error that `tryEval` cannot catch, which aborts the whole
evaluation. The driver then skips the option named by the last trace line,
keeps the results already written, and runs a further pass that resumes after
that option. A pass that goes without a trace line for the idle timeout, or
runs out of heap, ends the same way.

Each evaluator runs its own passes, in parallel with the others. The skipped
set is the union over the evaluators, and every evaluator's schema is pruned
to it. The pruned schemas are then compared, and a root option whose entry
differs between evaluators, which includes its type id, is skipped for every
evaluator as well. The first evaluator is the reference, and its pruned
schema is the export. `Export.schemas` keeps the pruned schema of every
evaluator.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from evalanche import harness, targets
from evalanche.evaluators import Evaluator

DEFAULT_IDLE_TIMEOUT = 60.0
DEFAULT_HEAP = "4G"
# Total bytes of stdout and stderr of one pass. The trace lines repeat the
# schema on stderr.
OUTPUT_LIMIT = 2**30
# The prefix of the trace lines `schema.nix` writes.
RECORD_PREFIX = "evalanche-schema "


@dataclass(frozen=True)
class Limits:
    """`idle` is the seconds a pass may go without a trace line, and `heap`
    the value of `GC_MAXIMUM_HEAP_SIZE`. Either may be `None`."""

    idle: float | None = DEFAULT_IDLE_TIMEOUT
    heap: str | None = DEFAULT_HEAP

    def harness_limits(self) -> harness.Limits:
        return harness.Limits(timeout=None, heap=self.heap, idle=self.idle)


@dataclass(frozen=True)
class Skip:
    """A root option one evaluator skipped, with its error line."""

    path: tuple[str, ...]
    has_default: bool
    evaluator: str
    error: str


@dataclass
class EvaluatorExport:
    """The passes of one evaluator. `schema` is not yet pruned."""

    evaluator: str
    schema: dict
    skips: list[Skip]
    passes: int
    elapsed: float
    peak_rss: int


@dataclass
class Export:
    """The pruned schema of every evaluator, the reference first, and the
    raw per-evaluator results."""

    schemas: dict[str, dict]
    runs: list[EvaluatorExport] = field(default_factory=list)

    @property
    def schema(self) -> dict:
        return next(iter(self.schemas.values()))

    def text(self) -> str:
        return dump(self.schema)


def dump(schema: dict) -> str:
    """The schema as JSON with sorted keys and no spaces, as `nix-instantiate
    --json` prints it."""
    return json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"


def error_line(result: harness.RawResult) -> str:
    """The error of an aborted pass, on one line."""
    first = targets.failure_message(result).splitlines()[0]
    return first.removeprefix("error: ").strip()


def merge_types(table: dict, new: dict, name: str) -> None:
    for key, node in new.items():
        if key in table and table[key] != node:
            raise targets.TargetError(
                f"schema export of `{name}` failed\n"
                f"two different type nodes share the id `{key}`. Raise fingerprintDepth."
            )
        table[key] = node


def export_one(
    evaluator: Evaluator,
    loaded: targets.LoadedTarget,
    depth: int,
    options: tuple[tuple[str, str], ...],
    limits: Limits,
) -> EvaluatorExport:
    """Run passes under one evaluator until one finishes."""
    name = loaded.target.name
    entries: list[dict] = []
    types: dict[str, dict] = {}
    skips: list[Skip] = []
    after: tuple[str, ...] | None = None
    passes = 0
    elapsed = 0.0
    peak_rss = 0
    while True:
        # Filled by the stderr reader, and read after it has finished.
        records: list[dict] = []

        def on_trace(text: str) -> None:
            if text.startswith(RECORD_PREFIX):
                records.append(json.loads(text[len(RECORD_PREFIX) :]))

        result = harness.evaluate(
            harness.Evaluation(
                evaluator,
                harness.Expression(targets.schema_expression(loaded.locked, depth, after)),
                limits=limits.harness_limits(),
                store=loaded.store_option(),
                options=options,
                json=True,
                output_limit=OUTPUT_LIMIT,
                on_trace=on_trace,
            )
        )
        passes += 1
        elapsed += result.elapsed
        peak_rss = max(peak_rss, result.peak_rss)
        if result.output_limited:
            raise RuntimeError(f"the schema of `{name}` is larger than {OUTPUT_LIMIT} bytes")
        if result.exit_code == 0 and not result.timed_out:
            schema = json.loads(result.stdout)
            merge_types(types, schema["types"], name)
            schema["options"] = entries + schema["options"]
            schema["types"] = types
            return EvaluatorExport(evaluator.name, schema, skips, passes, elapsed, peak_rss)
        # The options this pass finished before it aborted.
        for record in records:
            if "done" in record:
                entries.append(record["entry"])
                merge_types(types, record["types"], name)
        last = records[-1] if records else None
        if last is None or "start" not in last:
            # The abort happened outside the walk of a root option, such as
            # in `evalModules` or the root freeform type.
            raise targets.TargetError(
                f"schema export of `{name}` failed\n{result.evaluator}: "
                + targets.failure_message(result).replace("\nat ", "\n  at ")
            )
        path = tuple(last["start"])
        skips.append(Skip(path, last["hasDefault"], evaluator.name, error_line(result)))
        after = path


def reachable(schema: dict) -> set[str]:
    """The ids reachable from the root options and the root freeform type."""
    types = schema["types"]
    stack = [o["type"] for o in schema["options"]]
    if schema.get("freeformType") is not None:
        stack.append(schema["freeformType"])
    seen: set[str] = set()
    while stack:
        i = stack.pop()
        if i in seen:
            continue
        seen.add(i)
        node = types[i]
        stack.extend((node.get("nested") or {}).values())
        stack.extend(o["type"] for o in node.get("options") or ())
    return seen


def prune(schema: dict, skipped: list[dict]) -> dict:
    """`schema` without the skipped root options and the types only they
    reach, which is the export a pass with those options left out gives."""
    paths = {tuple(s["path"]) for s in skipped}
    out = dict(schema)
    out["options"] = [o for o in schema["options"] if tuple(o["path"]) not in paths]
    # Sorted by id, as `nix-instantiate --json` orders an attrset, since a
    # resumed export merges the tables of several passes.
    out["types"] = {k: schema["types"][k] for k in sorted(reachable(out))}
    out["skipped"] = skipped
    return out


def union(runs: list[EvaluatorExport]) -> list[dict]:
    """The skipped root options of every evaluator, in path order, each with
    the error line of every evaluator that skipped it."""
    by_path: dict[tuple[str, ...], dict] = {}
    for run in runs:
        for skip in run.skips:
            item = by_path.setdefault(
                skip.path,
                {
                    "path": list(skip.path),
                    "hasDefault": skip.has_default,
                    "errors": {},
                    "differs": [],
                },
            )
            item["errors"][skip.evaluator] = skip.error
    return [by_path[p] for p in sorted(by_path)]


def mismatches(schemas: dict[str, dict], name: str) -> list[dict]:
    """The root options whose entry differs between the evaluators, in path
    order. `differs` groups the evaluators that gave the same entry, each
    group with the type id of its entry, and an evaluator without the option
    gives none and the type `null`. A root freeform type that
    differs is a target error, since it cannot be skipped."""
    freeform = {s.get("freeformType") for s in schemas.values()}
    if len(freeform) > 1:
        raise targets.TargetError(
            f"schema export of `{name}` failed\nthe root freeform type differs: "
            + ", ".join(f"{e}: {s.get('freeformType')}" for e, s in schemas.items())
        )
    entries = {
        evaluator: {tuple(o["path"]): o for o in schema["options"]}
        for evaluator, schema in schemas.items()
    }
    paths = sorted({p for by_path in entries.values() for p in by_path})
    out = []
    for path in paths:
        groups: dict[str, dict] = {}
        found = []
        for evaluator, by_path in entries.items():
            entry = by_path.get(path)
            if entry is not None:
                found.append(entry)
            group = groups.setdefault(
                json.dumps(entry, sort_keys=True),
                {"evaluators": [], "type": None if entry is None else entry["type"]},
            )
            group["evaluators"].append(evaluator)
        if len(groups) > 1:
            out.append(
                {
                    "path": list(path),
                    "hasDefault": found[0]["hasDefault"],
                    "errors": {},
                    "differs": list(groups.values()),
                }
            )
    return out


def export(
    evaluators: tuple[Evaluator, ...],
    loaded: targets.LoadedTarget,
    depth: int,
    options: tuple[tuple[str, str], ...] = (),
    limits: Limits = Limits(),
) -> Export:
    """Export the schema of `loaded` under every evaluator in parallel."""
    with ThreadPoolExecutor(max_workers=len(evaluators)) as pool:
        futures = [
            pool.submit(export_one, e, loaded, depth, options, limits) for e in evaluators
        ]
        runs = [f.result() for f in futures]
    skipped = union(runs)
    schemas = {run.evaluator: prune(run.schema, skipped) for run in runs}
    differing = mismatches(schemas, loaded.target.name)
    if differing:
        skipped = sorted(skipped + differing, key=lambda item: item["path"])
        schemas = {run.evaluator: prune(run.schema, skipped) for run in runs}
    return Export(schemas, runs)
