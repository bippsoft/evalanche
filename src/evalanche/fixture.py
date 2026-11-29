"""The fixture directory that generated path values point into.

The run creates and owns the directory. It holds a file, a subdirectory, a
name with a space, and one path that does not exist. Its path is resolved
with `os.path.realpath`, since CppNix misreports positions in files reached
through a symlink and `/var` and `/tmp` are symlinks on macOS.

Every file holds `CONTENT`, which is a Nix expression and readable text, so
`import` and `readFile` of a generated path both succeed. A store copy is
named by its name and content alone, so a fixture path copies to the same
store path in every run, whatever the fixture root.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

FILE = "file"
SUBDIRECTORY = "dir"
SPACED = "with space"
MISSING = "missing"
CONTENT = '"file"\n'


@dataclass(frozen=True)
class FixtureDir:
    root: Path

    @classmethod
    def create(cls, parent: Path | None = None) -> FixtureDir:
        root = Path(os.path.realpath(tempfile.mkdtemp(prefix="evalanche-fixture-", dir=parent)))
        (root / FILE).write_text(CONTENT)
        (root / SUBDIRECTORY).mkdir()
        (root / SUBDIRECTORY / FILE).write_text(CONTENT)
        (root / SPACED).write_text(CONTENT)
        return cls(root)

    def remove(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> FixtureDir:
        return self

    def __exit__(self, *exc) -> None:
        self.remove()

    @property
    def existing(self) -> tuple[str, ...]:
        """Absolute paths that exist."""
        return tuple(
            str(self.root / name) for name in (FILE, SUBDIRECTORY, f"{SUBDIRECTORY}/{FILE}", SPACED)
        )

    @property
    def copyable(self) -> tuple[str, ...]:
        """Absolute paths that exist and whose names are valid store path
        names. Only these are drawn as path literals, since coercing a path
        literal to a string copies it into the store, and both evaluators
        abort without a catchable error on a missing path or a name with a
        space."""
        return tuple(
            str(self.root / name) for name in (FILE, SUBDIRECTORY, f"{SUBDIRECTORY}/{FILE}")
        )

    @property
    def missing(self) -> str:
        """An absolute path that does not exist."""
        return str(self.root / MISSING)
