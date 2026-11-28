"""The fixture directory that generated path values point into.

The run creates and owns the directory. It holds a file, a subdirectory, a
name with a space, and one path that does not exist. Its path is resolved
with `os.path.realpath`, since CppNix misreports positions in files reached
through a symlink and `/var` and `/tmp` are symlinks on macOS.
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


@dataclass(frozen=True)
class FixtureDir:
    root: Path

    @classmethod
    def create(cls, parent: Path | None = None) -> FixtureDir:
        root = Path(os.path.realpath(tempfile.mkdtemp(prefix="evalanche-fixture-", dir=parent)))
        (root / FILE).write_text("file\n")
        (root / SUBDIRECTORY).mkdir()
        (root / SUBDIRECTORY / FILE).write_text("file\n")
        (root / SPACED).write_text("file\n")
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
    def missing(self) -> str:
        """An absolute path that does not exist."""
        return str(self.root / MISSING)
