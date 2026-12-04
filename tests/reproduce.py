"""Run a reproducer with the command on its `run` line, as a user would paste it.

The line opens a new private store, which fetches the pinned nixpkgs. The
flake checks have no network, so the new store is replaced with one store
for each evaluator, seeded once per session with the pinned source from the
caller's store. The checks add that source to their store first. The line
runs under `/bin/sh` with `exec`, which checks its quoting and passes a
signal death through.
"""

from __future__ import annotations

import atexit
import functools
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from evalanche import oneshot, reproducer
from evalanche.evaluators import CPPNIX, EVALUATORS, pinned_source
from evalanche.stores import PrivateStores

NEW_STORE = '$(realpath "$(mktemp -d)")'


@functools.cache
def pinned_store_path() -> str:
    """The store path of the pinned nixpkgs source in the caller's store.

    `fetchTarball` names the store path from the NAR hash and finds it in
    the caller's store without a download. In the flake checks, which use a
    store of their own, it is the copy that `nix store add` made.
    """
    source = pinned_source()
    expression = (
        f"builtins.fetchTarball {{ url = {json.dumps(source.url)}; "
        f"sha256 = {json.dumps(source.nar_hash)}; }}"
    )
    result = oneshot.evaluate(CPPNIX, expression, json=True)
    assert result.ok, result.stderr
    return json.loads(result.stdout)


@functools.cache
def seeded_stores() -> PrivateStores:
    """Private stores that hold the pinned nixpkgs source."""
    workdir = Path(tempfile.mkdtemp(prefix="evalanche-reproduce-"))
    atexit.register(shutil.rmtree, workdir, ignore_errors=True)
    stores = PrivateStores.create(workdir, EVALUATORS)
    stores.seed(EVALUATORS, [pinned_store_path()])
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
