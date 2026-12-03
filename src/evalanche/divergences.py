"""The known divergence list from #21 and #46.

`divergences.nix` holds the entries. The package build writes
`divergences.json` beside it, and a run reads that file. Without it, as in
the development shell, the list is evaluated once with the pinned CppNix.

An entry matches a case when every evaluator of the case matches the side
of its family. A side matches when the class is equal and, when the side
sets `message`, the pattern fullmatches the evaluator's message with ANSI
and OSC 8 codes removed and no literal replaced. Entries are tried in file
order and the first match wins. A probe-only entry, which has no `match`,
never matches a case. Matching runs after grouping, so it applies only to
a case whose evaluators fall into more than one group.
"""

from __future__ import annotations

import functools
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from evalanche.evaluators import CPPNIX
from evalanche.harness import strip_ansi
from evalanche.outcome import error_text

HERE = Path(__file__).resolve().parent
DIVERGENCES_NIX = HERE / "divergences.nix"
DIVERGENCES_JSON = HERE / "divergences.json"
FIELDS = {"id", "description", "source", "intentional", "upstream", "probe", "match"}


@dataclass(frozen=True)
class Side:
    """One family's side of an entry."""

    outcome: str
    message: re.Pattern | None = None

    def matches(self, outcome: str, message: str | None) -> bool:
        if outcome != self.outcome:
            return False
        if self.message is None:
            return True
        return message is not None and self.message.fullmatch(message) is not None


@dataclass(frozen=True)
class Entry:
    id: str
    description: str
    source: str
    intentional: bool
    upstream: str | None
    probe: str
    # The side of each family, or None for a probe-only entry.
    match: dict[str, Side] | None = None

    def matches(self, sides) -> bool:
        """Whether every `(family, outcome, message)` in `sides` matches."""
        if self.match is None:
            return False
        for family, outcome, message in sides:
            side = self.match.get(family)
            if side is None or not side.matches(outcome, message):
                return False
        return True


def parse(data: list[dict]) -> tuple[Entry, ...]:
    """The entries of the JSON form of `divergences.nix`."""
    out = []
    for item in data:
        unknown = set(item) - FIELDS
        if unknown:
            raise ValueError(f"divergence {item.get('id')}: unknown fields {sorted(unknown)}")
        match = None
        if item.get("match") is not None:
            match = {
                family: Side(
                    side["class"],
                    None if side.get("message") is None else re.compile(side["message"], re.S),
                )
                for family, side in item["match"].items()
            }
        out.append(
            Entry(
                id=item["id"],
                description=item["description"],
                source=item["source"],
                intentional=item["intentional"],
                upstream=item.get("upstream"),
                probe=item["probe"],
                match=match,
            )
        )
    ids = [e.id for e in out]
    if len(set(ids)) != len(ids):
        raise ValueError("divergence ids are not unique")
    return tuple(out)


@functools.lru_cache(maxsize=1)
def load() -> tuple[Entry, ...]:
    """The divergence list, from the JSON the build wrote or from the Nix
    file through the pinned CppNix."""
    if DIVERGENCES_JSON.exists():
        return parse(json.loads(DIVERGENCES_JSON.read_text(encoding="utf-8")))
    result = subprocess.run(
        [
            str(CPPNIX.bin_dir() / "nix-instantiate"),
            "--eval",
            "--strict",
            "--json",
            "--store",
            "dummy://",
            str(DIVERGENCES_NIX),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return parse(json.loads(result.stdout))


def message(result) -> str | None:
    """The message an entry matches, the error line without ANSI or OSC 8
    codes and with no literal replaced."""
    text = error_text(result)
    return None if text is None else strip_ansi(text).strip()


def first_match(entries, sides) -> Entry | None:
    """The first entry that every `(family, outcome, message)` matches."""
    return next((e for e in entries if e.matches(sides)), None)
