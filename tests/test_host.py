"""Tests that need a real host, run only with `EVALANCHE_HOST=1`.

The flake checks run in the build sandbox, which has no systemd user
manager and no host Nix configuration. These tests run outside it, inside
`nix develop`, on a machine whose Nix configuration they may change through
the environment of the test process.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from evalanche import harness, targets
from evalanche.evaluators import EVALUATORS
from evalanche.harness import Evaluation, Expression, Limits, ReadOnlyStore, cgroup_wrapper
from evalanche.outcome import Outcome, classify
from evalanche.stores import PrivateStores

pytestmark = pytest.mark.skipif(
    os.environ.get("EVALANCHE_HOST") != "1", reason="needs a real host"
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CPPNIX = next(e for e in EVALUATORS if e.name == "cppnix")

# Ten million nested attrsets, which need more than 1 GiB with no heap cap.
CHAINED_ATTRSETS = (
    "builtins.seq (builtins.foldl' (acc: i: { inherit acc i; }) { }"
    " (builtins.genList (x: x) 10000000)) null"
)

# `systemd-run --user` finds the user manager through these. The harness
# gives the evaluator an environment built from nothing, so the test passes
# them on.
USER_BUS_ENV = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


@pytest.mark.skipif(sys.platform != "linux", reason="needs a systemd user manager")
@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_cgroup_overrun_is_out_of_memory(evaluator):
    env = {name: os.environ[name] for name in USER_BUS_ENV if name in os.environ}
    result = harness.evaluate(
        Evaluation(
            evaluator,
            Expression(CHAINED_ATTRSETS),
            limits=Limits(timeout=120.0, heap=None, wrapper=cgroup_wrapper("256M")),
            env=env,
        )
    )
    assert result.signal == signal.SIGKILL, result.stderr[-2000:]
    assert not result.timed_out
    assert not result.output_limited
    assert classify(result) is Outcome.OUT_OF_MEMORY


@pytest.mark.skipif(sys.platform != "linux", reason="needs a systemd user manager")
def test_cgroup_limit_lowers_available_memory():
    # The scope's own `memory.max` is 256 MiB, far below `MemAvailable` on
    # any runner, so the reader returns at most that.
    script = "from evalanche import budget; print(budget.linux_available())"
    result = subprocess.run(
        [*cgroup_wrapper("256M"), sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    available = int(result.stdout)
    assert 0 <= available <= 256 * 2**20


def unique_flake(tmp_path: Path) -> Path:
    """A copy of the `flake` fixture whose source no store holds yet."""
    flake = tmp_path / "flake"
    shutil.copytree(FIXTURES / "flake", flake)
    with (flake / "port.nix").open("a") as f:
        f.write(f"# {uuid.uuid4()}\n")
    return flake


def assert_store_reaches_evaluation(flake: Path, root: Path, workdir: Path):
    loaded = targets.load(CPPNIX, targets.from_flake(f"{flake}#service"))
    # CppNix 2.36.0 prints `local?root=X` back as `local://?root=X`.
    assert loaded.store is not None and loaded.store.endswith(f"?root={root}")
    # Loading copied the flake into the chroot store, and the host store
    # does not have it.
    source = loaded.locked.ref.removeprefix("path:").split("?")[0]
    assert source.startswith("/nix/store/")
    assert (root / source.lstrip("/")).is_dir()
    assert not Path(source).exists()

    # The private stores are seeded from the chroot store, which alone
    # holds the source.
    assert loaded.seed == (source,)
    workdir.mkdir()
    stores = PrivateStores.create(workdir, EVALUATORS)
    stores.seed(EVALUATORS, loaded.seed)
    baseline = targets.baseline(tuple(EVALUATORS), loaded, stores)
    for entry in baseline.results:
        assert entry.outcome is Outcome.SUCCESS, entry.result.stderr[-2000:]
        store = entry.result.argv[entry.result.argv.index("--store") + 1]
        assert store == harness.local_store_url(stores.roots[entry.result.evaluator])


def test_store_setting_reaches_the_evaluation(tmp_path, monkeypatch):
    root = tmp_path / "store"
    host = os.environ.get("NIX_CONFIG", "")
    monkeypatch.setenv("NIX_CONFIG", f"{host}\nstore = local?root={root}\n")
    monkeypatch.delenv("NIX_REMOTE", raising=False)
    assert_store_reaches_evaluation(unique_flake(tmp_path), root, tmp_path / "run")


def test_nix_remote_reaches_the_evaluation(tmp_path, monkeypatch):
    root = tmp_path / "store"
    monkeypatch.setenv("NIX_REMOTE", f"local?root={root}")
    assert_store_reaches_evaluation(unique_flake(tmp_path), root, tmp_path / "run")


def test_evaluation_without_the_store_misses_the_source(tmp_path, monkeypatch):
    root = tmp_path / "store"
    monkeypatch.setenv("NIX_REMOTE", f"local?root={root}")
    loaded = targets.load(CPPNIX, targets.from_flake(f"{unique_flake(tmp_path)}#service"))
    monkeypatch.delenv("NIX_REMOTE")
    result = harness.evaluate(
        Evaluation(
            CPPNIX,
            Expression(targets.evaluation_expression(loaded.locked)),
            store=ReadOnlyStore(),
        )
    )
    assert classify(result) is not Outcome.SUCCESS
