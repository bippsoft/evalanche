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

**Invalid mode** follows #17, #18, #19 and #23. With a rate above 0, each
slot draws a near miss at that rate. A slot is a position the module system
checks on its own and names in a rejection, which is an option, a list or
attrset element, a freeform value or an `attrTag` tag value. A near miss is
a value the whole type of the slot refuses, such as a table row's near
miss, a wrong scalar kind, `null` without `nullOr`, a second `attrTag` key
or, at an option merged by equality, two conflicting definitions under
`mkMerge`. It is wrapped in a `NearMiss` node that prints as its value. No
near miss is drawn below `either`, `coercedTo`, `functionTo` or
`deferredModule`, since an earlier branch, the coercion, an uncalled
function or a module nobody evaluates there can accept a value the inner
type refuses. Those subtrees and the Python hint API come from a second
generator at rate 0. Shrinking moves a slot toward its valid value.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fractions import Fraction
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
    MkMerge,
    NearMiss,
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
# Non-edge integers come from `[-INT_WINDOW, INT_WINDOW]` at the weight in
# `Bounds.window`, clipped to the type's bounds. The fuzz loop's buffer
# source ignores the integer weights of `st.integers`, so a wide range is
# uniform over its bits and almost never small without the window.
INT_WINDOW = 256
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

# Values of the wrong kind that invalid mode offers every slot. A slot keeps
# those its type refuses, which gives a wrong scalar kind and `null` without
# `nullOr`.
WRONG_KINDS = (Null(), Bool(False), Int(1), Float(1.5), Str("x"))
# Strings offered to `strMatching`. Nix matches with POSIX extended regex,
# which Python `re` does not follow, so a run keeps only the strings that
# `builtins.match` refuses, from `confirm_pattern_misses`.
PATTERN_MISSES = ("", "x", " ", "0", "-", "a b", "\U0001f980")
# A string no `enum` holds.
NOT_IN_ENUM = "evalanche-not-in-enum"
# Kinds merged with `mergeEqualOption`, where two different definitions
# conflict.
EQUALITY_MERGED = frozenset(("bool", "int", "float", "str", "enum", "strMatching"))


@dataclass(frozen=True)
class Bounds:
    """Sizes and depth from #17, which a run can override. `undefined` is
    the weight of leaving an option with a default undefined, `edge` the
    weight of drawing an edge value, and `window` the weight of drawing a
    non-edge integer near zero, as `(numerator, denominator)`."""

    max_size: int = 4
    max_depth: int = 4
    undefined: tuple[int, int] = (1, 3)
    edge: tuple[int, int] = (1, 4)
    null: tuple[int, int] = (1, 4)
    window: tuple[int, int] = (1, 2)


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


def patterns(analysis: Analysis) -> list[str]:
    """The distinct `strMatching` patterns of a schema, in id order."""
    out = []
    for type_id in sorted(analysis.types):
        if analysis.base_kinds[type_id] == "strMatching":
            out.append(analysis.node(type_id)["payload"]["pattern"])
    return list(dict.fromkeys(out))


