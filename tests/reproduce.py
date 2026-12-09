"""Run a reproducer with the command on its `run` line, as a user would paste it.

The line opens a new private store, which fetches the pinned nixpkgs. The
flake checks have no network, so the new store is replaced with one store
for each evaluator, seeded once per session by adding the pinned source
from its path in the host store, the parent of `EVALANCHE_PINNED_LIB`. The
line runs under `/bin/sh` with `exec`, which checks its quoting and passes a
signal death through.
"""

from __future__ import annotations

import atexit
import functools
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evalanche import harness, reproducer
from evalanche.evaluators import EVALUATORS, pinned_lib
from evalanche.stores import PrivateStores

NEW_STORE = '$(realpath "$(mktemp -d)")'


def add_source(evaluator, store: str | None = None) -> str:
    """Add the pinned nixpkgs source from its path in the host store, the
    parent of `EVALANCHE_PINNED_LIB`, to `store` or the caller's store,
    under the name `source`, which is the path `fetchTarball` looks for.
    Return the store path."""
    result = subprocess.run(
        evaluator.add_command("source", pinned_lib().parent, store),
        capture_output=True,
        text=True,
        env=dict(os.environ, NO_COLOR="1"),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@functools.cache
def pinned_store_path() -> str:
    """The store path of the pinned nixpkgs source in the caller's store,
    added there once per session. A flake check uses a store of its own,
    which holds no copy until this adds one."""
    return add_source(EVALUATORS[0])


@functools.cache
def seeded_stores() -> PrivateStores:
    """Private stores that hold the pinned nixpkgs source.

    Each evaluator adds the source under the name `source`, which is the
    path `fetchTarball` looks for, to its own store, all in parallel. The
    caller's store needs no copy of it.
    """
    workdir = Path(tempfile.mkdtemp(prefix="evalanche-reproduce-"))
    atexit.register(shutil.rmtree, workdir, ignore_errors=True)
    stores = PrivateStores.create(workdir, EVALUATORS)

    def add(evaluator) -> None:
        add_source(evaluator, harness.local_store_url(stores.roots[evaluator.name]))

    with ThreadPoolExecutor(max_workers=len(EVALUATORS)) as pool:
        list(pool.map(add, EVALUATORS))
    return stores


def run_line(text: str) -> str:
    line = next(l for l in text.splitlines() if l.startswith("# run"))
    assert reproducer.PRIVATE_STORE in line, line
    return line.removeprefix("# run").strip()


def command(text: str, path: Path, evaluator) -> list[str]:
    """The argv that runs the `run` line of `text` on `evaluator`, with
    the reproducer at `path`."""
    root = seeded_stores().roots[evaluator.name]
    binary = str(evaluator.bin_dir() / "nix-instantiate")
    line = run_line(text).replace(NEW_STORE, str(root))
    words = line.split(" ")
    assert words.count("nix-instantiate") == 1 and words[-1] == "THIS_FILE", line
    line = line.replace(" nix-instantiate ", f" {binary} ", 1).removesuffix("THIS_FILE")
    # `exec` keeps a signal death visible, since dash, the `/bin/sh` of
    # Ubuntu, forks the command and reports SIGABRT as exit 134.
    return ["/bin/sh", "-c", f'exec {line}"$0"', str(path)]


def run(text: str, path: Path, evaluator, **kwargs) -> subprocess.CompletedProcess:
    """Write `text` to `path` and run its `run` line on `evaluator`."""
    path.write_text(text)
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    return subprocess.run(command(text, path, evaluator), check=False, **kwargs)
