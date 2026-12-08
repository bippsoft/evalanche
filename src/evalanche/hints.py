"""Hints, following #19.

A hint set is the merge of the target's `hints` attrset and each
`--hints FILE`, in that order, and a later source wins per key. `hints.nix`
reads each source into tagged JSON, and this module parses it, resolves
every key against the exported schema, runs the load checks, and hands the
generator a `HintTable`.

- **Keys**: a path key is an option path with the schema placeholders, as
  the coverage list prints it, and `""` is the root. A type key is a type
  `name` or a schema id. A path hint beats an id hint, and an id hint beats
  a `name` hint.
- **Fields**: `value`, `oneOf`, `range`, `python` and `define = "never"`
  replace the derived strategy for a node and everything below it. `edges`,
  `keys`, `size` and `define = "always"` adjust it. `orderIndependent`
  marks a custom type for `merge.permute`.
- **Load checks**: every check raises `targets.TargetError`, which exits
  `2` before the baseline.
- **Expect entries** turn a matching `eval-error` into `expected-error`.
"""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from evalanche import coverage, harness, targets
from evalanche.constraints import Constraint, NonEmptyList
from evalanche.evaluators import Evaluator
from evalanche.harness import RawResult
from evalanche.signature import Placeholders, Signer, option_frame, parse_option
from evalanche.strategies import UNKNOWN_TYPE, Analysis, Gap, Option
from evalanche.values import (
    Attrs,
    Bool,
    Float,
    HintRef,
    Int,
    List,
    NixText,
    Null,
    PathLiteral,
    Str,
    Value,
    has_text,
    to_nix,
)

HINTS_NIX = Path(__file__).resolve().parent / "hints.nix"

TARGET = "target"
TARGET_BASE = "target.hints"

VALUE = "value"
ONE_OF = "oneOf"
RANGE = "range"
PYTHON = "python"
DEFINE = "define"
EDGES = "edges"
KEYS = "keys"
SIZE = "size"
ORDER_INDEPENDENT = "orderIndependent"

FIELDS = (VALUE, ONE_OF, RANGE, PYTHON, DEFINE, EDGES, KEYS, SIZE, ORDER_INDEPENDENT)
NEVER = "never"
ALWAYS = "always"

EXPECT_FIELDS = ("message", "option", "at")

# Kinds whose node holds a key pool or a size.
ATTRS_KINDS = ("attrsOf", "lazyAttrsOf")
LIST_KINDS = ("listOf", "attrListOf")
TRANSPARENT = ("either", "coercedTo", "nullOr", "unique", "functionTo")

NEAREST_LIMIT = 20000


class HintError(targets.TargetError):
    """A hint set that fails a load check."""


# Parsed hints.


@dataclass(frozen=True)
class Hint:
    """One hint as its source wrote it. `fields` holds parsed values:
    value trees for `value`, `oneOf` and `edges`, and plain data for the
    rest."""

    kind: str  # "path" or "type"
    key: str
    source: str
    fields: dict[str, Any]

    @property
    def replacing(self) -> str | None:
        """The replacing field, or None."""
        for name in (VALUE, ONE_OF, RANGE, PYTHON):
            if name in self.fields:
                return name
        if self.fields.get(DEFINE) == NEVER:
            return DEFINE
        return None

    @property
    def define(self) -> str | None:
        return self.fields.get(DEFINE)

    @property
    def edges(self) -> tuple[Value, ...]:
        return self.fields.get(EDGES, ())

    @property
    def order_independent(self) -> bool:
        return bool(self.fields.get(ORDER_INDEPENDENT, False))

    def name(self) -> str:
        shown = self.key if self.key else '""'
        return f"{self.kind} hint `{shown}` from {self.source}"

    def field_list(self) -> list[str]:
        out = []
        for name in FIELDS:
            if name not in self.fields:
                continue
            value = self.fields[name]
            if name in (PYTHON, DEFINE):
                out.append(f"{name} {value}")
            elif name == ORDER_INDEPENDENT:
                out.append(f"{name} {'true' if value else 'false'}")
            else:
                out.append(name)
        return out


@dataclass(frozen=True)
class Expect:
    """One `expect` entry. `message` is a full regex over the normalised
    message, `option` a path in placeholder form, and `at` a file relative
    to the target root."""

    message: str
    option: str | None
    at: str | None
    source: str
    pattern: re.Pattern = field(compare=False)

    def label(self) -> str:
        parts = [f"message `{self.message}`"]
        if self.option is not None:
            parts.append(f"option {self.option}")
        if self.at is not None:
            parts.append(f"at {self.at}")
        return ", ".join(parts)

    def matches(self, message: str | None, option: str | None, at: str | None) -> bool:
        if message is None or self.pattern.fullmatch(message) is None:
            return False
        if self.option is not None and option != self.option:
            return False
        return self.at is None or at == self.at


@dataclass(frozen=True)
class Source:
    """One source of hints. `base` is the Nix expression that a hint
    reference indexes into."""

    label: str
    base: str
    path: str | None
    data: dict


@dataclass
class HintSet:
    """The merged hints of a target, its `--hints` files and its Python
    file."""

    sources: list[Source]
    paths: dict[str, Hint]
    types: dict[str, Hint]
    expect: list[Expect]
    python: str | None
    python_source: str | None
    canonical: dict

    @property
    def empty(self) -> bool:
        return not (self.paths or self.types or self.expect)

    @property
    def digest(self) -> str:
        """sha256 over the canonical declarative hints and the Python file
        bytes."""
        h = hashlib.sha256(json.dumps(self.canonical, sort_keys=True, separators=(",", ":")).encode())
        if self.python is not None:
            h.update(b"\0")
            h.update(Path(self.python).read_bytes())
        return h.hexdigest()

    def source_labels(self) -> list[str]:
        return [s.label for s in self.sources]

    def entries(self) -> list[dict]:
        """Each hint in effect with its key, kind, fields and source."""
        out = []
        for hint in (*self.paths.values(), *self.types.values()):
            out.append(
                {
                    "key": hint.key,
                    "kind": hint.kind,
                    "fields": hint.field_list(),
                    "source": hint.source,
                }
            )
        for entry in self.expect:
            out.append(
                {"key": entry.label(), "kind": "expect", "fields": [], "source": entry.source}
            )
        return out


