"""The `fuzz` report, following #14.

The human report goes to stdout after the run, and `--json` replaces it
with one JSON document. With no corpus yet, each signature block prints its
reproducer text where the corpus path will go.

A `merge` block (#18) heads with `merge.<relation>`, shows one `observed`
line per side and lists each side's generated modules. Its JSON entry
carries `relation`, `observed` with a `side` per entry, and `sides` with
the definitions of each side.
"""

from __future__ import annotations

import json
import os
import platform
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

from evalanche import __version__, coverage, harness, hints, reproducer, targets
from evalanche.evaluators import pinned_source
from evalanche.fuzz import Evaluated, Failure, RunResult
from evalanche.outcome import Outcome
from evalanche.signature import (
    DIFFERENTIAL,
    INVALID_MESSAGE,
    PROPERTY_VIOLATED,
    SCHEME,
    Signer,
    has_message,
)
from evalanche.values import INDENT, to_nix

FORMAT = 1
BLOCK = "   "
DISPLAY = {"cppnix": "CppNix", "lix": "Lix"}
SOURCES = {
    "path-shorthand": "path shorthand",
    "target-file": "target file",
    "flake": "flake",
}


def host() -> str:
    machine = platform.machine()
    machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(machine.lower(), machine)
    return f"{machine}-{sys.platform}"


def version_number(line: str) -> str:
    """`2.36.0` from `nix (Nix) 2.36.0`."""
    return line.split()[-1]


def duration(seconds: float) -> str:
    whole = round(seconds)
    if whole < 60:
        return f"{seconds:.1f}s" if seconds < 10 else f"{whole}s"
    return f"{whole // 60}m{whole % 60:02d}s"


