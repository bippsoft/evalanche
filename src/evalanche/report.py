"""The `fuzz` report, following #14.

The human report goes to stdout after the run, and `--json` replaces it
with one JSON document. With a corpus (#45), each signature block carries
its status, `new` or `known`, and a `repro` line with the path of its
stored reproducer, and the replayed entries of the target form a `known
failures` group and the JSON `corpus` array. With `--no-corpus` each block
prints its reproducer text, and the header of that text says that the
fixture directory it names is removed when the run ends.

A `merge` block (#18) heads with `merge.<relation>`, shows one `observed`
line per side and lists each side's generated modules. Its JSON entry
carries `relation`, `observed` with a `side` per entry, and `sides` with
the definitions of each side.

A `differential` block (#21, #46) heads with the class of each group,
shows the grouping and one line per evaluator, and names evaluators only
through the sides it holds. Matched known divergences are counted in a
`known divergences` section after the signatures, on the count line, and in
the JSON `divergences` array.
"""

from __future__ import annotations

import json
import os
import platform
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

from evalanche import __version__, coverage, harness, hints, reproducer, success, targets, wording
from evalanche.budget import Jobs, RunBudget
from evalanche.evaluators import pinned_source
from evalanche.fuzz import Evaluated, Failure, RunResult
from evalanche.outcome import Outcome
from evalanche.signature import (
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
    budget: RunBudget
    jobs: Jobs
    assertions: bool
    exit: int
    hints: hints.HintSet | None = None
    covered: list[hints.Covered] = field(default_factory=list)
    # The replay results of the target's corpus entries, or None with
    # `--no-corpus`, and the corpus directory.
    corpus: list | None = None
    corpus_dir: str | None = None
    # The time the corpus replay took before exploring.
    replay_seconds: float = 0.0
    # The option paths the export left out as declared by
    # `mkRemovedOptionModule`, and whether `--show-removed` lists them.
    removed: list[tuple[str, ...]] = field(default_factory=list)
    show_removed: bool = False
    # The hints skipped since they lie outside the option selection.
    outside: list[dict] = field(default_factory=list)

    def explored_nothing(self) -> bool:
        """Whether the corpus replay left no time to explore."""
        return (
            self.corpus is not None
            and len(self.corpus) > 0
            and self.run.examples == 0
            and self.run.stopped == "time-budget"
        )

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
        version = self.versions.get(name)
        shown = DISPLAY.get(name, name)
        return shown if version is None else f"{shown} {version}"

    def stopped(self) -> str:
        return self.budget.stopped(self.run.stopped)


def status(evaluated: Evaluated) -> str:
    return status_of(evaluated.result)


def status_of(result: harness.RawResult) -> str:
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


def differential_expected(context: Context, failure: Failure) -> str:
    """The class of each group with its evaluators."""
    detail = failure.differential
    by_name = {s.name: s for s in detail.sides}
    parts = []
    for group in detail.groups:
        names = " and ".join(context.evaluator(n) for n in group)
        parts.append(f"{outcome_text(context, by_name[group[0]].outcome)} on {names}")
    return ", ".join(parts)


def same_wording(context: Context, a: Evaluated, b: Evaluated) -> bool:
    """Whether two results with one class agree under the wording table."""
    signer = context.signer
    return wording.same(signer.message(a.result) or "", signer.message(b.result) or "")


def expected(context: Context, failure: Failure) -> str:
    if failure.differential is not None:
        return differential_expected(context, failure)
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
    if same_wording(context, lix, failure.cppnix):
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
    if s.relation is not None:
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
    if signature.grouping is not None:
        if signature.paths is not None:
            text = ", ".join(signature.paths) or "no options defined"
        elif signature.derived is not None:
            text = f"derived values differ at {signature.derived}"
        elif signature.message is None:
            text = f"values differ at {signature.option or 'no option'}"
        else:
            text = signature.message
        return f"{failure.id} {signature.outcome} for {signature.grouping}: {text}"
    if signature.relation is not None and signature.derived is not None:
        text = f"{signature.relation} at derived {signature.derived}"
    elif signature.relation is not None:
        text = f"{signature.relation} at {signature.option or 'no option'}"
    elif signature.type is not None:
        text = f"{signature.message} at {signature.option}"
    elif signature.paths is not None:
        text = ", ".join(signature.paths) or "no options defined"
    else:
        text = signature.message or "no message"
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
        fixture=fixture_line(context, failure),
        derivation=derivation_line(failure),
    )
    if violated(failure):
        detail = failure.merge
        path: tuple = tuple(detail.path)
        if detail.derived is not None:
            path = ("derived", detail.derived[0], *detail.derived[1])
        elif context.loaded.derived:
            path = ("value", *path)
        return reproducer.render_merge(
            header,
            context.loaded,
            [(side.side, side.modules) for side in detail.sides],
            context.assertions,
            detail.relation,
            failure.signature.derived or failure.signature.option,
            path,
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


def derivation_line(failure: Failure) -> str | None:
    """The deepest differing derivations of a derived mismatch, or None."""
    names = failure.signature.derivation
    if names is None:
        return None
    return ", ".join(names) or "<none>"


def fixture_line(context: Context, failure: Failure) -> str | None:
    """The header note of a reproducer that names the run's temporary
    fixture directory, which only a run without a corpus prints."""
    root = context.signer.fixture_root
    if context.corpus is not None or root is None:
        return None
    if failure.merge is not None:
        text = "".join(to_nix(m.config) for s in failure.merge.sides for m in s.modules)
    else:
        text = to_nix(failure.config)
    if root not in text:
        return None
    return f"{root}, removed when the run ends"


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
    for item in context.outside:
        key = item["key"] or '""'
        out.append(f"            hint outside selection  {item['kind']}  {key}  {item['source']}")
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
        *([f"selection   {select_line(loaded)}"] if loaded.select is not None else []),
        *([f"exclude     {exclude_line(loaded)}"] if loaded.exclude else []),
        *([f"derived     {derived_line(loaded)}"] if shows_derived(loaded) else []),
        *([f"removed     {removed_line(context.removed)}"] if context.removed else []),
        f"root        {loaded.root}",
        f"lib         {context.lib_line()}",
        f"evaluators  {context.evaluator('cppnix')}, {context.evaluator('lix')}",
        f"host        {host()}",
        f"properties  {', '.join(context.properties)}",
        f"options     {options}",
        f"limits      timeout {context.limits.timeout:g} s, heap {heap}",
        f"budget      {context.budget.describe()}",
        f"jobs        {context.jobs.describe()}",
        f"run         {run.examples} examples in {duration(run.seconds)}, "
        f"stopped by {context.stopped()}",
        f"seed        {run.seed}",
        f"corpus      {corpus_line(context)}",
    ]
    if context.explored_nothing():
        lines.append("explored    nothing, the corpus replay used the whole time budget")
    if run.invalid.rate:
        lines.append(f"invalid     {invalid_line(run)}")
    lines += hint_lines(context)
    lines.append("")
    entries = context.coverage
    noun = "option" if len(entries) == 1 else "options"
    lines.append(f"coverage, {len(entries)} {noun} without full strategy")
    lines += [f"  {entry.line()}" for entry in entries]
    lines.append("")
    if context.removed and context.show_removed:
        lines += removed_lines(context.removed)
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

    lines += known_lines(context)

    failures = run.failures
    crosses = sum(f.found_by is not None for f in failures)
    noun = "signature" if len(failures) == 1 else "signatures"
    count = f"{len(failures)} failure {noun}"
    if crosses:
        count += f", {crosses} found by cross-check"
    matched = sum(m.count for m in run.divergences)
    if matched:
        noun = "case" if matched == 1 else "cases"
        count += f", {matched} {noun} matched known divergences"
    lines += [count, ""]
    ordered = [f for f in failures if f.found_by is None] + [
        f for f in failures if f.found_by is not None
    ]
    for number, failure in enumerate(ordered, 1):
        lines += block(context, number, failure)
        lines.append("")
    if run.divergences:
        lines.append("known divergences")
        for m in run.divergences:
            noun = "case" if m.count == 1 else "cases"
            lines.append(f"  {m.id}  {m.count} {noun}, found by {m.found_by}")
        lines.append("")
    if failures or any(r.result in ("failing", "changed") for r in context.corpus or ()):
        lines.append("run a reproducer with the command on its `run` line")
    lines.append(f"exit {context.exit}")
    return "\n".join(lines) + "\n"


