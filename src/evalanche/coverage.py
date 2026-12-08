"""The coverage list from #17.

The schema pass builds the list before the first evaluation, and the run
appends `high-rejection` entries at the end. Each entry names an option
path with `*` and `<name>` placeholders, the type, the reason it has no full
strategy, and the consequence for generation.

Reasons:

- `unknown-type`: a custom `mkOptionType` or a standard type the generator
  does not know.
- `opaque-type`: a type whose `check` reads data the schema does not export,
  such as `pkgs`, `fileset` and `optionType`.
- `constraint-mismatch`: a node that carries a table name and fails its row.
- `no-finite-value`: a submodule that requires an option whose every value
  contains the submodule again, so no finite value exists.
- `partial-deferred`: a `deferredModule`, whose consumers declare options
  the type cannot show.
- `high-rejection`: a path whose generated values the type check refuses
  too often, added by the run.
- `order-unknown`: a custom type without `orderIndependent` that alone
  keeps `merge.permute` from moving an option, added by `merge.order_unknown`
  when the run selects `permute`. The note holds the hints that turn
  `permute` on for it.
- `eval-error`: a root option the schema export skipped, since reading its
  type metadata aborted an evaluator or passed the export limits. The note
  holds the error line of each evaluator that skipped it and, after an
  abort below the root option, the innermost option path the walk was in,
  which `--exclude` can leave out instead of the whole root option.
- `export-mismatch`: a root option the schema export skipped, since its
  entry differs between evaluators. The note holds each group of evaluators
  that agree and the type id they gave.

Consequences:

- `left at default` and `no default, configs reading it fail`: the nearest
  option is never defined, and it has or lacks a default.
- `only values without it are generated`: the option is still defined, with
  values that avoid this position, such as an empty list or another
  `either` branch.
- `consumer options not generated`: the deferred module gets only `{}` and
  the options its type declares.
- `merge.permute does not move it`: the option is generated, and `permute`
  leaves its definitions in place.

A skipped option is not in the schema, so it is left at its default or has
none, like the nearest option of any other entry.

With `--strict`, any entry other than `high-rejection` and `order-unknown`
stops the run before the first evaluation, and `blocking` returns those
entries.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from evalanche.constraints import Constraint, NonEmptyList
from evalanche.strategies import (
    NO_FINITE_VALUE,
    PARTIAL_DEFERRED,
    Analysis,
    Gap,
    Option,
)

HIGH_REJECTION = "high-rejection"
ORDER_UNKNOWN = "order-unknown"
EVAL_ERROR = "eval-error"
EXPORT_MISMATCH = "export-mismatch"
# The reasons `--strict` lets through.
NOT_BLOCKING = frozenset((HIGH_REJECTION, ORDER_UNKNOWN))

LEFT_AT_DEFAULT = "left at default"
NO_DEFAULT = "no default, configs reading it fail"
AVOIDED = "only values without it are generated"
CONSUMERS = "consumer options not generated"
NOT_PERMUTED = "merge.permute does not move it"

BARE = re.compile(r"[A-Za-z_][A-Za-z0-9_'-]*")


@dataclass(frozen=True)
class Entry:
    path: str
    name: str
    functor: str | None
    description: str | None
    reason: str
    consequence: str
    note: str | None = None
    # The schema id of the node, which type hints match on.
    type_id: str | None = None

    def to_json(self) -> dict:
        return {
            "path": self.path,
            "type": {
                "name": self.name,
                "functor": self.functor,
                "description": self.description,
            },
            "reason": self.reason,
            "consequence": self.consequence,
            "note": self.note,
        }

    def line(self) -> str:
        """The text form. An `order-unknown` entry shows its note, which is
        the hint to add. An `eval-error` or `export-mismatch` entry, whose
        type is not in the schema, shows its note in place of the type name."""
        if self.reason in (EVAL_ERROR, EXPORT_MISMATCH):
            return f"{self.path}  {self.reason}  {self.consequence}  {self.note}"
        text = f"{self.path}  {self.name}  {self.reason}  {self.consequence}"
        if self.reason == ORDER_UNKNOWN and self.note:
            text += f"  hint {self.note}"
        return text


def show_path(path: Iterable[str]) -> str:
    """An option path as `showOption` prints it, keeping the `*` and
    `<name>` placeholders bare."""
    parts = []
    for name in path:
        if BARE.fullmatch(name) or name == "*" or re.fullmatch(r"<[^>]*>", name):
            parts.append(name)
        else:
            parts.append('"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"')
    return ".".join(parts)


def _reaching(analysis: Analysis) -> set[str]:
    """Every node from which the walk can reach an entry."""
    bad = {
        i
        for i, kind in analysis.kinds.items()
        if isinstance(kind, Gap) or kind == "deferredModule" or analysis.no_finite_value(i)
    }
    parents: dict[str, set[str]] = {}
    for i in analysis.types:
        for child in analysis.children(i):
            parents.setdefault(child, set()).add(i)
    seen = set(bad)
    stack = list(bad)
    while stack:
        for parent in parents.get(stack.pop(), ()):
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def build(analysis: Analysis) -> list[Entry]:
    """The schema part of the coverage list, in walk order."""
    reaching = _reaching(analysis)
    entries: list[Entry] = []

    def entry(type_id: str, path: tuple[str, ...], option: Option, reason, consequence, note):
        node = analysis.node(type_id)
        entries.append(
            Entry(
                path=show_path(path),
                name=node.get("name", ""),
                functor=node.get("functor"),
                description=node.get("description"),
                reason=reason,
                consequence=consequence,
                note=note,
                type_id=type_id,
            )
        )

    def lost(option: Option) -> str:
        """The consequence at a position inside `option`."""
        if analysis.finite(option.type):
            return AVOIDED
        return LEFT_AT_DEFAULT if option.has_default else NO_DEFAULT

    def walk_options(options: Iterable[Option], path: tuple[str, ...], stack: tuple[str, ...]):
        for o in options:
            if o.read_only:
                continue
            walk(o.type, (*path, *o.path), o, stack)

    def walk(type_id: str, path: tuple[str, ...], option: Option, stack: tuple[str, ...]):
        if type_id in stack or type_id not in reaching:
            return
        kind = analysis.kinds[type_id]
        if isinstance(kind, Gap):
            entry(type_id, path, option, kind.reason, lost(option), kind.note)
            return
        if analysis.no_finite_value(type_id) and kind == "submodule":
            entry(type_id, path, option, NO_FINITE_VALUE, lost(option), None)
            return
        stack = (*stack, type_id)
        nested = analysis.node(type_id).get("nested") or {}
        if isinstance(kind, Constraint):
            if isinstance(kind.strategy, NonEmptyList):
                walk(kind.strategy.element, (*path, "*"), option, stack)
            return
        match kind:
            case "listOf":
                walk(nested["elemType"], (*path, "*"), option, stack)
            case "attrListOf":
                walk(nested["elemType"], (*path, "*", "<name>"), option, stack)
            case "attrsOf" | "lazyAttrsOf":
                placeholder = (analysis.node(type_id).get("payload") or {}).get(
                    "placeholder"
                ) or "name"
                walk(nested["elemType"], (*path, f"<{placeholder}>"), option, stack)
            case "submodule":
                walk_options(analysis.sub_options(type_id), path, stack)
                if "freeformType" in nested:
                    walk(nested["freeformType"], path, option, stack)
            case "attrTag":
                for o in analysis.sub_options(type_id):
                    walk(o.type, (*path, *o.path), option, stack)
            case "deferredModule":
                entry(type_id, path, option, PARTIAL_DEFERRED, CONSUMERS, None)
                walk_options(analysis.sub_options(type_id), path, stack)
            case _:
                for child in nested.values():
                    walk(child, path, option, stack)

    walk_options(analysis.options, (), ())
    for item in analysis.schema.get("skipped") or ():
        entries.append(skipped_entry(item))
    if analysis.freeform is not None:
        root = Option(path=(), type=analysis.freeform, has_default=True, read_only=False)
        walk(analysis.freeform, (), root, ())
    return entries


def skipped_entry(item: dict) -> Entry:
    """The coverage entry of a root option the schema export skipped. An
    abort on any evaluator makes it `eval-error`, and otherwise its entry
    differed between evaluators."""
    if item["errors"]:
        reason = EVAL_ERROR
        # The innermost path is shown when it lies below the root option.
        innermost = {
            name: path
            for name, path in (item.get("innermost") or {}).items()
            if list(path) != list(item["path"])
        }
        note = ", ".join(
            f"{name}: {line}"
            + (f" at {show_path(innermost[name])}" if name in innermost else "")
            for name, line in item["errors"].items()
        )
    else:
        reason = EXPORT_MISMATCH
        note = ", ".join(
            "+".join(group["evaluators"]) + f": {group['type']}" for group in item["differs"]
        )
    return Entry(
        path=show_path(item["path"]),
        name="",
        functor=None,
        description=None,
        reason=reason,
        consequence=LEFT_AT_DEFAULT if item["hasDefault"] else NO_DEFAULT,
        note=note,
    )


def blocking(entries: Iterable[Entry]) -> list[Entry]:
    """The entries that make `--strict` exit before the first evaluation."""
    return [e for e in entries if e.reason not in NOT_BLOCKING]


# The types an option path passes through without a step of its own, as in
# `edgeSteps` of `schema.nix`.
_THROUGH = ("either", "coercedTo", "nullOr", "unique", "functionTo")


def _edge_steps(node: dict, edge: str) -> tuple[str, ...] | None:
    """The path steps a nested edge adds, or None when no path crosses it.
    The rule is `edgeSteps` in `schema.nix`."""
    name = node.get("name", "").split(" ", 1)[0]
    functor = node.get("functor")
    if edge == "freeformType":
        return ()
    if name in ("attrsOf", "lazyAttrsOf") and functor == "attrsWith":
        placeholder = (node.get("payload") or {}).get("placeholder") or "name"
        return (f"<{placeholder}>",)
    if functor == "listOf":
        return ("*",)
    if name == "attrListOf" and functor == "attrListOf":
        return ("*", "<name>")
    if name in _THROUGH and functor == name:
        return ()
    return None


def positions(schema: dict) -> Iterable[tuple[str, tuple[str, ...]]]:
    """Every type node that holds options, with each option path it sits
    at in placeholder form. A node is not entered again below itself."""
    types = schema["types"]
    seen: set[tuple[str, tuple[str, ...]]] = set()

    def walk(type_id: str, path: tuple[str, ...], stack: tuple[str, ...]):
        if type_id in stack or (type_id, path) in seen:
            return
        seen.add((type_id, path))
        node = types[type_id]
        stack = (*stack, type_id)
        if "options" in node:
            yield type_id, path
            for o in node["options"]:
                yield from walk(o["type"], (*path, *o["path"]), stack)
        for edge, child in (node.get("nested") or {}).items():
            steps = _edge_steps(node, edge)
            if steps is not None:
                yield from walk(child, (*path, *steps), stack)

    for o in schema["options"]:
        yield from walk(o["type"], tuple(o["path"]), ())
    if schema.get("freeformType") is not None:
        yield from walk(schema["freeformType"], (), ())


def _below(schema: dict, field: str) -> list[tuple[str, ...]]:
    """The paths in `field` of the root and of every type node, each made
    absolute by the paths the node sits at, sorted and without repeats."""
    out = {tuple(p) for p in schema.get(field) or ()}
    types = schema["types"]
    for type_id, path in positions(schema):
        for rel in types[type_id].get(field) or ():
            out.add((*path, *rel))
    return sorted(out)


def removed_paths(schema: dict) -> list[tuple[str, ...]]:
    """The options the export left out as declared by
    `mkRemovedOptionModule`, at every path they sit at."""
    return _below(schema, "removed")


def excluded_paths(schema: dict) -> list[tuple[str, ...]]:
    """The exclusions that took at least one option, at every path."""
    return _below(schema, "excluded")


def removed_at(schema: dict) -> list[tuple[str | None, tuple[str, ...], tuple[str, ...]]]:
    """Each removed option as the type node that declares it, or None for a
    root option, the path the node sits at, and the option's path relative
    to the node."""
    out = [(None, (), tuple(p)) for p in schema.get("removed") or ()]
    types = schema["types"]
    for type_id, path in positions(schema):
        out += [(type_id, path, tuple(rel)) for rel in types[type_id].get("removed") or ()]
    return out
