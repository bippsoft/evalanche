"""The value tree and its printer.

Generated values travel as Nix text and never as JSON. The generator builds
a tree of the nodes below, and `to_nix` is the one printer that renders a
tree as Nix text. Reproducers print the same text, so a value prints the
same way in a fuzzing run and in the file a user runs.

A generated module is a function of its module arguments that returns an
attrset with `_file = "<evalanche-generated-N>"` and the definitions under
`config`. Both evaluators print the `_file` name in type-check messages,
which tells a rejected generated value apart from a target bug. A generated
file holds `target: <module>`, and the evaluation applies it to the target,
so generated text is evaluated where `target` is bound. `write_modules`
writes the files and returns their real paths as `generated_sources`, since
a parse error names the file and not `_file`.

The `merge` property (#18) adds the module-system wrappers `MkIf`,
`MkMerge`, `MkOverride` and `MkOrder`, and `Module`, one generated module
with its own `_file` index. The printer writes the named `lib.mk*` form when
a priority or order matches one, so `MkOverride(50, v)` prints as
`lib.mkForce v`. A drawn priority 100 or order 1000 has no name and prints
in full, which keeps it apart from a definition without the wrapper.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

INT_MIN = -(2**63)
INT_MAX = 2**63 - 1

# Words that cannot be a bare attribute name. `or` is accepted bare by both
# evaluators for compatibility, and it is quoted all the same.
KEYWORDS = frozenset(
    ("assert", "else", "if", "in", "inherit", "let", "or", "rec", "then", "with")
)
BARE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_'-]*")

INDENT = "  "


@dataclass(frozen=True)
class Null:
    pass


@dataclass(frozen=True)
class Bool:
    value: bool


@dataclass(frozen=True)
class Int:
    """A 64-bit signed int."""

    value: int

    def __post_init__(self) -> None:
        if not INT_MIN <= self.value <= INT_MAX:
            raise ValueError(f"{self.value} does not fit in 64 bits")


@dataclass(frozen=True)
class Float:
    """A finite float that is zero or normal, since Nix has no literal for
    infinity, NaN or a subnormal."""

    value: float


@dataclass(frozen=True)
class Str:
    """A string without NUL, since neither evaluator accepts NUL in a
    string literal."""

    value: str

    def __post_init__(self) -> None:
        if "\x00" in self.value:
            raise ValueError("a Nix string cannot hold NUL")


@dataclass(frozen=True)
class PathLiteral:
    """An absolute path literal, printed as `/. + "<path>"` so that any
    character survives."""

    path: str

    def __post_init__(self) -> None:
        if not self.path.startswith("/"):
            raise ValueError(f"path literal `{self.path}' is not absolute")


@dataclass(frozen=True)
class List:
    items: tuple[Value, ...] = ()


@dataclass(frozen=True)
class Attrs:
    """An attrset. `items` keeps the order the generator drew, and the
    printer keeps it too. Names are unique."""

    items: tuple[tuple[str, Value], ...] = ()

    def __post_init__(self) -> None:
        names = [name for name, _ in self.items]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate attribute names in {names}")

    def get(self, name: str) -> Value | None:
        return next((value for key, value in self.items if key == name), None)


@dataclass(frozen=True)
class Lambda:
    """A function that ignores its argument and returns `body`, or with
    `if_null` set returns `if_null` for a `null` argument and `body`
    otherwise."""

    body: Value
    if_null: Value | None = None


@dataclass(frozen=True)
class StubDerivation:
    """A `derivation` call that passes `package` and is never built.

    `outputs` is passed to `derivation`, and `main_program` and `shell_path`
    are added with `//` when set.
    """

    name: str
    outputs: tuple[str, ...] = ("out",)
    main_program: str | None = None
    shell_path: str | None = None


@dataclass(frozen=True)
class StoreFile:
    """A store path string for a file that the evaluation writes itself,
    `builtins.toFile <name> ""` with its string context discarded (#83).

    The value is a store path that exists in whatever store the evaluation
    opens, so it needs no seed. It prints as the expression and never as
    the literal path, since the path depends on the store directory.
    """

    name: str


@dataclass(frozen=True)
class HintRef:
    """A value in a hint set that is used as the exact Nix value, such as a
    derivation or a function. `base` is the Nix expression of the hint set,
    `target.hints` or an `import` of a `--hints` file, and `index` the
    attribute names and list indexes down to the value."""

    base: str
    index: tuple[str | int, ...]


@dataclass(frozen=True)
class MkMerge:
    """`lib.mkMerge [ ... ]` over one or more definitions. Invalid mode
    draws one over two values that differ, which a type merged by equality
    refuses as conflicting definitions (#18)."""

    items: tuple[Value, ...]


@dataclass(frozen=True)
class MkIf:
    """`lib.mkIf <condition> <content>` with a literal condition."""

    condition: bool
    content: Value


@dataclass(frozen=True)
class MkOverride:
    """`lib.mkOverride <priority> <content>`, priority 0 to 9999."""

    priority: int
    content: Value


@dataclass(frozen=True)
class MkOrder:
    """`lib.mkOrder <priority> <content>`, priority 0 to 9999."""

    priority: int
    content: Value


@dataclass(frozen=True)
class Module:
    """One generated module, its definitions and the index of its `_file`.
    Modules that `merge.split-merge` splits from one module keep its
    index."""

    file: int
    config: Attrs


@dataclass(frozen=True)
class NearMiss:
    """A value that invalid mode drew to fail the type of its position, and
    `type_id` the schema node of that type. It prints as `value`, so the
    generated text does not show the mark."""

    value: Value
    type_id: str


@dataclass(frozen=True)
class NixText:
    """Nix text from a `{ nix = "<text>"; }` hint value, printed verbatim.
    It is evaluated inside the generated module, where the module arguments
    `config`, `lib` and `pkgs` are bound."""

    text: str


Value = (
    Null
    | Bool
    | Int
    | Float
    | Str
    | PathLiteral
    | List
    | Attrs
    | Lambda
    | StubDerivation
    | StoreFile
    | HintRef
    | NixText
    | MkMerge
    | MkIf
    | MkOverride
    | MkOrder
    | NearMiss
)

# The named forms of `lib.mkOverride` and `lib.mkOrder` in the pinned lib.
OVERRIDE_NAMES = {
    10: "lib.mkVMOverride",
    50: "lib.mkForce",
    60: "lib.mkImageMediaOverride",
    1000: "lib.mkDefault",
    1500: "lib.mkOptionDefault",
}
ORDER_NAMES = {500: "lib.mkBefore", 1500: "lib.mkAfter"}
WRAPPERS = (MkMerge, MkIf, MkOverride, MkOrder)


def string(text: str) -> str:
    """A double-quoted Nix string.

    `${` is escaped so that it stays literal. A raw carriage return is read
    as a newline by both evaluators, so `\\r` is escaped along with `\\n`
    and `\\t`. Every other character is written as it is.
    """
    out = []
    for i, c in enumerate(text):
        if c == "\\":
            out.append("\\\\")
        elif c == '"':
            out.append('\\"')
        elif c == "$" and text[i + 1 : i + 2] == "{":
            out.append("\\$")
        elif c == "\n":
            out.append("\\n")
        elif c == "\r":
            out.append("\\r")
        elif c == "\t":
            out.append("\\t")
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


def attr_name(name: str) -> str:
    if BARE_NAME.fullmatch(name) and name not in KEYWORDS:
        return name
    return string(name)


def float_literal(value: float) -> str:
    """A float as Nix reads it back. Nix needs a digit before the exponent
    and a `.` in the mantissa, so `1e+16` is written `1.0e+16`."""
    text = repr(value)
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    mantissa, _, exponent = text.partition("e")
    if "." not in mantissa:
        mantissa += ".0"
    body = mantissa + (f"e{exponent}" if exponent else "")
    return f"({sign}{body})" if sign else body


def int_literal(value: int) -> str:
    if value == INT_MIN:
        # `-9223372036854775808` does not parse, since the literal overflows
        # before the negation.
        return f"(-{INT_MAX} - 1)"
    return f"({value})" if value < 0 else str(value)


def _atomic(value: Value) -> bool:
    """Whether `value` prints as a single token or a bracketed form that
    needs no parentheses in a list. Negative numbers, path literals, Nix
    text, store files and `elemAt` hint references print their own
    parentheses."""
    if isinstance(value, NearMiss):
        return _atomic(value.value)
    return not isinstance(value, Lambda | StubDerivation | MkMerge | MkIf | MkOverride | MkOrder)


def _scalar(value: Value) -> bool:
    match value:
        case NearMiss(inner, _):
            return _scalar(inner)
        case Null() | Bool() | Int() | Float() | Str() | PathLiteral():
            return True
        case List(items) | Attrs(items):
            return not items
    return False


def _leaves(attrs: Attrs, prefix: tuple[str, ...] = ()) -> Iterable[tuple[tuple[str, ...], Value]]:
    """Each non-attrset value with its attribute path. A non-empty nested
    attrset is written as dotted paths, which keeps definitions as short as
    `services.greeter.enable = true;`. An empty attrset stays a leaf, so a
    dotted path never shares a prefix with a `name = { ... };` binding."""
    for name, value in attrs.items:
        path = (*prefix, name)
        if isinstance(value, Attrs) and value.items:
            yield from _leaves(value, path)
        else:
            yield path, value


def _print(value: Value, level: int) -> str:
    pad = INDENT * level
    inner = INDENT * (level + 1)
    match value:
        case Null():
            return "null"
        case Bool(v):
            return "true" if v else "false"
        case Int(v):
            return int_literal(v)
        case Float(v):
            return float_literal(v)
        case Str(v):
            return string(v)
        case PathLiteral(path):
            return f"(/. + {string(path)})"
        case List(items):
            if not items:
                return "[ ]"
            parts = [
                _print(item, level + 1) if _atomic(item) else f"({_print(item, level + 1)})"
                for item in items
            ]
            if all(_scalar(item) for item in items):
                return "[ " + " ".join(parts) + " ]"
            return "[\n" + "".join(f"{inner}{part}\n" for part in parts) + f"{pad}]"
        case Attrs(items):
            if not items:
                return "{ }"
            lines = [
                f"{inner}{'.'.join(attr_name(n) for n in path)} = {_print(v, level + 1)};\n"
                for path, v in _leaves(value)
            ]
            return "{\n" + "".join(lines) + f"{pad}}}"
        case Lambda(body, None):
            return f"_: {_print(body, level)}"
        case Lambda(body, if_null):
            branches = [
                _print(v, level) if _atomic(v) else f"({_print(v, level)})"
                for v in (if_null, body)
            ]
            return f"x: if x == null then {branches[0]} else {branches[1]}"
        case StubDerivation():
            return _stub(value)
        case StoreFile(name):
            return store_file(name)
        case HintRef(base, index):
            return hint_ref(base, index)
        case MkMerge(items):
            parts = [
                _print(v, level + 1) if _atomic(v) else f"({_print(v, level + 1)})"
                for v in items
            ]
            if all(_scalar(v) for v in items):
                return "lib.mkMerge [ " + " ".join(parts) + " ]"
            return "lib.mkMerge [\n" + "".join(f"{inner}{p}\n" for p in parts) + f"{pad}]"
        case MkIf(condition, content):
            return f"lib.mkIf {'true' if condition else 'false'} {_argument(content, level)}"
        case MkOverride(priority, content):
            name = OVERRIDE_NAMES.get(priority, f"lib.mkOverride {priority}")
            return f"{name} {_argument(content, level)}"
        case MkOrder(priority, content):
            name = ORDER_NAMES.get(priority, f"lib.mkOrder {priority}")
            return f"{name} {_argument(content, level)}"
        case NearMiss(inner, _):
            return _print(inner, level)
        case NixText(text):
            if "\n" in text or "#" in text:
                return f"(\n{inner}{text}\n{pad})"
            return f"({text})"
    raise TypeError(f"not a value tree node: {value!r}")


def _argument(value: Value, level: int) -> str:
    """`value` as a function argument, in parentheses unless it is one
    token or a bracketed form."""
    text = _print(value, level)
    return text if _atomic(value) else f"({text})"


def _stub(stub: StubDerivation) -> str:
    args = (
        f"name = {string(stub.name)}; system = builtins.currentSystem; "
        'builder = "/bin/sh";'
    )
    if stub.outputs != ("out",):
        args += " outputs = [ " + " ".join(string(o) for o in stub.outputs) + " ];"
    extra = []
    if stub.main_program is not None:
        extra.append(f"meta.mainProgram = {string(stub.main_program)};")
    if stub.shell_path is not None:
        extra.append(f"shellPath = {string(stub.shell_path)};")
    text = f"derivation {{ {args} }}"
    if extra:
        text += " // { " + " ".join(extra) + " }"
    return text


def store_file(name: str) -> str:
    """The Nix expression for the store path of a `StoreFile`."""
    return f"(builtins.unsafeDiscardStringContext (builtins.toFile {string(name)} \"\"))"


def hint_ref(base: str, index: Sequence[str | int]) -> str:
    """The Nix expression for a value inside a hint set. An attribute is a
    selection and a list index an `elemAt` call."""
    text = base
    for step in index:
        if isinstance(step, int):
            text = f"(builtins.elemAt {text} {step})"
        else:
            text = f"{text}.{attr_name(step)}"
    return text


def has_text(value: Value) -> bool:
    """Whether `value` holds a `NixText` node anywhere."""
    match value:
        case NixText():
            return True
        case List(items):
            return any(has_text(v) for v in items)
        case Attrs(items):
            return any(has_text(v) for _, v in items)
        case Lambda(body, if_null):
            return has_text(body) or (if_null is not None and has_text(if_null))
        case MkMerge(items):
            return any(has_text(v) for v in items)
        case MkIf(_, content) | MkOverride(_, content) | MkOrder(_, content):
            return has_text(content)
        case NearMiss(inner, _):
            return has_text(inner)
    return False


def has_wrapper(value: Value) -> bool:
    """Whether `value` holds a `lib.mk*` wrapper, which needs `lib`."""
    match value:
        case MkMerge() | MkIf() | MkOverride() | MkOrder():
            return True
        case List(items):
            return any(has_wrapper(v) for v in items)
        case Attrs(items):
            return any(has_wrapper(v) for _, v in items)
        case NearMiss(inner, _):
            return has_wrapper(inner)
    return False


def to_nix(value: Value) -> str:
    """The Nix text for one value."""
    return _print(value, 0)


def generated_file(index: int) -> str:
    return f"<evalanche-generated-{index}>"


def module_expression(config: Attrs, index: int, level: int = 0) -> str:
    """A generated module holding `config`, marked with `_file`. The module
    is a function of its module arguments. When a hint value carries Nix
    text, the module names `config`, `lib` and `pkgs` so that the text can
    read them. A `lib.mk*` wrapper makes the module name `lib`. Module
    arguments are passed lazily, so a target without `pkgs` fails only
    when the text uses it."""
    pad = INDENT * level
    inner = INDENT * (level + 1)
    body = _print(config, level + 1)
    if has_text(config):
        args = "{ config, lib, pkgs, ... }"
    elif has_wrapper(config):
        args = "{ lib, ... }"
    else:
        args = "{ ... }"
    return (
        f"{args}:\n{pad}{{\n{inner}_file = {string(generated_file(index))};\n"
        f"{inner}config = {body};\n{pad}}}"
    )


def module_text(config: Attrs, index: int) -> str:
    """The text of a generated file, a function of the target that returns
    the module from `module_expression`."""
    return f"target:\n{module_expression(config, index)}\n"


def write_modules(
    directory: Path, configs: Sequence[Attrs], files: Sequence[int] | None = None
) -> tuple[str, ...]:
    """Write one generated module per config into `directory` and return
    the real path of each file, in order. These paths are the
    `generated_sources` of an evaluation. `files` holds the `_file` index
    of each module, its position by default."""
    root = Path(os.path.realpath(directory))
    root.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, config in enumerate(configs):
        path = root / f"generated-{index}.nix"
        file = index if files is None else files[index]
        path.write_text(module_text(config, file), encoding="utf-8")
        paths.append(str(path))
    return tuple(paths)


def from_python(value: Any) -> Value:
    """A value tree for plain data, as JSON reads it. Used for `enum`
    values from the schema payload."""
    match value:
        case None:
            return Null()
        case bool():
            return Bool(value)
        case int():
            return Int(value)
        case float():
            return Float(value)
        case str():
            return Str(value)
        case list():
            return List(tuple(from_python(v) for v in value))
        case dict():
            return Attrs(tuple((k, from_python(v)) for k, v in value.items()))
    raise TypeError(f"no value tree for {value!r}")


def to_python(value: Value) -> Any:
    """Plain Python data for a value tree, for the rules in
    `evalanche.constraints`. A path literal becomes a `PurePosixPath`, and
    lambdas, stub derivations, store files, hint references and Nix text
    stay as nodes."""
    match value:
        case Null():
            return None
        case Bool(v) | Int(v) | Float(v) | Str(v):
            return v
        case PathLiteral(path):
            return PurePosixPath(path)
        case List(items):
            return [to_python(v) for v in items]
        case Attrs(items):
            return {k: to_python(v) for k, v in items}
        case NearMiss(inner, _):
            return to_python(inner)
    return value


# The exact JSON form of a value tree, which the corpus (#45) stores beside
# the Nix text so that replay rebuilds the tree, including near misses and
# `_file` indexes that the text does not show.


def tree_to_json(value: Value | Module) -> dict:
    """A value tree as JSON data that `tree_from_json` reads back equal."""
    match value:
        case Null():
            return {"node": "null"}
        case Bool(v):
            return {"node": "bool", "value": v}
        case Int(v):
            return {"node": "int", "value": v}
        case Float(v):
            return {"node": "float", "value": v}
        case Str(v):
            return {"node": "str", "value": v}
        case PathLiteral(path):
            return {"node": "path", "value": path}
        case List(items):
            return {"node": "list", "items": [tree_to_json(v) for v in items]}
        case Attrs(items):
            return {"node": "attrs", "items": [[k, tree_to_json(v)] for k, v in items]}
        case Lambda(body, if_null):
            return {
                "node": "lambda",
                "body": tree_to_json(body),
                "ifNull": None if if_null is None else tree_to_json(if_null),
            }
        case StubDerivation(name, outputs, main_program, shell_path):
            return {
                "node": "derivation",
                "name": name,
                "outputs": list(outputs),
                "mainProgram": main_program,
                "shellPath": shell_path,
            }
        case StoreFile(name):
            return {"node": "storeFile", "name": name}
        case HintRef(base, index):
            return {"node": "hint", "base": base, "index": list(index)}
        case NixText(text):
            return {"node": "nix", "text": text}
        case MkMerge(items):
            return {"node": "mkMerge", "items": [tree_to_json(v) for v in items]}
        case MkIf(condition, content):
            return {"node": "mkIf", "condition": condition, "content": tree_to_json(content)}
        case MkOverride(priority, content):
            return {"node": "mkOverride", "priority": priority, "content": tree_to_json(content)}
        case MkOrder(priority, content):
            return {"node": "mkOrder", "priority": priority, "content": tree_to_json(content)}
        case NearMiss(inner, type_id):
            return {"node": "nearMiss", "value": tree_to_json(inner), "type": type_id}
        case Module(file, config):
            return {"node": "module", "file": file, "config": tree_to_json(config)}
    raise TypeError(f"not a value tree node: {value!r}")


def tree_from_json(data: dict) -> Any:
    """The value tree of `tree_to_json` output."""
    match data["node"]:
        case "null":
            return Null()
        case "bool":
            return Bool(bool(data["value"]))
        case "int":
            return Int(int(data["value"]))
        case "float":
            return Float(float(data["value"]))
        case "str":
            return Str(data["value"])
        case "path":
            return PathLiteral(data["value"])
        case "list":
            return List(tuple(tree_from_json(v) for v in data["items"]))
        case "attrs":
            return Attrs(tuple((k, tree_from_json(v)) for k, v in data["items"]))
        case "lambda":
            if_null = data.get("ifNull")
            return Lambda(
                tree_from_json(data["body"]), None if if_null is None else tree_from_json(if_null)
            )
        case "derivation":
            return StubDerivation(
                data["name"], tuple(data["outputs"]), data.get("mainProgram"), data.get("shellPath")
            )
        case "storeFile":
            return StoreFile(data["name"])
        case "hint":
            return HintRef(data["base"], tuple(data["index"]))
        case "nix":
            return NixText(data["text"])
        case "mkMerge":
            return MkMerge(tuple(tree_from_json(v) for v in data["items"]))
        case "mkIf":
            return MkIf(bool(data["condition"]), tree_from_json(data["content"]))
        case "mkOverride":
            return MkOverride(int(data["priority"]), tree_from_json(data["content"]))
        case "mkOrder":
            return MkOrder(int(data["priority"]), tree_from_json(data["content"]))
        case "nearMiss":
            return NearMiss(tree_from_json(data["value"]), data["type"])
        case "module":
            return Module(int(data["file"]), tree_from_json(data["config"]))
    raise ValueError(f"unknown value tree node `{data['node']}`")


def map_tree_text(data: Any, change) -> Any:
    """`tree_to_json` output with `change` applied to the value of every
    string and path literal, which is where generated values name the
    fixture directory. It works on the JSON form, since a path literal
    node holds only absolute paths and the stored form holds the
    `<fixture>` placeholder."""
    if isinstance(data, list):
        return [map_tree_text(v, change) for v in data]
    if not isinstance(data, dict):
        return data
    out = {k: map_tree_text(v, change) for k, v in data.items()}
    if data.get("node") in ("str", "path"):
        out["value"] = change(data["value"])
    return out
