"""The built-in table of standard constrained types.

Verified at nixpkgs 2786a2a72088ecf32aea5b3ec52099e6a7cff78f on CppNix 2.36.0
and Lix 2.95.4. `VERIFIED_REV` holds the same rev, and the `constraints` flake
check fails when it differs from the `nixpkgs` rev in `flake.lock`.

Many `lib.types` carry their rule only in `check`, which the schema cannot
export. Their bounds appear in `description`, and the table reads them from
there. A schema type node gets a row only when its `name`, `functor` and
`description` all match the row. A node that carries a table name and fails
its row is a `constraint-mismatch`, and the option is left at its default.

Each row gives the parameters of a strategy and not the strategy itself. A
strategy parameter object such as `IntRange` or `Strings` also states the
rule through `accepts`, which follows the Nix `check` on plain Python values.
Python `int`, `float`, `str` and `list` stand for the Nix values, and
`PurePosixPath` stands for a path literal.

`lookup` takes one node of the exported `types` table and returns a
`Constraint`, a `Mismatch` or `None` when the node is outside the table.
"""

import math
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import PurePosixPath
from typing import Any

VERIFIED_REV = "2786a2a72088ecf32aea5b3ec52099e6a7cff78f"

CONSTRAINT_MISMATCH = "constraint-mismatch"

INT_MIN = -(2**63)
INT_MAX = 2**63 - 1
MIN_NORMAL = sys.float_info.min
STORE_DIR = "/nix/store"

# `N` in #23: an integer as `toString` prints it.
INT_RE = r"-?[0-9]+"
# `J` in #23: a number as `toJSON` prints it, such as `1e-07` or `1.0`.
JSON_NUMBER_RE = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"

PASSWD_EXCLUDED = frozenset(":\n")
PASSWD_SUFFIX = ", not containing newlines or colons"


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _is_number(x: Any) -> bool:
    return _is_int(x) or isinstance(x, float)


def _le(a: int | float, b: int | float) -> bool:
    """`a <= b` as Nix compares, where an int meets a float as a double."""
    if _is_int(a) and _is_int(b):
        return a <= b
    return float(a) <= float(b)


def _fits(x: int) -> bool:
    return INT_MIN <= x <= INT_MAX


def _printable(x: float) -> bool:
    """Whether Nix can write `x` as a float literal, which rules out
    infinities, NaN and subnormals."""
    return math.isfinite(x) and (x == 0.0 or abs(x) >= MIN_NORMAL)


# Strategy parameters. `evalanche.strategies` turns each of these into a
# Hypothesis strategy.


@dataclass(frozen=True)
class IntRange:
    """64-bit ints in `[lo, hi]`."""

    lo: int
    hi: int

    def accepts(self, x: Any) -> bool:
        return _is_int(x) and self.lo <= x <= self.hi


@dataclass(frozen=True)
class FloatRange:
    """Finite floats in `[lo, hi]` that are zero or normal, since Nix has no
    literal for a subnormal."""

    lo: float
    hi: float


@dataclass(frozen=True)
class Numbers:
    """Ints and floats drawn half and half, or floats only when `ints` is
    `None` because no int lies in range. `lo` and `hi` keep the bounds as
    the type holds them, int or float."""

    lo: int | float
    hi: int | float
    ints: IntRange | None
    floats: FloatRange

    def accepts(self, x: Any) -> bool:
        return _is_number(x) and _le(self.lo, x) and _le(x, self.hi)


@dataclass(frozen=True)
class Strings:
    """The `str` strategy, or `from_regex(pattern, fullmatch=True)` when
    `pattern` is set, filtered by the rule.

    The rule rejects any character in `excluded` and, when `blank` is set, a
    string that fully matches `blank`. `trailing_newline` is the weight of
    appending one `\\n` to a draw that is otherwise free of newlines.
    """

    pattern: str | None = None
    excluded: frozenset[str] = frozenset()
    blank: str | None = None
    trailing_newline: Fraction | None = None

    def accepts(self, x: Any) -> bool:
        if not isinstance(x, str):
            return False
        body = x
        if self.trailing_newline is not None and body.endswith("\n"):
            body = body[:-1]
        if any(c in self.excluded for c in body):
            return False
        if self.blank is not None and re.fullmatch(self.blank, x):
            return False
        # Nix `strMatching` uses POSIX extended regex, and Python `re` stands
        # in for it here.
        if self.pattern is not None and not re.fullmatch(self.pattern, x):
            return False
        return True


