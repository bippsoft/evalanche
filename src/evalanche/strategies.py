"""Hypothesis strategies built from an exported schema.

`Analysis` classifies every type node of a schema from `schema.nix`, and
`Generator` turns the classified nodes into strategies that draw value trees
from `evalanche.values`. The rules follow #17 and the built-in table in
`evalanche.constraints`.

- **Classification**: a node that a table row claims gets the row's
  strategy, or a `constraint-mismatch` gap when it fails the row. Any other
  node is a standard type recognised by `name` and `functor`, an opaque type,
  or an unknown type. Gaps have no strategy and go on the coverage list.
- **Finite values**: a node has a finite value when one can be drawn from
  strategies alone. Containers always do, since they can be empty. A
  submodule needs a finite value for every option it requires, and a
  submodule whose required option needs the submodule itself has none. Such
  a node gets `no-finite-value`. A required option that has no strategy at
  all is left undefined, as #17 does at the top level.
- **Depth**: lists, attrsets, attribute lists, submodules, `attrTag` and
  deferred modules nest at most `Bounds.max_depth` deep. At the cap a node draws its smallest
  valid value and recurses only into children of a lower rank, where the
  rank is the round of the fixed point in which a node got a finite value.
  This is what ends generation on recursive types.

Each type node becomes one `st.deferred` strategy keyed on its id and depth,
so mutually recursive submodules work. Every strategy lists its simplest
choice first, so shrinking moves toward undefined options, empty
containers, `null` and the first edge value.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hypothesis import strategies as st

from evalanche import harness
from evalanche.constraints import (
    INT_MAX,
    INT_MIN,
    MIN_NORMAL,
    STORE_DIR,
    Constraint,
    IntRange,
    LuaInline,
    Mismatch,
    NonEmptyList,
    Numbers,
    Paths,
    Strings,
    StubDerivation,
    lookup,
)
from evalanche.evaluators import Evaluator
from evalanche.fixture import FixtureDir
from evalanche.hint_api import UNDEFINED, Context, clean
from evalanche.values import (
    Attrs,
    Bool,
    Float,
    Int,
    Lambda,
    List,
    Null,
    PathLiteral,
    Str,
    Value,
    from_python,
    to_python,
)
from evalanche.values import StubDerivation as Stub

UNKNOWN_TYPE = "unknown-type"
OPAQUE_TYPE = "opaque-type"
CONSTRAINT_MISMATCH = "constraint-mismatch"
NO_FINITE_VALUE = "no-finite-value"
PARTIAL_DEFERRED = "partial-deferred"
# The kind of a node that a type hint with a replacing field owns.
HINTED = "hinted"

# Standard types by exported `name`, with the `functor` each must carry.
STRUCTURAL: dict[str, str] = {
    "anything": "anything",
    "attrListOf": "attrListOf",
    "attrTag": "attrTag",
    "attrs": "attrs",
    "attrsOf": "attrsWith",
    "bool": "bool",
    "boolByOr": "boolByOr",
    "coercedTo": "coercedTo",
    "deferredModule": "deferredModuleWith",
    "either": "either",
    "enum": "enum",
    "float": "float",
    "functionTo": "functionTo",
    "int": "int",
    "lazyAttrsOf": "attrsWith",
    "listOf": "listOf",
    "nullOr": "nullOr",
    "package": "package",
    "path": "path",
    "raw": "raw",
    "separatedString": "separatedString",
    "str": "str",
    "strMatching": "strMatching",
    "submodule": "submodule",
    "unique": "unique",
    "unspecified": "unspecified",
}

# Types whose `check` reads `_type` or other data the schema does not export.
OPAQUE = frozenset(("pkgs", "fileset", "optionType", "optionDeclaration"))

INT_EDGES = (0, 1, -1, 2**31 - 1, 2**31, 2**32, 2**53, INT_MAX, INT_MIN)
FLOAT_EDGES = (0.0, 1.0, -1.0, 0.1, 1.0e308, -1.0e308, MIN_NORMAL, 2.0)
STR_EDGES = (
    "",
    " ",
    "\n",
    "\t",
    "${",
    "''",
    "\\",
    '"',
    "é",
    "\U0001f980",
    "‹name›",
    "x" * 4096,
    "-x",
    "true",
    "null",
    "0",
)
NAME_EDGES = (
    "",
    "a.b",
    "with space",
    "${x}",
    "_module",
    "__functor",
    "__toString",
    "outPath",
    "type",
)
# Names left out of attrsets that a sibling check coerces to a string.
COERCED_NAMES = frozenset(("__toString", "outPath"))
STUB_NAMES = ("foo", "foo-1.0", "hello-2.12.1", "a")
SHELL_PATHS = ("/bin/sh", "/run/current-system/sw/bin/bash")
RELATIVE_PATHS = ("relative", "a/b", "with space/x")

# Nix base32, which store path hashes are written in.
NIX_BASE32 = "0123456789abcdfghijklmnpqrsvwxyz"
NONEXISTENT_HASH = NIX_BASE32[:32]

TEXT_MAX = 64

# The characters a store path name may hold.
STORE_NAME = re.compile(r"[A-Za-z0-9+\-_?=][A-Za-z0-9+\-._?=]*")


@dataclass(frozen=True)
class Bounds:
    """Sizes and depth from #17, which a run can override. `undefined` is
    the weight of leaving an option with a default undefined, and `edge`
    the weight of drawing an edge value, as `(numerator, denominator)`."""

    max_size: int = 4
    max_depth: int = 4
    undefined: tuple[int, int] = (1, 3)
    edge: tuple[int, int] = (1, 4)
    null: tuple[int, int] = (1, 4)


@dataclass(frozen=True)
class Gap:
    """A type node without a strategy."""

    reason: str
    note: str | None = None


@dataclass(frozen=True)
class Option:
    """One option entry of the schema."""

    path: tuple[str, ...]
    type: str
    has_default: bool
    read_only: bool

    @classmethod
    def read(cls, entry: dict) -> Option:
        return cls(
            path=tuple(entry["path"]),
            type=entry["type"],
            has_default=bool(entry.get("hasDefault")),
            read_only=bool(entry.get("readOnly")),
        )

    @property
    def required(self) -> bool:
        return not self.has_default and not self.read_only


Kind = Constraint | Gap | str


def classify(node: dict) -> Kind:
    """A table `Constraint`, a `Gap`, or the name of a standard type."""
    row = lookup(node)
    if isinstance(row, Constraint):
        return row
    if isinstance(row, Mismatch):
        return Gap(CONSTRAINT_MISMATCH, row.note)
    name = node.get("name", "")
    functor = node.get("functor")
    if name in OPAQUE:
        return Gap(OPAQUE_TYPE)
    base = name.split(" ", 1)[0]
    if base == "strMatching" and functor == "strMatching":
        if isinstance((node.get("payload") or {}).get("pattern"), str):
            return "strMatching"
        return Gap(UNKNOWN_TYPE, "the `strMatching` payload has no pattern")
    if name in STRUCTURAL and functor == STRUCTURAL[name]:
        if name == "enum" and not enum_values(node):
            return Gap(OPAQUE_TYPE, "no `enum` value can be written as Nix text from the schema")
        return name
    return Gap(UNKNOWN_TYPE)


def enum_values(node: dict) -> tuple[Value, ...]:
    """The `enum` values that the payload holds as JSON. A value the
    exporter could not serialise is skipped."""
    values = []
    for v in (node.get("payload") or {}).get("values") or ():
        if isinstance(v, dict) and set(v) == {"unserialisable"}:
            continue
        values.append(from_python(v))
    return tuple(values)


class Analysis:
    """The classification and the finite-value fixed point of one schema."""

    def __init__(self, schema: dict, replaced: frozenset[str] = frozenset()):
        self.schema = schema
        self.types: dict[str, dict] = schema["types"]
        self.options = tuple(Option.read(o) for o in schema["options"])
        self.freeform: str | None = schema.get("freeformType")
        # `replaced` holds the nodes a type hint with a replacing field owns.
        # They get the kind `hinted` and a finite value, and `base_kinds`
        # keeps their classification.
        self.base_kinds: dict[str, Kind] = {i: classify(n) for i, n in self.types.items()}
        self.kinds: dict[str, Kind] = {
            i: HINTED if i in replaced else k for i, k in self.base_kinds.items()
        }
        self._sub_options = {
            i: tuple(Option.read(o) for o in n.get("options") or ())
            for i, n in self.types.items()
        }
        # Every node with a finite value when each submodule is assumed to
        # have one. A node outside this set lacks a strategy somewhere.
        self.optimistic = set(self._fixpoint(optimistic=True))
        self.rank = self._fixpoint(optimistic=False)
        self.coerced_attrs = self._coerced_attrs()

    def node(self, type_id: str) -> dict:
        return self.types[type_id]

    def nested(self, type_id: str, edge: str) -> str | None:
        return (self.types[type_id].get("nested") or {}).get(edge)

    def sub_options(self, type_id: str) -> tuple[Option, ...]:
        return self._sub_options[type_id]

    def finite(self, type_id: str) -> bool:
        return type_id in self.rank

    def no_finite_value(self, type_id: str) -> bool:
        """A node that has strategies throughout and still no finite value,
        which only a recursive submodule can cause."""
        return type_id in self.optimistic and type_id not in self.rank

    def branches(self, type_id: str) -> tuple[str, ...]:
        """The `either` chain under `type_id` flattened, as #17 decides."""
        if self.kinds[type_id] != "either":
            return (type_id,)
        out: list[str] = []
        for edge in ("left", "right"):
            child = self.nested(type_id, edge)
            if child is not None:
                out.extend(self.branches(child))
        return tuple(out)

    def coerces(self, type_id: str) -> bool:
        """Whether the node's `check` coerces an attrset to a string. The
        `path` and `package` checks call `toString` through `isStringLike`
        and `isStorePath`."""
        kind = self.kinds[type_id]
        if isinstance(kind, Constraint):
            return isinstance(kind.strategy, Paths)
        return kind in ("path", "package")

    def _coerced_attrs(self) -> set[str]:
        """Attrset nodes that a sibling check coerces to a string.

        `either` and `coercedTo` run the checks of their branches on the same
        value, and a `path` or `package` check calls `toString` on an
        attrset. An attrset whose `__toString` is not a function, or whose
        `outPath` cannot be coerced, then fails with an error that `tryEval`
        cannot catch, as `json` shows with its `path` branch ahead of
        `attrsOf`. These nodes draw no `__toString` or `outPath` key.
        """
        out: set[str] = set()
        for type_id, kind in self.kinds.items():
            if kind == "either":
                sides = self.branches(type_id)
            elif kind == "coercedTo":
                sides = tuple(
                    s
                    for e in ("coercedType", "finalType")
                    for s in self.branches(self.nested(type_id, e))
                )
            else:
                continue
            if any(self.coerces(s) for s in sides):
                out.update(
                    s for s in sides if self.kinds[s] in ("attrsOf", "lazyAttrsOf", "submodule")
                )
        return out

    def skippable(self, option: Option) -> bool:
        """A required option that a submodule leaves undefined because its
        type has no strategy."""
        return option.type not in self.optimistic

    def _finite_now(self, type_id: str, known: dict[str, int] | set, optimistic: bool) -> bool:
        kind = self.kinds[type_id]
        if isinstance(kind, Gap):
            return False
        if isinstance(kind, Constraint):
            if isinstance(kind.strategy, NonEmptyList):
                return kind.strategy.element in known
            return True
        match kind:
            case "listOf" | "attrListOf" | "attrsOf" | "lazyAttrsOf" | "nullOr" | "deferredModule":
                return True
            case "either":
                return any(self.nested(type_id, e) in known for e in ("left", "right"))
            case "coercedTo":
                return any(
                    self.nested(type_id, e) in known for e in ("coercedType", "finalType")
                )
            case "unique" | "functionTo":
                return self.nested(type_id, "elemType") in known
            case "submodule":
                if optimistic:
                    return True
                return all(
                    o.type in known or self.skippable(o)
                    for o in self.sub_options(type_id)
                    if o.required
                )
            case "attrTag":
                return any(o.type in known for o in self.sub_options(type_id))
        return True

    def _fixpoint(self, optimistic: bool) -> dict[str, int]:
        """Each node with a finite value and the round it got one in. A node
        is decided only from nodes of earlier rounds, so every node depends
        on children of a strictly lower rank."""
        rank: dict[str, int] = {}
        round_ = 0
        while True:
            round_ += 1
            new = [
                i
                for i in self.types
                if i not in rank and self._finite_now(i, rank, optimistic)
            ]
            if not new:
                return rank
            for i in new:
                rank[i] = round_

    def children(self, type_id: str) -> Iterable[str]:
        """Every node directly under `type_id`."""
        kind = self.kinds[type_id]
        if isinstance(kind, Constraint) and isinstance(kind.strategy, NonEmptyList):
            yield kind.strategy.element
        yield from (self.types[type_id].get("nested") or {}).values()
        for o in self.sub_options(type_id):
            yield o.type