# Reading sources.


def walker() -> str:
    return f"(import {targets.nix_path(HINTS_NIX)})"


def file_base(path: str) -> str:
    return f"(import {targets.nix_path(Path(path))})"


def read(
    evaluator: Evaluator,
    loaded: targets.LoadedTarget,
    files: Sequence[str],
    no_hints: bool,
    options: tuple[tuple[str, str], ...] = (),
) -> HintSet:
    """Read and merge the target's hints and each `--hints` file."""
    paths = []
    for file in files:
        path = Path(file).expanduser()
        if not path.is_file():
            raise HintError(f"hints file `{file}` does not exist")
        paths.append(harness.real_path(path.resolve()))
    label = f"target `{loaded.name}`"
    target_part = "null" if no_hints else (
        f"{walker()}.read {targets.nix_string(label)} {loaded.locked.expression}.hints"
    )
    file_parts = " ".join(
        f"({walker()}.read {targets.nix_string(f'`{file}`')} {file_base(path)})"
        for file, path in zip(files, paths, strict=True)
    )
    expression = f"{{ target = {target_part}; files = [ {file_parts} ]; }}"
    result = harness.evaluate(
        harness.Evaluation(
            evaluator,
            harness.Expression(expression),
            limits=harness.Limits(timeout=None, heap=None),
            store=loaded.store_option(),
            options=options,
            json=True,
        )
    )
    if result.exit_code != 0:
        raise HintError(f"reading hints failed\n{targets.failure_message(result)}")
    data = json.loads(result.stdout)
    sources = []
    if data["target"] is not None:
        sources.append(Source(TARGET, TARGET_BASE, None, data["target"]))
    for file, path, walked in zip(files, paths, data["files"], strict=True):
        sources.append(Source(file, file_base(path), path, walked))
    return merge(sources)


def merge(sources: Sequence[Source]) -> HintSet:
    """Merge sources per key in order. The later source wins a key, `expect`
    entries add up, and the last `python` file wins."""
    paths: dict[str, Hint] = {}
    types: dict[str, Hint] = {}
    expect: list[Expect] = []
    python = python_source = None
    canonical: dict[str, Any] = {"options": {}, "types": {}, "expect": []}
    used = []
    for source in sources:
        data = source.data
        touched = False
        for table, out, kind in (("options", paths, "path"), ("types", types, "type")):
            for key, fields in data[table].items():
                out[key] = parse_hint(kind, key, fields, source, (table, key))
                canonical[table][key] = fields
                touched = True
        for i, entry in enumerate(data["expect"]):
            expect.append(parse_expect(entry, source, i))
            canonical["expect"].append(entry)
            touched = True
        if data["python"] is not None:
            python, python_source = data["python"], source.label
            touched = True
        if touched:
            used.append(source)
    return HintSet(
        sources=used,
        paths=paths,
        types=types,
        expect=expect,
        python=python,
        python_source=python_source,
        canonical=canonical,
    )


def to_value(node: dict, base: str, index: tuple[str | int, ...]) -> Value:
    """A value tree for one walked node."""
    t, v = node["t"], node["v"]
    match t:
        case "null":
            return Null()
        case "bool":
            return Bool(v)
        case "int":
            return Int(v)
        case "float":
            return Float(v)
        case "string":
            return Str(v)
        case "path":
            return PathLiteral(v)
        case "list":
            return List(tuple(to_value(x, base, (*index, i)) for i, x in enumerate(v)))
        case "attrs":
            return Attrs(tuple((k, to_value(x, base, (*index, k))) for k, x in v.items()))
        case "nix":
            return NixText(v)
        case "ref":
            return HintRef(base, index)
    raise ValueError(f"unknown walked node {t!r}")


def plain(node: dict) -> Any:
    """Plain data for a walked node, or a `_Opaque` marker for a path, a
    reference or Nix text."""
    t, v = node["t"], node["v"]
    if t == "list":
        return [plain(x) for x in v]
    if t == "attrs":
        return {k: plain(x) for k, x in v.items()}
    if t in ("path", "ref", "nix"):
        return _Opaque(t)
    return v


@dataclass(frozen=True)
class _Opaque:
    tag: str