@dataclass(frozen=True)
class Paths:
    """Path literals and absolute strings into the fixture directory, as
    `pathWith` allows them. `absolute` and `in_store` follow its payload,
    and `excluded` holds characters the path may not contain. `store_dir`
    is the evaluator's `builtins.storeDir`, which a run reads once since
    `NIX_STORE_DIR` can move it."""

    absolute: bool | None
    in_store: bool | None
    excluded: frozenset[str] = frozenset()
    store_dir: str = STORE_DIR

    def accepts(self, x: Any) -> bool:
        if isinstance(x, PurePosixPath):
            # A path literal is always absolute and is copied into the store
            # only when coerced, so it is never in the store.
            if self.in_store is not None and not self.in_store:
                return False
            text, absolute, in_store = str(x), True, False
        elif isinstance(x, str):
            text = x
            absolute = x.startswith("/")
            in_store = x.startswith(self.store_dir.rstrip("/") + "/")
        else:
            return False
        if any(c in self.excluded for c in text):
            return False
        if self.in_store is not None and self.in_store != in_store:
            return False
        if self.absolute is not None and self.absolute != absolute:
            return False
        return True


@dataclass(frozen=True)
class NonEmptyList:
    """`listOf` with `min_size` to `max_size` elements of the type `element`.
    At the depth cap from #17 the list holds one element at that element's
    smallest value, and the cap rule applies again inside the element."""

    element: str
    min_size: int = 1
    max_size: int = 4

    def accepts(self, x: Any) -> bool:
        return isinstance(x, list) and len(x) >= self.min_size


@dataclass(frozen=True)
class StubDerivation:
    """A stub derivation from #17, with or without `shellPath`. It contains
    no store path strings."""

    shell_path: bool = True

    def accepts(self, x: Any) -> bool:
        return isinstance(x, StubDerivation) and x.shell_path


@dataclass(frozen=True)
class LuaInline:
    """`{ _type = "lua-inline"; expr = <str>; }`, the value that
    `lib.mkLuaInline` returns, with `expr` from the `str` strategy."""

    def accepts(self, x: Any) -> bool:
        return isinstance(x, dict) and x.get("_type") == "lua-inline"


Strategy = IntRange | Numbers | Strings | Paths | NonEmptyList | StubDerivation | LuaInline


@dataclass(frozen=True)
class Constraint:
    """A node matched to a row.

    `bounds` is `(lo, hi)` for a bounded row and `None` otherwise, and `hi`
    is `None` when the row has no upper bound. `edges`
    holds the edge values from #17 that the rule accepts, and `near_misses`
    holds the values invalid mode draws, which the rule rejects.
    """

    row: str
    strategy: Strategy
    bounds: tuple[int | float, int | float | None] | None = None
    edges: tuple[Any, ...] = ()
    near_misses: tuple[Any, ...] = ()

    def accepts(self, x: Any) -> bool:
        return self.strategy.accepts(x)


@dataclass(frozen=True)
class Mismatch:
    """A node that carries a table name and fails its row. The coverage entry
    holds `name`, `functor` and `description`, and `note` says which part
    failed."""

    name: str
    functor: str
    description: str | None
    note: str
    reason: str = CONSTRAINT_MISMATCH