def _weighted(weight: tuple[int, int], rare: st.SearchStrategy, common: st.SearchStrategy):
    """`rare` with probability `weight`, otherwise `common`. `rare` is the
    first choice, so shrinking moves toward it."""
    num, den = weight
    choices = (True,) * num + (False,) * (den - num)
    return st.sampled_from(choices).flatmap(lambda pick: rare if pick else common)


def _without(chars: Iterable[str]) -> st.SearchStrategy[str]:
    """Unicode characters without NUL, surrogates and `chars`."""
    return st.characters(exclude_categories=("Cs",), exclude_characters="\x00" + "".join(chars))


def _text(excluded: frozenset[str] = frozenset()) -> st.SearchStrategy[str]:
    """Unicode text without NUL or surrogates, ASCII weighted 3 to 1."""
    ascii_chars = "".join(chr(c) for c in range(1, 128) if chr(c) not in excluded)
    ascii_text = st.text(st.sampled_from(ascii_chars), max_size=TEXT_MAX)
    unicode_text = st.text(_without(excluded), max_size=TEXT_MAX)
    return st.one_of(ascii_text, ascii_text, ascii_text, unicode_text)


def _compiles(pattern: str) -> bool:
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True


def _store_path(store_dir: str, digest: str, name: str) -> str:
    return f"{store_dir}/{digest}-{name}"