def select_line(loaded) -> str:
    """The option selection in `lib.showOption` form and its source."""
    paths = ", ".join(targets.show_attr_path(prefix) for prefix in loaded.select)
    source = "--select" if loaded.select_source == "flag" else "options attribute"
    return f"{paths} ({source})"


def exclude_line(loaded) -> str:
    """The exclusions in `lib.showOption` form and their source."""
    paths = ", ".join(coverage.show_path(path) for path in loaded.exclude)
    source = "--exclude" if loaded.exclude_source == "flag" else "exclude attribute"
    return f"{paths} ({source})"


def removed_line(removed: list[tuple[str, ...]]) -> str:
    """The count of options left out as removed."""
    noun = "option" if len(removed) == 1 else "options"
    return f"{len(removed)} {noun} declared by mkRemovedOptionModule left out"


def removed_lines(removed: list[tuple[str, ...]]) -> list[str]:
    """The `--show-removed` section."""
    noun = "option" if len(removed) == 1 else "options"
    return [f"removed, {len(removed)} {noun}", *(f"  {coverage.show_path(p)}" for p in removed)]


def shows_derived(loaded) -> bool:
    """Whether the report has a `derived` line: with derived paths, or with
    `--no-derived`."""
    return bool(loaded.derived) or loaded.derived_source == "flag"