@dataclass(frozen=True)
class Row:
    """One table entry.

    `names` lists the exported `name` values the row claims, and
    `name_prefix` claims every name with that prefix. `functor` is `None`
    when the row reads it from the node. `patterns` are full-match regexes
    on `description`, tried in order, and a row may list more than one when
    an older lib prints the description differently. A null `description`
    skips the pattern, and `build` receives `None` in place of the match.
    """

    key: str
    rule: str
    build: Callable[[dict, re.Match | None], "Constraint | str"]
    names: tuple[str, ...] = ()
    name_prefix: str | None = None
    functor: str | None = None
    patterns: tuple[str, ...] = ()
    claims_extra: Callable[[dict], bool] = field(default=lambda node: True)

    def claims(self, node: dict) -> bool:
        name = node.get("name", "")
        named = name in self.names or (
            self.name_prefix is not None and name.startswith(self.name_prefix)
        )
        return named and self.claims_extra(node)

    def match(self, node: dict) -> "Constraint | str":
        if self.functor is not None and node.get("functor") != self.functor:
            return f"functor is `{node.get('functor')}', expected `{self.functor}'"
        description = node.get("description")
        if description is None:
            return self.build(node, None)
        for pattern in self.patterns:
            m = re.fullmatch(pattern, description, re.DOTALL)
            if m:
                return self.build(node, m)
        return f"description does not match the `{self.key}' row"


# Helpers for the rows.


def _int_edges(lo: int, hi: int) -> tuple[int, ...]:
    """`lo`, `hi`, `lo+1`, `hi-1`, and `0` when in range, as in #17."""
    values = [lo, hi, lo + 1, hi - 1]
    if lo <= 0 <= hi:
        values.append(0)
    return tuple(dict.fromkeys(v for v in values if lo <= v <= hi))


def _int_near_misses(lo: int | None, hi: int | None) -> tuple[int, ...]:
    """`lo-1` and `hi+1`, skipping a neighbour that overflows 64 bits."""
    values = []
    if lo is not None and _fits(lo - 1):
        values.append(lo - 1)
    if hi is not None and _fits(hi + 1):
        values.append(hi + 1)
    return tuple(values)


def _int_constraint(row: str, lo: int, hi: int) -> Constraint:
    return Constraint(
        row=row,
        strategy=IntRange(lo, hi),
        bounds=(lo, hi),
        edges=_int_edges(lo, hi),
        near_misses=_int_near_misses(lo, hi),
    )


def _parse_int(text: str) -> int | None:
    value = int(text)
    return value if _fits(value) else None


def _parse_json_number(text: str) -> int | float | None:
    if re.search(r"[.eE]", text):
        value = float(text)
        return value if _printable(value) else None
    return _parse_int(text)


def _sized(name: str) -> int:
    return int(re.search(r"[0-9]+$", name).group())


def _sized_bounds(name: str) -> tuple[int, int]:
    bits = _sized(name)
    if name.startswith("unsigned"):
        return 0, 2**bits - 1
    return -(2 ** (bits - 1)), 2 ** (bits - 1) - 1


def _sized_description(name: str) -> str:
    lo, hi = _sized_bounds(name)
    kind = "unsigned" if name.startswith("unsigned") else "signed"
    return re.escape(
        f"{_sized(name)} bit {kind} integer; between {lo} and {hi} (both inclusive)"
    )


def _numbers(
    row: str,
    lo: int | float,
    hi: int | float,
    edges: tuple[int | float, ...],
    near_misses: tuple[int | float, ...],
    bounds: tuple[int | float, int | float | None] | None = None,
) -> Constraint:
    int_lo = max(math.ceil(lo), INT_MIN)
    int_hi = min(math.floor(hi), INT_MAX)
    ints = IntRange(int_lo, int_hi) if int_lo <= int_hi else None
    return Constraint(
        row=row,
        strategy=Numbers(lo, hi, ints, FloatRange(float(lo), float(hi))),
        bounds=bounds,
        edges=edges,
        near_misses=near_misses,
    )


