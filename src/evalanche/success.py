"""Success values, which `merge` compares and `differential` (#46) will.

A success value is the configuration walked by `success.nix` and printed
with `--json`. Two values are compared as JSON trees, and a difference is
named by its value path, the attribute names and list indexes down to it.
`differences` lists every differing path in sorted order, so its first
entry is the first differing path that #18 signs with.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evalanche import harness

SUCCESS_NIX = Path(__file__).resolve().parent / "success.nix"

ValuePath = tuple[str | int, ...]


def _nix_path(path: Path) -> str:
    text = str(path).replace("\\", "\\\\").replace('"', '\\"').replace("${", "\\${")
    return f'(/. + "{text}")'


def expression(evaluation: str) -> str:
    """The success value of the Nix expression `evaluation`."""
    return f"(import {_nix_path(Path(harness.real_path(SUCCESS_NIX)))}) ({evaluation})"


def walker_text() -> str:
    """The walker as one Nix expression without its comments, for a
    reproducer to inline."""
    lines = SUCCESS_NIX.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#")).strip()


def parse(result: harness.RawResult) -> Any:
    """The value a successful `--json` evaluation printed."""
    return json.loads(result.stdout)


def differences(a: Any, b: Any, prefix: ValuePath = ()) -> list[ValuePath]:
    """Every value path where `a` and `b` differ, in sorted order. A key
    or an index on one side only differs at that key or index, and two
    values of different JSON kinds differ where they sit."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[ValuePath] = []
        for key in sorted(a.keys() | b.keys()):
            if key not in a or key not in b:
                out.append((*prefix, key))
            else:
                out += differences(a[key], b[key], (*prefix, key))
        return out
    if isinstance(a, list) and isinstance(b, list):
        out = []
        for index in range(max(len(a), len(b))):
            if index >= len(a) or index >= len(b):
                out.append((*prefix, index))
            else:
                out += differences(a[index], b[index], (*prefix, index))
        return out
    if type(a) is not type(b) or a != b:
        return [prefix]
    return []


def at(value: Any, path: ValuePath) -> Any:
    """The value at `path`, or None when the path is missing."""
    for step in path:
        if isinstance(step, int):
            if not isinstance(value, list) or step >= len(value):
                return None
            value = value[step]
        else:
            if not isinstance(value, dict) or step not in value:
                return None
            value = value[step]
    return value