def derived_line(loaded) -> str:
    """The derived paths in `lib.showOption` form and their source."""
    paths = ", ".join(targets.show_attr_path(path) for path in loaded.derived) or "none"
    source = {"flag": "--derived", "field": "derived attribute", "default": "default"}[
        loaded.derived_source
    ]
    if loaded.derived_source == "flag" and not loaded.derived:
        source = "--no-derived"
    return f"{paths} ({source})"


def corpus_line(context: Context) -> str:
    if context.corpus_dir is None:
        return "off"
    if not context.corpus:
        return context.corpus_dir
    replayed = sum(r.result != "not-replayed" for r in context.corpus)
    return (
        f"{context.corpus_dir}, replayed {replayed} of {len(context.corpus)} entries "
        f"in {duration(context.replay_seconds)}"
    )


def known_lines(context: Context) -> list[str]:
    """The `known failures` group: each replayed entry with its result."""
    if not context.corpus:
        return []
    noun = "entry" if len(context.corpus) == 1 else "entries"
    lines = [f"known failures, {len(context.corpus)} {noun}"]
    for result in context.corpus:
        lines += [f"  {line}" for line in result_lines(result)]
    lines.append("")
    return lines


def result_lines(result) -> list[str]:
    """One replay result. A `changed` result prints the stored and the new
    components in full."""
    id = result.display or result.entry.digest[:8]
    text = f"{id}  {result.result:<8}  {result.summary()}"
    if result.detail is not None:
        text += f", now {result.detail}"
    if result.moved is not None:
        text += f", re-signed from {result.moved[:8]}"
    lines = [text]
    if result.failure is not None and result.result == "changed":
        pad = " " * (len(id) + 2)
        new = result.new_display or result.failure.signature.id
        lines.append(f"{pad}stored    {components_text(result.entry.signature)}")
        lines.append(f"{pad}now       {new} {components_text(result.failure.signature)}")
    return lines


def components_text(signature) -> str:
    """Every component of a signature as `name=value`."""
    parts = []
    for name, value in signature.components():
        value = value.replace("\n", ", ") if name == "paths" else value
        parts.append(f"{name}={value}")
    return ", ".join(parts)


def invalid_line(run: RunResult) -> str:
    counts = run.invalid
    noun = "candidate" if counts.candidates == 1 else "candidates"
    return (
        f"rate {counts.rate:g}, {counts.candidates} {noun} with a near miss, "
        f"{counts.refused} refused at one"
    )