def _between_edges(lo: int | float, hi: int | float) -> tuple[int | float, ...]:
    """The bounds, their inward neighbours and `0` when in range. Int bounds
    add `lo+1` and `hi-1`, and float neighbours come from `math.nextafter`."""
    values: list[int | float] = [lo, hi]
    for bound, toward in ((lo, hi), (hi, lo)):
        if _is_int(bound):
            values.append(bound + 1 if toward is hi else bound - 1)
        values.append(math.nextafter(float(bound), float(toward)))
    if _le(lo, 0) and _le(0, hi):
        values.append(0)
    rule = Numbers(lo, hi, None, FloatRange(float(lo), float(hi)))
    kept = []
    for v in values:
        if rule.accepts(v) and (_is_int(v) or _printable(v)) and v not in kept:
            kept.append(v)
    return tuple(kept)


def _between_near_misses(lo: int | float, hi: int | float) -> tuple[int | float, ...]:
    """`math.nextafter` outside each bound. When that float cannot be
    written in Nix, an int bound falls back to `lo-1` or `hi+1`."""
    values: list[int | float] = []
    for bound, away, step in ((lo, -math.inf, -1), (hi, math.inf, 1)):
        outside = math.nextafter(float(bound), away)
        if _printable(outside):
            values.append(outside)
        elif _is_int(bound) and _fits(bound + step):
            values.append(bound + step)
    return tuple(values)


# Row builders. Each returns a `Constraint`, or a note for a `Mismatch`.


def _build_ints_between(node: dict, m: re.Match | None) -> Constraint | str:
    if m is None:
        return "description is null, so the bounds are unknown"
    lo, hi = _parse_int(m.group(1)), _parse_int(m.group(2))
    if lo is None or hi is None:
        return "a bound does not fit in 64 bits"
    if lo > hi:
        return f"lower bound {lo} is above upper bound {hi}"
    return _int_constraint("ints.between", lo, hi)


def _build_sized(row: str) -> Callable[[dict, re.Match | None], Constraint | str]:
    def build(node: dict, m: re.Match | None) -> Constraint | str:
        # The row lists the description of every size, and a node matches
        # only the one for its own name.
        if m is not None and not re.fullmatch(_sized_description(node["name"]), m.group(0)):
            return f"description does not match `{node['name']}'"
        lo, hi = _sized_bounds(node["name"])
        return _int_constraint(row, lo, hi)

    return build


def _build_unsigned(node: dict, m: re.Match | None) -> Constraint:
    return Constraint(
        row="ints.unsigned",
        strategy=IntRange(0, INT_MAX),
        bounds=(0, INT_MAX),
        edges=_int_edges(0, INT_MAX),
        near_misses=(-1,),
    )


def _build_positive(node: dict, m: re.Match | None) -> Constraint:
    return Constraint(
        row="ints.positive",
        strategy=IntRange(1, INT_MAX),
        bounds=(1, INT_MAX),
        edges=_int_edges(1, INT_MAX),
        near_misses=(0,),
    )


def _build_numbers_between(node: dict, m: re.Match | None) -> Constraint | str:
    if m is None:
        return "description is null, so the bounds are unknown"
    lo, hi = _parse_json_number(m.group(1)), _parse_json_number(m.group(2))
    if lo is None or hi is None:
        return "a bound does not fit in 64 bits or is not a finite normal float"
    if not _le(lo, hi):
        return f"lower bound {lo} is above upper bound {hi}"
    return _numbers(
        "numbers.between",
        lo,
        hi,
        edges=_between_edges(lo, hi),
        near_misses=_between_near_misses(lo, hi),
        bounds=(lo, hi),
    )


def _build_numbers_nonnegative(node: dict, m: re.Match | None) -> Constraint:
    return _numbers(
        "numbers.nonnegative",
        0,
        sys.float_info.max,
        edges=(0, 0.0, 1, MIN_NORMAL),
        near_misses=(-1, -0.1),
        bounds=(0, None),
    )


def _build_numbers_positive(node: dict, m: re.Match | None) -> Constraint:
    return _numbers(
        "numbers.positive",
        MIN_NORMAL,
        sys.float_info.max,
        edges=(1, MIN_NORMAL),
        near_misses=(0, 0.0),
        bounds=(MIN_NORMAL, None),
    )