def _number(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


def parse_hint(kind: str, key: str, fields: dict, source: Source, index: tuple) -> Hint:
    shown = f"{kind} hint `{key or '\"\"'}` from {source.label}"

    def bad(message: str) -> HintError:
        return HintError(f"{shown}: {message}")

    if not fields:
        raise bad("holds no field")
    unknown = [n for n in fields if n not in FIELDS]
    if unknown:
        raise bad(
            f"unknown field `{unknown[0]}`, expected one of "
            + ", ".join(f"`{n}`" for n in FIELDS)
        )
    out: dict[str, Any] = {}
    for name, node in fields.items():
        here = (*index, name)
        if name == VALUE:
            out[name] = to_value(node, source.base, here)
            continue
        if name in (ONE_OF, EDGES):
            if node["t"] != "list" or not node["v"]:
                raise bad(f"`{name}` must be a non-empty list")
            out[name] = tuple(
                to_value(x, source.base, (*here, i)) for i, x in enumerate(node["v"])
            )
            continue
        value = plain(node)
        match name:
            case "range":
                if not (
                    isinstance(value, list) and len(value) == 2 and all(map(_number, value))
                ):
                    raise bad("`range` must be a list `[ lo hi ]` of two numbers")
                if value[0] > value[1]:
                    raise bad(f"`range` has lo {value[0]} above hi {value[1]}")
                out[name] = (value[0], value[1])
            case "python":
                if not isinstance(value, str) or not value.isidentifier():
                    raise bad("`python` must be the name of a function in the Python file")
                out[name] = value
            case "define":
                if value not in (NEVER, ALWAYS):
                    raise bad('`define` must be "never" or "always"')
                out[name] = value
            case "keys":
                if not (
                    isinstance(value, list) and value and all(isinstance(k, str) for k in value)
                ):
                    raise bad("`keys` must be a non-empty list of strings")
                if len(set(value)) != len(value):
                    raise bad("`keys` lists a name twice")
                out[name] = tuple(value)
            case "size":
                if not (
                    isinstance(value, list)
                    and len(value) == 2
                    and all(isinstance(n, int) and not isinstance(n, bool) for n in value)
                    and 0 <= value[0] <= value[1]
                ):
                    raise bad("`size` must be a list `[ min max ]` of ints with 0 <= min <= max")
                out[name] = (value[0], value[1])
            case "orderIndependent":
                if not isinstance(value, bool):
                    raise bad("`orderIndependent` must be a bool")
                out[name] = value
    hint = Hint(kind, key, source.label, out)
    check_fields(hint, [hint])
    if hint.order_independent and kind == "path" and hint.replacing is None:
        raise bad("`orderIndependent` on a path hint needs a replacing field")
    return hint


def check_fields(merged: Hint, contributors: Sequence[Hint]) -> None:
    """The field combination rules, applied to one hint or to the hints that
    meet at one node."""
    names = " and ".join(h.name() for h in contributors)
    replacing = [
        n for n in (VALUE, ONE_OF, RANGE, PYTHON) if n in merged.fields
    ] + ([DEFINE] if merged.fields.get(DEFINE) == NEVER else [])
    if len(replacing) > 1:
        raise HintError(
            f"{names}: more than one replacing field, "
            + ", ".join(f"`{n}`" for n in replacing)
        )
    if EDGES in merged.fields and replacing and replacing[0] != RANGE:
        raise HintError(f"{names}: `edges` combines only with `range` or no replacing field")
    for name in (KEYS, SIZE):
        if name in merged.fields and replacing and replacing[0] in (VALUE, DEFINE):
            raise HintError(
                f"{names}: `{name}` does not combine with "
                + ("`value`" if replacing[0] == VALUE else '`define = "never"`')
            )


def parse_expect(entry: dict, source: Source, i: int) -> Expect:
    shown = f"`expect` entry {i + 1} from {source.label}"
    data = {k: plain(v) for k, v in entry.items()}
    unknown = [n for n in data if n not in EXPECT_FIELDS]
    if unknown:
        raise HintError(
            f"{shown}: unknown field `{unknown[0]}`, expected one of "
            + ", ".join(f"`{n}`" for n in EXPECT_FIELDS)
        )
    message = data.get("message")
    if not isinstance(message, str):
        raise HintError(f"{shown}: `message` must be a string")
    try:
        pattern = re.compile(message, re.S)
    except re.error as exc:
        raise HintError(f"{shown}: `message` is not a valid regex, {exc}") from None
    option = data.get("option")
    if option is not None and not isinstance(option, str):
        raise HintError(f"{shown}: `option` must be a string")
    at = data.get("at")
    if at is not None:
        if not isinstance(at, str) or at.startswith("/") or re.search(r":\d+$", at):
            raise HintError(
                f"{shown}: `at` must be a file relative to the target root, with no line"
            )
        at = os.path.normpath(at)
    return Expect(message, option, at, source.label, pattern)


# Positions in the schema.


@dataclass(frozen=True)
class Node:
    """A type node at a path. `option` is set when the path ends at an
    option. `steps` lead from the root to the node for `hints.nix`, and
    `above` lists the type nodes passed on the way."""

    type_id: str
    option: Option | None
    steps: tuple
    above: tuple[str, ...]


@dataclass(frozen=True)
class Group:
    """An attrset of options that is not a type node, such as
    `services.greeter` or the root. `options` is the option list of the
    owner and `rel` the prefix within it."""

    options: tuple[Option, ...]
    rel: tuple[str, ...]
    freeform: str | None
    above: tuple[str, ...]


Position = Node | Group

OPTION_STEP = "option"
NESTED_STEP = "nested"
FREEFORM_STEP = "freeform"


class Resolver:
    """Finds the positions of placeholder paths in a schema."""

    def __init__(self, analysis: Analysis):
        self.analysis = analysis
        self.concrete: list[str] = []

    def resolve(self, segments: tuple[str, ...]) -> list[Position]:
        self.concrete = []
        a = self.analysis
        return self._options(a.options, a.freeform, segments, (), (), (FREEFORM_STEP,))

    def relative(self, type_id: str, segments: tuple[str, ...]) -> list[Position]:
        return self._type(type_id, segments, (), (), frozenset())

    def within(self, group: Group, segments: tuple[str, ...]) -> list[Position]:
        return self._options(
            group.options,
            group.freeform if not group.rel else None,
            (*group.rel, *segments),
            (),
            group.above,
            (FREEFORM_STEP,),
        )

    def _options(self, options, freeform, segments, steps, above, freeform_step):
        for o in sorted(options, key=lambda o: -len(o.path)):
            if segments[: len(o.path)] == o.path:
                rest = segments[len(o.path) :]
                here = (*steps, (OPTION_STEP, o.path))
                if not rest:
                    return [Node(o.type, o, here, above)]
                return self._type(o.type, rest, here, above, frozenset())
        if not segments or any(o.path[: len(segments)] == segments for o in options):
            return [Group(tuple(options), segments, freeform, above)]
        if freeform is not None:
            return self._type(freeform, segments, (*steps, freeform_step), above, frozenset())
        return []

    def _type(self, type_id, segments, steps, above, seen) -> list[Position]:
        if not segments:
            return [Node(type_id, None, steps, above)]
        a = self.analysis
        kind = a.kinds[type_id]
        node = a.node(type_id)
        nested = node.get("nested") or {}
        up = (*above, type_id)
        head, rest = segments[0], segments[1:]

        def down(edge: str, remaining: tuple[str, ...]) -> list[Position]:
            return self._type(nested[edge], remaining, (*steps, (NESTED_STEP, edge)), up, frozenset())

        if isinstance(kind, Constraint) and isinstance(kind.strategy, NonEmptyList):
            edge = next((e for e, c in nested.items() if c == kind.strategy.element), None)
            if head == "*" and edge is not None:
                return down(edge, rest)
            return []
        match kind:
            case "listOf":
                return down("elemType", rest) if head == "*" else []
            case "attrListOf":
                if head == "*" and rest[:1] == ("<name>",):
                    return down("elemType", rest[1:])
                return []
            case "attrsOf" | "lazyAttrsOf":
                placeholder = f"<{(node.get('payload') or {}).get('placeholder') or 'name'}>"
                if head == placeholder:
                    return down("elemType", rest)
                if not re.fullmatch(r"<[^>]*>", head):
                    self.concrete.append(
                        f"`{head}` is a concrete name at a `{placeholder}` position. "
                        f"Write `{placeholder}` and set the names with `keys` on the attrset."
                    )
                return []
            case "submodule":
                return self._options(
                    a.sub_options(type_id),
                    nested.get("freeformType"),
                    segments,
                    steps,
                    up,
                    (NESTED_STEP, "freeformType"),
                )
            case "deferredModule" | "attrTag":
                return self._options(a.sub_options(type_id), None, segments, steps, up, None)
            case _ if kind in TRANSPARENT:
                out: list[Position] = []
                for edge, child in nested.items():
                    key = (child, len(segments))
                    if key in seen:
                        continue
                    out += self._type(
                        child, segments, (*steps, (NESTED_STEP, edge)), up, seen | {key}
                    )
                return list(dict.fromkeys(out))
        return []

    def chain(self, type_id: str) -> list[str]:
        """The node and every node below it through edges that add no path
        segment."""
        out = [type_id]
        for t in out:
            if self.analysis.kinds[t] in TRANSPARENT:
                for child in (self.analysis.node(t).get("nested") or {}).values():
                    if child not in out:
                        out.append(child)
        return out

    def witnesses(self) -> dict[str, tuple]:
        """The steps to the first position of each type node, breadth first."""
        a = self.analysis
        queue: list[tuple[str, tuple]] = [(o.type, ((OPTION_STEP, o.path),)) for o in a.options]
        if a.freeform is not None:
            queue.append((a.freeform, ((FREEFORM_STEP,),)))
        out: dict[str, tuple] = {}
        while queue:
            type_id, steps = queue.pop(0)
            if type_id in out:
                continue
            out[type_id] = steps
            for edge, child in (a.node(type_id).get("nested") or {}).items():
                queue.append((child, (*steps, (NESTED_STEP, edge))))
            for o in a.sub_options(type_id):
                queue.append((o.type, (*steps, (OPTION_STEP, o.path))))
        return out

    def all_paths(self) -> list[str]:
        """Paths in placeholder form for the nearest-path hint, bounded."""
        a = self.analysis
        out: dict[str, None] = {"": None}

        def add(path: tuple[str, ...]) -> None:
            for i in range(1, len(path) + 1):
                out.setdefault(coverage.show_path(path[:i]), None)

        def walk(type_id: str, path: tuple[str, ...], stack: tuple[str, ...]) -> None:
            if len(out) > NEAREST_LIMIT or type_id in stack:
                return
            add(path)
            stack = (*stack, type_id)
            kind = a.kinds[type_id]
            nested = a.node(type_id).get("nested") or {}
            if isinstance(kind, Constraint) and isinstance(kind.strategy, NonEmptyList):
                walk(kind.strategy.element, (*path, "*"), stack)
                return
            match kind:
                case "listOf":
                    walk(nested["elemType"], (*path, "*"), stack)
                case "attrListOf":
                    walk(nested["elemType"], (*path, "*", "<name>"), stack)
                case "attrsOf" | "lazyAttrsOf":
                    ph = (a.node(type_id).get("payload") or {}).get("placeholder") or "name"
                    walk(nested["elemType"], (*path, f"<{ph}>"), stack)
                case "submodule" | "deferredModule" | "attrTag":
                    for o in a.sub_options(type_id):
                        walk(o.type, (*path, *o.path), stack)
                    if "freeformType" in nested:
                        walk(nested["freeformType"], path, stack)
                case _:
                    for child in nested.values():
                        walk(child, path, stack)

        for o in a.options:
            walk(o.type, o.path, ())
        if a.freeform is not None:
            walk(a.freeform, (), ())
        return list(out)


def nearest(key: str, candidates: Iterable[str]) -> str | None:
    found = difflib.get_close_matches(key, list(candidates), n=1, cutoff=0.0)
    return found[0] if found else None


# The resolved table.


@dataclass(frozen=True)
class Effective:
    """The hints that meet at one node, merged by precedence. `owner` holds
    the replacing field when there is one."""

    owner: Hint | None
    replacing: str | None
    edges: tuple[Value, ...]
    keys: tuple[str, ...] | None
    size: tuple[int, int] | None
    define: str | None
    contributors: tuple[Hint, ...]

    def field(self, name: str) -> Any:
        return None if self.owner is None else self.owner.fields.get(name)


def combine(hints: Sequence[Hint]) -> Effective | None:
    """Merge the hints at one node, highest precedence first. The first
    replacing field owns the node, and hints of lower precedence than it are
    beaten. `edges` stack across the rest, and `keys`, `size` and `define`
    come from the first hint that sets them."""
    if not hints:
        return None
    owner = next((h for h in hints if h.replacing is not None), None)
    kept = list(hints[: hints.index(owner) + 1]) if owner is not None else list(hints)
    fields: dict[str, Any] = {}
    edges: list[Value] = []
    for h in kept:
        for name, value in h.fields.items():
            if name == EDGES:
                edges.extend(value)
            elif name not in fields:
                fields[name] = value
    if edges:
        fields[EDGES] = tuple(edges)
    if owner is not None:
        for name in (VALUE, ONE_OF, RANGE, PYTHON, DEFINE):
            fields.pop(name, None)
            if name in owner.fields:
                fields[name] = owner.fields[name]
    merged = Hint("merged", "", "", fields)
    if len(kept) > 1:
        check_fields(merged, kept)
    return Effective(
        owner=owner,
        replacing=owner.replacing if owner is not None else None,
        edges=tuple(edges),
        keys=fields.get(KEYS),
        size=fields.get(SIZE),
        define=fields.get(DEFINE),
        contributors=tuple(kept),
    )


class HintTable:
    """The resolved hint set that the generator reads."""

    def __init__(
        self,
        hints: HintSet,
        analysis: Analysis,
        path_hints: dict[tuple[str, ...], Hint],
        groups: dict[tuple[str, ...], Hint],
        type_hints: dict[str, tuple[Hint, ...]],
        module: ModuleType | None,
        order_independent: dict[str, bool],
    ):
        self.hints = hints
        self.analysis = analysis
        self.path_hints = path_hints
        self.group_hints = groups
        self.type_hints = type_hints
        self.module = module
        self._order_independent = order_independent
        # The hints skipped since they lie outside the option selection,
        # each as `{ kind; key; source; }`, which the report lists under
        # `outsideSelection`.
        self.outside: list[dict] = []
        # A group hint needs its prefixes tracked as well, or a hint set
        # with only group hints never reaches the generator.
        self.prefixes = {k[:i] for k in (*path_hints, *groups) for i in range(len(k) + 1)}
        self._effective: dict[tuple, Effective | None] = {}

    @classmethod
    def empty(cls, analysis: Analysis) -> HintTable:
        return cls(
            HintSet([], {}, {}, [], None, None, {"options": {}, "types": {}, "expect": []}),
            analysis,
            {},
            {},
            {},
            None,
            {},
        )

    def replaced_types(self) -> frozenset[str]:
        """The type nodes that a type hint with a replacing field owns."""
        return frozenset(
            t for t, hs in self.type_hints.items() if combine(hs) and combine(hs).owner is not None
        )

    def tracks(self, path: tuple[str, ...] | None) -> bool:
        """Whether a path hint lies at or below `path`."""
        return path is not None and path in self.prefixes

    def path_hint(self, path: tuple[str, ...] | None) -> Hint | None:
        return None if path is None else self.path_hints.get(path)

    def effective(self, type_id: str, path: tuple[str, ...] | None) -> Effective | None:
        """The merged hints at the outermost node at `path`, or at a node
        reached only by its type when `path` is None."""
        key = (type_id, path)
        if key not in self._effective:
            hints = []
            ph = self.path_hint(path)
            if ph is not None:
                hints.append(ph)
            hints += self.type_hints.get(type_id, ())
            self._effective[key] = combine(hints)
        return self._effective[key]

    def adjust(self, type_id: str, path: tuple[str, ...] | None) -> tuple:
        """`keys` and `size` for a container node at `path`, from the path
        hint first and the type hints after it."""
        keys = size = None
        for h in (self.path_hint(path), *self.type_hints.get(type_id, ())):
            if h is None:
                continue
            keys = keys if keys is not None else h.fields.get(KEYS)
            size = size if size is not None else h.fields.get(SIZE)
        return keys, size

    def groups(
        self, path: tuple[str, ...] | None, options: Sequence[Option]
    ) -> list[tuple[tuple[str, ...], Hint]]:
        """The group hints inside the option list at `path`, with their
        prefix relative to it."""
        if not self.tracks(path):
            return []
        out = []
        for key, hint in self.group_hints.items():
            if key[: len(path)] != path or len(key) == len(path):
                continue
            rel = key[len(path) :]
            if any(o.path[: len(rel)] == rel and len(o.path) > len(rel) for o in options):
                out.append((rel, hint))
        return out

    def root(self) -> Hint | None:
        return self.group_hints.get(())

    def function(self, name: str) -> Callable:
        return getattr(self.module, name)

    def order_independent(self, type_id: str) -> bool:
        """Whether a hint declares the custom type `type_id`
        order-independent for `merge.permute` (#18). A custom type without
        such a hint counts as order-dependent."""
        return self._order_independent.get(type_id, False)

    def path_order(self, path: tuple[str, ...] | None) -> bool | None:
        """The `orderIndependent` value of the path hint at `path`, or None
        when no path hint there sets it."""
        hint = self.path_hint(path)
        return None if hint is None else hint.fields.get(ORDER_INDEPENDENT)

    def order_flag(self, type_id: str, path: tuple[str, ...] | None) -> bool | None:
        """The `orderIndependent` value for the custom node `type_id` as the
        outermost node at `path`: the path hint first, then the type hints
        with an id hint over a name hint. None when no hint sets it."""
        flag = self.path_order(path)
        return flag if flag is not None else self._order_independent.get(type_id)


def standard(analysis: Analysis, type_id: str) -> bool:
    """Whether the node is a standard `lib.types` type. Only a node the
    generator does not know is custom."""
    kind = analysis.kinds[type_id]
    return not (isinstance(kind, Gap) and kind.reason == UNKNOWN_TYPE)


def type_ids(analysis: Analysis, key: str) -> list[str]:
    if key in analysis.types:
        return [key]
    return [i for i, n in analysis.types.items() if n.get("name") == key]


def resolve(
    hints: HintSet,
    schema: dict,
    evaluator: Evaluator,
    loaded: targets.LoadedTarget,
    options: tuple[tuple[str, str], ...] = (),
    partial: Callable[[targets.Selection], dict] | None = None,
) -> HintTable:
    """Resolve every key against `schema` and run the load checks.
    `partial` exports the root options under a selection, for path hints
    outside the selection, and defaults to an export under `evaluator`
    alone. Under an
    option selection or exclusions, a hint that lies outside them is
    skipped and recorded in `HintTable.outside` (#19, #26)."""
    analysis = Analysis(schema)
    if hints.empty and hints.python is None:
        return HintTable(hints, analysis, {}, {}, {}, None, {})
    resolver = Resolver(analysis)
    all_paths: list[str] | None = None

    def nearest_path(key: str) -> str:
        nonlocal all_paths
        if all_paths is None:
            all_paths = resolver.all_paths()
        found = nearest(key, all_paths)
        return '""' if found == "" else f"`{found}`"

    # Under a selection or exclusions, a type the schema lacks can exist
    # outside them, and a type key that matches nothing is skipped.
    selecting = loaded.select is not None or bool(loaded.exclude)
    outside: list[dict] = []

    # Type keys.
    type_hints: dict[str, list[Hint]] = {}
    for key, hint in hints.types.items():
        ids = type_ids(analysis, key)
        if not ids and selecting:
            outside.append({"kind": hint.kind, "key": key, "source": hint.source})
            continue
        if not ids:
            names = {n.get("name", "") for n in analysis.types.values()} | set(analysis.types)
            found = nearest(key, names)
            raise HintError(
                f"{hint.name()}: no type in the schema has this name or id"
                + (f", the nearest is `{found}`" if found else "")
            )
        for i in ids:
            type_hints.setdefault(i, []).append(hint)
    # An id hint beats a `name` hint.
    ordered = {
        i: tuple(sorted(hs, key=lambda h: 0 if h.key == i else 1)) for i, hs in type_hints.items()
    }
    replaced_types = {i: combine(hs) for i, hs in ordered.items()}
    for i, eff in replaced_types.items():
        for name in (KEYS, SIZE):
            if eff is not None and getattr(eff, name) is not None and eff.owner is None:
                _container_check(analysis, resolver, resolver.chain(i), name, eff.contributors[0])
        if eff is not None and eff.define is not None:
            raise HintError(f"{eff.contributors[0].name()}: `define` applies only to a path hint")

    # Path keys.
    path_hints: dict[tuple[str, ...], Hint] = {}
    groups: dict[tuple[str, ...], Hint] = {}
    positions: dict[tuple[str, ...], list[Position]] = {}
    # Each with its hint error, built only when it is raised.
    unresolved: dict[tuple[str, ...], tuple[Hint, Callable[[], str]]] = {}
    for key, hint in hints.paths.items():
        segments = parse_option(key)
        found = resolver.resolve(segments)
        if not found:
            reason = resolver.concrete[0] if resolver.concrete else "no option path matches it"
            unresolved[segments] = (
                hint,
                lambda hint=hint, reason=reason, key=key: (
                    f"{hint.name()}: {reason}, the nearest path is {nearest_path(key)}"
                ),
            )
            continue
        positions[segments] = found
        path_hints[segments] = hint
    outside += outside_paths(unresolved, schema, evaluator, loaded, options, partial)
    for segments, hint in path_hints.items():
        for other, above in path_hints.items():
            if (
                above is not hint
                and above.replacing is not None
                and len(other) < len(segments)
                and segments[: len(other)] == other
            ):
                raise HintError(f"{hint.name()} lies below the replacing {above.name()}")
        for pos in positions[segments]:
            for type_id in pos.above:
                eff = replaced_types.get(type_id)
                if eff is not None and eff.owner is not None:
                    raise HintError(f"{hint.name()} lies below the replacing {eff.owner.name()}")
            if isinstance(pos, Group):
                _group_check(hint, pos, analysis)
                groups[segments] = hint
                continue
            eff = combine([hint, *ordered.get(pos.type_id, ())])
            chain = resolver.chain(pos.type_id)
            if hint.define is not None:
                if pos.option is None:
                    raise HintError(f"{hint.name()}: `define` applies only to an option")
                if hint.define == ALWAYS and pos.option.read_only:
                    raise HintError(
                        f"{hint.name()}: `define = \"always\"` on a read-only option, "
                        "which is never defined"
                    )
            for name in (KEYS, SIZE):
                if name in hint.fields and (eff is None or eff.owner is None or eff.owner is hint):
                    _container_check(analysis, resolver, chain, name, hint)
            if hint.order_independent and standard(analysis, pos.type_id):
                raise HintError(
                    f"{hint.name()}: `orderIndependent` on a standard type, "
                    "whose merge order lib already fixes"
                )

    # `orderIndependent` on type hints.
    order_independent: dict[str, bool] = {}
    for key, hint in hints.types.items():
        if ORDER_INDEPENDENT not in hint.fields:
            continue
        for i in type_ids(analysis, key):
            if standard(analysis, i):
                raise HintError(
                    f"{hint.name()}: `orderIndependent` on the standard type `{i}`, "
                    "whose merge order lib already fixes"
                )
    for i, hs in ordered.items():
        flagged = next((h for h in hs if ORDER_INDEPENDENT in h.fields), None)
        if flagged is not None:
            order_independent[i] = flagged.order_independent

    for entry in hints.expect:
        if entry.option is not None and not resolver.resolve(parse_option(entry.option)):
            raise HintError(
                f"`expect` entry {entry.label()} from {entry.source}: `option` matches no "
                f"option path, the nearest path is {nearest_path(entry.option)}"
            )

    module = load_python(hints)
    check_literals(hints, path_hints, positions, ordered, resolver, evaluator, loaded, options)
    table = HintTable(
        hints,
        analysis,
        {k: v for k, v in path_hints.items() if k not in groups},
        groups,
        ordered,
        module,
        order_independent,
    )
    table.outside = outside
    return table


def outside_paths(
    unresolved: dict[tuple[str, ...], tuple[Hint, Callable[[], str]]],
    schema: dict,
    evaluator: Evaluator,
    loaded: targets.LoadedTarget,
    options: tuple[tuple[str, str], ...],
    partial: Callable[[targets.Selection], dict] | None,
) -> list[dict]:
    """The path hints the schema lacks that lie outside the selection, as
    `HintTable.outside` records them. A path inside an excluded part is
    outside. A path outside every selected prefix is checked in full
    against a partial export of the root options it names, and it is outside
    when that export has it, inside an excluded part or not. Any other path
    is a hint error, and so is a path to a removed option."""
    if not unresolved:
        return []
    out: list[dict] = []
    later: list[tuple[str, ...]] = []
    for segments, (hint, error) in sorted(unresolved.items()):
        _refuse_removed(hint, segments, schema, evaluator, loaded, options)
        if _excluded(segments, schema):
            out.append({"kind": hint.kind, "key": hint.key, "source": hint.source})
        elif loaded.select is not None and not any(
            segments[: len(p)] == p or p[: len(segments)] == segments for p in loaded.select
        ):
            later.append(segments)
        else:
            raise HintError(error())
    if not later:
        return out
    if partial is None:
        from evalanche import export

        def partial(select: targets.Selection) -> dict:
            return export.export((evaluator,), loaded, 3, options, select=select).schema

    part = partial(tuple(later))
    resolver = Resolver(Analysis(part))
    for segments in later:
        hint, error = unresolved[segments]
        _refuse_removed(hint, segments, part, evaluator, loaded, options)
        if resolver.resolve(segments) or _excluded(segments, part):
            out.append({"kind": hint.kind, "key": hint.key, "source": hint.source})
        else:
            raise HintError(error())
    return out


def _excluded(segments: tuple[str, ...], schema: dict) -> bool:
    return any(segments[: len(e)] == e for e in coverage.excluded_paths(schema))


def _refuse_removed(
    hint: Hint,
    segments: tuple[str, ...],
    schema: dict,
    evaluator: Evaluator,
    loaded: targets.LoadedTarget,
    options: tuple[tuple[str, str], ...],
) -> None:
    """Raise when `segments` names an option the export left out as removed,
    quoting the text its `apply` throws, which is the replacement text given
    to `mkRemovedOptionModule`."""
    for type_id, at, rel in coverage.removed_at(schema):
        if (*at, *rel) != segments:
            continue
        steps = () if type_id is None else Resolver(Analysis(schema)).witnesses()[type_id]
        option = "[ " + " ".join(targets.nix_string(n) for n in rel) + " ]"
        expression = (
            f"let target = {loaded.locked.expression}; in "
            f"{walker()}.removedApply target {_steps_nix(steps)} {option}"
        )
        result = harness.evaluate(
            harness.Evaluation(
                evaluator,
                harness.Expression(expression),
                limits=harness.Limits(timeout=None, heap=None),
                store=loaded.store_option(),
                options=options,
                json=True,
            )
        )
        said = (
            ""
            if result.exit_code == 0
            else f", which says \"{targets.failure_message(result).splitlines()[0]}\""
        )
        raise HintError(
            f"{hint.name()} names an option removed with `mkRemovedOptionModule`{said}"
        )


def _group_check(hint: Hint, pos: Group, analysis: Analysis) -> None:
    if ORDER_INDEPENDENT in hint.fields:
        # A group can hold standard options whose merge order lib fixes, so
        # the flag goes on the type or on one option instead.
        inside = [o.path[len(pos.rel) :] for o in pos.options if o.path[: len(pos.rel)] == pos.rel]
        example = coverage.show_path((*parse_option(hint.key), *inside[0])) if inside else "<option>"
        raise HintError(
            f"{hint.name()}: `orderIndependent` does not apply to an attrset of options. "
            "Set it on a type hint, `types.<name>.orderIndependent = true`, or on a path "
            f'hint with a replacing field at the option itself, such as `options."{example}"`'
        )
    allowed = {VALUE, ONE_OF, PYTHON}
    if not pos.rel and pos.freeform is not None:
        allowed.add(KEYS)
    extra = [n for n in hint.fields if n not in allowed]
    if extra:
        raise HintError(
            f"{hint.name()}: `{extra[0]}` does not apply to an attrset of options, "
            "which takes `value`, `oneOf` or `python`"
        )


def _container_check(
    analysis: Analysis, resolver: Resolver, chain: Sequence[str], name: str, hint: Hint
) -> None:
    def fits(type_id: str) -> bool:
        kind = analysis.kinds[type_id]
        nested = analysis.node(type_id).get("nested") or {}
        if kind in ATTRS_KINDS or (kind == "submodule" and "freeformType" in nested):
            return True
        if name == SIZE:
            return kind in LIST_KINDS or (
                isinstance(kind, Constraint) and isinstance(kind.strategy, NonEmptyList)
            )
        return False

    if not any(fits(t) for t in chain):
        what = "an attrset or freeform" if name == KEYS else "a list or attrset"
        raise HintError(f"{hint.name()}: `{name}` applies only to {what} node")


def load_python(hints: HintSet) -> ModuleType | None:
    """Import the Python file and check that each `python` field names a
    function in it."""
    names = [
        h for h in (*hints.paths.values(), *hints.types.values()) if PYTHON in h.fields
    ]
    if hints.python is None:
        if names:
            raise HintError(f"{names[0].name()}: `python` is set and the hint set has no Python file")
        return None
    path = Path(hints.python)
    if not path.is_file():
        raise HintError(f"the Python file `{hints.python}` from {hints.python_source} does not exist")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(f"evalanche_hints_{digest}", path)
    if spec is None or spec.loader is None:
        raise HintError(f"cannot import the Python file `{hints.python}`")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise HintError(f"importing the Python file `{hints.python}` failed: {exc!r}") from None
    for hint in names:
        function = getattr(module, hint.fields[PYTHON], None)
        if not callable(function):
            raise HintError(
                f"{hint.name()}: the Python file `{hints.python}` defines no function "
                f"`{hint.fields[PYTHON]}`"
            )
    return module


def _steps_nix(steps: tuple) -> str:
    parts = []
    for step in steps:
        if step[0] == OPTION_STEP:
            names = " ".join(targets.nix_string(n) for n in step[1])
            parts.append(f"{{ option = [ {names} ]; }}")
        elif step[0] == NESTED_STEP:
            parts.append(f"{{ nested = {targets.nix_string(step[1])}; }}")
        else:
            parts.append("{ freeform = true; }")
    return "[ " + " ".join(parts) + " ]"


def check_literals(
    hints: HintSet,
    path_hints: dict[tuple[str, ...], Hint],
    positions: dict[tuple[str, ...], list[Position]],
    type_hints: dict[str, tuple[Hint, ...]],
    resolver: Resolver,
    evaluator: Evaluator,
    loaded: targets.LoadedTarget,
    options: tuple[tuple[str, str], ...],
) -> None:
    """Evaluate the type's `check` once per `value`, `oneOf`, `edges` and
    `range` literal. A literal with Nix text is skipped, since the text
    reads module arguments."""
    items: list[tuple[Hint, str, tuple, Value]] = []

    def literals(hint: Hint) -> Iterable[Value]:
        if VALUE in hint.fields:
            yield hint.fields[VALUE]
        yield from hint.fields.get(ONE_OF, ())
        yield from hint.fields.get(EDGES, ())
        if RANGE in hint.fields:
            for bound in hint.fields[RANGE]:
                yield Int(bound) if isinstance(bound, int) else Float(float(bound))

    for segments, hint in path_hints.items():
        for pos in positions[segments]:
            if isinstance(pos, Node):
                for value in literals(hint):
                    items.append((hint, pos.type_id, pos.steps, value))
    witnesses = resolver.witnesses() if type_hints else {}
    seen: set[int] = set()
    for type_id, hs in type_hints.items():
        for hint in hs:
            for value in literals(hint):
                items.append((hint, type_id, witnesses[type_id], value))
                seen.add(id(hint))
    items = [i for i in items if not has_text(i[3])]
    if not items:
        return
    entries = " ".join(
        f"{{ steps = {_steps_nix(steps)}; value = {to_nix(value)}; }}"
        for _, _, steps, value in items
    )
    expression = (
        f"let target = {loaded.locked.expression}; in "
        f"{walker()}.check target [ {entries} ]"
    )
    result = harness.evaluate(
        harness.Evaluation(
            evaluator,
            harness.Expression(expression),
            limits=harness.Limits(timeout=None, heap=None),
            store=loaded.store_option(),
            options=options,
            json=True,
        )
    )
    if result.exit_code != 0:
        raise HintError(f"checking hint literals failed\n{targets.failure_message(result)}")
    for (hint, type_id, _, value), ok in zip(items, json.loads(result.stdout), strict=True):
        if not ok:
            node = resolver.analysis.node(type_id)
            raise HintError(
                f"{hint.name()}: the literal `{to_nix(value)}` fails the check of the type "
                f"`{node.get('description') or node.get('name')}` ({type_id})"
            )


# Coverage.


@dataclass(frozen=True)
class Covered:
    entry: coverage.Entry
    hint: Hint

    def line(self) -> str:
        return f"{self.entry.line()}  by {self.hint.name()}"

    def to_json(self) -> dict:
        return {
            **self.entry.to_json(),
            "hint": {"key": self.hint.key, "kind": self.hint.kind, "source": self.hint.source},
        }


def split_coverage(
    entries: Sequence[coverage.Entry], table: HintTable
) -> tuple[list[coverage.Entry], list[Covered]]:
    """The entries no hint covers, and those a replacing hint covers. A path
    hint covers its path and everything below it, and a type hint covers
    the entries of its nodes."""
    keep: list[coverage.Entry] = []
    covered: list[Covered] = []
    owners = [(k, h) for k, h in (*table.path_hints.items(), *table.group_hints.items())]
    for entry in entries:
        segments = parse_option(entry.path)
        hint = next(
            (
                h
                for k, h in owners
                if h.replacing is not None and segments[: len(k)] == k
            ),
            None,
        )
        if hint is None and entry.type_id is not None:
            eff = combine(table.type_hints.get(entry.type_id, ()))
            if eff is not None and eff.owner is not None:
                hint = eff.owner
        if hint is None:
            keep.append(entry)
        else:
            covered.append(Covered(entry, hint))
    return keep, covered


# Expect entries.


class ExpectMatcher:
    """Matches results against the `expect` entries and counts matches per
    entry."""

    def __init__(self, entries: Sequence[Expect], signer: Signer, placeholders: Placeholders):
        self.entries = list(entries)
        self.signer = signer
        self.placeholders = placeholders
        self.counts = [0] * len(self.entries)

    def matching(self, result: RawResult) -> list[int]:
        if not self.entries:
            return []
        message = self.signer.message(result)
        option = self.placeholders.option(option_frame(result))
        position = self.signer.position(result)
        at = None if position is None else position.file
        return [
            i for i, e in enumerate(self.entries) if e.matches(message, option, at)
        ]

    def __call__(self, result: RawResult) -> bool:
        return bool(self.matching(result))

    def count(self, result: RawResult) -> None:
        for i in self.matching(result):
            self.counts[i] += 1

    def unused(self) -> list[Expect]:
        return [e for e, n in zip(self.entries, self.counts, strict=True) if n == 0]
