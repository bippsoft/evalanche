"""Private stores for the evaluations of one command invocation, following #24.

`fuzz`, the shrink pass, the Lix cross-check and the baseline evaluate
generated definitions, which copy fixture paths into a store and read them
back. A read-only store computes the store path of a copy without writing
it, so a later `readFile` of the copy fails unless the host store already
holds the path. Each evaluator therefore gets a `harness.LocalStore` of its
own under the run workdir, removed with it, and CppNix and Lix never share a
store database. `schema`, hint reading and target loading stay on the
caller's store through `LoadedTarget.store_option()`.

A private store reads the host `/nix/store` as a plain filesystem, so the
pinned lib imports, but it holds none of the flake sources and inputs that
loading fetched. Before the first evaluation each store is seeded with
`nix copy --no-check-sigs` from the caller's store, both stores at once. A
target with nothing to seed skips the copy. The run then needs no network,
and inputs that need `access-tokens` still evaluate.

`local?root=DIR` keeps the store directory of `NIX_STORE_DIR`, or
`/nix/store`, in the names of its paths and writes them under
`DIR/nix/store` on CppNix 2.36.0 and Lix 2.95.4. A store seeded by the
evaluator that opens it agrees with itself on both.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from evalanche import harness
from evalanche.evaluators import Evaluator


class SeedError(RuntimeError):
    """A `nix copy` into a private store that failed."""


@dataclass(frozen=True)
class PrivateStores:
    """One private store root for each evaluator, under `root`.

    `seconds` holds the time the last seed took by evaluator name, and
    stays empty until `seed` copies something. `seeded` holds the paths
    copied so far by evaluator name.
    """

    root: Path
    roots: dict[str, Path]
    seconds: dict[str, float]
    seeded: dict[str, set[str]]

    @classmethod
    def create(cls, workdir: Path, evaluators: Iterable[Evaluator]) -> PrivateStores:
        root = Path(harness.real_path(workdir)) / "stores"
        roots = {}
        for evaluator in evaluators:
            path = root / evaluator.name
            path.mkdir(parents=True, exist_ok=True)
            roots[evaluator.name] = path
        return cls(root, roots, {}, {})

    def store(self, evaluator: Evaluator) -> harness.LocalStore:
        return harness.LocalStore(self.roots[evaluator.name])

    def seed(
        self,
        evaluators: Iterable[Evaluator],
        paths: Iterable[str],
    ) -> None:
        """Copy `paths` from the caller's store into the store of each
        evaluator, in parallel."""
        paths = tuple(dict.fromkeys(paths))
        if not paths:
            return
        evaluators = tuple(evaluators)
        with ThreadPoolExecutor(max_workers=len(evaluators)) as pool:
            done = list(pool.map(lambda e: self._copy(e, paths), evaluators))
        for evaluator, seconds in zip(evaluators, done, strict=True):
            self.seconds[evaluator.name] = seconds
            self.seeded.setdefault(evaluator.name, set()).update(paths)

    def _copy(self, evaluator: Evaluator, paths: tuple[str, ...]) -> float:
        # The copy runs under the caller configuration, so it reads the
        # store that loading wrote to, as `store` or `NIX_REMOTE` names it.
        command = [
            str(evaluator.bin_dir() / "nix"),
            "--extra-experimental-features",
            "nix-command",
            "copy",
            "--no-check-sigs",
            "--to",
            harness.local_store_url(self.roots[evaluator.name]),
            *paths,
        ]
        start = time.monotonic()
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            env=dict(os.environ, NO_COLOR="1"),
            check=False,
        )
        if result.returncode != 0:
            raise SeedError(
                f"seeding the {evaluator.name} store failed\n{result.stderr.strip()}"
            )
        return time.monotonic() - start

    def holds(self, evaluator: Evaluator, paths: Iterable[str]) -> bool:
        """Whether a seed has already copied every path in `paths` into the
        store of `evaluator`."""
        return set(paths) <= self.seeded.get(evaluator.name, set())

    def remove(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