def block(context: Context, number: int, failure: Failure) -> list[str]:
    signature = failure.signature
    signer = context.signer
    cpp = failure.cppnix
    lines = [f"{number:<2} {property_label(failure)}  {signature.outcome}  {failure.id}"]
    if failure.found_by is not None:
        lines.append(f"{BLOCK}found by {failure.found_by}")
    if failure.differential is not None:
        return lines + differential_block(context, failure)
    if violated(failure):
        return lines + merge_block(context, failure)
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
    lines.append(f"{BLOCK}cppnix    {status(cpp)}")
    lines.append(f"{BLOCK}lix       {lix_line(context, failure)}")
    return lines + tail(context, failure)


def tail(context: Context, failure: Failure) -> list[str]:
    """The examples, definitions and reproducer lines that end a block."""
    lines = []
    if failure.status is not None:
        lines.append(f"{BLOCK}status    {failure.status}")
    examples = str(failure.examples)
    if not failure.shrunk:
        examples += ", not fully shrunk"
    lines.append(f"{BLOCK}examples  {examples}")
    lines.append(f"{BLOCK}definitions")
    lines += [f"{BLOCK}  {line}" for line in definitions(failure)] or [f"{BLOCK}  none"]
    if failure.repro is not None:
        lines.append(f"{BLOCK}repro     {failure.repro}")
        return lines
    lines.append(f"{BLOCK}reproducer")
    lines += [
        f"{BLOCK}  {line}" if line else "" for line in reproducer_text(context, failure).splitlines()
    ]
    return lines


def differential_block(context: Context, failure: Failure) -> list[str]:
    """The lines of a `differential` block after the class line: the
    grouping, the chosen components, and one line per evaluator."""
    signature = failure.signature
    detail = failure.differential
    choice = detail.choice
    lines = [f"{BLOCK}groups    {signature.grouping}"]
    if signature.paths is not None:
        lines.append(f"{BLOCK}paths     {', '.join(signature.paths) or 'none'}")
    elif signature.derived is not None:
        lines.append(f"{BLOCK}{signature.derived} differs between groups")
        lines += derived_lines(signature)
    elif signature.message is None:
        shown = signature.option or "the configuration"
        lines.append(f"{BLOCK}{shown} differs between groups")
        lines.append(f"{BLOCK}option    {signature.option or '<none>'}")
        if choice.others:
            lines.append(f"{BLOCK}also      {', '.join(choice.others)}")
    else:
        lines.append(f"{BLOCK}{signature.message}")
        if signature.option is not None:
            lines.append(f"{BLOCK}option    {signature.option}")
        position = context.signer.position(choice.side.result) if choice.side else None
        lines.append(f"{BLOCK}at        {position.long() if position else '<none>'}")
    values = signature.message is None and signature.paths is None
    width = max(9, *(len(s.name) + 1 for s in detail.sides))
    for side in sorted(detail.sides, key=lambda s: s.name):
        lines.append(f"{BLOCK}{side.name:<{width}} {side_text(side, choice, values)}")
    return lines + tail(context, failure)


def side_text(side, choice, values: bool) -> str:
    """One evaluator's line: its status and class, then its value at the
    signature option when both groups succeed, or its message when it is
    not the side the signature shows."""
    text = f"{status_of(side.result)}, {side.outcome}"
    if values and side.has_value and choice.derived is not None:
        key, below = choice.derived
        shown = success.at((side.derived or {}).get(key), below)
        return f"{text}, {json.dumps(shown, ensure_ascii=False)}"
    if values and side.has_value:
        return f"{text}, {json.dumps(success.at(side.value, choice.path), ensure_ascii=False)}"
    if side.result.error is not None and choice.side is not side:
        message = harness.strip_ansi(side.result.error.raw_msg or side.result.error.msg).strip()
        return f"{text}, {message.splitlines()[0] if message else 'no message'}"
    return text


def derived_lines(signature) -> list[str]:
    """The `derived` and `derivation` lines of a derived mismatch."""
    lines = [f"{BLOCK}derived   {signature.derived}"]
    if signature.derivation is not None:
        lines.append(f"{BLOCK}derivation {', '.join(signature.derivation) or '<none>'}")
    return lines