def budget(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{seconds:g}s"


@dataclass
class Context:
    """Everything the report names besides the failures."""

    loaded: targets.LoadedTarget
    versions: dict[str, str]
    properties: Sequence[str]
    options: Sequence[tuple[str, str]]
    limits: harness.Limits
    entries: list[coverage.Entry]
    run: RunResult
    signer: Signer
    time_budget: float | None
    max_examples: int | None
    assertions: bool
    exit: int
    hints: hints.HintSet | None = None
    covered: list[hints.Covered] = field(default_factory=list)

    @property
    def coverage(self) -> list[coverage.Entry]:
        return self.entries + self.run.high_rejection

    def lib_rev(self) -> str | None:
        return pinned_source().rev if self.loaded.lib_source == "pinned" else None

    def lib_line(self) -> str:
        version = self.loaded.lib_version or "unknown version"
        rev = self.lib_rev()
        if rev is not None:
            line = f"nixpkgs {version}, pinned {rev[:7]}"
        else:
            line = f"{version}, {self.loaded.lib_source}"
        return f"{line}, root {self.lib_root()}"

    def lib_root(self) -> str:
        """The lib root, relative to the target root when it lies under
        it, or `unknown`."""
        lib_root = self.loaded.lib_root
        if lib_root is None:
            return "unknown"
        root = self.loaded.root
        if os.path.commonpath([lib_root, root]) == root:
            return os.path.relpath(lib_root, root)
        return lib_root

    def evaluator(self, name: str) -> str:
        return f"{DISPLAY[name]} {self.versions[name]}"

    def stopped(self) -> str:
        match self.run.stopped:
            case "time-budget":
                return f"--time-budget {budget(self.time_budget or 0)}"
            case "max-examples":
                return f"--max-examples {self.max_examples}"
        return self.run.stopped


def status(evaluated: Evaluated) -> str:
    result = evaluated.result
    if result.timed_out:
        return f"timed out after {result.elapsed:.0f} s"
    if result.output_limited:
        return "killed at the output limit"
    if result.exit_code is not None:
        return f"exit {result.exit_code}"
    return f"signal {result.signal}"


def raw_message(evaluated: Evaluated | None) -> str | None:
    if evaluated is None or evaluated.result.error is None:
        return None
    error = evaluated.result.error
    return harness.strip_ansi(error.raw_msg or error.msg).strip()


def violated(failure: Failure) -> bool:
    return failure.merge is not None and failure.signature.outcome == PROPERTY_VIOLATED


def expected(context: Context, failure: Failure) -> str:
    if failure.mark is not None:
        return accepted(context, failure)
    if violated(failure):
        return merge_expected(context, failure)
    cpp_outcome = outcome_text(context, failure.cppnix.outcome)
    cpp = f"{cpp_outcome} on {context.evaluator('cppnix')}"
    lix = failure.lix
    if lix is None:
        return f"{cpp}, Lix not run"
    if lix.outcome is not failure.cppnix.outcome:
        return f"{cpp}, {outcome_text(context, lix.outcome)} on {context.evaluator('lix')}"
    signer = context.signer
    if signer.message(lix.result) == signer.message(failure.cppnix.result):
        return f"{cpp_outcome} on {context.evaluator('cppnix')} and {context.evaluator('lix')}"
    return f"{cpp}, and on {context.evaluator('lix')} as `{raw_message(lix)}`"


def outcome_text(context: Context, outcome: Outcome) -> str:
    """The outcome with the limit it depends on, since the reproducer's
    command line carries neither the timeout nor the output limit."""
    if outcome is Outcome.TIMEOUT and context.limits.timeout is not None:
        return f"timeout after {context.limits.timeout:g} s"
    if outcome is Outcome.OUTPUT_LIMIT:
        return f"output-limit at {reproducer.mib(harness.DEFAULT_OUTPUT_LIMIT)}"
    return str(outcome)


def accepted(context: Context, failure: Failure) -> str:
    """The expected line of an `invalid-accepted` reproducer, which throws
    once the configuration evaluates."""
    cpp = context.evaluator("cppnix")
    lix = failure.lix
    if lix is None:
        return f"accepted on {cpp}, Lix not run, then the reproducer throws"
    if lix.outcome is failure.cppnix.outcome:
        return f"accepted on {cpp} and {context.evaluator('lix')}, then the reproducer throws"
    return f"accepted on {cpp}, {lix.outcome} on {context.evaluator('lix')}"


def merge_expected(context: Context, failure: Failure) -> str:
    """The expected line of a `property-violated` reproducer, which throws
    when the sides differ."""
    cpp = context.evaluator("cppnix")
    sides = failure.merge.sides
    if any(s.lix is None for s in sides):
        return f"throws on {cpp}, Lix not run"
    if lix_agrees(context, failure):
        return f"throws on {cpp} and {context.evaluator('lix')}"
    return f"throws on {cpp}, sides agree on {context.evaluator('lix')}"


def lix_agrees(context: Context, failure: Failure) -> bool:
    """Whether every side has the same class on Lix as on CppNix."""
    return all(
        s.lix is not None and s.lix.outcome is s.cppnix.outcome for s in failure.merge.sides
    )


def property_label(failure: Failure) -> str:
    """`merge.<relation>` for a merge verdict, else the property."""
    s = failure.signature
    if s.relation is not None and s.property != DIFFERENTIAL:
        return f"{s.property}.{s.relation}"
    return s.property


def near_miss(failure: Failure) -> str:
    """The accepted near miss as one line of Nix."""
    return reproducer.one_line(to_nix(failure.mark.value))


def accepted_throw(failure: Failure) -> str:
    """The text an `invalid-accepted` reproducer throws, which names the
    path, the value and the type."""
    mark = failure.mark
    path = coverage.show_path(mark.concrete)
    return f"{INVALID_MESSAGE}: {path} = {near_miss(failure)} passed `{failure.signature.type}'"


def summary(failure: Failure) -> str:
    signature = failure.signature
    if signature.relation is not None:
        text = f"{signature.relation} at {signature.option or 'no option'}"
    elif signature.type is not None:
        text = f"{signature.message} at {signature.option}"
    elif signature.paths is not None:
        text = ", ".join(signature.paths) or "no options defined"
    else:
        text = signature.message or "no message"
    if signature.property == DIFFERENTIAL:
        return f"{failure.id} {signature.outcome} on CppNix, {signature.lix_outcome} on Lix: {text}"
    return f"{failure.id} {signature.outcome}: {text}"


def reproducer_text(context: Context, failure: Failure) -> str:
    header = reproducer.Header(
        target=context.loaded.name,
        lib=lib_comment(context),
        property=property_label(failure),
        signature=summary(failure),
        expected=expected(context, failure),
        options=context.options,
        hints=hints_line(context),
        limits=context.limits,
    )
    if violated(failure):
        detail = failure.merge
        return reproducer.render_merge(
            header,
            context.loaded,
            [(side.side, side.modules) for side in detail.sides],
            context.assertions,
            detail.relation,
            failure.signature.option,
            detail.path,
        )
    if failure.merge is not None:
        modules = failure.merge.reproduce
        return reproducer.render(
            header,
            context.loaded,
            [m.config for m in modules],
            context.assertions,
            files=[m.file for m in modules],
        )
    throw = accepted_throw(failure) if failure.mark is not None else None
    return reproducer.render(
        header, context.loaded, [failure.config], context.assertions, throw=throw
    )


def hints_line(context: Context) -> str | None:
    """The digest and the sources of the hint set, or None without one."""
    if context.hints is None:
        return None
    sources = ", ".join(context.hints.source_labels()) or "none"
    line = f"digest {context.hints.digest[:12]}, sources {sources}"
    if context.hints.python is not None:
        line += f", python {context.hints.python}"
    return line


def hint_lines(context: Context) -> list[str]:
    """The `hints` header block: the digest and sources, then each hint in
    effect with its key, kind, fields and source."""
    line = hints_line(context)
    if line is None:
        return []
    out = [f"hints       {line}"]
    for entry in context.hints.entries():
        key = entry["key"] or '""'
        fields = ", ".join(entry["fields"])
        parts = [entry["kind"], key] + ([fields] if fields else []) + [entry["source"]]
        out.append(f"            {'  '.join(parts)}")
    return out


def lib_comment(context: Context) -> str:
    version = context.loaded.lib_version or "unknown version"
    rev = context.lib_rev()
    if rev is not None:
        return f"nixpkgs {version} ({rev[:7]})"
    return f"{version} ({context.loaded.lib_source})"


def definition_lines(config) -> list[str]:
    """The definitions of one config, one per line, without the braces."""
    lines = to_nix(config).splitlines()
    if len(lines) < 2:
        return []
    return [line.removeprefix(INDENT) for line in lines[1:-1]]


def definitions(failure: Failure) -> list[str]:
    """The definitions of the example, one per line, without the braces.
    A merge failure lists each module of each side under a heading."""
    if failure.merge is None:
        return definition_lines(failure.config)
    out = []
    for side in failure.merge.sides:
        for index, module in enumerate(side.modules):
            file = f", file {module.file}" if module.file != index else ""
            out.append(f"{side.side}, module {index}{file}")
            out += [f"  {line}" for line in definition_lines(module.config)] or ["  none"]
    return out


def observed_text(side) -> str:
    """What one side gave, its value at the signature option as JSON, or
    its class and message."""
    if side.has_value:
        return json.dumps(side.value, ensure_ascii=False)
    message = raw_message(side.cppnix)
    first = message.splitlines()[0] if message else "no message"
    return f"{side.cppnix.outcome}, {first}"


def differential_ids(failures: Sequence[Failure]) -> dict[tuple, str]:
    """The differential id for each signature that a cross-check split."""
    out = {}
    for failure in failures:
        if failure.signature.property == DIFFERENTIAL:
            s = failure.signature
            out[(s.outcome, s.message, s.option, s.position, s.paths, s.relation)] = failure.id
    return out


def human(context: Context) -> str:
    loaded = context.loaded
    run = context.run
    options = (
        ", ".join(f"{name} = {value}" for name, value in context.options)
        if context.options
        else "none"
    )
    heap = context.limits.heap or "no cap"
    lines = [
        f"evalanche {__version__} fuzz {loaded.name}",
        "",
        f"target      {loaded.name} (kind {loaded.kind}, {SOURCES[loaded.source]})",
        *([f"ref         {loaded.flake_ref}"] if loaded.flake_ref else []),
        f"root        {loaded.root}",
        f"lib         {context.lib_line()}",
        f"evaluators  {context.evaluator('cppnix')}, {context.evaluator('lix')}",
        f"host        {host()}",
        f"properties  {', '.join(context.properties)}",
        f"options     {options}",
        f"limits      timeout {context.limits.timeout:g} s, heap {heap}",
        f"run         {run.examples} examples in {duration(run.seconds)}, "
        f"stopped by {context.stopped()}",
        f"seed        {run.seed}",
    ]
    if run.invalid.rate:
        lines.append(f"invalid     {invalid_line(run)}")
    lines += hint_lines(context)
    lines.append("")
    entries = context.coverage
    noun = "option" if len(entries) == 1 else "options"
    lines.append(f"coverage, {len(entries)} {noun} without full strategy")
    lines += [f"  {entry.line()}" for entry in entries]
    lines.append("")
    if context.covered:
        noun = "option" if len(context.covered) == 1 else "options"
        lines.append(f"covered by hint, {len(context.covered)} {noun}")
        lines += [f"  {item.line()}" for item in context.covered]
        lines.append("")
    if run.unused_expect:
        noun = "entry" if len(run.unused_expect) == 1 else "entries"
        lines.append(f"unused expect, {len(run.unused_expect)} {noun}")
        lines += [f"  {e.label()}  {e.source}" for e in run.unused_expect]
        lines.append("")

    failures = run.failures
    crosses = sum(f.found_by is not None for f in failures)
    noun = "signature" if len(failures) == 1 else "signatures"
    count = f"{len(failures)} failure {noun}"
    if crosses:
        count += f", {crosses} found by cross-check"
    lines += [count, ""]
    split = differential_ids(failures)
    ordered = [f for f in failures if f.found_by is None] + [
        f for f in failures if f.found_by is not None
    ]
    for number, failure in enumerate(ordered, 1):
        lines += block(context, number, failure, split)
        lines.append("")
    if failures:
        lines.append("run a reproducer with the command on its `run` line")
    lines.append(f"exit {context.exit}")
    return "\n".join(lines) + "\n"


def invalid_line(run: RunResult) -> str:
    counts = run.invalid
    noun = "candidate" if counts.candidates == 1 else "candidates"
    return (
        f"rate {counts.rate:g}, {counts.candidates} {noun} with a near miss, "
        f"{counts.refused} refused at one"
    )


def block(context: Context, number: int, failure: Failure, split: dict) -> list[str]:
    signature = failure.signature
    signer = context.signer
    cpp = failure.cppnix
    lines = [f"{number:<2} {property_label(failure)}  {signature.outcome}  {failure.id}"]
    if failure.found_by is not None:
        lines.append(f"{BLOCK}found by {failure.found_by}")
    if violated(failure):
        return lines + merge_block(context, failure, split)
    if signature.message is not None:
        lines.append(f"{BLOCK}{signature.message}")
    if signature.option is not None:
        lines.append(f"{BLOCK}option    {signature.option}")
    if signature.type is not None:
        lines.append(f"{BLOCK}type      {signature.type}")
        lines.append(f"{BLOCK}value     {near_miss(failure)}")
    elif signature.paths is not None:
        lines.append(f"{BLOCK}paths     {', '.join(signature.paths) or 'none'}")
    else:
        position = signer.position(cpp.result)
        lines.append(f"{BLOCK}at        {position.long() if position else '<none>'}")
    lix = failure.lix
    if failure.found_by is not None:
        lines.append(f"{BLOCK}cppnix    {status(cpp)}, {cpp.outcome}")
        lines.append(f"{BLOCK}lix       {status(lix)}, {lix.outcome}")
    else:
        lines.append(f"{BLOCK}cppnix    {status(cpp)}")
        lines.append(f"{BLOCK}lix       {lix_line(context, failure, split)}")
    examples = str(failure.examples)
    if not failure.shrunk:
        examples += ", not fully shrunk"
    lines.append(f"{BLOCK}examples  {examples}")
    lines.append(f"{BLOCK}definitions")
    lines += [f"{BLOCK}  {line}" for line in definitions(failure)] or [f"{BLOCK}  none"]
    lines.append(f"{BLOCK}reproducer")
    lines += [
        f"{BLOCK}  {line}" if line else "" for line in reproducer_text(context, failure).splitlines()
    ]
    return lines


def merge_block(context: Context, failure: Failure, split: dict) -> list[str]:
    """The lines of a `property-violated` block after the class line."""
    signature = failure.signature
    detail = failure.merge
    label = detail.sides[-1].side
    shown = signature.option or "the configuration"
    lines = [f"{BLOCK}{shown} differs between base and {label}"]
    lines.append(f"{BLOCK}option    {signature.option or '<none>'}")
    if detail.others:
        lines.append(f"{BLOCK}also      {', '.join(detail.others)}")
    for side in detail.sides:
        lines.append(f"{BLOCK}observed  {side.side} gives {observed_text(side)}")
    if failure.found_by is None:
        lines.append(f"{BLOCK}lix       {merge_lix_line(context, failure, split)}")
    else:
        lines.append(f"{BLOCK}lix       {status(failure.lix)}, {failure.lix.outcome}")
    examples = str(failure.examples)
    if not failure.shrunk:
        examples += ", not fully shrunk"
    lines.append(f"{BLOCK}examples  {examples}")
    lines.append(f"{BLOCK}definitions")
    lines += [f"{BLOCK}  {line}" for line in definitions(failure)]
    lines.append(f"{BLOCK}reproducer")
    lines += [
        f"{BLOCK}  {line}" if line else "" for line in reproducer_text(context, failure).splitlines()
    ]
    return lines


def merge_lix_line(context: Context, failure: Failure, split: dict) -> str:
    sides = failure.merge.sides
    if any(s.lix is None for s in sides):
        return "not run, the time budget was spent"
    if not lix_agrees(context, failure):
        s = failure.signature
        found = split.get((s.outcome, s.message, s.option, s.position, s.paths, s.relation))
        return f"different outcome, see differential {found}"
    return "same"


def lix_line(context: Context, failure: Failure, split: dict) -> str:
    lix = failure.lix
    if lix is None:
        return "not run, the time budget was spent"
    cpp = failure.cppnix
    if lix.outcome is not cpp.outcome:
        s = failure.signature
        found = split.get((s.outcome, s.message, s.option, s.position, s.paths, s.relation))
        return f"different outcome, see differential {found}"
    signer = context.signer
    if not has_message(cpp.outcome, cpp.result) or signer.message(lix.result) == signer.message(
        cpp.result
    ):
        return "same"
    return f"{status(lix)}, {raw_message(lix)}"


def evaluator_json(context: Context, evaluated: Evaluated | None) -> dict | None:
    if evaluated is None:
        return None
    result = evaluated.result
    frames = context.signer.roots.target_frames(result)
    return {
        "exit": result.exit_code,
        "signal": result.signal,
        "outcome": str(evaluated.outcome),
        "message": raw_message(evaluated),
        "position": frames[0][0].to_json() if frames else None,
        "trace": [{**position.to_json(), "message": text} for position, text in frames],
    }


def to_json(context: Context) -> dict:
    loaded = context.loaded
    run = context.run
    failures = []
    for failure in run.failures:
        text = reproducer_text(context, failure)
        failures.append(
            {
                "id": failure.id,
                "property": failure.signature.property,
                "relation": failure.signature.relation,
                "foundBy": failure.found_by,
                "outcome": failure.signature.outcome,
                "signature": failure.signature.to_json(),
                "evaluators": {
                    "cppnix": evaluator_json(context, failure.cppnix),
                    "lix": evaluator_json(context, failure.lix),
                },
                "examples": failure.examples,
                "shrunk": failure.shrunk,
                "definitions": json_definitions(failure),
                "nearMiss": None
                if failure.mark is None
                else {
                    "path": coverage.show_path(failure.mark.concrete),
                    "value": to_nix(failure.mark.value),
                },
                "observed": json_observed(failure),
                "sides": json_sides(failure),
                "reproducer": {"file": None, "text": text},
            }
        )
    return {
        "format": FORMAT,
        "evalanche": __version__,
        "signatureScheme": SCHEME,
        "host": host(),
        "target": {
            "name": loaded.name,
            "kind": loaded.kind,
            "source": loaded.source,
            "ref": loaded.flake_ref,
            "root": loaded.root,
        },
        "lib": {
            "version": loaded.lib_version,
            "source": loaded.lib_source,
            "rev": context.lib_rev(),
            "root": loaded.lib_root,
            "rootSource": loaded.lib_root_source,
        },
        "evaluators": dict(context.versions),
        "properties": list(context.properties),
        "options": [{"name": name, "value": value} for name, value in context.options],
        "limits": {"timeout": context.limits.timeout, "heap": context.limits.heap},
        "run": {
            "examples": run.examples,
            "seconds": round(run.seconds, 1),
            "stopped": run.stopped,
            "seed": run.seed,
            "invalid": run.invalid.to_json(),
            "outcomes": run.outcomes,
        },
        "coverage": [entry.to_json() for entry in context.coverage],
        "hints": hints_json(context),
        "failures": failures,
        "exit": context.exit,
    }


def json_definitions(failure: Failure) -> list[str]:
    """The definitions as Nix text, one entry per base module of a merge
    failure."""
    if failure.merge is None:
        return [to_nix(failure.config)]
    return [to_nix(m.config) for m in failure.merge.sides[0].modules]


def json_observed(failure: Failure) -> list[dict] | None:
    if not violated(failure):
        return None
    out = []
    for side in failure.merge.sides:
        out.append(
            {
                "side": side.side,
                "outcome": str(side.cppnix.outcome),
                "value": json.dumps(side.value, ensure_ascii=False) if side.has_value else None,
                "message": None if side.has_value else raw_message(side.cppnix),
            }
        )
    return out


def json_sides(failure: Failure) -> list[dict] | None:
    """Each side with its modules, which the corpus (#45) replays."""
    if failure.merge is None:
        return None
    return [
        {
            "side": side.side,
            "definitions": [to_nix(m.config) for m in side.modules],
            "files": [m.file for m in side.modules],
        }
        for side in failure.merge.sides
    ]


def hints_json(context: Context) -> dict | None:
    hint_set = context.hints
    if hint_set is None:
        return None
    return {
        "digest": hint_set.digest,
        "sources": hint_set.source_labels(),
        "python": hint_set.python,
        "entries": hint_set.entries(),
        "coveredByHint": [item.to_json() for item in context.covered],
        "unusedExpect": [
            {"message": e.message, "option": e.option, "at": e.at, "source": e.source}
            for e in context.run.unused_expect
        ],
        "outsideSelection": [],
    }


def render(context: Context, as_json: bool) -> str:
    if as_json:
        return json.dumps(to_json(context), indent=2) + "\n"
    return human(context)
