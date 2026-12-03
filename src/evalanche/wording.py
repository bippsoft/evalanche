"""The wording table from #21 and #46.

Each pair holds a CppNix regex and a Lix regex over the output of
`signature.normalise`, for two messages that mean the same. A message that
fullmatches either side of a pair has the pair as its wording key, and any
other message has its normalised text. Two evaluators with the same class
and the same key agree, whatever their families, so the relation is an
equivalence. The first pair in table order wins.

A pair is added only when a run or a probe has seen both messages, and
`tests/test_wording.py` checks each pair with the measured messages.
Parser, `hashString`, `storePath` and `fetchurl` wording is left out, since
a generated module never reaches it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Pair:
    id: str
    cppnix: re.Pattern
    lix: re.Pattern

    def matches(self, message: str) -> bool:
        return bool(self.cppnix.fullmatch(message) or self.lix.fullmatch(message))


def _pair(id: str, cppnix: str, lix: str) -> Pair:
    return Pair(id, re.compile(cppnix), re.compile(lix))


PAIRS = (
    _pair(
        "list-bounds",
        r"'builtins\.(?:head|tail)' called on an empty list"
        r"|'builtins\.elemAt' called with index <int> on a list of size <int>",
        r"list index <int> is out of bounds|<name> called on an empty list",
    ),
    _pair(
        "assert",
        r"assertion <name> failed|.* is not equal to .*",
        r"assertion failed",
    ),
    _pair(
        "compare",
        r"cannot compare [^;()]*?(?:; values of that type are incomparable)?"
        r"(?:; values are .*| \(values are .*\))",
        r"cannot compare [^;()]*?(?:; values of that type are incomparable)?",
    ),
    _pair(
        "regex",
        r"invalid regular expression <name>",
        r"invalid regular expression <name>: .*",
    ),
    _pair(
        "missing-path",
        r"path <name> does not exist",
        r"(?:getting status of|opening file) <name>: No such file or directory",
    ),
    _pair(
        "float-to-int",
        r"NixFloat argument \S+ is not in the range of NixInt",
        r"builtins\.ceil result <float> is out of range for Nix integer \(i64\)",
    ),
)


def pair(message: str) -> Pair | None:
    """The first pair that `message` fullmatches on either side."""
    return next((p for p in PAIRS if p.matches(message)), None)


def key(message: str) -> tuple[str, str]:
    """The wording key of a normalised message: the pair id, or the text."""
    found = pair(message)
    return ("pair", found.id) if found is not None else ("message", message)


def same(a: str, b: str) -> bool:
    """Whether two normalised messages agree."""
    return key(a) == key(b)
