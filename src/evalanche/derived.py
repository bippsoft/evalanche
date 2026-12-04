"""Derived paths of a target, following #63.

A target with derived paths evaluates to `{ value; derived; }`, where
`value` is the forced configuration and `derived` holds one entry per
derived path, keyed by the path in `lib.showOption` form. A derivation
there is its `drvPath`, and any other value is forced as `force.nix` forces
it. `merge` and `differential` compare `value` first and `derived` second.

A derived difference names the first differing key in sorted order, with
the first differing value path below it when the value is not a
derivation. When both sides hold a `drvPath`, `walk` reads the two `.drv`
files and descends through their input derivations, pairing inputs by the
name after the hash, to the deepest derivations that differ while every
paired input agrees. Their names, without the hash and passed through
`signature.normalise`, are the `derivation` component.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from evalanche import success
from evalanche.signature import normalise

# A store path that names a `.drv` file, in any store directory.
DRV_PATH = re.compile(r"(?:/[^\s/'\"`]+)+/[0-9abcdfghijklmnpqrsvwxyz]{32}-[^\s/'\"`]+\.drv")
HASH_PREFIX = re.compile(r"^[0-9abcdfghijklmnpqrsvwxyz]{32}-")

ValuePath = success.ValuePath


def split(parsed: Any, wrapped: bool) -> tuple[Any, dict | None]:
    """The configuration value and the derived values of a parsed success
    value, which has the `{ value; derived; }` shape when `wrapped`."""
    if not wrapped:
        return parsed, None
    return parsed["value"], parsed["derived"]


def differences(a: dict, b: dict) -> list[tuple[str, ValuePath]]:
    """Each differing derived key with the value path below it, in sorted
    key order. A key on one side only differs at the key."""
    out: list[tuple[str, ValuePath]] = []
    for key in sorted(a.keys() | b.keys()):
        if key not in a or key not in b:
            out.append((key, ()))
            continue
        out += [(key, path) for path in success.differences(a[key], b[key])]
    return out


def shown(key: str, path: ValuePath) -> str:
    """A derived difference as the `derived` component: the key, then the
    value path below it, an index written as `.<n>`."""
    return ".".join([key, *(str(step) for step in path)])


def is_drv(value: Any) -> bool:
    return isinstance(value, str) and DRV_PATH.fullmatch(value) is not None


def name_of(drv: str) -> str:
    """The name of a `.drv` path without the hash and the `.drv` suffix."""
    return HASH_PREFIX.sub("", Path(drv).name).removesuffix(".drv")


# ATerm, the format of a `.drv` file.


class ATermError(ValueError):
    """A `.drv` file that this parser does not read."""


def parse_aterm(text: str) -> Any:
    """An ATerm as Python values: a string as `str`, a list as `list`, a
    tuple as `tuple`, and a constructor application as `(name, args)`."""
    value, end = _term(text, 0)
    if end != len(text.rstrip()):
        raise ATermError(f"text after the term at offset {end}")
    return value


ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}


def _term(text: str, i: int) -> tuple[Any, int]:
    if i >= len(text):
        raise ATermError("unexpected end")
    c = text[i]
    if c == '"':
        out = []
        i += 1
        while i < len(text) and text[i] != '"':
            if text[i] == "\\" and i + 1 < len(text):
                i += 1
                out.append(ESCAPES.get(text[i], text[i]))
            else:
                out.append(text[i])
            i += 1
        if i >= len(text):
            raise ATermError("unterminated string")
        return "".join(out), i + 1
    if c in "[(":
        close = "]" if c == "[" else ")"
        items, i = _items(text, i + 1, close)
        return (items if c == "[" else tuple(items)), i
    match = re.compile(r"[A-Za-z][A-Za-z0-9]*").match(text, i)
    if match is None:
        raise ATermError(f"unexpected `{c}` at offset {i}")
    name = match.group(0)
    i = match.end()
    if i < len(text) and text[i] == "(":
        args, i = _items(text, i + 1, ")")
        return (name, tuple(args)), i
    return (name, ()), i


def _items(text: str, i: int, close: str) -> tuple[list, int]:
    items: list = []
    if i < len(text) and text[i] == close:
        return items, i + 1
    while True:
        value, i = _term(text, i)
        items.append(value)
        if i >= len(text):
            raise ATermError("unexpected end")
        if text[i] == ",":
            i += 1
            continue
        if text[i] == close:
            return items, i + 1
        raise ATermError(f"unexpected `{text[i]}` at offset {i}")


def input_drvs(text: str) -> list[str]:
    """The input derivation paths of a `.drv` file. The second argument of
    `Derive` lists them, each as a tuple whose first element is the path."""
    name, args = parse_aterm(text)
    if name != "Derive" or len(args) < 2 or not isinstance(args[1], list):
        raise ATermError(f"not a `Derive` term: `{name}`")
    return [entry[0] for entry in args[1] if isinstance(entry, tuple) and entry]


Reader = Callable[[str], str | None]


def reader(root: Path | None) -> Reader:
    """A function that reads a `.drv` file from the private store under
    `root`, or from the host store without one, and gives None when it is
    missing. A `local?root=DIR` store names its paths under the store
    directory of `NIX_STORE_DIR` and writes them under `DIR/nix/store`
    (`stores.py`), so both places under `root` are tried."""

    def read(drv: str) -> str | None:
        if root is None:
            candidates = [Path(drv)]
        else:
            candidates = [Path(root) / drv.lstrip("/"), Path(root) / "nix" / "store" / Path(drv).name]
        for path in candidates:
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                continue
        return None

    return read


def walk(read_a: Reader, drv_a: str, read_b: Reader, drv_b: str) -> tuple[str, ...]:
    """The normalised names of the deepest differing derivations below two
    `.drv` paths, sorted, or empty when the paths are equal.

    Inputs are paired by name. A differing pair is followed when each side
    has one input of that name. A pair is a leaf when it follows no input,
    which covers a pair whose inputs all agree and a `.drv` file that
    cannot be read. It is a leaf as well when an input differs in a way
    that cannot be followed: a name on one side only, or a name with
    several inputs that differ. A pair that follows an input is not checked
    for a difference of its own beside it."""
    leaves: set[str] = set()
    seen: set[tuple[str, str]] = set()
    pending = [(drv_a, drv_b)]
    while pending:
        a, b = pending.pop()
        if a == b or (a, b) in seen:
            continue
        seen.add((a, b))
        followed = False
        text_a, text_b = read_a(a), read_b(b)
        if text_a is not None and text_b is not None:
            try:
                inputs_a, inputs_b = _by_name(input_drvs(text_a)), _by_name(input_drvs(text_b))
            except ATermError:
                inputs_a = inputs_b = {}
            stuck = False
            for name in sorted(inputs_a.keys() | inputs_b.keys()):
                pa, pb = inputs_a.get(name, []), inputs_b.get(name, [])
                if pa == pb:
                    continue
                if len(pa) == 1 and len(pb) == 1:
                    pending.append((pa[0], pb[0]))
                    followed = True
                else:
                    stuck = True
            if stuck:
                leaves.add(normalise(name_of(a), None))
        if not followed:
            leaves.add(normalise(name_of(a), None))
    return tuple(sorted(leaves))


def _by_name(paths: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for path in sorted(paths):
        out.setdefault(name_of(path), []).append(path)
    return out


def localise(
    a: dict, b: dict, read_a: Reader, read_b: Reader
) -> tuple[str, ValuePath, tuple[str, ...] | None] | None:
    """The first derived difference between two derived values as the key,
    the value path below it, and the walked derivation names when both
    sides hold a `drvPath` there, or None without a difference."""
    found = differences(a, b)
    if not found:
        return None
    key, path = found[0]
    names = None
    if not path and is_drv(a.get(key)) and is_drv(b.get(key)):
        names = walk(read_a, a[key], read_b, b[key])
    return key, path, names