NON_EMPTY_STR = Strings(blank=r"[ \t\n]*")
SINGLE_LINE_STR = Strings(excluded=frozenset("\n\r"), trailing_newline=Fraction(1, 4))


def _build_non_empty_str(node: dict, m: re.Match | None) -> Constraint:
    return Constraint(
        row="nonEmptyStr", strategy=NON_EMPTY_STR, near_misses=("", " ", "\n")
    )


def _build_single_line_str(node: dict, m: re.Match | None) -> Constraint:
    return Constraint(
        row="singleLineStr", strategy=SINGLE_LINE_STR, near_misses=("a\nb", "a\r")
    )


def _path_phrase(absolute: bool | None, in_store: bool | None) -> str:
    """The description `pathWith` prints for its payload."""
    prefix = "" if absolute is None else ("absolute " if absolute else "relative ")
    suffix = (
        "" if in_store is None else (" in the Nix store" if in_store else " not in the Nix store")
    )
    return f"{prefix}path{suffix}"


PASSWD_NOTE = (
    "`passwdEntry` cannot check a value that is not a string or a path, since "
    "`hasInfix` fails on one with an uncatchable `cannot coerce ... to a string`"
)


def _build_passwd_entry(node: dict, m: re.Match | None) -> Constraint | str:
    """`passwdEntry T` exports no nested edge, so `T` is read from the `name`
    suffix, the `functor` and the `payload`."""
    inner = node["name"].removeprefix("passwdEntry ")
    functor = node.get("functor")
    payload = node.get("payload") or {}
    strategy: Strategy
    if inner == "str" and functor == "str":
        phrase, strategy = "string", Strings(excluded=PASSWD_EXCLUDED)
        near = ("a:b", "a\nb")
    elif inner == "nonEmptyStr" and functor == "nonEmptyStr":
        phrase = "non-empty string"
        strategy = Strings(excluded=PASSWD_EXCLUDED, blank=NON_EMPTY_STR.blank)
        near = ("a:b", "a\nb")
    elif inner == "singleLineStr" and functor == "singleLineStr":
        phrase = "(optionally newline-terminated) single-line string"
        strategy = Strings(excluded=PASSWD_EXCLUDED | SINGLE_LINE_STR.excluded)
        near = ("a:b", "a\nb")
    elif (
        inner.startswith("strMatching ")
        and functor == "strMatching"
        and isinstance(payload.get("pattern"), str)
    ):
        pattern = payload["pattern"]
        phrase = f"string matching the pattern {pattern}"
        strategy = Strings(pattern=pattern, excluded=PASSWD_EXCLUDED)
        near = ("a:b", "a\nb")
    elif inner == "path" and functor == "path":
        absolute, in_store = payload.get("absolute"), payload.get("inStore")
        if absolute not in (True, False, None) or in_store not in (True, False, None):
            return "the `path` payload is not a `pathWith` payload"
        phrase = _path_phrase(absolute, in_store)
        strategy = Paths(absolute, in_store, PASSWD_EXCLUDED)
        near = ("/a:b", "/a\nb")
    else:
        return f"inner type `{inner}' is not accepted. {PASSWD_NOTE}"
    if m is not None and m.group(1) != phrase:
        return f"description does not match the inner type `{inner}'"
    return Constraint(row="passwdEntry", strategy=strategy, near_misses=near)


def _build_non_empty_list(node: dict, m: re.Match | None) -> Constraint | str:
    element = (node.get("nested") or {}).get("elemType")
    if element is None:
        return "the node has no `elemType` edge"
    return Constraint(
        row="nonEmptyListOf", strategy=NonEmptyList(element), near_misses=([],)
    )


def _build_shell_package(node: dict, m: re.Match | None) -> Constraint:
    return Constraint(
        row="shellPackage",
        strategy=StubDerivation(shell_path=True),
        near_misses=(StubDerivation(shell_path=False),),
    )


def _build_lua_inline(node: dict, m: re.Match | None) -> Constraint:
    return Constraint(row="luaInline", strategy=LuaInline(), near_misses=("x",))


