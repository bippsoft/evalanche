"""Locate the pinned evaluators and query them."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Evaluator:
    """One evaluator under test. `family` names the code base, `cppnix` or
    `lix`, so that two versions of one evaluator share it. The wording table
    and the divergence list pair the sides of different families (#46).

    `add_path` is the `nix` subcommand that adds a path to a store under a
    name of the caller's choosing. Lix 2.95.4 has only `store add-path`, and
    CppNix 2.36.0 keeps it as a deprecated alias of `store add`."""

    name: str
    env_var: str
    override: Path | None = None
    family: str | None = None
    add_path: tuple[str, ...] = ("store", "add-path")

    @property
    def kin(self) -> str:
        """The family, or the name for an evaluator without one."""
        return self.family or self.name

    def bin_dir(self) -> Path:
        if self.override is not None:
            return self.override
        value = os.environ.get(self.env_var)
        if not value:
            raise RuntimeError(
                f"{self.env_var} is not set. Run evalanche through `nix run` "
                "or inside `nix develop`."
            )
        return Path(value)

    def add_command(self, name: str, path: Path, store: str | None = None) -> list[str]:
        """The argv that adds `path` to `store`, or to the caller's store
        when it is None, as a store path named `name`. It prints the path."""
        where = [] if store is None else ["--store", store]
        return [
            str(self.bin_dir() / "nix"),
            "--extra-experimental-features",
            "nix-command",
            *self.add_path,
            "--name",
            name,
            *where,
            str(path),
        ]

    def version(self) -> str:
        result = subprocess.run(
            [str(self.bin_dir() / "nix"), "--version"],
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.splitlines()[0].strip()


CPPNIX = Evaluator("cppnix", "EVALANCHE_CPPNIX_BIN", family="cppnix")
LIX = Evaluator("lix", "EVALANCHE_LIX_BIN", family="lix")
EVALUATORS = (CPPNIX, LIX)


def pinned_lib() -> Path:
    """The `lib` directory of the pinned nixpkgs."""
    value = os.environ.get("EVALANCHE_PINNED_LIB")
    if not value:
        raise RuntimeError(
            "EVALANCHE_PINNED_LIB is not set. Run evalanche through `nix run` "
            "or inside `nix develop`."
        )
    return Path(value)


@dataclass(frozen=True)
class PinnedSource:
    """The pinned nixpkgs as a tarball that reproducers fetch."""

    rev: str
    nar_hash: str

    @property
    def url(self) -> str:
        return f"https://github.com/NixOS/nixpkgs/archive/{self.rev}.tar.gz"


def pinned_source() -> PinnedSource:
    """The rev and NAR hash of the pinned nixpkgs."""
    rev = os.environ.get("EVALANCHE_PINNED_REV")
    nar_hash = os.environ.get("EVALANCHE_PINNED_NARHASH")
    if not rev or not nar_hash:
        raise RuntimeError(
            "EVALANCHE_PINNED_REV and EVALANCHE_PINNED_NARHASH are not set. Run "
            "evalanche through `nix run` or inside `nix develop`."
        )
    return PinnedSource(rev, nar_hash)
