"""The `merge` property, following #18 with the corrections in #42.

Generated definitions are spread over a flat list of 1 to 4 generated
modules and wrapped in `mkIf`, `mkMerge`, `mkOverride` and `mkOrder`. One of
five metamorphic relations transforms the modules, and the property holds
when both sides give the same outcome.

**Generation.** `Spread` starts from one config that `Generator.config()`
draws, which passes every option type, and gives each defined position 1 to
3 definitions.

- The first definition is the winner. It holds the drawn value, is active,
  and sets the lowest generated priority of its position.
- A co-winner has the winner's priority. It copies the value for a type
  merged by equality, and otherwise takes a share of the keys, the list
  elements or the submodule options, so the merged value is valid.
- A loser has a priority strictly above the winner's and a freshly drawn
  value.
- An inactive definition sits under `mkIf false`.
- A position with a default can have every definition under `mkIf false`. A
  position without one, and every `lazyAttrsOf` key, keeps an active
  winner.

A definition's chain follows the leaf grammar of #18, which is `mkIf` over
`mkOverride` over `mkOrder` over the value, with at most one of each.
Definitions of one position that land in the same module are joined under
`mkMerge`, so `mkIf` and `mkMerge` nest at most 2 deep. Inside a value,
`attrsOf` elements take the same chain, `listOf` elements take `mkIf` only,
and submodule options are positions of their own.

A namespace level is an attribute prefix of declared options, at the top of
a module or inside a submodule value. It takes `mkIf true`, or a `mkIf b`
or `mkOverride p` lifted from every option below it, or `mkMerge` over a
partition of its attributes. Lifting is the inverse of `push-down`, so the
effective priority of every definition stays as drawn. A `mkOverride` is
lifted only from options whose chain holds nothing but `mkOrder` below it,
since lib fails on `mkOverride` over `mkIf` or over another `mkOverride`.

**Relations.** Each takes the base modules and returns the transformed
side, or None when the relation does not apply, which rejects the draw.

- `drop-losers` deletes each generated definition whose priority is above
  the lowest active generated priority at its position, per option after
  push-down and again per `attrsOf` key and submodule option.
- `permute` moves one definition of an order-independent position, reached
  without a namespace wrapper, into another module.
- `split-merge` turns one `mkMerge [ a b ]`, reached without a wrapper or a
  list element, into adjacent modules. They are ordered `b a` at an even
  submodule depth and `a b` at an odd one, and each keeps the `_file` of
  its source module.
- `unwrap-if` replaces `mkIf true d` with `d` and deletes `mkIf false d`,
  except the only definition of a `lazyAttrsOf` key.
- `push-down` moves one namespace `mkIf` or `mkOverride` onto each option
  below it. A wrapper on an option value is never a namespace wrapper, so
  the relation never crosses an `attrsOf` or `lazyAttrsOf` element, where
  the pinned lib gives a different value (#29).

**Shrinking.** After the Hypothesis pass, `MergeFuzzer.simplify` removes
spare structure from the base modules of each shrunk case: an empty
module, then one `mkIf true`, `mkOverride 100` or `mkMerge` of one
element at a time. Each simpler base is tried with every transformed side
its relation gives, and the first case that keeps the signature stays.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from hypothesis import reject
from hypothesis import strategies as st

from evalanche import coverage, derived, harness, success, targets
from evalanche.constraints import Constraint, IntRange, NonEmptyList, Numbers, Paths, Strings
from evalanche.evaluators import LIX
from evalanche.fuzz import Evaluated, Failure, Fuzzer, InternalError, SignatureFailure
from evalanche.outcome import Kind, Outcome
from evalanche.signature import (
    LIST_ENTRY,
    MERGE,
    PROPERTY_VIOLATED,
    Signature,
    has_message,
    option_frame,
    parse_option,
)
from evalanche.strategies import EQUALITY_MERGED, HINTED, UNKNOWN_TYPE, Analysis, Gap, Option
from evalanche.values import (
    Attrs,
    List,
    MkIf,
    MkMerge,
    MkOrder,
    MkOverride,
    Module,
    Null,
    Value,
    module_text,
    write_modules,
)

DROP_LOSERS = "drop-losers"
PERMUTE = "permute"
SPLIT_MERGE = "split-merge"
UNWRAP_IF = "unwrap-if"
PUSH_DOWN = "push-down"
RELATIONS = (DROP_LOSERS, PERMUTE, SPLIT_MERGE, UNWRAP_IF, PUSH_DOWN)
BASE = "base"
LABELS = {
    DROP_LOSERS: "dropped",
    PERMUTE: "permuted",
    SPLIT_MERGE: "split",
    UNWRAP_IF: "unwrapped",
    PUSH_DOWN: "pushed",
}

# Draws list their simplest choice first, so shrinking moves toward it.
MODULE_COUNTS = (1, 1, 2, 3, 4)
PERMUTE_MODULE_COUNTS = (2, 2, 3, 4)
DEFINITION_COUNTS = (1, 1, 1, 2, 3)
# `permute` changes nothing unless a position has definitions in two
# modules, so it favours two definitions.
PERMUTE_DEFINITION_COUNTS = (1, 2, 2, 3)
NAMED_PRIORITIES = (10, 50, 60, 100, 1000, 1500)
NAMED_ORDERS = (500, 1000, 1500)
MAX_PRIORITY = 9999
# The priority of an option default, `mkOptionDefault`.
DEFAULT_PRIORITY = 1500

# A side with one of these classes is signed under its class, never as
# `property-violated` (#18).
RESOURCE = (Outcome.TIMEOUT, Outcome.OUT_OF_MEMORY, Outcome.OUTPUT_LIMIT, Outcome.CRASH)

# The `Definition values` block of a module-system message, which names
# files and so differs between sides that hold the same definitions.
LOCATION_BLOCK = re.compile(r"\s*\bdefinition values:.*\Z", re.I | re.S)

# Order independence (#18). Leaves merge to the same value in any order,
# containers when every nested type does, and the rest never.
OI_LEAVES = frozenset(
    (
        "bool",
        "boolByOr",
        "int",
        "float",
        "str",
        "strMatching",
        "enum",
        "path",
        "package",
        "raw",
        "unique",
        "anything",
    )
)
OI_CONTAINERS = frozenset(
    (
        "attrsOf",
        "lazyAttrsOf",
        "nullOr",
        "either",
        "coercedTo",
        "functionTo",
        "submodule",
        "attrTag",
    )
)
# Kinds whose copies merge to the copy, so a co-winner can repeat the value.
COPYABLE = EQUALITY_MERGED | {"boolByOr", "path"}

Steps = tuple[str | int, ...]
# A step into a wrapper's content.
CONTENT = -1


def label(relation: str) -> str:
    return LABELS[relation]


def relations(properties: Iterable[str]) -> tuple[str, ...]:
    """The relations a list of `--property` values selects, in table
    order. `merge` selects all five."""
    chosen: set[str] = set()
    for name in properties:
        if name == MERGE:
            chosen.update(RELATIONS)
        elif name.startswith(f"{MERGE}."):
            chosen.add(name.split(".", 1)[1])
    return tuple(r for r in RELATIONS if r in chosen)


def order_independent(
    analysis: Analysis, table, type_id: str, path: tuple[str, ...] | None = None
) -> bool:
    """Whether a type and every type nested in it merge to the same value
    in any definition order. A custom type counts only with a hint that
    sets `orderIndependent`. `path` is the placeholder path of the node,
    which lets a path hint set the flag, or None when it is unknown."""
    return _order_blockers(analysis, table, type_id, path, True, frozenset()) == []


@dataclass(frozen=True)
class _Blocker:
    """A custom type without `orderIndependent`. `path` is set when the
    node is the outermost node at that placeholder path, where a path hint
    can reach it, and `pinned` when such a hint sets the flag to false."""

    type_id: str
    path: tuple[str, ...] | None
    pinned: bool


def _order_blockers(
    analysis: Analysis,
    table,
    type_id: str,
    path: tuple[str, ...] | None,
    fresh: bool,
    seen: frozenset,
) -> list[_Blocker] | None:
    """The custom types without `orderIndependent` in the subtree of
    `type_id`, or None when the subtree is order-dependent for another
    reason, which no hint changes. An empty list means order-independent.
    `fresh` says the node is the outermost one at `path`, which is the
    node a path hint applies to."""
    if type_id in seen:
        return []
    kind = analysis.kinds[type_id]
    if kind == HINTED or isinstance(kind, Gap):
        at = path if fresh else None
        if table is not None and table.order_flag(type_id, at):
            return []
        base = analysis.base_kinds[type_id]
        if not (isinstance(base, Gap) and base.reason == UNKNOWN_TYPE):
            return None
        pinned = table is not None and table.path_order(at) is False
        return [_Blocker(type_id, at, pinned)]
    if isinstance(kind, Constraint):
        return None if isinstance(kind.strategy, NonEmptyList) else []
    if kind in OI_LEAVES:
        return []
    if kind in OI_CONTAINERS:
        out: list[_Blocker] = []
        for child, below, step in _order_children(analysis, type_id, path):
            found = _order_blockers(analysis, table, child, below, step, seen | {type_id})
            if found is None:
                return None
            out += [b for b in found if b not in out]
        return out
    return None


def _order_children(analysis: Analysis, type_id: str, path: tuple[str, ...] | None):
    """Each node under a container with its placeholder path and whether
    it is the outermost node there, following the hint resolver: an
    `attrsOf` element adds the placeholder, a submodule or `attrTag`
    option adds its path, and the other edges keep the path."""
    kind = analysis.kinds[type_id]
    node = analysis.node(type_id)
    for edge, child in (node.get("nested") or {}).items():
        if kind in ("attrsOf", "lazyAttrsOf") and edge == "elemType":
            placeholder = (node.get("payload") or {}).get("placeholder") or "name"
            yield child, None if path is None else (*path, f"<{placeholder}>"), True
        else:
            yield child, path, False
    for o in analysis.sub_options(type_id):
        yield o.type, None if path is None else (*path, *o.path), True


def order_unknown(analysis: Analysis, table) -> list[coverage.Entry]:
    """One `order-unknown` entry per option and custom type that keeps
    `permute` from moving the option. An option whose subtree is
    order-dependent for another reason gets none, since no hint would let
    `permute` move it. The root freeform type counts as an option at the
    root, as in `coverage.build`. The note names the type hint and, where
    the type is the outermost node at its path, the path hint."""
    roots = [(o.path, o.type) for o in analysis.options if not o.read_only]
    if analysis.freeform is not None:
        roots.append(((), analysis.freeform))
    entries = []
    for path, type_id in roots:
        found = _order_blockers(analysis, table, type_id, path, bool(path), frozenset()) or ()
        for custom in dict.fromkeys(b.type_id for b in found):
            mine = [b for b in found if b.type_id == custom]
            node = analysis.node(custom)
            entries.append(
                coverage.Entry(
                    path=coverage.show_path(path),
                    name=node.get("name", ""),
                    functor=node.get("functor"),
                    description=node.get("description"),
                    reason=coverage.ORDER_UNKNOWN,
                    consequence=coverage.NOT_PERMUTED,
                    note=_order_note(analysis, custom, mine),
                    type_id=custom,
                )
            )
    return entries


def _order_note(analysis: Analysis, type_id: str, blockers: list[_Blocker]) -> str | None:
    """The hints that turn `permute` on for one custom type in one option.
    The type hint is left out when a path hint pins the flag to false at
    one of its positions, since the path hint wins there. The path form
    is offered only when every position has a path. None when neither
    form alone is enough."""
    paths = [b.path for b in blockers]
    forms = []
    if not any(b.pinned for b in blockers):
        forms.append(f"types.{_hint_key(analysis, type_id)}.orderIndependent = true")
    if all(p is not None for p in paths):
        keys = [_nix_key(coverage.show_path(p)) for p in paths]
        forms.append(" and ".join(f"options.{k}.orderIndependent = true" for k in keys))
    return " or ".join(forms) or None


def _nix_key(text: str) -> str:
    """A string as a quoted Nix attribute name."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("${", "\\${") + '"'


def _hint_key(analysis: Analysis, type_id: str) -> str:
    """The type hint key for a custom node: its name when every node of
    that name is custom, since a name hint reaches all of them, and its
    id otherwise."""
    name = analysis.node(type_id).get("name") or ""
    same = [i for i, n in analysis.types.items() if n.get("name") == name]
    custom = all(
        isinstance(analysis.base_kinds[i], Gap) and analysis.base_kinds[i].reason == UNKNOWN_TYPE
        for i in same
    )
    key = name if name and custom else type_id
    return coverage.show_path((key,))


# Schema contexts.

OPTION = "option"
NAMESPACE = "namespace"
FREEFORM = "freeform"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Context:
    """An attrset of options: the top level of a module or a submodule
    value. `depth` counts the submodule boundaries above it."""

    options: dict[tuple[str, ...], Option]
    prefixes: frozenset[tuple[str, ...]]
    freeform: str | None
    lazy_freeform: bool

    def classify(self, rel: tuple[str, ...]) -> tuple[str, Any]:
        option = self.options.get(rel)
        if option is not None:
            return OPTION, option
        if rel in self.prefixes:
            return NAMESPACE, None
        if len(rel) == 1 and self.freeform is not None:
            return FREEFORM, self.freeform
        return UNKNOWN, None


class Shape:
    """Schema lookups for the merge walks."""

    def __init__(self, analysis: Analysis):
        self.analysis = analysis
        self._contexts: dict[str | None, Context] = {}

    def context(self, type_id: str | None) -> Context:
        known = self._contexts.get(type_id)
        if known is not None:
            return known
        analysis = self.analysis
        if type_id is None:
            options, freeform = analysis.options, analysis.freeform
        else:
            options = analysis.sub_options(type_id)
            freeform = analysis.nested(type_id, "freeformType")
        element = lazy = None
        if freeform is not None and self.kind(freeform) in ("attrsOf", "lazyAttrsOf"):
            element = analysis.nested(freeform, "elemType")
            lazy = self.kind(freeform) == "lazyAttrsOf"
        prefixes = frozenset(o.path[:i] for o in options for i in range(1, len(o.path)))
        context = Context({o.path: o for o in options}, prefixes, element, bool(lazy))
        self._contexts[type_id] = context
        return context

    def kind(self, type_id: str):
        kind = self.analysis.kinds[type_id]
        return kind

    def takes_order(self, type_id: str, seen: frozenset = frozenset()) -> bool:
        """Whether a definition of the type can carry `mkOrder`. A
        submodule merge destructures each definition as `{ value, file }`,
        and `sortProperties` adds `priority`, so the pinned lib fails on
        `mkOrder` over a value that a submodule merges, also through
        `nullOr` or `either`. A custom type carries none either."""
        if type_id in seen:
            return True
        kind = self.kind(type_id)
        if kind == "submodule" or kind == HINTED or isinstance(kind, Gap):
            return False
        if kind in ("nullOr", "unique", "either", "coercedTo"):
            nested = self.analysis.node(type_id).get("nested") or {}
            return all(self.takes_order(c, seen | {type_id}) for c in nested.values())
        return True

    def elem(self, type_id: str) -> str:
        return self.analysis.nested(type_id, "elemType")

    def submodule(self, type_id: str) -> bool:
        """A submodule whose attrset values are its options, which rules out
        `shorthandOnlyDefinesConfig = false`."""
        if self.kind(type_id) != "submodule":
            return False
        payload = self.analysis.node(type_id).get("payload") or {}
        return payload.get("shorthandOnlyDefinesConfig") is not False


def items_of(value: Value) -> tuple[Value, ...]:
    return value.items if isinstance(value, MkMerge) else (value,)


def join(chains: list[Value]) -> Value:
    return chains[0] if len(chains) == 1 else MkMerge(tuple(chains))


def _nest(value: Value) -> int:
    """The `mkIf` and `mkMerge` nesting at the top of a chain."""
    match value:
        case MkIf(_, content):
            return 1 + _nest(content)
        case MkMerge(items):
            return 1 + max((_nest(i) for i in items), default=0)
        case MkOverride(_, content) | MkOrder(_, content):
            return _nest(content)
    return 0


def _r_form(value: Value) -> bool:
    """A chain with nothing but `mkOrder` above its value."""
    match value:
        case MkOrder(_, content):
            return not isinstance(content, MkIf | MkMerge | MkOverride | MkOrder)
        case MkIf() | MkMerge() | MkOverride():
            return False
    return True


# Generation.


class Spread:
    """The draws of one case. `draw` is the Hypothesis draw function."""

    def __init__(self, cases: CaseStrategy, draw: Callable, relation: str | None = None):
        self.cases = cases
        self.relation = relation
        self.shape = cases.shape
        self.draw = draw

    def chance(self, numerator: int, denominator: int) -> bool:
        return self.draw(st.integers(0, denominator - 1)) >= denominator - numerator

    def priority(self) -> int | None:
        """None for no `mkOverride`, else a named or drawn priority."""
        kind = self.draw(st.integers(0, 5))
        if kind <= 2:
            return None
        if kind <= 4:
            return self.draw(st.sampled_from(NAMED_PRIORITIES))
        return self.draw(st.integers(0, MAX_PRIORITY))

    def loser_priority(self, floor: int) -> int:
        named = [p for p in NAMED_PRIORITIES if p > floor]
        if named and self.chance(1, 2):
            return self.draw(st.sampled_from(named))
        return self.draw(st.integers(floor + 1, MAX_PRIORITY))

    def order(self) -> int:
        if self.chance(2, 3):
            return self.draw(st.sampled_from(NAMED_ORDERS))
        return self.draw(st.integers(0, MAX_PRIORITY))

    def fresh(self, type_id: str, depth: int) -> Value:
        return self.draw(self.cases.generator.value(type_id, depth))

    # Positions.

    def definitions(
        self,
        type_id: str,
        value: Value,
        required: bool,
        depth: int,
        default: bool = False,
        shared: int | None = None,
    ) -> list[Value]:
        """The chains of one position, winner first. `shared` is the winner
        priority of the namespace above, when it draws one. At a position
        with a default the winner never takes priority 1500, where the
        default sits, since it would merge with the default."""
        counts = PERMUTE_DEFINITION_COUNTS if self.relation == PERMUTE else DEFINITION_COUNTS
        count = self.draw(st.sampled_from(counts))
        mode = self.co_mode(type_id, value)
        kinds = ["loser", "inactive"] + (["co"] if mode is not None else [])
        extras = [self.draw(st.sampled_from(kinds)) for _ in range(count - 1)]
        parts = self.split(mode, value, extras.count("co"))
        winner = self.priority() if shared is None else shared
        if default and winner == DEFAULT_PRIORITY:
            winner = None
        floor = 100 if winner is None else winner
        chains = [self.chain(type_id, parts[0], winner, True, depth)]
        shares = iter(parts[1:])
        for kind in extras:
            if kind == "co":
                chains.append(self.chain(type_id, next(shares), winner, True, depth))
            elif kind == "loser" and floor < MAX_PRIORITY:
                loser = self.fresh(type_id, depth)
                chains.append(
                    self.chain(type_id, loser, self.loser_priority(floor), True, depth)
                )
            else:
                inactive = self.fresh(type_id, depth)
                chains.append(self.chain(type_id, inactive, self.priority(), False, depth))
        if not required and self.chance(1, 8):
            chains = [_inactive(c) for c in chains]
        return chains

    def chain(self, type_id: str, value: Value, priority: int | None, active: bool, depth: int):
        out = self.inner(type_id, value, depth)
        if self.shape.takes_order(type_id) and self.chance(1, 6):
            out = MkOrder(self.order(), out)
        if priority is not None:
            out = MkOverride(priority, out)
        if not active:
            return MkIf(False, out)
        if self.chance(1, 5):
            return MkIf(True, out)
        return out

    def co_mode(self, type_id: str, value: Value) -> str | None:
        """How a co-winner shares the value, or None when the type takes a
        single definition at a priority."""
        shape = self.shape
        kind = shape.kind(type_id)
        if isinstance(kind, Constraint):
            if isinstance(kind.strategy, IntRange | Numbers | Strings | Paths):
                return "copy"
            return None
        if kind in COPYABLE:
            return "copy"
        if kind == "listOf" and isinstance(value, List):
            return "list"
        if kind in ("attrsOf", "lazyAttrsOf") and isinstance(value, Attrs):
            return "attrs"
        if shape.submodule(type_id) and isinstance(value, Attrs):
            return "attrs"
        if kind == "nullOr":
            if isinstance(value, Null):
                return "copy"
            return self.co_mode(shape.elem(type_id), value)
        return None

    def split(self, mode: str | None, value: Value, shares: int) -> list[Value]:
        if not shares:
            return [value]
        if mode == "copy":
            return [value] * (shares + 1)
        if mode == "list":
            groups: list[list[Value]] = [[] for _ in range(shares + 1)]
            for item in value.items:
                groups[self.draw(st.integers(0, shares))].append(item)
            return [List(tuple(g)) for g in groups]
        groups_a: list[list[tuple[str, Value]]] = [[] for _ in range(shares + 1)]
        for item in value.items:
            groups_a[self.draw(st.integers(0, shares))].append(item)
        return [Attrs(tuple(g)) for g in groups_a]

    def inner(self, type_id: str, value: Value, depth: int) -> Value:
        """Wrappers inside a value: submodule options, `attrsOf` elements
        and `listOf` elements."""
        shape = self.shape
        kind = shape.kind(type_id)
        if shape.submodule(type_id) and isinstance(value, Attrs):
            return self.options(shape.context(type_id), value, depth + 1)
        if kind in ("attrsOf", "lazyAttrsOf") and isinstance(value, Attrs):
            element = shape.elem(type_id)
            lazy = kind == "lazyAttrsOf"
            return Attrs(
                tuple(
                    (k, join(self.definitions(element, v, lazy, depth))) for k, v in value.items
                )
            )
        if kind == "listOf" and isinstance(value, List):
            element = shape.elem(type_id)
            items: list[Value] = []
            for item in value.items:
                inner = self.inner(element, item, depth)
                items.append(MkIf(True, inner) if self.chance(1, 5) else inner)
                if self.chance(1, 8):
                    items.append(MkIf(False, self.fresh(element, depth)))
            return List(tuple(items))
        if kind in ("nullOr", "unique") and not isinstance(value, Null):
            return self.inner(shape.elem(type_id), value, depth)
        return value

    def bindings(self, context: Context, value: Attrs, prefix=()):
        """Each binding of a drawn config: its relative path, its class and
        its value. Namespaces are walked through."""
        for name, v in value.items:
            rel = (*prefix, name)
            kind, info = context.classify(rel)
            if kind == NAMESPACE and isinstance(v, Attrs):
                yield from self.bindings(context, v, rel)
            else:
                yield rel, kind, info, v

    def position(
        self, context: Context, kind: str, info, value: Value, depth: int, shared=None
    ) -> list[Value]:
        if kind == OPTION:
            return self.definitions(
                info.type, value, info.required, depth, info.has_default, shared
            )
        if kind == FREEFORM:
            return self.definitions(info, value, context.lazy_freeform, depth)
        return [value]

    def shared(self, context: Context, value: Attrs) -> dict[tuple[str, ...], int]:
        """A winner priority for some namespaces, which every option below
        takes, so that a module can lift it as a namespace `mkOverride`."""
        out = {}
        prefixes = {rel[:i] for rel, *_ in self.bindings(context, value) for i in range(1, len(rel))}
        for prefix in sorted(prefixes):
            if prefix in context.prefixes and self.chance(1, 2):
                if self.chance(1, 2):
                    out[prefix] = self.draw(st.sampled_from(NAMED_PRIORITIES))
                else:
                    out[prefix] = self.draw(st.integers(0, MAX_PRIORITY))
        return out

    @staticmethod
    def shared_at(shared: dict, rel: tuple[str, ...]) -> int | None:
        for i in range(len(rel) - 1, 0, -1):
            if rel[:i] in shared:
                return shared[rel[:i]]
        return None

    def options(self, context: Context, value: Attrs, depth: int) -> Attrs:
        """A submodule value, which is one definition, with its options
        as positions of their own."""
        tree: dict = {}
        shared = self.shared(context, value)
        for rel, kind, info, v in self.bindings(context, value):
            chains = self.position(context, kind, info, v, depth, self.shared_at(shared, rel))
            _put(tree, rel, join(chains))
        return self.lift(context, tree)

    def modules(self, config: Attrs, relation: str) -> tuple[Module, ...]:
        counts = PERMUTE_MODULE_COUNTS if relation == PERMUTE else MODULE_COUNTS
        count = self.draw(st.sampled_from(counts))
        context = self.shape.context(None)
        trees: list[dict] = [{} for _ in range(count)]
        shared = self.shared(context, config)
        for rel, kind, info, v in self.bindings(context, config):
            placed: dict[int, list[Value]] = {}
            for chain in self.position(context, kind, info, v, 0, self.shared_at(shared, rel)):
                placed.setdefault(self.draw(st.integers(0, count - 1)), []).append(chain)
            for index, chains in placed.items():
                _put(trees[index], rel, join(chains))
        return tuple(Module(i, self.lift(context, tree)) for i, tree in enumerate(trees))

    # Namespace wrappers.

    def lift(self, context: Context, tree: dict) -> Attrs:
        value, _ = self._lift(context, (), tree)
        return value

    def _lift(self, context: Context, prefix: tuple[str, ...], tree: dict) -> tuple[Value, int]:
        items = []
        namespaces = set()
        nest = 0
        for name, v in tree.items():
            rel = (*prefix, name)
            if isinstance(v, dict):
                v, n = self._lift(context, rel, v)
                namespaces.add(name)
            else:
                n = _nest(v)
            nest = max(nest, n)
            items.append((name, v))
        attrs = Attrs(tuple(items))
        if not prefix or not items:
            return attrs, nest
        values = [v for _, v in items]
        stripped = Attrs(tuple((k, getattr(v, "content", v)) for k, v in items))
        applicable: list[tuple[Value, int]] = []
        if nest < 2:
            applicable.append((MkIf(True, attrs), nest + 1))
        if all(isinstance(v, MkIf) for v in values) and len({v.condition for v in values}) == 1:
            applicable.append((MkIf(values[0].condition, stripped), nest))
        if (
            not namespaces
            and all(isinstance(v, MkOverride) for v in values)
            and len({v.priority for v in values}) == 1
            and all(_r_form(v.content) for v in values)
            and self.chance(1, 2)
        ):
            # A common `mkOverride` is lifted at half the draws where it
            # can be, since no other draw gives a namespace `mkOverride`.
            return MkOverride(values[0].priority, stripped), 0
        if nest < 2 and len(items) >= 2:
            applicable.append((None, nest + 1))
        if not applicable:
            return attrs, nest
        # Half the draws leave the namespace bare, and the rest pick one
        # applicable wrapper.
        choice = self.draw(st.integers(0, 2 * len(applicable) - 1)) - len(applicable)
        if choice < 0:
            return attrs, nest
        wrapped, n = applicable[choice]
        if wrapped is not None:
            return wrapped, n
        groups: tuple[list, list] = ([], [])
        for item in items:
            groups[self.draw(st.integers(0, 1))].append(item)
        if groups[0] and groups[1]:
            return MkMerge((Attrs(tuple(groups[0])), Attrs(tuple(groups[1])))), n
        return attrs, nest


def _inactive(chain: Value) -> Value:
    if isinstance(chain, MkIf):
        return MkIf(False, chain.content)
    return MkIf(False, chain)


def _put(tree: dict, path: tuple[str, ...], value: Value) -> None:
    for name in path[:-1]:
        tree = tree.setdefault(name, {})
    tree[path[-1]] = value


# Trees.


def get(value: Value, steps: Steps) -> Value:
    for step in steps:
        match value, step:
            case Attrs(), str():
                value = value.get(step)
            case MkMerge(items) | List(items), int() if step >= 0:
                value = items[step]
            case MkIf() | MkOverride() | MkOrder(), -1:
                value = value.content
            case _:
                raise KeyError(steps)
    return value


def replace(value: Value, steps: Steps, new: Value) -> Value:
    if not steps:
        return new
    step, rest = steps[0], steps[1:]
    match value:
        case Attrs(items):
            return Attrs(tuple((k, replace(v, rest, new) if k == step else v) for k, v in items))
        case MkMerge(items):
            return MkMerge(tuple(replace(v, rest, new) if i == step else v for i, v in enumerate(items)))
        case List(items):
            return List(tuple(replace(v, rest, new) if i == step else v for i, v in enumerate(items)))
        case MkIf(condition, content):
            return MkIf(condition, replace(content, rest, new))
        case MkOverride(priority, content):
            return MkOverride(priority, replace(content, rest, new))
        case MkOrder(priority, content):
            return MkOrder(priority, replace(content, rest, new))
    raise KeyError(steps)


def prune(value: Value, dead: set[Steps], steps: Steps = ()) -> Value | None:
    """`value` without the nodes at `dead`. A wrapper or `mkMerge` left
    without content goes too, and an attrset stays, possibly empty."""
    if steps in dead:
        return None
    match value:
        case Attrs(items):
            kept = []
            for k, v in items:
                v2 = prune(v, dead, (*steps, k))
                if v2 is not None:
                    kept.append((k, v2))
            return Attrs(tuple(kept))
        case MkMerge(items) | List(items):
            kept_items = [
                v2
                for i, v in enumerate(items)
                if (v2 := prune(v, dead, (*steps, i))) is not None
            ]
            if isinstance(value, List):
                return List(tuple(kept_items))
            return MkMerge(tuple(kept_items)) if kept_items else None
        case MkIf(condition, content):
            c = prune(content, dead, (*steps, CONTENT))
            return None if c is None else MkIf(condition, c)
        case MkOverride(priority, content):
            c = prune(content, dead, (*steps, CONTENT))
            return None if c is None else MkOverride(priority, c)
        case MkOrder(priority, content):
            c = prune(content, dead, (*steps, CONTENT))
            return None if c is None else MkOrder(priority, c)
    return value


def _without(config: Attrs, keys: tuple[str, ...]) -> Attrs:
    """`config` without the binding at `keys`. The prefixes are
    namespaces, so one left empty goes too."""
    name, rest = keys[0], keys[1:]
    items = []
    for k, v in config.items:
        if k != name:
            items.append((k, v))
        elif rest and isinstance(v, Attrs):
            inner = _without(v, rest)
            if inner.items:
                items.append((k, inner))
    return Attrs(tuple(items))


def _nested_attrs(keys: tuple[str, ...], value: Value) -> Attrs:
    for name in reversed(keys):
        value = Attrs(((name, value),))
    return value


def _insert(config: Attrs, keys: tuple[str, ...], chain: Value) -> Attrs | None:
    """`config` with `chain` added at `keys`, joined under `mkMerge` with a
    binding already there, or None when a prefix holds a wrapper."""
    name, rest = keys[0], keys[1:]
    current = config.get(name)
    if not rest:
        new = chain if current is None else MkMerge((*items_of(current), *items_of(chain)))
    elif current is None:
        new = _nested_attrs(rest, chain)
    elif isinstance(current, Attrs):
        new = _insert(current, rest, chain)
        if new is None:
            return None
    else:
        return None
    if current is None:
        return Attrs((*config.items, (name, new)))
    return Attrs(tuple((k, new if k == name else v) for k, v in config.items))


def flatten(modules: Iterable[Module]) -> Attrs:
    """Every definition of the modules in one plain config, without
    wrappers, for the defined option paths of a signature."""
    tree: dict = {}
    for module in modules:
        _flat(tree, module.config)
    return _to_attrs(tree)


def _flat(tree: dict, value: Value) -> None:
    for name, v in value.items:
        for item in _plain(v):
            if isinstance(item, Attrs):
                sub = tree.get(name)
                if not isinstance(sub, dict):
                    if name in tree:
                        continue
                    sub = tree[name] = {}
                _flat(sub, item)
            elif name not in tree:
                tree[name] = _strip(item)


def _plain(value: Value) -> list[Value]:
    match value:
        case MkIf(_, content) | MkOverride(_, content) | MkOrder(_, content):
            return _plain(content)
        case MkMerge(items):
            return [x for i in items for x in _plain(i)]
    return [value]


def _strip(value: Value) -> Value:
    match value:
        case MkIf() | MkOverride() | MkOrder() | MkMerge():
            first = _plain(value)
            return _strip(first[0]) if first else Attrs()
        case List(items):
            return List(tuple(_strip(i) for i in items))
    return value


def _to_attrs(tree: dict) -> Attrs:
    return Attrs(tuple((k, _to_attrs(v) if isinstance(v, dict) else v) for k, v in tree.items()))


# Relations.


@dataclass
class _Def:
    module: int
    root: Steps
    payload: Value
    steps: Steps
    active: bool
    priority: int


class _DropLosers:
    def __init__(self, shape: Shape):
        self.shape = shape
        self.dead: set[tuple[int, Steps]] = set()

    def run(self, modules: tuple[Module, ...]) -> tuple[Module, ...]:
        groups: dict = {}
        context = self.shape.context(None)
        for index, module in enumerate(modules):
            self.collect(context, index, module.config, (), True, None, (), groups)
        self.process(groups)
        out = []
        for index, module in enumerate(modules):
            dead = {steps for i, steps in self.dead if i == index}
            config = prune(module.config, dead) if dead else module.config
            out.append(Module(module.file, config))
        return tuple(out)

    def collect(self, context, module, value, steps, active, priority, prefix, groups) -> None:
        if not isinstance(value, Attrs):
            return
        for name, v in value.items:
            rel = (*prefix, name)
            here = (*steps, name)
            kind, info = context.classify(rel)
            if kind == NAMESPACE:
                self.namespace(context, module, v, here, active, priority, rel, groups)
            elif kind in (OPTION, FREEFORM):
                type_id = info.type if kind == OPTION else info
                entry = groups.setdefault(rel, (type_id, []))
                entry[1].extend(self.defs(module, v, here, active, priority, here))

    def namespace(self, context, module, v, steps, active, priority, rel, groups) -> None:
        match v:
            case Attrs():
                self.collect(context, module, v, steps, active, priority, rel, groups)
            case MkIf(condition, content):
                self.namespace(
                    context, module, content, (*steps, CONTENT), active and condition,
                    priority, rel, groups,
                )
            case MkOverride(p, content):
                self.namespace(
                    context, module, content, (*steps, CONTENT), active,
                    p if priority is None else priority, rel, groups,
                )
            case MkMerge(items):
                for i, item in enumerate(items):
                    self.namespace(context, module, item, (*steps, i), active, priority, rel, groups)

    def defs(self, module, v, steps, active, priority, root) -> list[_Def]:
        match v:
            case MkIf(condition, content):
                return self.defs(module, content, (*steps, CONTENT), active and condition, priority, root)
            case MkMerge(items):
                return [
                    d
                    for i, item in enumerate(items)
                    for d in self.defs(module, item, (*steps, i), active, priority, (*steps, i))
                ]
            case MkOverride(p, content):
                return self.defs(
                    module, content, (*steps, CONTENT), active,
                    p if priority is None else priority, root,
                )
            case MkOrder(_, content):
                return [_Def(module, root, content, (*steps, CONTENT), active, priority or 100)]
        return [_Def(module, root, v, steps, active, 100 if priority is None else priority)]

    def process(self, groups: dict) -> None:
        for type_id, defs in groups.values():
            active = [d for d in defs if d.active]
            if not active:
                continue
            lowest = min(d.priority for d in active)
            for d in defs:
                if d.priority > lowest:
                    self.dead.add((d.module, d.root))
            self.descend(type_id, [d for d in active if d.priority == lowest])

    def descend(self, type_id: str, defs: list[_Def]) -> None:
        shape = self.shape
        kind = shape.kind(type_id)
        if shape.submodule(type_id):
            groups: dict = {}
            context = shape.context(type_id)
            for d in defs:
                self.collect(context, d.module, d.payload, d.steps, True, None, (), groups)
            self.process(groups)
        elif kind in ("attrsOf", "lazyAttrsOf"):
            keyed: dict = {}
            element = shape.elem(type_id)
            for d in defs:
                if isinstance(d.payload, Attrs):
                    for k, v in d.payload.items:
                        here = (*d.steps, k)
                        entry = keyed.setdefault(k, (element, []))
                        entry[1].extend(self.defs(d.module, v, here, True, None, here))
            self.process(keyed)
        elif kind == "listOf":
            element = shape.elem(type_id)
            for d in defs:
                if not isinstance(d.payload, List):
                    continue
                for i, item in enumerate(d.payload.items):
                    steps: Steps = (*d.steps, i)
                    active = True
                    while isinstance(item, MkIf):
                        active = active and item.condition
                        item, steps = item.content, (*steps, CONTENT)
                    if active:
                        self.descend(element, [_Def(d.module, steps, item, steps, True, 100)])
        elif kind in ("nullOr", "unique"):
            self.descend(shape.elem(type_id), [d for d in defs if not isinstance(d.payload, Null)])


class _UnwrapIf:
    def __init__(self, shape: Shape):
        self.shape = shape

    def options(self, context: Context, value: Attrs, prefix=()) -> Attrs:
        kept = []
        for name, v in value.items:
            rel = (*prefix, name)
            kind, info = context.classify(rel)
            if kind == OPTION:
                new = self.chain(info.type, v, False)
            elif kind == FREEFORM:
                new = self.chain(info, v, context.lazy_freeform)
            elif kind == NAMESPACE:
                new = self.namespace(context, v, rel)
            else:
                new = v
            if new is not None:
                kept.append((name, new))
        return Attrs(tuple(kept))

    def namespace(self, context: Context, v: Value, rel) -> Value | None:
        match v:
            case Attrs():
                return self.options(context, v, rel)
            case MkIf(True, content):
                return self.namespace(context, content, rel)
            case MkIf(False, _):
                return None
            case MkMerge(items):
                kept = [x for i in items if (x := self.namespace(context, i, rel)) is not None]
                return MkMerge(tuple(kept)) if kept else None
            case MkOverride(p, content):
                c = self.namespace(context, content, rel)
                return None if c is None else MkOverride(p, c)
        return v

    def chain(self, type_id: str, v: Value, lazy_key: bool) -> Value | None:
        out = self.unwrap(type_id, v)
        if out is None and lazy_key:
            # The only definition of a `lazyAttrsOf` key keeps the key.
            return v
        return out

    def unwrap(self, type_id: str, v: Value) -> Value | None:
        match v:
            case MkIf(True, content):
                return self.unwrap(type_id, content)
            case MkIf(False, _):
                return None
            case MkMerge(items):
                kept = [x for i in items if (x := self.unwrap(type_id, i)) is not None]
                return MkMerge(tuple(kept)) if kept else None
            case MkOverride(p, content):
                c = self.unwrap(type_id, content)
                return None if c is None else MkOverride(p, c)
            case MkOrder(p, content):
                c = self.unwrap(type_id, content)
                return None if c is None else MkOrder(p, c)
        return self.value(type_id, v)

    def value(self, type_id: str, v: Value) -> Value:
        shape = self.shape
        kind = shape.kind(type_id)
        if shape.submodule(type_id) and isinstance(v, Attrs):
            return self.options(shape.context(type_id), v)
        if kind in ("attrsOf", "lazyAttrsOf") and isinstance(v, Attrs):
            element = shape.elem(type_id)
            lazy = kind == "lazyAttrsOf"
            kept = []
            for k, x in v.items:
                new = self.chain(element, x, lazy)
                if new is not None:
                    kept.append((k, new))
            return Attrs(tuple(kept))
        if kind == "listOf" and isinstance(v, List):
            element = shape.elem(type_id)
            items = []
            for item in v.items:
                while isinstance(item, MkIf) and item.condition:
                    item = item.content
                if isinstance(item, MkIf):
                    continue
                items.append(self.value(element, item))
            return List(tuple(items))
        if kind in ("nullOr", "unique") and not isinstance(v, Null):
            return self.value(shape.elem(type_id), v)
        return v


@dataclass(frozen=True)
class _Site:
    module: int
    steps: tuple[str, ...]
    depth: int = 0
    context: Context | None = None
    rel: tuple[str, ...] = ()


class _Sites:
    """The places a drawn relation can act on."""

    def __init__(self, shape: Shape, table):
        self.shape = shape
        self.table = table

    # `permute`: bindings reached through plain namespaces.

    def movable(self, modules: tuple[Module, ...]) -> list[_Site]:
        out = []
        context = self.shape.context(None)
        analysis = self.shape.analysis
        for index, module in enumerate(modules):
            for rel, type_id in self._plain_bindings(context, module.config, ()):
                if order_independent(analysis, self.table, type_id, self._hint_path(rel)):
                    out.append(_Site(index, rel))
        return out

    def _plain_bindings(self, context: Context, value: Attrs, prefix):
        for name, v in value.items:
            rel = (*prefix, name)
            kind, info = context.classify(rel)
            if kind == NAMESPACE and isinstance(v, Attrs):
                yield from self._plain_bindings(context, v, rel)
            elif kind == OPTION:
                yield rel, info.type
            elif kind == FREEFORM:
                yield rel, info

    def _hint_path(self, rel: tuple[str, ...]) -> tuple[str, ...]:
        """The placeholder path of a top-level binding: the option path,
        or the freeform placeholder for a freeform key."""
        if rel in self.shape.context(None).options:
            return rel
        freeform = self.shape.analysis.freeform
        payload = self.shape.analysis.node(freeform).get("payload") or {}
        return (f"<{payload.get('placeholder') or 'name'}>",)

    # `split-merge`: `mkMerge` nodes reached without a wrapper or a list.

    def merges(self, modules: tuple[Module, ...]) -> list[_Site]:
        out: list[_Site] = []
        for index, module in enumerate(modules):
            self._merges(self.shape.context(None), module.config, (), (), 0, index, out)
        return out

    def _merges(self, context, value: Attrs, steps, prefix, depth, index, out) -> None:
        for name, v in value.items:
            rel = (*prefix, name)
            here = (*steps, name)
            kind, info = context.classify(rel)
            if kind == NAMESPACE:
                if isinstance(v, Attrs):
                    self._merges(context, v, here, rel, depth, index, out)
                elif isinstance(v, MkMerge):
                    out.append(_Site(index, here, depth))
            elif kind in (OPTION, FREEFORM):
                type_id = info.type if kind == OPTION else info
                self._chain_merges(type_id, v, here, depth, index, out)

    def _chain_merges(self, type_id, v, steps, depth, index, out) -> None:
        if isinstance(v, MkMerge):
            out.append(_Site(index, steps, depth))
            return
        if isinstance(v, MkIf | MkOverride | MkOrder):
            return
        shape = self.shape
        kind = shape.kind(type_id)
        if shape.submodule(type_id) and isinstance(v, Attrs):
            self._merges(shape.context(type_id), v, steps, (), depth + 1, index, out)
        elif kind in ("attrsOf", "lazyAttrsOf") and isinstance(v, Attrs):
            for k, x in v.items:
                self._chain_merges(shape.elem(type_id), x, (*steps, k), depth, index, out)
        elif kind in ("nullOr", "unique") and not isinstance(v, Null):
            self._chain_merges(shape.elem(type_id), v, steps, depth, index, out)

    # `push-down`: namespace `mkIf` and `mkOverride` anywhere.

    def namespace_wrappers(self, modules: tuple[Module, ...]) -> list[_Site]:
        out: list[_Site] = []
        for index, module in enumerate(modules):
            self._wrappers(self.shape.context(None), module.config, (), (), index, out)
        return out

    def _wrappers(self, context, value: Value, steps, prefix, index, out) -> None:
        if not isinstance(value, Attrs):
            return
        for name, v in value.items:
            rel = (*prefix, name)
            here = (*steps, name)
            kind, info = context.classify(rel)
            if kind == NAMESPACE:
                self._namespace(context, v, here, rel, index, out)
            elif kind in (OPTION, FREEFORM):
                type_id = info.type if kind == OPTION else info
                self._in_chain(type_id, v, here, index, out)

    def _namespace(self, context, v, steps, rel, index, out) -> None:
        match v:
            case Attrs():
                self._wrappers(context, v, steps, rel, index, out)
            case MkIf(_, content) | MkOverride(_, content):
                if isinstance(content, Attrs):
                    out.append(_Site(index, steps, context=context, rel=rel))
                self._namespace(context, content, (*steps, CONTENT), rel, index, out)
            case MkMerge(items):
                for i, item in enumerate(items):
                    self._namespace(context, item, (*steps, i), rel, index, out)

    def _in_chain(self, type_id, v, steps, index, out) -> None:
        match v:
            case MkIf(_, content) | MkOverride(_, content) | MkOrder(_, content):
                self._in_chain(type_id, content, (*steps, CONTENT), index, out)
                return
            case MkMerge(items):
                for i, item in enumerate(items):
                    self._in_chain(type_id, item, (*steps, i), index, out)
                return
        shape = self.shape
        kind = shape.kind(type_id)
        if shape.submodule(type_id) and isinstance(v, Attrs):
            self._wrappers(shape.context(type_id), v, steps, (), index, out)
        elif kind in ("attrsOf", "lazyAttrsOf") and isinstance(v, Attrs):
            for k, x in v.items:
                self._in_chain(shape.elem(type_id), x, (*steps, k), index, out)
        elif kind == "listOf" and isinstance(v, List):
            for i, x in enumerate(v.items):
                self._in_chain(shape.elem(type_id), x, (*steps, i), index, out)
        elif kind in ("nullOr", "unique") and not isinstance(v, Null):
            self._in_chain(shape.elem(type_id), v, steps, index, out)


def _push(wrapper: Value, attrs: Attrs, context: Context, prefix) -> Attrs:
    """`wrapper` moved from a namespace onto each option below it."""

    def wrap(v: Value) -> Value:
        if isinstance(wrapper, MkIf):
            return MkIf(wrapper.condition, v)
        return MkOverride(wrapper.priority, v)

    items = []
    for name, v in attrs.items:
        rel = (*prefix, name)
        kind, _ = context.classify(rel)
        if kind == NAMESPACE and isinstance(v, Attrs):
            items.append((name, _push(wrapper, v, context, rel)))
        else:
            items.append((name, wrap(v)))
    return Attrs(tuple(items))


class Relations:
    """The five relations over one schema."""

    def __init__(self, shape: Shape, table=None):
        self.shape = shape
        self.sites = _Sites(shape, table)

    def apply(
        self, relation: str, modules: tuple[Module, ...], choose: Callable
    ) -> tuple[Module, ...] | None:
        """The transformed side, or None. A relation with a choice calls
        `choose` once with its non-empty list of choices and takes the
        item it returns."""
        out = getattr(self, relation.replace("-", "_"))(modules, choose)
        if out is None or out == modules:
            return None
        return out

    def variants(self, relation: str, modules: tuple[Module, ...]) -> Iterator[tuple[Module, ...]]:
        """Every transformed side the relation can give, one per choice in
        choice order, without repeats."""
        seen: list[tuple[Module, ...]] = []
        index, count = 0, 1
        while index < count:

            def choose(items, index=index):
                nonlocal count
                count = len(items)
                return items[index]

            out = self.apply(relation, modules, choose)
            index += 1
            if out is not None and out not in seen:
                seen.append(out)
                yield out

    def drop_losers(self, modules, choose):
        return _DropLosers(self.shape).run(modules)

    def unwrap_if(self, modules, choose):
        walk = _UnwrapIf(self.shape)
        context = self.shape.context(None)
        return tuple(Module(m.file, walk.options(context, m.config)) for m in modules)

    def permute(self, modules, choose):
        if len(modules) < 2:
            return None
        moves = []
        for site in self.sites.movable(modules):
            chain = get(modules[site.module].config, site.steps)
            for target in range(len(modules)):
                if target == site.module:
                    continue
                inserted = _insert(modules[target].config, site.steps, chain)
                if inserted is not None:
                    moves.append((site, target, inserted))
        if not moves:
            return None
        site, target, inserted = choose(moves)
        out = list(modules)
        source = modules[site.module]
        out[site.module] = Module(source.file, _without(source.config, site.steps))
        out[target] = Module(modules[target].file, inserted)
        return tuple(out)

    def split_merge(self, modules, choose):
        sites = self.sites.merges(modules)
        if not sites:
            return None
        site = choose(sites)
        module = modules[site.module]
        node = get(module.config, site.steps)
        items = list(node.items)
        if site.depth % 2 == 0:
            items.reverse()
        split = [Module(module.file, replace(module.config, site.steps, items[0]))]
        split += [Module(module.file, _nested_attrs(site.steps, item)) for item in items[1:]]
        return (*modules[: site.module], *split, *modules[site.module + 1 :])

    def push_down(self, modules, choose):
        sites = self.sites.namespace_wrappers(modules)
        if not sites:
            return None
        site = choose(sites)
        module = modules[site.module]
        wrapper = get(module.config, site.steps)
        pushed = _push(wrapper, wrapper.content, site.context, site.rel)
        out = list(modules)
        out[site.module] = Module(module.file, replace(module.config, site.steps, pushed))
        return tuple(out)


# Cases.


@dataclass(frozen=True)
class MergeCase:
    relation: str
    base: tuple[Module, ...]
    transformed: tuple[Module, ...]

    @property
    def label(self) -> str:
        return label(self.relation)

    def sides(self) -> tuple[tuple[str, tuple[Module, ...]], tuple[str, tuple[Module, ...]]]:
        return (BASE, self.base), (self.label, self.transformed)


class CaseStrategy:
    """Draws merge cases from a generator and a relation list."""

    def __init__(self, generator, analysis: Analysis, relations: tuple[str, ...], table=None):
        self.generator = generator
        self.shape = Shape(analysis)
        self.relations = relations
        self.apply = Relations(self.shape, table)

    def strategy(self) -> st.SearchStrategy[MergeCase]:
        config = self.generator.config()

        @st.composite
        def case(draw) -> MergeCase:
            relation = draw(st.sampled_from(self.relations))
            spread = Spread(self, draw, relation)
            base = spread.modules(draw(config), relation)
            transformed = self.apply.apply(
                relation, base, lambda items: draw(st.sampled_from(items))
            )
            if transformed is None:
                reject()
            return MergeCase(relation, base, transformed)

        return case()


# Simplifying a shrunk case (#62).


def _spare(value: Value, steps: Steps = ()) -> Iterator[tuple[Steps, Value]]:
    """Each `mkIf true`, `mkOverride 100` and `mkMerge` of one element in
    a module config, outermost first, with what replaces it. Each one
    leaves the value as it was."""
    match value:
        case MkIf(True, content) | MkOverride(100, content):
            yield steps, content
            yield from _spare(content, (*steps, CONTENT))
        case MkIf(_, content) | MkOverride(_, content) | MkOrder(_, content):
            yield from _spare(content, (*steps, CONTENT))
        case MkMerge(items):
            if len(items) == 1:
                yield steps, items[0]
            for i, item in enumerate(items):
                yield from _spare(item, (*steps, i))
        case Attrs(items):
            for name, item in items:
                yield from _spare(item, (*steps, name))
        case List(items):
            for i, item in enumerate(items):
                yield from _spare(item, (*steps, i))


def simpler_bases(modules: tuple[Module, ...]) -> Iterator[tuple[Module, ...]]:
    """The base modules with one piece of spare structure removed: an
    empty module, while another module remains, then one wrapper from
    `_spare`. The modules left after a removal are numbered again from 0,
    as generation numbers them."""
    if len(modules) > 1:
        for index, module in enumerate(modules):
            if not module.config.items:
                kept = modules[:index] + modules[index + 1 :]
                yield tuple(Module(n, m.config) for n, m in enumerate(kept))
    for index, module in enumerate(modules):
        for steps, inner in _spare(module.config):
            config = replace(module.config, steps, inner)
            yield (*modules[:index], Module(module.file, config), *modules[index + 1 :])


def side_text(modules: tuple[Module, ...]) -> str:
    return "".join(module_text(m.config, m.file) for m in modules)


# The loop.


@dataclass(frozen=True)
class SideCandidate:
    label: str
    modules: tuple[Module, ...]
    text: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class MergeCandidate:
    case: MergeCase
    text: str
    sides: tuple[SideCandidate, SideCandidate]
    # Every base definition without wrappers, for defined option paths.
    config: Attrs
    marks: tuple = ()

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(p for side in self.sides for p in side.paths)

    @property
    def shown(self) -> str:
        return "\n".join(f"{side.label}:\n{side.text}" for side in self.sides)


@dataclass(frozen=True)
class SideResult:
    evaluated: Evaluated
    # The parsed success value, or None.
    value: Any = None
    # The derived values of a target with derived paths (#63), or None.
    derived: Any = None


@dataclass(frozen=True)
class MergeEvaluated:
    sides: tuple[SideResult, SideResult]

    @property
    def outcome(self) -> Outcome:
        for side in self.sides:
            if side.evaluated.outcome is Outcome.INTERNAL_ERROR:
                return Outcome.INTERNAL_ERROR
        return self.sides[0].evaluated.outcome

    @property
    def result(self) -> harness.RawResult:
        for side in self.sides:
            if side.evaluated.outcome is Outcome.INTERNAL_ERROR:
                return side.evaluated.result
        return self.sides[0].evaluated.result


@dataclass
class Observed:
    """One side of a merge failure as the report shows it."""

    side: str
    modules: tuple[Module, ...]
    cppnix: Evaluated
    lix: Evaluated | None
    # The JSON value at the signature option on success, else None.
    value: Any = None
    has_value: bool = False


@dataclass
class MergeDetail:
    """What a merge failure adds to `Failure`."""

    relation: str
    sides: list[Observed]
    # The concrete attribute path of the signature option, or empty.
    path: tuple[str, ...] = ()
    # Further differing options, outside the signature.
    others: list[str] = field(default_factory=list)
    # The modules the reproducer evaluates for a class signature.
    reproduce: tuple[Module, ...] = ()
    # The derived key and the value path below it of a derived mismatch.
    derived: tuple[str, tuple] | None = None


class MergeFuzzer(Fuzzer):
    """One run of `merge` over the selected relations."""

    property = MERGE

    def __init__(self, *args, relations: tuple[str, ...] = RELATIONS, **kwargs):
        super().__init__(*args, **kwargs)
        self.relations = relations
        self.cases = CaseStrategy(self.generator, self.analysis, relations, self.table)
        self.side_cache: dict[str, Evaluated] = {}
        self.findings: dict[str, list[tuple]] = {}

    def strategy(self):
        return self.cases.strategy()

    def no_example(self) -> str:
        names = ", ".join(f"{MERGE}.{r}" for r in self.relations)
        return f"no drawn example lets {names} apply to this target"

    # Candidates.

    def candidate(self, case: MergeCase) -> MergeCandidate:
        sides_text = [(name, modules, side_text(modules)) for name, modules in case.sides()]
        text = f"{case.relation}\0" + "\0".join(t for _, _, t in sides_text)
        known = self.candidates.get(text)
        if known is not None:
            return known
        directory = self.workdir / "candidates" / str(len(self.candidates))
        sides = []
        for n, (name, modules, side) in enumerate(sides_text):
            paths = write_modules(
                directory / str(n), [m.config for m in modules], [m.file for m in modules]
            )
            sides.append(SideCandidate(name, modules, side, paths))
        known = self.candidates[text] = MergeCandidate(
            case, text, (sides[0], sides[1]), flatten(case.base)
        )
        return known

    def side_evaluation(self, evaluator, side: SideCandidate, timeout: float):
        expression = success.expression(
            targets.evaluation_expression(self.loaded.locked, side.paths, self.loaded.removed)
        )
        return harness.Evaluation(
            evaluator,
            harness.Expression(expression),
            limits=harness.Limits(timeout=timeout, heap=self.run.limits.heap),
            store=self.stores.store(evaluator),
            options=self.run.options,
            json=True,
        )

    def side_result(self, side: SideCandidate, result: harness.RawResult) -> Evaluated:
        outcome = self._classify(side.paths, result)
        return Evaluated(result, outcome)

    def _classify(self, paths, result):
        from evalanche.outcome import classify

        return classify(
            result,
            coverage=self.gaps,
            generated_sources=paths,
            expect=self.expect if self.expect.entries else None,
        )

    def evaluate_side(self, evaluator, side: SideCandidate) -> Evaluated | None:
        timeout, cut = self.timeout()
        if timeout is None:
            self.expired = True
            return None
        result = harness.evaluate(self.side_evaluation(evaluator, side, timeout))
        if cut and result.timed_out:
            self.expired = True
            return None
        return self.side_result(side, result)

    def evaluated(self, candidate: MergeCandidate, sides: list[Evaluated]) -> MergeEvaluated:
        out = []
        for evaluated in sides:
            value = values = None
            if evaluated.outcome is Outcome.SUCCESS:
                value, values = derived.split(
                    success.parse(evaluated.result), bool(self.loaded.derived)
                )
            out.append(SideResult(evaluated, value, values))
        return MergeEvaluated((out[0], out[1]))

    def evaluate_one(self, evaluator, candidate: MergeCandidate) -> MergeEvaluated | None:
        sides = []
        for side in candidate.sides:
            cache = self.side_cache if evaluator is self.cppnix else None
            known = cache.get(side.text) if cache is not None else None
            if known is None:
                known = self.evaluate_side(evaluator, side)
                if known is None:
                    return None
                if cache is not None:
                    cache[side.text] = known
            sides.append(known)
        return self.evaluated(candidate, sides)

    def evaluate_batch(self, todo: list[MergeCandidate]) -> None:
        timeout, cut = self.timeout()
        if timeout is None:
            self.expired = True
            return
        pending = list(
            {s.text: s for c in todo for s in c.sides if s.text not in self.side_cache}.values()
        )
        evaluations = (self.side_evaluation(self.cppnix, s, timeout) for s in pending)
        results = harness.evaluate_many(evaluations, self.run.jobs)
        for side, result in zip(pending, results, strict=True):
            if cut and result.timed_out:
                self.expired = True
                continue
            evaluated = self.side_result(side, result)
            if evaluated.outcome is Outcome.TIMEOUT:
                # A timeout from a parallel batch is kept only when it
                # times out again alone.
                confirmed = self.evaluate_side(self.cppnix, side)
                if confirmed is None:
                    continue
                evaluated = confirmed
            self.side_cache[side.text] = evaluated
        for candidate in todo:
            sides = [self.side_cache.get(s.text) for s in candidate.sides]
            if all(s is not None for s in sides):
                self.cache[candidate.text] = self.evaluated(candidate, sides)

    # Verdicts.

    def message(self, evaluated: Evaluated) -> str | None:
        text = self.signer.message(evaluated.result)
        return None if text is None else LOCATION_BLOCK.sub("", text)

    def agree(self, a: SideResult, b: SideResult) -> bool:
        """The same outcome rule of #18."""
        if a.evaluated.outcome is not b.evaluated.outcome:
            return False
        if a.evaluated.outcome is Outcome.SUCCESS:
            return not success.differences(a.value, b.value) and a.derived == b.derived
        if has_message(a.evaluated.outcome, a.evaluated.result):
            return self.message(a.evaluated) == self.message(b.evaluated)
        return True

    def violated_option(self, evaluated: MergeEvaluated) -> tuple[str | None, tuple[str, ...], list[str]]:
        """The signature option of differing sides, its concrete path and
        the further differing options."""
        base, other = evaluated.sides
        placeholders = self.placeholders
        if base.evaluated.outcome is Outcome.SUCCESS and other.evaluated.outcome is Outcome.SUCCESS:
            paths = success.differences(base.value, other.value)
            options: list[str] = []
            for path in paths:
                shown, _ = placeholders.declared(path)
                if shown is not None and shown not in options:
                    options.append(shown)
            first, concrete = placeholders.declared(paths[0]) if paths else (None, ())
            return first, concrete, [o for o in options if o != first]
        failing = base if base.evaluated.outcome is not Outcome.SUCCESS else other
        frame = option_frame(failing.evaluated.result)
        concrete: tuple[str, ...] = ()
        if frame is not None:
            names = []
            for name in parse_option(frame):
                if LIST_ENTRY.fullmatch(name):
                    break
                names.append(name)
            _, concrete = placeholders.declared(tuple(names))
        return self.signer.frame_option(failing.evaluated.result), concrete, []

    def violated_derived(self, evaluated: MergeEvaluated) -> tuple | None:
        """The derived key, the value path below it and the walked
        derivation names when both sides succeed with equal values and
        unequal derived values, else None. Both sides evaluate in the
        CppNix store."""
        base, other = evaluated.sides
        if (
            base.evaluated.outcome is not Outcome.SUCCESS
            or other.evaluated.outcome is not Outcome.SUCCESS
            or base.derived is None
            or other.derived is None
            or success.differences(base.value, other.value)
        ):
            return None
        read = self.comparer.reader(self.cppnix.name)
        return derived.localise(base.derived, other.derived, read, read)

    def finding_keys(self, candidate: MergeCandidate, evaluated: MergeEvaluated) -> list[tuple]:
        base, other = evaluated.sides
        relation = candidate.case.relation
        for side in (base, other):
            if side.evaluated.outcome in RESOURCE:
                return [(MERGE, str(side.evaluated.outcome))]
        if base.evaluated.outcome is Outcome.REJECTED:
            return []
        keys = []
        if not self.agree(base, other):
            found = self.violated_derived(evaluated)
            if found is not None:
                key, below, names = found
                keys.append(
                    (MERGE, relation, PROPERTY_VIOLATED, None, derived.shown(key, below), names)
                )
            else:
                option, _, _ = self.violated_option(evaluated)
                keys.append((MERGE, relation, PROPERTY_VIOLATED, option))
        if (
            base.evaluated.outcome.kind is Kind.BUG_CANDIDATE
            and base.evaluated.outcome is other.evaluated.outcome
        ):
            keys.append(self.class_key(base.evaluated))
        return keys

    def class_key(self, evaluated: Evaluated) -> tuple:
        return (MERGE, *self.signer.shrink_key(evaluated.outcome, evaluated.result)[1:])

    def finding(self, candidate, evaluated) -> tuple | None:
        keys = self.finding_keys(candidate, evaluated)
        self.findings[candidate.text] = keys
        return keys[0] if keys else None

    def found(self, buffer, candidate, evaluated, test, key) -> None:
        for extra in self.findings.get(candidate.text, [])[1:]:
            self.note(extra, candidate, evaluated)
        self.note(key, candidate, evaluated)
        self.mode = "check"
        try:
            test.hypothesis.fuzz_one_input(buffer)
        except SignatureFailure:
            pass

    def note(self, key: tuple, candidate, evaluated) -> None:
        if key not in self.counts:
            self.order.append(key)
            if key[2:3] == (PROPERTY_VIOLATED,) and len(key) > 4:
                text = f"{PROPERTY_VIOLATED}: {key[1]} at derived {key[4]}"
            elif key[2:3] == (PROPERTY_VIOLATED,):
                text = f"{PROPERTY_VIOLATED}: {key[1]} at {key[3] or 'no option'}"
            else:
                text = f"{key[1]}"
            self.progress(f"fuzz: new signature at example {self.examples}, {text}")
        self.counts[key] += 1
        smallest = self.smallest.get(key)
        if smallest is None or len(candidate.text) < len(smallest.text):
            self.smallest[key] = candidate

    def record(self, candidate, evaluated) -> None:
        """Count the case once, under the class of its base side."""
        base = evaluated.sides[0].evaluated
        self.outcomes["cppnix"][base.outcome] += 1
        if base.outcome is Outcome.EXPECTED_ERROR:
            self.expect.count(base.result)

    # Shrinking.

    def shrink(self, test) -> None:
        """The Hypothesis pass, then `simplify` on each shrunk signature in
        the order the signatures were found."""
        super().shrink(test)
        for key in [k for k in self.order if k in self.shrunk]:
            if self.halted:
                return
            self.simplify(key)

    def simplify(self, key: tuple) -> None:
        """Remove spare structure that Hypothesis keeps, since one choice
        there moves the draws after it. Each base from `simpler_bases` is
        tried with every transformed side the relation gives, and the
        first case that still gives `key` is kept. This repeats until no
        base gives `key`. Nothing is drawn from Hypothesis, so the result
        depends on the shrunk case alone."""
        case = self.shrunk[key].case
        while True:
            found = None
            for base in simpler_bases(case.base):
                for transformed in self.cases.apply.variants(case.relation, base):
                    candidate = self.candidate(MergeCase(case.relation, base, transformed))
                    if self.gives(key, candidate):
                        found = candidate
                        break
                    if self.halted:
                        return
                if found is not None:
                    break
            if found is None:
                return
            self.shrunk[key] = found
            self.keep_current(key, found)
            case = found.case

    def gives(self, key: tuple, candidate: MergeCandidate) -> bool:
        evaluated = self.cache.get(candidate.text)
        if evaluated is None:
            evaluated = self.evaluate_one(self.cppnix, candidate)
            if evaluated is None:
                self.halted = True
                return False
            self.cache[candidate.text] = evaluated
        if evaluated.outcome is Outcome.INTERNAL_ERROR:
            self.internal = (candidate, evaluated)
            raise InternalError()
        return key in self.finding_keys(candidate, evaluated)

    # Signatures and the cross-check.

    def signature(self, key: tuple, candidate: MergeCandidate, evaluated: MergeEvaluated) -> Signature:
        if key[2:3] == (PROPERTY_VIOLATED,):
            return self.signer.violated(key[1], key[3], *key[4:])
        base, other = evaluated.sides
        if len(key) == 2:
            side = next(
                (i for i, s in enumerate(evaluated.sides) if str(s.evaluated.outcome) == key[1]), 0
            )
            config = flatten(candidate.sides[side].modules)
            sig = self.signer.sign(evaluated.sides[side].evaluated.outcome,
                                   evaluated.sides[side].evaluated.result, config)
            return self.signer.under(sig, MERGE)
        sig = self.signer.sign(base.evaluated.outcome, base.evaluated.result, candidate.config)
        return self.signer.under(sig, MERGE)

    def detail(self, key, candidate: MergeCandidate, cpp: MergeEvaluated, lix: MergeEvaluated | None):
        option, concrete, others = (None, (), [])
        found = None
        if key[2:3] == (PROPERTY_VIOLATED,) and len(key) > 4:
            found = self.violated_derived(cpp)
        elif key[2:3] == (PROPERTY_VIOLATED,):
            option, concrete, others = self.violated_option(cpp)
        sides = []
        for n, side in enumerate(candidate.sides):
            result = cpp.sides[n]
            observed = Observed(
                side.label,
                side.modules,
                result.evaluated,
                None if lix is None else lix.sides[n].evaluated,
            )
            if result.evaluated.outcome is Outcome.SUCCESS and found is not None:
                observed.value = success.at((result.derived or {}).get(found[0]), found[1])
                observed.has_value = True
            elif result.evaluated.outcome is Outcome.SUCCESS:
                observed.value = success.at(result.value, concrete)
                observed.has_value = True
            sides.append(observed)
        reproduce = candidate.sides[0].modules
        if len(key) == 2:
            index = next(
                (i for i, s in enumerate(cpp.sides) if str(s.evaluated.outcome) == key[1]), 0
            )
            reproduce = candidate.sides[index].modules
        return MergeDetail(
            candidate.case.relation,
            sides,
            concrete,
            others,
            reproduce,
            None if found is None else (found[0], found[1]),
        )

    def failures(self) -> list[Failure]:
        out: list[Failure] = []
        differential: list[Failure] = []
        keys = self.order + [k for k in self.shrunk if k not in self.counts]
        for key in keys:
            candidate = self.shrunk.get(key) or self.smallest.get(key)
            if candidate is None:
                continue
            cpp = self.cache[candidate.text]
            signature = self.signature(key, candidate, cpp)
            lix = self.evaluate_one(self.lix, candidate)
            if lix is not None:
                self.outcomes[LIX.name][lix.sides[0].evaluated.outcome] += 1
            detail = self.detail(key, candidate, cpp, lix)
            side = next(
                (i for i, s in enumerate(detail.sides) if s.modules == detail.reproduce), 0
            )
            failure = Failure(
                signature=signature,
                found_by=None,
                examples=self.counts.get(key, 0),
                config=flatten(detail.reproduce),
                cppnix=cpp.sides[side].evaluated,
                lix=None if lix is None else lix.sides[side].evaluated,
                shrunk=key in self.shrunk,
            )
            failure.merge = detail
            out.append(failure)
            if lix is not None:
                changed = [
                    n
                    for n in range(2)
                    if lix.sides[n].evaluated.outcome is not cpp.sides[n].evaluated.outcome
                ]
                if changed:
                    n = changed[0]
                    cross = self.cross_check(
                        failure,
                        cpp.sides[n].evaluated,
                        lix.sides[n].evaluated,
                        flatten(candidate.sides[n].modules),
                    )
                    if cross is not None:
                        cross.merge = detail
                        differential.append(cross)
        seen: set[str] = set()
        unique = []
        for failure in out + differential:
            if failure.id not in seen:
                seen.add(failure.id)
                unique.append(failure)
        return unique

    def provisional(self, key: tuple, candidate: MergeCandidate) -> Failure:
        cpp = self.cache[candidate.text]
        detail = self.detail(key, candidate, cpp, None)
        side = next((i for i, s in enumerate(detail.sides) if s.modules == detail.reproduce), 0)
        failure = Failure(
            signature=self.signature(key, candidate, cpp),
            found_by=None,
            examples=self.counts.get(key, 0),
            config=flatten(detail.reproduce),
            cppnix=cpp.sides[side].evaluated,
            lix=None,
            shrunk=False,
        )
        failure.merge = detail
        return failure
