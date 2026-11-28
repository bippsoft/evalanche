"""The API a hint set's Python file uses, from #19.

A function named in a `python` field takes a `Context` and returns a
Hypothesis strategy for the value tree at its node:

    from hypothesis import strategies as st
    from evalanche.hint_api import UNDEFINED, attrs, lit

    def greeter_pair(ctx):
        @st.composite
        def draw(draw):
            enable = draw(ctx.child("enable"))
            hosts = draw(ctx.child("hosts"))
            if enable == lit(True) and hosts == lit([]):
                hosts = lit(["localhost"])
            return attrs({"enable": enable, "hosts": hosts, "port": UNDEFINED})
        return draw()

`lit` wraps plain Python data as value-tree literals, `attrs` builds an
attrset from a mapping and drops `UNDEFINED` entries, and `UNDEFINED`
leaves an option undefined.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from hypothesis import strategies as st

from evalanche.values import Attrs, Value, from_python


class _Undefined:
    """The sentinel that leaves an option undefined."""

    _instance: _Undefined | None = None

    def __new__(cls) -> _Undefined:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNDEFINED"


UNDEFINED = _Undefined()


def lit(value: Any) -> Value:
    """A value tree for `None`, a bool, an int, a float, a string, or a list
    or dict of those."""
    return from_python(value)


def attrs(items: Mapping[str, Any]) -> Attrs:
    """An attrset from a mapping of names to value trees or plain data. An
    entry whose value is `UNDEFINED` is left out."""
    out = []
    for name, value in items.items():
        if value is UNDEFINED:
            continue
        out.append((name, value if _is_value(value) else lit(value)))
    return Attrs(tuple(out))


def _is_value(value: Any) -> bool:
    return type(value).__module__ == "evalanche.values"


def clean(value: Any, where: str) -> Any:
    """`value` with every `UNDEFINED` attrset entry removed. `UNDEFINED`
    itself is kept, and anything that is not a value tree is an error."""
    if value is UNDEFINED:
        return value
    if isinstance(value, Attrs):
        return Attrs(
            tuple((k, clean(v, where)) for k, v in value.items if v is not UNDEFINED)
        )
    if not _is_value(value):
        raise TypeError(
            f"the Python hint at {where} returned {value!r}, which is not a value tree. "
            "Wrap plain data with `evalanche.hint_api.lit`."
        )
    return value


@dataclass(frozen=True)
class Context:
    """What a Python hint sees of its node.

    - `path`: the node's path in placeholder form, `""` at the root.
    - `type`: the node's schema type node, or None at an attrset of options
      that is not a type node, such as the root.
    - `type_id`: the node's schema id, or None as for `type`.
    - `derived`: the strategy the node would get without the hint.
    - `invalid`: a strategy for near misses when the position is in invalid
      mode, and None otherwise. Invalid mode is not built yet, so it is
      always None.
    """

    path: str
    type: dict | None
    type_id: str | None
    derived: st.SearchStrategy
    invalid: st.SearchStrategy | None
    _child: Callable[[str], st.SearchStrategy]

    def child(self, name: str) -> st.SearchStrategy:
        """The strategy the child `name` would get, derived or hinted by a
        type hint. `name` is a path relative to the node in placeholder
        form, such as `enable`, `<name>` or `*`, and it may hold several
        segments. An option child always draws a value, so a function that
        wants it undefined returns `UNDEFINED` in its place."""
        return self._child(name)