def _probe(node: dict, name: str) -> Any:
    return (node.get("probes") or {}).get(name)


SIGNED = ("signedInt8", "signedInt16", "signedInt32")
UNSIGNED = ("unsignedInt8", "unsignedInt16", "unsignedInt32")

# `port` exports exactly as `ints.u16`, so a node always matches the `ints.u*`
# row first and both rows give the same parameters.
ROWS: tuple[Row, ...] = (
    Row(
        key="ints.between",
        names=("intBetween",),
        functor="int",
        patterns=(rf"integer between ({INT_RE}) and ({INT_RE}) \(both inclusive\)",),
        rule="lo <= x <= hi",
        build=_build_ints_between,
    ),
    Row(
        key="ints.u*",
        names=UNSIGNED,
        functor="int",
        patterns=tuple(_sized_description(n) for n in UNSIGNED),
        rule="0 <= x <= 2^n-1",
        build=_build_sized("ints.u*"),
    ),
    Row(
        key="ints.s*",
        names=SIGNED,
        functor="int",
        patterns=tuple(_sized_description(n) for n in SIGNED),
        rule="-2^(n-1) <= x <= 2^(n-1)-1",
        build=_build_sized("ints.s*"),
    ),
    Row(
        key="port",
        names=("unsignedInt16",),
        functor="int",
        patterns=(_sized_description("unsignedInt16"),),
        rule="0 <= x <= 65535",
        build=_build_sized("port"),
    ),
    Row(
        key="ints.unsigned",
        names=("unsignedInt",),
        functor="int",
        patterns=(re.escape("unsigned integer, meaning >=0"),),
        rule="x >= 0",
        build=_build_unsigned,
    ),
    Row(
        key="ints.positive",
        names=("positiveInt",),
        functor="int",
        patterns=(re.escape("positive integer, meaning >0"),),
        rule="x > 0",
        build=_build_positive,
    ),
    Row(
        key="numbers.between",
        names=("numberBetween",),
        functor="either",
        patterns=(
            "integer or floating point number between "
            rf"({JSON_NUMBER_RE}) and ({JSON_NUMBER_RE}) \(both inclusive\)",
        ),
        rule="lo <= x <= hi",
        build=_build_numbers_between,
    ),
    Row(
        key="numbers.nonnegative",
        names=("numberNonnegative",),
        functor="either",
        patterns=(re.escape("nonnegative integer or floating point number, meaning >=0"),),
        rule="x >= 0",
        build=_build_numbers_nonnegative,
    ),
    Row(
        key="numbers.positive",
        names=("numberPositive",),
        functor="either",
        patterns=(re.escape("positive integer or floating point number, meaning >0"),),
        rule="x > 0",
        build=_build_numbers_positive,
    ),
    Row(
        key="nonEmptyStr",
        names=("nonEmptyStr",),
        functor="nonEmptyStr",
        patterns=(re.escape("non-empty string"),),
        rule="not a full match of `[ \\t\\n]*`",
        build=_build_non_empty_str,
    ),
    Row(
        key="singleLineStr",
        names=("singleLineStr",),
        functor="singleLineStr",
        patterns=(re.escape("(optionally newline-terminated) single-line string"),),
        rule="full match of `[^\\n\\r]*\\n?`",
        build=_build_single_line_str,
    ),
    Row(
        key="passwdEntry",
        name_prefix="passwdEntry ",
        patterns=(rf"(.*){re.escape(PASSWD_SUFFIX)}",),
        rule="the inner type's rule, and no `:` or `\\n`",
        build=_build_passwd_entry,
    ),
    Row(
        key="nonEmptyListOf",
        names=("listOf",),
        functor="listOf",
        patterns=(r"non-empty \(.*\)",),
        rule="length >= 1",
        build=_build_non_empty_list,
        claims_extra=lambda node: node.get("hasEmptyValue") is False,
    ),
    Row(
        key="shellPackage",
        names=("package",),
        functor="package",
        patterns=(re.escape("package"),),
        rule="probe `derivationWithoutShellPath` is false",
        build=_build_shell_package,
        claims_extra=lambda node: _probe(node, "derivationWithoutShellPath") is False,
    ),
    Row(
        key="luaInline",
        names=("luaInline",),
        functor="luaInline",
        patterns=(re.escape("inline lua"),),
        rule='`_type = "lua-inline"`',
        build=_build_lua_inline,
    ),
)