def merge_block(context: Context, failure: Failure) -> list[str]:
    """The lines of a `property-violated` block after the class line."""
    signature = failure.signature
    detail = failure.merge
    label = detail.sides[-1].side
    if signature.derived is not None:
        lines = [f"{BLOCK}{signature.derived} differs between base and {label}"]
        lines += derived_lines(signature)
    else:
        shown = signature.option or "the configuration"
        lines = [f"{BLOCK}{shown} differs between base and {label}"]
        lines.append(f"{BLOCK}option    {signature.option or '<none>'}")
    if detail.others:
        lines.append(f"{BLOCK}also      {', '.join(detail.others)}")
    for side in detail.sides:
        lines.append(f"{BLOCK}observed  {side.side} gives {observed_text(side)}")
    lines.append(f"{BLOCK}lix       {merge_lix_line(context, failure)}")
    return lines + tail(context, failure)


def cross_text(failure: Failure) -> str | None:
    """The `lix` line of a block whose cross-check found a different class."""
    if failure.cross is not None:
        return f"different outcome, see differential {failure.cross}"
    if failure.divergence is not None:
        return f"different outcome, known divergence {failure.divergence}"
    return None


def merge_lix_line(context: Context, failure: Failure) -> str:
    sides = failure.merge.sides
    if any(s.lix is None for s in sides):
        return "not run, the time budget was spent"
    if not lix_agrees(context, failure):
        changed = next(s for s in sides if s.lix.outcome is not s.cppnix.outcome)
        return cross_text(failure) or f"{status(changed.lix)}, {changed.lix.outcome}"
    return "same"


def lix_line(context: Context, failure: Failure) -> str:
    """`same` when the class agrees and the messages agree under the
    wording table, the Lix message when only the wording differs, and a
    pointer to the cross-check result when the class differs."""
    lix = failure.lix
    if lix is None:
        return "not run, the time budget was spent"
    cpp = failure.cppnix
    if lix.outcome is not cpp.outcome:
        return cross_text(failure) or f"{status(lix)}, {lix.outcome}"
    if not has_message(cpp.outcome, cpp.result) or same_wording(context, lix, cpp):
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
        text = failure.repro_text or reproducer_text(context, failure)
        failures.append(
            {
                "id": failure.id,
                "digest": failure.digest,
                "status": failure.status,
                "property": failure.signature.property,
                "relation": failure.signature.relation,
                "foundBy": failure.found_by,
                "outcome": failure.signature.outcome,
                "signature": failure.signature.to_json(),
                "evaluators": json_evaluators(context, failure),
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
                "reproducer": {"file": failure.repro, "text": text},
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
            "select": None if loaded.select is None else [list(p) for p in loaded.select],
            "selectSource": loaded.select_source,
            "exclude": [list(p) for p in loaded.exclude],
            "excludeSource": loaded.exclude_source,
            "derived": [list(p) for p in loaded.derived],
            "derivedSource": loaded.derived_source,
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
            "budget": context.budget.to_json(),
            "jobs": context.jobs.to_json(),
            "invalid": run.invalid.to_json(),
            "outcomes": run.outcomes,
            "replaySeconds": round(context.replay_seconds, 1),
            "explored": not context.explored_nothing(),
        },
        "coverage": [entry.to_json() for entry in context.coverage],
        "removed": [list(p) for p in context.removed],
        "hints": hints_json(context),
        "corpus": None if context.corpus is None else [r.to_json() for r in context.corpus],
        "failures": failures,
        "divergences": [m.to_json() for m in run.divergences],
        "exit": context.exit,
    }


def json_evaluators(context: Context, failure: Failure) -> dict:
    """Each evaluator's result. A differential failure lists every side."""
    if failure.differential is not None:
        return {
            s.name: evaluator_json(context, Evaluated(s.result, s.outcome))
            for s in sorted(failure.differential.sides, key=lambda s: s.name)
        }
    return {
        "cppnix": evaluator_json(context, failure.cppnix),
        "lix": evaluator_json(context, failure.lix),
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
        "outsideSelection": list(context.outside),
    }


def render(context: Context, as_json: bool) -> str:
    if as_json:
        return json.dumps(to_json(context), indent=2) + "\n"
    return human(context)
