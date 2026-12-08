"""The failure corpus, decided in #20 and built in #45.

The corpus is a local directory, `.evalanche/` in the working directory by
default, with one JSON file per failure signature of each target.

```
.evalanche/
  .gitignore
  fixture/
  corpus/<target-key>/
    target.json
    .lock
    <digest>.json
    <digest>.nix
```

`<target-key>` is a slug of the target name and 8 hex digits of sha256 over
the canonical target identity, which `target.json` holds. `<digest>` is the
full signature digest. A display id is the shortest prefix of 8 or more hex
digits that is unique within one target directory, computed when the
corpus is read, so a collision never renames a file.

The directory, its `.gitignore` holding `*`, and `fixture/` are created by
the first write. `fixture/` has the layout of `evalanche.fixture`, and every
write checks and rewrites it (#24). Stored definitions name it through the
`<fixture>` placeholder, which replay replaces with its path.

Every write takes an `fcntl.flock` on the target's `.lock`, reads the
entry, merges into it, and renames a temporary file from the same
directory into place. Readers take no lock, since a rename is atomic.
`flock` is advisory and not reliable on NFS.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from evalanche import targets
from evalanche.fixture import FixtureDir
from evalanche.signature import ID_LENGTH, Signature

FORMAT = 1
DEFAULT_DIR = ".evalanche"
PLACEHOLDER = "<fixture>"
GITIGNORE = "*\n"
SLUG_LENGTH = 40
KEY_HEX = 8
DIGEST = re.compile(r"[0-9a-f]{64}")


class CorpusError(RuntimeError):
    """A corpus that cannot be read or written."""


def identity(target: targets.Target) -> dict:
    """The canonical identity of a target, as `target.json` holds it. A
    flake target is its ref as given, with a local path made canonical,
    and its name, or `attrPath` for a dotted fragment. A target file is its
    canonical path and its name. Path shorthand is the canonical module
    paths in the order given. A `--select` selection adds `select`, since
    stored definitions evaluate differently under another selection.
    `--derived` and `--no-derived` add `derived`, empty for `--no-derived`,
    since derived paths decide whether an error inside them is reached
    (#63). The `derived` attribute and the default stay out, as `options`
    does. `--exclude` adds `exclude`, since excluded paths are neither
    generated nor forced (#26), and the `exclude` attribute stays out."""
    if isinstance(target, targets.FlakeTarget):
        if target.path is not None:
            out = {"source": "flake", "ref": target.ref, "attrPath": list(target.path)}
        else:
            out = {"source": "flake", "ref": target.ref, "name": target.attr}
    elif isinstance(target, targets.FileTarget):
        out = {"source": "target-file", "file": str(target.path), "name": target.attr}
    elif isinstance(target, targets.PathsTarget):
        out = {"source": "path-shorthand", "paths": [str(p) for p in target.paths]}
    else:
        raise TypeError(target)
    if target.select is not None:
        out["select"] = [list(prefix) for prefix in target.select]
    if target.derived is not None:
        out["derived"] = [list(path) for path in target.derived]
    if target.exclude is not None:
        out["exclude"] = [list(path) for path in target.exclude]
    return out


def target_json(target: targets.Target) -> dict:
    """`target.json`: the display name and the identity."""
    return {"name": target.name, "identity": identity(target)}


def from_identity(data: dict) -> targets.Target:
    """The target that a stored identity names, read again."""
    source = data.get("source")
    select = data.get("select")
    select = None if select is None else tuple(tuple(prefix) for prefix in select)
    derived = data.get("derived")
    derived = None if derived is None else tuple(tuple(path) for path in derived)
    exclude = data.get("exclude")
    exclude = None if exclude is None else tuple(tuple(path) for path in exclude)
    if source == "flake":
        if "attrPath" in data:
            path = tuple(data["attrPath"])
            # A path of one name is quoted, since a bare name would read
            # `evalancheTargets.<name>`.
            fragment = (
                targets.nix_string(path[0]) if len(path) == 1 else targets.show_attr_path(path)
            )
            return targets.from_flake(f"{data['ref']}#{fragment}", select, derived, exclude)
        return targets.from_flake(f"{data['ref']}#{data['name']}", select, derived, exclude)
    if source == "target-file":
        return targets.from_file(data["file"], data["name"], select, derived, exclude)
    if source == "path-shorthand":
        return targets.from_paths(list(data["paths"]), select, derived, exclude)
    raise CorpusError(f"unknown target source `{source}`")


def slug(name: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return text[:SLUG_LENGTH].strip("-") or "target"


def target_key(target: targets.Target) -> str:
    canonical = json.dumps(identity(target), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()[:KEY_HEX]
    return f"{slug(target.name)}-{digest}"


def display_ids(digests: list[str]) -> dict[str, str]:
    """The shortest prefix of each digest, at least 8 hex digits, that no
    other digest in the list shares."""
    out = {}
    for digest in digests:
        length = ID_LENGTH
        while any(o != digest and o.startswith(digest[:length]) for o in digests):
            length += 1
        out[digest] = digest[:length]
    return out


def definitions_length(entry: dict) -> int:
    """How long an entry's example prints, for keeping the shorter one."""
    if entry.get("sides") is not None:
        return sum(len(d["text"]) for side in entry["sides"] for d in side["definitions"])
    return sum(len(d["text"]) for d in entry.get("definitions") or [])


@dataclass(frozen=True)
class Entry:
    """One stored entry, as read from `<digest>.json`."""

    key: str
    data: dict

    @property
    def digest(self) -> str:
        return self.data["digest"]

    @property
    def signature(self) -> Signature:
        return Signature.from_stored(self.data["components"])

    @property
    def found_by(self) -> str | None:
        return self.data.get("foundBy")


@dataclass(frozen=True)
class TargetDir:
    """One target directory with its `target.json` and entries."""

    key: str
    target: dict
    entries: list[Entry]

    def ids(self) -> dict[str, str]:
        return display_ids([e.digest for e in self.entries])


@dataclass(frozen=True)
class Corpus:
    """The corpus directory, `.evalanche/` or the `--corpus` directory."""

    root: Path

    @classmethod
    def at(cls, directory: str | None) -> Corpus:
        path = Path(directory if directory is not None else DEFAULT_DIR).expanduser()
        return cls(Path(os.path.abspath(path)))

    @property
    def targets_dir(self) -> Path:
        return self.root / "corpus"

    @property
    def fixture_path(self) -> Path:
        return self.root / "fixture"

    def directory(self, key: str) -> Path:
        return self.targets_dir / key

    # Reading.

    def read(self, key: str) -> TargetDir | None:
        """A target directory, or None when it does not exist."""
        directory = self.directory(key)
        target_file = directory / "target.json"
        if not target_file.is_file():
            return None
        target = _load(target_file)
        entries = []
        for path in sorted(directory.glob("*.json")):
            if path.name == "target.json" or not DIGEST.fullmatch(path.stem):
                continue
            data = _load(path)
            if data.get("format") != FORMAT:
                raise CorpusError(f"{path} has format {data.get('format')}, expected {FORMAT}")
            entries.append(Entry(key, data))
        return TargetDir(key, target, entries)

    def all(self) -> list[TargetDir]:
        if not self.targets_dir.is_dir():
            return []
        out = []
        for directory in sorted(self.targets_dir.iterdir()):
            if directory.is_dir():
                read = self.read(directory.name)
                if read is not None:
                    out.append(read)
        return out

    # Writing.

    def prepare(self) -> FixtureDir:
        """Create the corpus on its first write, and check and rewrite the
        fixture on every write."""
        self.root.mkdir(parents=True, exist_ok=True)
        gitignore = self.root / ".gitignore"
        if not gitignore.is_file() or gitignore.read_text() != GITIGNORE:
            _replace(gitignore, GITIGNORE)
        self.targets_dir.mkdir(exist_ok=True)
        return FixtureDir.at(self.fixture_path)

    def fixture(self) -> FixtureDir:
        """The corpus fixture, checked and rewritten."""
        return self.prepare()

    @contextlib.contextmanager
    def lock(self, key: str, target: dict) -> Iterator[Path]:
        """The target directory under its lock, with `target.json` written."""
        self.prepare()
        directory = self.directory(key)
        directory.mkdir(parents=True, exist_ok=True)
        with open(directory / ".lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                target_file = directory / "target.json"
                if not target_file.is_file():
                    _replace(target_file, _dump(target))
                yield directory
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def write(
        self,
        key: str,
        target: dict,
        new: dict,
        render: Callable[[dict], str],
        observed: bool = False,
        created: bool = False,
    ) -> dict:
        """Record one observation of a signature and return the entry as
        written. An existing entry keeps `first`, gets `last`, and counts
        the run unless `observed` says this run counted it already. When
        `created` says this run created the entry, its `first` record is
        replaced too, since both records describe one observation. Its
        definitions are replaced only when the new ones print shorter, or
        print as long and are shrunk where the stored ones are not. The
        `.nix` file is rendered from the entry and written on every
        write."""
        digest = new["digest"]
        with self.lock(key, target) as directory:
            path = directory / f"{digest}.json"
            if path.is_file():
                entry = _load(path)
                entry["last"] = new["last"]
                if created:
                    entry["first"] = new["first"]
                if not observed:
                    entry["count"] = entry.get("count", 0) + 1
                shorter = definitions_length(new) - definitions_length(entry)
                if shorter < 0 or (shorter == 0 and new.get("shrunk") and not entry.get("shrunk")):
                    for name in ("definitions", "sides", "shrunk"):
                        entry[name] = new.get(name)
            else:
                entry = dict(new)
            _replace(path, _dump(entry))
            _replace(directory / f"{digest}.nix", render(entry))
        return entry

    def retire(self, key: str, target: dict, digests: list[str]) -> None:
        """Delete the files of each entry, under the lock."""
        with self.lock(key, target) as directory:
            for digest in digests:
                for suffix in (".json", ".nix"):
                    with contextlib.suppress(FileNotFoundError):
                        (directory / f"{digest}{suffix}").unlink()

    def move(self, key: str, target: dict, old: str, new: str, scheme: int) -> None:
        """Move the entry `old`, signed under an older scheme, to the digest
        `new` under the lock. It keeps `first`, `count` and its definitions.
        When `new` has an entry already, `old` is removed, and the write
        that follows merges the observation into `new` as for `changed`."""
        with self.lock(key, target) as directory:
            source = directory / f"{old}.json"
            if not source.is_file():
                return
            destination = directory / f"{new}.json"
            if not destination.is_file():
                entry = _load(source)
                entry["signatureScheme"] = scheme
                entry["digest"] = new
                _replace(destination, _dump(entry))
            for suffix in (".json", ".nix"):
                with contextlib.suppress(FileNotFoundError):
                    (directory / f"{old}{suffix}").unlink()

    def nix_path(self, key: str, digest: str) -> Path:
        return self.directory(key) / f"{digest}.nix"


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CorpusError(f"cannot read {path}: {exc}") from exc


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _replace(path: Path, text: str) -> None:
    """Write a temporary file in the same directory and rename it over
    `path`."""
    handle, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