def lookup(node: dict) -> Constraint | Mismatch | None:
    """The row for one exported type node.

    Returns `None` when no row claims the node's `name`, the first matching
    `Constraint` otherwise, and a `Mismatch` when every claiming row fails.
    """
    claiming = [row for row in ROWS if row.claims(node)]
    if not claiming:
        return None
    notes = []
    for row in claiming:
        result = row.match(node)
        if isinstance(result, Constraint):
            return result
        notes.append(result)
    return Mismatch(
        name=node.get("name", ""),
        functor=node.get("functor", ""),
        description=node.get("description"),
        note=notes[0],
    )


# Every name in `lib.types` at the verified rev, with the members of `ints`
# and `numbers` written as `ints.<name>` and `numbers.<name>`. The flake check
# fails when lib adds or removes a name.
#
# - `row`: a type with a row in the table, or the attrset holding such types.
# - `described`: a type whose exported metadata describes it fully.
# - `constructor`: a function or a type built from nested types.
# - `opaque`: a type whose `check` reads `_type` or other data the schema
#   does not export, reported as `opaque-type`.
# - `helper`: a function or value in `lib.types` that is not an option type.
LIB_TYPES: dict[str, str] = {
    "addCheck": "constructor",
    "anything": "described",
    "attrListOf": "constructor",
    "attrListWith": "constructor",
    "attrTag": "constructor",
    "attrs": "described",
    "attrsOf": "constructor",
    "attrsWith": "constructor",
    "bool": "described",
    "boolByOr": "described",
    "coercedTo": "constructor",
    "commas": "described",
    "defaultFunctor": "helper",
    "defaultTypeMerge": "helper",
    "deferredModule": "constructor",
    "deferredModuleWith": "constructor",
    "either": "constructor",
    "enum": "constructor",
    "envVar": "described",
    "externalPath": "described",
    "fileset": "opaque",
    "float": "described",
    "functionTo": "constructor",
    "int": "described",
    "ints": "row",
    "ints.between": "row",
    "ints.positive": "row",
    "ints.s16": "row",
    "ints.s32": "row",
    "ints.s8": "row",
    "ints.u16": "row",
    "ints.u32": "row",
    "ints.u8": "row",
    "ints.unsigned": "row",
    "isOptionType": "helper",
    "isType": "helper",
    "json": "described",
    "lazyAttrsOf": "constructor",
    "lines": "described",
    "listOf": "constructor",
    "loaOf": "constructor",
    "luaInline": "row",
    "mergeTypes": "helper",
    "mkOptionType": "helper",
    "noCheckForDocsModule": "helper",
    "nonEmptyListOf": "row",
    "nonEmptyStr": "row",
    "nullOr": "constructor",
    "number": "described",
    "numbers": "row",
    "numbers.between": "row",
    "numbers.nonnegative": "row",
    "numbers.positive": "row",
    "oneOf": "constructor",
    "optionDeclaration": "opaque",
    "optionDescriptionPhrase": "helper",
    "optionType": "opaque",
    "package": "described",
    "passwdEntry": "row",
    "path": "described",
    "pathInStore": "described",
    "pathWith": "constructor",
    "pkgs": "opaque",
    "port": "row",
    "raw": "described",
    "separatedString": "constructor",
    "serializableValueWith": "constructor",
    "setType": "helper",
    "shellPackage": "row",
    "singleLineStr": "row",
    "str": "described",
    "strMatching": "constructor",
    "submodule": "constructor",
    "submoduleWith": "constructor",
    "toml": "described",
    "types": "helper",
    "uniq": "constructor",
    "unique": "constructor",
    "unspecified": "described",
}