def confirm_pattern_misses(
    evaluator: Evaluator, pattern_list: Iterable[str]
) -> dict[str, frozenset[str]]:
    """For each pattern, the `PATTERN_MISSES` that `builtins.match` refuses.
    Each pattern is evaluated once and alone, so a pattern Nix cannot
    compile only loses its own near misses."""
    from evalanche.values import string

    candidates = " ".join(string(s) for s in PATTERN_MISSES)
    out = {}
    for pattern in pattern_list:
        result = harness.evaluate(
            harness.Evaluation(
                evaluator,
                harness.Expression(
                    f"map (s: builtins.match {string(pattern)} s == null) [ {candidates} ]"
                ),
                limits=harness.Limits(timeout=60, heap=None),
                json=True,
            )
        )
        refused = json.loads(result.stdout) if result.exit_code == 0 else []
        out[pattern] = frozenset(s for s, r in zip(PATTERN_MISSES, refused) if r)
    return out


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
        invalid: float = 0.0,
        pattern_misses: dict[str, frozenset[str]] | None = None,
    ):
        self.hints = hints
        replaced = hints.replaced_types() if hints is not None else frozenset()
        self.analysis = analysis or Analysis(schema, replaced)
        self.fixture = fixture
        self.store_dir = store_dir
        self.bounds = bounds
        self._cache: dict[tuple, st.SearchStrategy[Value]] = {}
        # The `PATTERN_MISSES` that Nix refuses, per `strMatching` pattern.
        # Without it Python `re` stands in, which only unit tests rely on.
        self.pattern_misses = pattern_misses
        existing_store_paths = tuple(existing_store_paths)
        # The invalid-mode rate as a fraction, and the generator at rate 0
        # for the subtrees where no near miss is drawn.
        self.invalid = Fraction(invalid).limit_denominator(1000)
        if not 0 <= self.invalid <= 1:
            raise ValueError(f"the invalid-mode rate {invalid} is not between 0 and 1")
        self.plain: Generator = self
        if self.invalid:
            self.plain = Generator(
                schema,
                fixture,
                store_dir=store_dir,
                existing_store_paths=existing_store_paths,
                bounds=bounds,
                analysis=self.analysis,
                hints=hints,
                pattern_misses=pattern_misses,
            )
        self._near_values: dict[str, tuple[Value, ...]] = {}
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
                plain = self.plain
                return self._python(
                    hint,
                    path,
                    type_id,
                    lambda: plain._build(type_id, depth, path, True, derived=True),
                    lambda name: plain._child(type_id, depth, name),
                    self._invalid_api(self._near(type_id, depth, path, use_hints=False)),
                )
        raise TypeError(f"no strategy for the replacing field {effective.replacing!r}")

    def _invalid_api(self, near: st.SearchStrategy | None) -> st.SearchStrategy | None:
        """`ctx.invalid`: None at rate 0, and otherwise the near misses of
        the node, which may be none."""
        if not self.invalid:
            return None
        return near if near is not None else st.nothing()

    def _python(self, hint, path, type_id, derived, child, invalid) -> st.SearchStrategy[Value]:
        from evalanche.coverage import show_path

        shown = show_path(path) if path is not None else hint.key
        context = Context(
            path=shown,
            type=None if type_id is None else self.analysis.node(type_id),
            type_id=type_id,
            derived=st.deferred(derived),
            invalid=invalid,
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
                plain = self.plain

                def child(name: str):
                    found = Resolver(self.analysis).within(group, parse_option(name))
                    return plain._position(found, depth - 1, name)

                invalid = self._invalid_api(self._group_near(group, depth))
                return self._python(hint, path, None, lambda: derived, child, invalid)
        raise TypeError(f"no strategy for the replacing field {hint.replacing!r}")

    # Invalid mode.

    def _slot(
        self, type_id: str, depth: int, path: tuple[str, ...] | None = None, option: bool = False
    ) -> st.SearchStrategy[Value]:
        """The value of a slot, a near miss at the invalid-mode rate. An
        option slot also offers conflicting definitions."""
        base = self.value(type_id, depth, path)
        if not self.invalid:
            return base
        near = self._near(type_id, depth, path, option=option)
        if near is None:
            return base
        num, den = self.invalid.numerator, self.invalid.denominator
        # The valid value is the simplest choice, so shrinking keeps a near
        # miss only where the failure needs it.
        return st.integers(0, den - 1).flatmap(lambda i: near if i >= den - num else base)

    def _near(
        self,
        type_id: str,
        depth: int,
        path: tuple[str, ...] | None,
        option: bool = False,
        use_hints: bool = True,
    ) -> st.SearchStrategy[Value] | None:
        """The near misses of a slot, marked, or None when it has none.

        A `range` hint draws `lo-1` and `hi+1`. A node that a `value`,
        `oneOf` or `python` hint owns draws none (#19), and `use_hints`
        False reads the type alone, for `ctx.invalid`.
        """
        if self.hints is None or not self.hints.tracks(path):
            path = None
        effective = self.hints.effective(type_id, path) if self.hints is not None else None
        parts: list[st.SearchStrategy[Value]] = []
        if use_hints and effective is not None and effective.replacing not in (None, "define"):
            if effective.replacing != "range":
                return None
            values = range_near_misses(*effective.owner.fields["range"])
            if values:
                parts.append(st.sampled_from(values))
        else:
            values = self.near_values(type_id)
            if values:
                parts.append(st.sampled_from(values))
            second = self._second_tag(type_id, depth)
            if second is not None:
                parts.append(second)
            if option:
                conflict = self._conflict(type_id, depth)
                if conflict is not None:
                    parts.append(conflict)
        if not parts:
            return None
        return st.one_of(*parts).map(lambda v: NearMiss(v, type_id))

    def _group_near(self, group, depth: int) -> st.SearchStrategy[Attrs] | None:
        """At an attrset of options, an attrset that defines one of the
        options at a near miss."""
        parts = []
        for o in group.options:
            if o.read_only or o.path[: len(group.rel)] != group.rel:
                continue
            rel = o.path[len(group.rel) :]
            if not rel:
                continue
            near = self._near(o.type, depth, None, option=True)
            if near is not None:
                parts.append(near.map(lambda v, rel=rel: _to_attrs(_nested(rel, v))))
        return st.one_of(*parts) if parts else None

    def near_values(self, type_id: str) -> tuple[Value, ...]:
        """The fixed near misses of a node: its own candidates and the
        wrong kinds, kept where the whole type refuses them."""
        if type_id not in self._near_values:
            candidates = [*self._near_candidates(type_id, frozenset()), *WRONG_KINDS]
            kept = [v for v in candidates if self.rejects(type_id, v)]
            self._near_values[type_id] = tuple(dict.fromkeys(kept))
        return self._near_values[type_id]

    def _near_candidates(self, type_id: str, seen: frozenset[str]) -> list[Value]:
        if type_id in seen:
            return []
        seen = seen | {type_id}
        kind = self.analysis.kinds[type_id]
        if isinstance(kind, Constraint):
            return [_near_value(x) for x in kind.near_misses]
        nested = lambda edge: self._near_candidates(self.analysis.nested(type_id, edge), seen)  # noqa: E731
        match kind:
            case "strMatching":
                return [Str(x) for x in PATTERN_MISSES]
            case "enum":
                return [Str(NOT_IN_ENUM)]
            case "path":
                return [
                    Str(RELATIVE_PATHS[0]),
                    Str(self.fixture.existing[0]),
                    Str(self.store_paths[-1]),
                ]
            case "nullOr" | "unique":
                return nested("elemType")
            case "either":
                return [v for b in self.analysis.branches(type_id) for v in self._near_candidates(b, seen)]
            case "coercedTo":
                return nested("coercedType") + nested("finalType")
        return []

    def rejects(self, type_id: str, v: Value) -> bool:
        """Whether the type's `check` refuses `v` for certain. Unknown and
        hinted types refuse nothing, so they get no near miss."""
        if isinstance(v, NearMiss):
            v = v.value
        if not isinstance(v, (Null, Bool, Int, Float, Str, PathLiteral, List, Attrs, Lambda, Stub)):
            return False
        kind = self.analysis.kinds[type_id]
        if isinstance(kind, Gap) or kind == HINTED:
            return False
        if isinstance(kind, Constraint):
            return self._constraint_rejects(kind, v)
        scalar = isinstance(v, (Null, Bool, Int, Float, List))
        match kind:
            case "bool" | "boolByOr":
                return not isinstance(v, Bool)
            case "int":
                return not isinstance(v, Int)
            case "float":
                return not isinstance(v, Float)
            case "str" | "separatedString":
                return not isinstance(v, Str)
            case "strMatching":
                if not isinstance(v, Str):
                    return True
                pattern = self.analysis.node(type_id)["payload"]["pattern"]
                if self.pattern_misses is not None:
                    return v.value in self.pattern_misses.get(pattern, frozenset())
                return _compiles(pattern) and re.fullmatch(pattern, v.value) is None
            case "enum":
                if not isinstance(v, (Null, Bool, Int, Float, Str)):
                    return True
                return to_python(v) not in [to_python(e) for e in enum_values(self.analysis.node(type_id))]
            case "path":
                if isinstance(v, (Str, PathLiteral)):
                    payload = self.analysis.node(type_id).get("payload") or {}
                    rule = Paths(payload.get("absolute"), payload.get("inStore"), store_dir=self.store_dir)
                    return not rule.accepts(to_python(v))
                return scalar
            case "package":
                if isinstance(v, Str):
                    return not v.value.startswith(self.store_dir.rstrip("/") + "/")
                return scalar or isinstance(v, Lambda)
            case "listOf" | "attrListOf":
                return not isinstance(v, List)
            case "attrsOf" | "lazyAttrsOf" | "attrs":
                return not isinstance(v, (Attrs, Stub))
            case "submodule" | "deferredModule":
                if isinstance(v, Str):
                    return not v.value.startswith("/")
                return scalar
            case "attrTag":
                if not isinstance(v, Attrs):
                    return True
                tags = {o.path[0] for o in self.analysis.sub_options(type_id)}
                return len(v.items) != 1 or v.items[0][0] not in tags
            case "functionTo":
                return not isinstance(v, Lambda)
            case "nullOr":
                return not isinstance(v, Null) and self.rejects(
                    self.analysis.nested(type_id, "elemType"), v
                )
            case "unique":
                return self.rejects(self.analysis.nested(type_id, "elemType"), v)
            case "either":
                return all(self.rejects(b, v) for b in self.analysis.branches(type_id))
            case "coercedTo":
                return all(
                    self.rejects(self.analysis.nested(type_id, e), v)
                    for e in ("coercedType", "finalType")
                )
        return False

    def _constraint_rejects(self, c: Constraint, v: Value) -> bool:
        rule = c.strategy
        plain = isinstance(v, (Null, Bool, Int, Float, Str, PathLiteral, List, Lambda))
        match rule:
            case StubDerivation():
                return plain or (isinstance(v, Stub) and v.shell_path is None)
            case LuaInline():
                if isinstance(v, Attrs):
                    return v.get("_type") != Str("lua-inline")
                return plain or isinstance(v, Stub)
            case Paths():
                if isinstance(v, (Str, PathLiteral)):
                    rule = dataclasses.replace(rule, store_dir=self.store_dir)
                    return not rule.accepts(to_python(v))
                return plain
        if isinstance(v, Stub):
            return True
        return not c.accepts(to_python(v))

    def _second_tag(self, type_id: str, depth: int) -> st.SearchStrategy[Value] | None:
        """An `attrTag` value with two tags, below the depth cap."""
        if self.analysis.kinds[type_id] != "attrTag" or self._at_cap(depth):
            return None
        tags = [o for o in self.analysis.sub_options(type_id) if self.analysis.finite(o.type)]
        if len(tags) < 2:
            return None
        plain = self.plain

        def values(pair):
            return st.tuples(*(plain.value(o.type, depth + 1) for o in pair)).map(
                lambda vs: Attrs(tuple((o.path[0], v) for o, v in zip(pair, vs, strict=True)))
            )

        return st.lists(st.sampled_from(tags), min_size=2, max_size=2, unique=True).flatmap(values)

    def _conflict(self, type_id: str, depth: int) -> st.SearchStrategy[Value] | None:
        """Two different definitions under `mkMerge`, for an option whose
        type merges by equality (#18)."""
        kind = self.analysis.kinds[type_id]
        if isinstance(kind, Constraint):
            if not isinstance(kind.strategy, IntRange) or kind.strategy.lo == kind.strategy.hi:
                return None
        elif kind not in EQUALITY_MERGED:
            return None
        elif kind == "enum" and len(enum_values(self.analysis.node(type_id))) < 2:
            return None
        base = self.plain.value(type_id, depth)
        return st.lists(base, min_size=2, max_size=2, unique=True).map(
            lambda xs: MkMerge(tuple(xs))
        )

    # Scalars.

    def _ints(self, lo: int, hi: int, edges: Iterable[int]) -> st.SearchStrategy[Value]:
        base = st.integers(lo, hi)
        near_lo, near_hi = max(lo, -INT_WINDOW), min(hi, INT_WINDOW)
        if near_lo <= near_hi and (near_lo, near_hi) != (lo, hi):
            base = _weighted(self.bounds.window, st.integers(near_lo, near_hi), base)
        return self._edges((Int(e) for e in edges), base.map(Int))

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
            # Coercing a path literal to a string copies it into the store,
            # which both evaluators abort on without a catchable error when
            # the path is missing or its name is not a valid store path
            # name. Those two are drawn as strings only.
            candidates += [PathLiteral(p) for p in self.fixture.copyable]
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
                        self._slot(element, depth, sub), min_size=min_size, max_size=min_size
                    ).map(lambda xs: List(tuple(xs)))
                if size is None:
                    max_size = min(max_size, self.bounds.max_size)
                sizes = st.integers(min_size, max_size)
                child = self._slot(element, depth + 1, sub)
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

    @property
    def package_store_paths(self) -> tuple[str, ...]:
        """The existing store paths that `package` options draw. An
        evaluation passes them to `builtins.storePath`, so the private
        stores must hold them."""
        if not any(kind == "package" for kind in self.analysis.kinds.values()):
            return ()
        return self.store_paths[:-1]

    def _t_package(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        # `types.package` turns a store path string into a derivation with
        # `builtins.storePath`, which a writable store substitutes when the
        # path is missing. Only store paths that exist are drawn.
        existing = self.store_paths[:-1]
        if not existing:
            return self._stubs(shell=False)
        store = st.sampled_from(tuple(Str(p) for p in existing))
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
                tuple(PathLiteral(p) for p in self.fixture.copyable)
                + tuple(Str(p) for p in (*self.fixture.existing, self.fixture.missing))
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
        return lambda d: self._slot(type_id, d, path)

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
        return st.one_of(*(self.plain.value(c, depth, path, False) for c in kept))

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
        body = self.plain.value(self.analysis.nested(type_id, "elemType"), depth, path, False)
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
                self._slot(o.type, child_depth, _sub(path, *o.path)).map(
                    lambda v, o=o: Attrs(((o.path[0], v),))
                )
                for o in tags
            )
        )

    def _t_deferredModule(self, type_id: str, depth: int, path=None) -> st.SearchStrategy[Value]:
        if self._at_cap(depth):
            return st.just(Attrs())
        static = self.plain._options(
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
            plan.append((o, self._slot(o.type, depth, here, option=True), always))
        for rel, hint in groups:
            derived = self.plain._group(options, rel, depth)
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


def range_near_misses(lo: int | float, hi: int | float) -> tuple[Value, ...]:
    """`lo-1` and `hi+1` for a `range` hint, or the next float outside each
    bound, skipping one that does not fit or cannot be written."""
    out: list[Value] = []
    if isinstance(lo, int) and isinstance(hi, int):
        out += [Int(x) for x in (lo - 1, hi + 1) if INT_MIN <= x <= INT_MAX]
    else:
        for x in (math.nextafter(float(lo), -math.inf), math.nextafter(float(hi), math.inf)):
            if math.isfinite(x) and (x == 0.0 or abs(x) >= MIN_NORMAL):
                out.append(Float(x))
    return tuple(out)


def _near_value(x: Any) -> Value:
    """A value tree for a near miss of the built-in table."""
    if isinstance(x, StubDerivation):
        return Stub(STUB_NAMES[0], shell_path=SHELL_PATHS[0] if x.shell_path else None)
    return from_python(x)


def _nested(path: tuple[str, ...], value: Value) -> dict:
    tree: dict[str, Any] = {}
    _set_path(tree, path, value)
    return tree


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