def existing_store_path(store_dir: str, candidate: Path | str | None) -> str | None:
    """The store path that holds `candidate`, when it lies in `store_dir`."""
    if candidate is None:
        return None
    text = os.path.realpath(candidate)
    prefix = store_dir.rstrip("/") + "/"
    if not text.startswith(prefix):
        return None
    top = text[len(prefix) :].split("/", 1)[0]
    if not re.fullmatch(r"[0-9a-z]{32}-.+", top):
        return None
    return prefix + top


def read_store_dir(evaluator: Evaluator) -> str:
    """`builtins.storeDir` as the evaluator sees it. `Paths.accepts` checks
    store paths against this, since a run under another `NIX_STORE_DIR` has
    another store directory."""
    result = harness.evaluate(
        harness.Evaluation(
            evaluator,
            harness.Expression("builtins.storeDir"),
            limits=harness.Limits(timeout=60, heap=None),
            json=True,
        )
    )
    if result.exit_code != 0:
        raise RuntimeError(f"{evaluator.name} could not read builtins.storeDir\n{result.stderr}")
    return json.loads(result.stdout)


class Generator:
    """Strategies for every node of one schema.

    `hints` is a `evalanche.hints.HintTable` or None. Path hints need the
    position of a node, so a strategy is keyed on its node, its depth and
    its path in placeholder form. The path is tracked only while a path
    hint lies at or below it, and elsewhere it is None, so a schema without
    path hints builds one strategy per node and depth as before. `fresh` is
    False for a node reached through `nullOr`, `either`, `coercedTo`,
    `unique` or `functionTo`, which add no segment, so a path hint applies
    once at the outermost node of its path.
    """

    def __init__(
        self,
        schema: dict,
        fixture: FixtureDir,
        *,
        store_dir: str = STORE_DIR,
        existing_store_paths: Iterable[str] = (),
        bounds: Bounds = Bounds(),
        analysis: Analysis | None = None,
        hints: Any = None,
    ):
        self.hints = hints
        replaced = hints.replaced_types() if hints is not None else frozenset()
        self.analysis = analysis or Analysis(schema, replaced)
        self.fixture = fixture
        self.store_dir = store_dir
        self.bounds = bounds
        self._cache: dict[tuple, st.SearchStrategy[Value]] = {}
        nonexistent = _store_path(store_dir, NONEXISTENT_HASH, "x")
        self.store_paths: tuple[str, ...] = (*existing_store_paths, nonexistent)
        self.store_subpaths: tuple[str, ...] = (f"{nonexistent}/bin/x",)
        self._sizes = st.sampled_from((0, 1, 0, 1, 2, 3, 4)).map(
            lambda n: min(n, self.bounds.max_size)
        )
        self._defined = st.sampled_from(
            (False,) * bounds.undefined[0] + (True,) * (bounds.undefined[1] - bounds.undefined[0])
        )
        self.names = self._edged(st.sampled_from(NAME_EDGES), _text())

    # Entry points.

    def config(self) -> st.SearchStrategy[Attrs]:
        """The definitions of one generated module: the root options under
        the definedness rule and keys for the root freeform type."""
        root = self._root()
        root_hint = self.hints.root() if self.hints is not None else None
        if root_hint is not None and root_hint.replacing is not None:
            return self._group_hint(root_hint, root, 0, ()).map(
                lambda v: Attrs() if v is UNDEFINED else v
            )
        return root

    def _root(self, without_root_hint: bool = False) -> st.SearchStrategy[Attrs]:
        path = () if self.hints is not None and self.hints.tracks(()) else None
        keys = None
        if self.hints is not None and self.hints.root() is not None:
            keys = self.hints.root().fields.get("keys")
        return self._options(
            self.analysis.options, 0, False, self.analysis.freeform, path=path, keys=keys
        )

    def value(
        self,
        type_id: str,
        depth: int = 0,
        path: tuple[str, ...] | None = None,
        fresh: bool = True,
    ) -> st.SearchStrategy[Value]:
        """Values of the node `type_id` at nesting depth `depth`, at `path`
        when a path hint lies at or below it."""
        depth = min(depth, self.bounds.max_depth)
        if self.hints is None or not self.hints.tracks(path):
            path, fresh = None, True
        key = (type_id, depth, path, fresh)
        if key not in self._cache:
            self._cache[key] = st.deferred(lambda: self._build(type_id, depth, path, fresh))
        return self._cache[key]

    # Helpers.

    def _edged(self, edges: st.SearchStrategy, base: st.SearchStrategy) -> st.SearchStrategy:
        return _weighted(self.bounds.edge, edges, base)

    def _edges(self, values: Iterable[Value], base: st.SearchStrategy) -> st.SearchStrategy:
        values = tuple(values)
        if not values:
            return base
        return self._edged(st.sampled_from(values), base)

    def _at_cap(self, depth: int) -> bool:
        return depth >= self.bounds.max_depth

    def _lower(self, type_id: str, candidates: Iterable[str]) -> list[str]:
        """The candidates of a lower rank than `type_id`, used at the cap."""
        rank = self.analysis.rank[type_id]
        return [c for c in candidates if self.analysis.rank.get(c, math.inf) < rank]

    def _finite(self, candidates: Iterable[str]) -> list[str]:
        return list(dict.fromkeys(c for c in candidates if self.analysis.finite(c)))

    def _replaced_at(self, type_id: str, path: tuple[str, ...] | None) -> bool:
        """Whether a path hint with a replacing field owns the node at
        `path`, which gives it a value whatever its type."""
        if self.hints is None or path is None:
            return False
        hint = self.hints.path_hint(path)
        return hint is not None and hint.replacing not in (None, "define")

    def _finite_at(self, type_id: str, path: tuple[str, ...] | None) -> bool:
        return self.analysis.finite(type_id) or self._replaced_at(type_id, path)

    def _build(
        self,
        type_id: str,
        depth: int,
        path: tuple[str, ...] | None,
        fresh: bool,
        derived: bool = False,
    ) -> st.SearchStrategy[Value]:
        effective = None
        if self.hints is not None and not derived:
            effective = self.hints.effective(type_id, path if fresh else None)
        if effective is not None and effective.replacing not in (None, "define"):
            return self._replacing(effective, type_id, depth, path)
        kind = self.analysis.kinds[type_id]
        if kind == HINTED:
            kind = self.analysis.base_kinds[type_id]
            if isinstance(kind, Gap):
                return st.nothing()
        elif not self.analysis.finite(type_id):
            return st.nothing()
        if isinstance(kind, Constraint):
            strategy = self._constraint(type_id, kind, depth, path)
        else:
            builder: Callable[..., st.SearchStrategy[Value]] = getattr(self, f"_t_{kind}")
            strategy = builder(type_id, depth, path)
        if effective is not None and effective.edges:
            strategy = self._edges(effective.edges, strategy)
        return strategy

    # Hints.

    def _replacing(self, effective, type_id: str, depth: int, path) -> st.SearchStrategy[Value]:
        hint = effective.owner
        match effective.replacing:
            case "value":
                return st.just(hint.fields["value"])
            case "oneOf":
                return st.sampled_from(hint.fields["oneOf"])
            case "range":
                lo, hi = hint.fields["range"]
                if isinstance(lo, int) and isinstance(hi, int):
                    base = st.integers(lo, hi).map(Int)
                else:
                    base = self._floats(float(lo), float(hi))
                return self._edges(effective.edges, base)
            case "python":
                return self._python(
                    hint,
                    path,
                    type_id,
                    lambda: self._build(type_id, depth, path, True, derived=True),
                    lambda name: self._child(type_id, depth, name),
                )
        raise TypeError(f"no strategy for the replacing field {effective.replacing!r}")

    def _python(self, hint, path, type_id, derived, child) -> st.SearchStrategy[Value]:
        from evalanche.coverage import show_path

        shown = show_path(path) if path is not None else hint.key
        context = Context(
            path=shown,
            type=None if type_id is None else self.analysis.node(type_id),
            type_id=type_id,
            derived=st.deferred(derived),
            invalid=None,
            _child=child,
        )
        strategy = self.hints.function(hint.fields["python"])(context)
        if not isinstance(strategy, st.SearchStrategy):
            raise TypeError(
                f"the Python hint `{hint.fields['python']}` at {shown or '\"\"'} returned "
                f"{strategy!r}, which is not a strategy"
            )
        return strategy.map(lambda v: clean(v, shown or '""'))

    def _child(self, type_id: str, depth: int, name: str) -> st.SearchStrategy[Value]:
        from evalanche.hints import Group, Node, Resolver
        from evalanche.signature import parse_option

        found = Resolver(self.analysis).relative(type_id, parse_option(name))
        return self._position(found, depth, name)

    def _position(self, found, depth: int, name: str) -> st.SearchStrategy[Value]:
        from evalanche.hints import Group

        if not found:
            raise KeyError(f"no child `{name}`")
        pos = found[0]
        if isinstance(pos, Group):
            return self._group(pos.options, pos.rel, depth + 1)
        return self.value(pos.type_id, depth + 1)

    def _group(
        self, options: tuple[Option, ...], rel: tuple[str, ...], depth: int
    ) -> st.SearchStrategy[Attrs]:
        """The definitions below `rel` in an option list, as an attrset
        relative to `rel`."""
        inner = tuple(
            dataclasses.replace(o, path=o.path[len(rel) :])
            for o in options
            if o.path[: len(rel)] == rel and len(o.path) > len(rel)
        )
        return self._options(inner, depth, self._at_cap(depth), None)

    def _group_hint(self, hint, derived, depth: int, path, options=(), rel=()):
        """The strategy of a replacing hint at an attrset of options."""
        match hint.replacing:
            case "value":
                return st.just(hint.fields["value"])
            case "oneOf":
                return st.sampled_from(hint.fields["oneOf"])
            case "python":
                from evalanche.hints import Group, Resolver
                from evalanche.signature import parse_option

                group = Group(tuple(options), rel, None, ())
                if path == ():
                    group = Group(self.analysis.options, (), self.analysis.freeform, ())

                def child(name: str):
                    found = Resolver(self.analysis).within(group, parse_option(name))
                    return self._position(found, depth - 1, name)

                return self._python(hint, path, None, lambda: derived, child)
        raise TypeError(f"no strategy for the replacing field {hint.replacing!r}")

    # Scalars.

    def _ints(self, lo: int, hi: int, edges: Iterable[int]) -> st.SearchStrategy[Value]:
        return self._edges((Int(e) for e in edges), st.integers(lo, hi).map(Int))

    def _floats(self, lo: float | None = None, hi: float | None = None) -> st.SearchStrategy[Value]:
        return st.floats(
            lo, hi, allow_nan=False, allow_infinity=False, allow_subnormal=False
        ).map(Float)

    def _strings(self, rule: Strings, edges: bool = True) -> st.SearchStrategy[Value]:
        if rule.pattern is not None and _compiles(rule.pattern):
            # Nix `strMatching` uses POSIX extended regex. A pattern that
            # Python `re` reads differently shows as a high rejection rate.
            base = st.from_regex(rule.pattern, fullmatch=True, alphabet=_without(rule.excluded))
        else:
            base = _text(rule.excluded)
        if rule.trailing_newline is not None:
            weight = (rule.trailing_newline.numerator, rule.trailing_newline.denominator)
            base = _weighted(weight, base.map(lambda s: s + "\n"), base)
        base = base.filter(rule.accepts)
        edge_values = (Str(e) for e in STR_EDGES if rule.accepts(e)) if edges else ()
        return self._edges(edge_values, base.map(Str))

    def _paths(self, rule: Paths) -> st.SearchStrategy[Value]:
        rule = dataclasses.replace(rule, store_dir=self.store_dir)
        candidates: list[Value] = []
        if rule.in_store is not True:
            literals = list(self.fixture.existing)
            if rule.excluded:
                # `passwdEntry` coerces a path literal to a string, which
                # copies it into the store. Both evaluators abort without a
                # catchable error when the path is missing or its name is
                # not a valid store path name, such as one with a space.
                literals = [p for p in literals if STORE_NAME.fullmatch(os.path.basename(p))]
            else:
                literals.append(self.fixture.missing)
            candidates += [PathLiteral(p) for p in literals]
            candidates += [Str(p) for p in (*self.fixture.existing, self.fixture.missing)]
        else:
            candidates += [Str(p) for p in (*self.store_paths, *self.store_subpaths)]
        if rule.absolute is not True:
            candidates += [Str(p) for p in RELATIVE_PATHS]
        kept = tuple(c for c in candidates if rule.accepts(to_python(c)))
        return st.sampled_from(kept) if kept else st.nothing()

    def _stubs(self, shell: bool) -> st.SearchStrategy[Value]:
        names = st.one_of(
            st.sampled_from(STUB_NAMES),
            st.from_regex(r"[a-z][a-z0-9]{0,7}(-[0-9]{1,2}(\.[0-9]{1,2}){0,2})?", fullmatch=True),
        )
        return st.builds(
            Stub,
            name=names,
            outputs=st.sampled_from((("out",), ("out", "bin", "dev"))),
            main_program=st.one_of(st.none(), names),
            shell_path=st.sampled_from(SHELL_PATHS) if shell else st.none(),
        )

    def _constraint(
        self, type_id: str, c: Constraint, depth: int, path=None
    ) -> st.SearchStrategy[Value]:
        rule = c.strategy
        match rule:
            case IntRange(lo, hi):
                return self._ints(lo, hi, c.edges)
            case Numbers(lo, hi, ints, floats):
                parts = [self._floats(floats.lo, floats.hi)]
                if ints is not None:
                    parts.insert(0, st.integers(ints.lo, ints.hi).map(Int))
                edges = (Int(e) if isinstance(e, int) else Float(e) for e in c.edges)
                return self._edges(edges, st.one_of(*parts))
            case Strings():
                return self._strings(rule, edges=rule.pattern is None)
            case Paths():
                return self._paths(rule)
            case NonEmptyList(element, min_size, max_size):
                sub = _sub(path, "*")
                _, size = self._adjust(type_id, path)
                if size is not None:
                    min_size, max_size = max(size[0], min_size), max(size[1], min_size)
                if self._at_cap(depth):
                    # One element at its own smallest value, and the cap
                    # rule applies again inside the element.
                    return st.lists(
                        self.value(element, depth, sub), min_size=min_size, max_size=min_size
                    ).map(lambda xs: List(tuple(xs)))
                if size is None:
                    max_size = min(max_size, self.bounds.max_size)
                sizes = st.integers(min_size, max_size)
                child = self.value(element, depth + 1, sub)
                return sizes.flatmap(
                    lambda n: st.lists(child, min_size=n, max_size=n).map(lambda xs: List(tuple(xs)))
                )
            case StubDerivation():
                return self._stubs(shell=True)
            case LuaInline():
                return self._strings(Strings()).map(
                    lambda expr: Attrs((("_type", Str("lua-inline")), ("expr", expr)))
                )
        raise TypeError(f"no strategy for {rule!r}")

    def _t_bool(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return st.booleans().map(Bool)

    _t_boolByOr = _t_bool

    def _t_int(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self._ints(INT_MIN, INT_MAX, INT_EDGES)

    def _t_float(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self._edges((Float(e) for e in FLOAT_EDGES), self._floats())

    def _t_str(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self._strings(Strings())

    _t_separatedString = _t_str

    def _t_strMatching(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        pattern = self.analysis.node(type_id)["payload"]["pattern"]
        return self._strings(Strings(pattern=pattern), edges=False)

    def _t_enum(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return st.sampled_from(enum_values(self.analysis.node(type_id)))

    def _t_path(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        payload = self.analysis.node(type_id).get("payload") or {}
        return self._paths(Paths(payload.get("absolute"), payload.get("inStore")))

    def _t_package(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        store = st.sampled_from(tuple(Str(p) for p in self.store_paths))
        return st.sampled_from((False,) * 7 + (True,)).flatmap(
            lambda pick: store if pick else self._stubs(shell=False)
        )

    # Generic data for `anything`, `attrs`, `raw` and `unspecified`.

    def _data(self, depth: int, lambdas: bool, top_attrs: bool = False) -> st.SearchStrategy[Value]:
        leaves = [
            st.just(Null()),
            st.booleans().map(Bool),
            self._t_int("", depth),
            self._t_float("", depth),
            self._strings(Strings()),
            st.sampled_from(
                tuple(PathLiteral(p) for p in self.fixture.existing)
                + tuple(Str(p) for p in self.fixture.existing)
            ),
            self._stubs(shell=False),
        ]
        if lambdas:
            leaves.append(self._data(self.bounds.max_depth, False).map(Lambda))
        attrs = self._attrs_of(lambda d: self._data(d, lambdas), depth)
        if top_attrs:
            return attrs
        if self._at_cap(depth):
            return st.one_of(*leaves)
        lists = self._list_of(lambda d: self._data(d, lambdas), depth)
        return st.one_of(*leaves, lists, attrs)

    def _t_anything(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self._data(depth, lambdas=False)

    def _t_attrs(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self._data(depth, lambdas=False, top_attrs=True)

    def _t_raw(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self._data(depth, lambdas=True)

    _t_unspecified = _t_raw

    # Containers.

    def _adjust(self, type_id: str, path) -> tuple:
        """`keys` and `size` from the hints at a container node."""
        if self.hints is None:
            return None, None
        return self.hints.adjust(type_id, path)

    def _size_strategy(self, size: tuple[int, int] | None) -> st.SearchStrategy[int]:
        return self._sizes if size is None else st.integers(size[0], size[1])

    def _list_of(
        self,
        element: Callable[[int], st.SearchStrategy],
        depth: int,
        size: tuple[int, int] | None = None,
    ):
        if self._at_cap(depth):
            if size is None or size[0] == 0:
                return st.just(List())
            child = element(depth)
            return st.lists(child, min_size=size[0], max_size=size[0]).map(
                lambda xs: List(tuple(xs))
            )
        child = element(depth + 1)
        return self._size_strategy(size).flatmap(
            lambda n: st.lists(child, min_size=n, max_size=n).map(lambda xs: List(tuple(xs)))
        )

    def _attrs_of(
        self,
        element: Callable[[int], st.SearchStrategy],
        depth: int,
        reserved: frozenset[str] = frozenset(),
        keys: tuple[str, ...] | None = None,
        size: tuple[int, int] | None = None,
    ):
        if keys is not None:
            pool = tuple(k for k in keys if k not in reserved)
            names = st.sampled_from(pool) if pool else st.nothing()
            cap = len(pool)
        else:
            names = self.names.filter(lambda n: n not in reserved) if reserved else self.names
            cap = None
        if self._at_cap(depth):
            if size is None or size[0] == 0:
                return st.just(Attrs())
            child = element(depth)
            sizes = st.just(size[0])
        else:
            child = element(depth + 1)
            sizes = self._size_strategy(size)
        if cap is not None:
            sizes = sizes.map(lambda n: min(n, cap))

        def build(n: int):
            ks = st.lists(names, min_size=n, max_size=n, unique=True)
            return ks.flatmap(
                lambda ks: st.tuples(*(child for _ in ks)).map(
                    lambda vs: Attrs(tuple(zip(ks, vs, strict=True)))
                )
            )

        return sizes.flatmap(build)

    def _element(self, type_id: str, path=None) -> Callable[[int], st.SearchStrategy]:
        return lambda d: self.value(type_id, d, path)

    def _t_listOf(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        element = self.analysis.nested(type_id, "elemType")
        sub = _sub(path, "*")
        if not self._finite_at(element, sub):
            return st.just(List())
        _, size = self._adjust(type_id, path)
        return self._list_of(self._element(element, sub), depth, size)

    def _placeholder(self, type_id: str) -> str:
        payload = self.analysis.node(type_id).get("payload") or {}
        return f"<{payload.get('placeholder') or 'name'}>"

    def _t_attrsOf(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        element = self.analysis.nested(type_id, "elemType")
        sub = _sub(path, self._placeholder(type_id))
        if not self._finite_at(element, sub):
            return st.just(Attrs())
        keys, size = self._adjust(type_id, path)
        return self._attrs_of(
            self._element(element, sub), depth, self._reserved(type_id), keys, size
        )

    _t_lazyAttrsOf = _t_attrsOf

    def _t_attrListOf(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        """A list of 0 to 4 single-key attrsets. The keys come from the
        attribute-name strategy and need not differ, since the type keeps
        every entry in order."""
        element = self.analysis.nested(type_id, "elemType")
        sub = _sub(path, "*", "<name>")
        if not self._finite_at(element, sub):
            return st.just(List())
        keys, size = self._adjust(type_id, path)
        child = self.value(element, depth + 1, sub)
        names = self.names if keys is None else st.sampled_from(keys)
        entry = st.tuples(names, child).map(lambda kv: Attrs((kv,)))
        return self._list_of(lambda d: entry, depth, size)

    def _reserved(self, type_id: str) -> frozenset[str]:
        return COERCED_NAMES if type_id in self.analysis.coerced_attrs else frozenset()

    def _t_nullOr(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        inner = self.analysis.nested(type_id, "elemType")
        if self._at_cap(depth) or not self.analysis.finite(inner):
            return st.just(Null())
        return _weighted(self.bounds.null, st.just(Null()), self.value(inner, depth, path, False))

    def _pick(self, type_id: str, candidates: Iterable[str], depth: int, path=None):
        """One of `candidates` uniformly, keeping those with a finite value
        and, at the cap, those of a lower rank."""
        kept = self._finite(candidates)
        if self._at_cap(depth):
            kept = self._lower(type_id, kept)
        return st.one_of(*(self.value(c, depth, path, False) for c in kept))

    def _t_either(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self._pick(type_id, self.analysis.branches(type_id), depth, path)

    def _t_coercedTo(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        # The coercion function is not exported, so half the values come
        # from each side.
        sides = (self.analysis.nested(type_id, e) for e in ("coercedType", "finalType"))
        return self._pick(type_id, sides, depth, path)

    def _t_unique(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        return self.value(self.analysis.nested(type_id, "elemType"), depth, path, False)

    def _t_functionTo(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        body = self.value(self.analysis.nested(type_id, "elemType"), depth, path, False)
        if self._at_cap(depth):
            return body.map(Lambda)
        switch = st.tuples(body, body).map(lambda ab: Lambda(ab[1], if_null=ab[0]))
        return _weighted((3, 4), body.map(Lambda), switch)

    def _t_submodule(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        node = self.analysis.node(type_id)
        freeform = self.analysis.nested(type_id, "freeformType")
        at_cap = self._at_cap(depth)
        child_depth = depth if at_cap else depth + 1
        keys = size = None
        if freeform is not None:
            keys, size = self._adjust(type_id, path)
            if keys is None and size is None:
                keys, size = self._adjust(freeform, None)
        options = self._options(
            self.analysis.sub_options(type_id),
            child_depth,
            at_cap,
            freeform,
            self._reserved(type_id),
            path=path,
            keys=keys,
            size=size,
        )
        if (node.get("payload") or {}).get("shorthandOnlyDefinesConfig") is False:
            # Without the shorthand an attrset is a module, so the values go
            # under `config`.
            return options.map(lambda a: Attrs((("config", a),)))
        return options

    def _t_attrTag(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        at_cap = self._at_cap(depth)
        child_depth = depth if at_cap else depth + 1
        tags = [
            o
            for o in self.analysis.sub_options(type_id)
            if self._finite_at(o.type, _sub(path, *o.path))
        ]
        if at_cap:
            lower = set(self._lower(type_id, (o.type for o in tags)))
            tags = [o for o in tags if o.type in lower]
        return st.one_of(
            *(
                self.value(o.type, child_depth, _sub(path, *o.path)).map(
                    lambda v, o=o: Attrs(((o.path[0], v),))
                )
                for o in tags
            )
        )

    def _t_deferredModule(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        if self._at_cap(depth):
            return st.just(Attrs())
        static = self._options(
            self.analysis.sub_options(type_id), depth + 1, False, None, path=path
        )
        # A deferred module is a module, so its definitions go under
        # `config` and an option named `imports` stays an option.
        return st.one_of(st.just(Attrs()), static.map(lambda a: Attrs((("config", a),))))

    def _options(
        self,
        options: tuple[Option, ...],
        depth: int,
        at_cap: bool,
        freeform: str | None,
        reserved: frozenset[str] = frozenset(),
        path: tuple[str, ...] | None = None,
        keys: tuple[str, ...] | None = None,
        size: tuple[int, int] | None = None,
    ) -> st.SearchStrategy[Attrs]:
        """Definitions for a set of options. An option with a default is left
        undefined at the weight in `Bounds.undefined`, one without is always
        defined, and a `readOnly` option never is. At the cap only options
        without a default are defined. An option whose type has no finite
        value is left undefined.

        A `define` hint changes the rule for its option. An attrset of
        options with a replacing hint, such as `services.greeter`, is drawn
        by that hint as one value."""
        groups = self.hints.groups(path, options) if self.hints is not None else []
        plan = []
        for o in options:
            if o.read_only or any(o.path[: len(rel)] == rel for rel, _ in groups):
                continue
            here = _sub(path, *o.path)
            hint = self.hints.path_hint(here) if self.hints is not None else None
            define = hint.define if hint is not None else None
            if define == "never" or not self._finite_at(o.type, here):
                continue
            if at_cap and o.has_default and define != "always":
                continue
            always = define == "always" or not o.has_default
            plan.append((o, self.value(o.type, depth, here), always))
        for rel, hint in groups:
            derived = self._group(options, rel, depth)
            strategy = self._group_hint(hint, derived, depth, _sub(path, *rel), options, rel)
            plan.append((Option(rel, "", True, False), strategy, True))
        reserved = reserved | {"_module", *(o.path[0] for o in options)}
        extras = None
        if freeform is not None and not at_cap:
            element = self.analysis.nested(freeform, "elemType")
            if self.analysis.kinds[freeform] in ("attrsOf", "lazyAttrsOf") and self.analysis.finite(
                element
            ):
                # The freeform keys sit at the same level as the options,
                # so they take the depth the options get.
                sub = _sub(path, self._placeholder(freeform))
                extras = self._attrs_of(
                    self._element(element, sub), depth - 1, reserved, keys, size
                )

        @st.composite
        def draw(draw_) -> Attrs:
            tree: dict[str, Any] = {}
            for o, strategy, always in plan:
                if not always and not draw_(self._defined):
                    continue
                value = draw_(strategy)
                if value is UNDEFINED:
                    continue
                _set_path(tree, o.path, value)
            if extras is not None:
                for name, value in draw_(extras).items:
                    tree[name] = value
            return _to_attrs(tree)

        return draw()


def _sub(path: tuple[str, ...] | None, *segments: str) -> tuple[str, ...] | None:
    return None if path is None else (*path, *segments)


def _set_path(tree: dict, path: tuple[str, ...], value: Value) -> None:
    for name in path[:-1]:
        tree = tree.setdefault(name, {})
    tree[path[-1]] = value


def _to_attrs(tree: dict) -> Attrs:
    return Attrs(
        tuple((k, _to_attrs(v) if isinstance(v, dict) else v) for k, v in tree.items())
    )


def defined_paths(config: Attrs, options: Iterable[Option]) -> list[tuple[str, ...]]:
    """The option paths that `config` defines, in schema order."""
    out = []
    for o in options:
        node: Value | None = config
        for name in o.path:
            node = node.get(name) if isinstance(node, Attrs) else None
        if node is not None:
            out.append(o.path)
    return out
