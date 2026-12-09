"""Check the failure corpus and `replay` (#20, #45).

The five catalogue sequences from #29 run on a copy of the
`head-empty-list` fixture in `tmp_path`, with the corpus in its default
place, `.evalanche/` in the working directory:

1. a fuzz run writes an entry;
2. replay reports it `failing`;
3. the bug is fixed, replay reports it `fixed`, and `--retire` removes it;
4. a second fuzz run reports it `known` without shrinking it again;
5. a change makes replay report it `changed`.

Further tests replay entries of the other properties from catalogue rows,
a class without a message, and a cross-check signature, and check the
storage rules without an evaluator.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from evalanche import corpus, replay
from evalanche.corpus import Corpus, display_ids
from evalanche.evaluators import EVALUATORS
from evalanche.fixture import CONTENT
from evalanche.signature import Signature
from evalanche.values import (
    Attrs,
    Bool,
    Int,
    List,
    NearMiss,
    NixText,
    PathLiteral,
    StoreFile,
    Str,
    map_tree_text,
    tree_from_json,
    tree_to_json,
)

import catalogue
import reproduce

FIXTURES = catalogue.FIXTURES
HEAD = FIXTURES / "planted" / "head-empty-list.nix"
HEAD_LINE = "builtins.head cfg.hosts"
ROWS = {row.case: row for row in catalogue.ROWS}


def evalanche(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["evalanche", *args], cwd=cwd, capture_output=True, text=True, check=False
    )


def fuzz(cwd: Path, *args: str, seed: int = 1) -> subprocess.CompletedProcess:
    return evalanche(
        "fuzz", "--json", "--seed", str(seed), "--max-examples", "188", "head-empty-list.nix",
        *args, cwd=cwd,
    )


def replay_json(cwd: Path, *args: str) -> tuple[subprocess.CompletedProcess, dict]:
    done = evalanche("replay", "--json", *args, cwd=cwd)
    assert done.returncode in (0, 1), done.stderr
    return done, json.loads(done.stdout)


def entries(report: dict) -> list[dict]:
    return [e for target in report["targets"] for e in target["entries"]]


def stored(root: Path) -> dict[str, dict]:
    """Every entry in a corpus directory, by digest."""
    out = {}
    for path in (root / "corpus").glob("*/*.json"):
        if path.name != "target.json":
            out[path.stem] = json.loads(path.read_text())
    return out


@pytest.fixture
def head(tmp_path: Path) -> Path:
    """A working directory with a copy of the planted `head` module."""
    work = tmp_path / "work"
    work.mkdir()
    shutil.copy(HEAD, work / "head-empty-list.nix")
    return Path(os.path.realpath(work))


def edit(work: Path, new: str) -> None:
    path = work / "head-empty-list.nix"
    text = path.read_text()
    assert text.count(HEAD_LINE) == 1
    path.write_text(text.replace(HEAD_LINE, new))


# The five sequences.


def test_fuzz_writes_an_entry(head: Path, tmp_path: Path):
    done = fuzz(head)
    assert done.returncode == 1, done.stderr
    report = json.loads(done.stdout)
    root = head / ".evalanche"
    assert (root / ".gitignore").read_text() == "*\n"
    for name in ("file", "dir/file", "with space"):
        assert (root / "fixture" / name).read_text() == CONTENT
    (failure,) = report["failures"]
    assert failure["status"] == "new"
    assert report["corpus"] == []
    (key,) = [p.name for p in (root / "corpus").iterdir()]
    assert key.startswith("head-empty-list-nix-")
    target = json.loads((root / "corpus" / key / "target.json").read_text())
    assert target["identity"] == {
        "source": "path-shorthand",
        "paths": [str(head / "head-empty-list.nix")],
    }
    entry = stored(root)[failure["digest"]]
    assert entry["format"] == 1
    assert entry["signatureScheme"] == 4
    assert entry["digest"].startswith(failure["id"])
    assert Signature.from_stored(entry["components"]).digest == entry["digest"]
    assert entry["components"]["message"] == "'builtins.head' called on an empty list"
    assert entry["components"]["option"] == "greeter.banner"
    assert entry["components"]["position"] == "head-empty-list.nix:20"
    assert entry["foundBy"] is None and entry["sides"] is None
    assert entry["shrunk"] is True
    (definition,) = entry["definitions"]
    assert catalogue.definitions([definition["text"]]) == (
        "greeter.enable = true;",
        "greeter.hosts = [ ];",
    )
    assert tree_from_json(definition["value"]) == Attrs(
        (("greeter", Attrs((("enable", Bool(True)), ("hosts", List())))),)
    )
    assert entry["count"] == 1
    assert entry["options"] == []
    assert entry["hints"]["files"] == [] and entry["hints"]["noHints"] is False
    first = entry["first"]
    assert first == entry["last"]
    assert first["command"] == "fuzz" and first["seed"] == 1
    assert [e["name"] for e in first["evaluators"]] == ["cppnix", "lix"]
    assert {e["outcome"] for e in first["evaluators"]} == {"eval-error"}
    assert first["evaluators"][0]["position"]["line"] == 20
    assert first["lib"]["source"] == "pinned"
    assert first["lib"]["rootSource"] == "detected"
    assert first["lib"]["root"].endswith("/lib")
    repro = Path(failure["reproducer"]["file"])
    assert repro == root / "corpus" / key / f"{entry['digest']}.nix"
    assert repro.read_text() == failure["reproducer"]["text"]
    codes = catalogue.reproducer_codes(repro.read_text(), report, tmp_path)
    assert codes == {"cppnix": 1, "lix": 1}


def test_replay_reports_failing(head: Path):
    assert fuzz(head).returncode == 1
    done, report = replay_json(head)
    assert done.returncode == 1
    (result,) = entries(report)
    assert result["result"] == "failing"
    (entry,) = stored(head / ".evalanche").values()
    assert entry["count"] == 2
    assert entry["last"]["command"] == "replay"
    assert entry["last"]["seed"] is None
    assert entry["first"]["command"] == "fuzz"


def test_fixed_then_retired(head: Path):
    assert fuzz(head).returncode == 1
    edit(head, 'builtins.head (cfg.hosts ++ [ "x" ])')
    done, report = replay_json(head)
    assert done.returncode == 0
    (result,) = entries(report)
    assert (result["result"], result["detail"]) == ("fixed", "success")
    assert len(stored(head / ".evalanche")) == 1
    done = evalanche("replay", "--retire", cwd=head)
    assert done.returncode == 0, done.stderr
    assert f"retired {result['id']}" in done.stdout
    assert stored(head / ".evalanche") == {}
    assert not list((head / ".evalanche" / "corpus").glob("*/*.nix"))


def test_second_fuzz_reports_known_without_shrinking(head: Path):
    assert fuzz(head).returncode == 1
    done = fuzz(head, seed=2)
    assert done.returncode == 1, done.stderr
    report = json.loads(done.stdout)
    (known,) = report["corpus"]
    assert known["result"] == "failing"
    (failure,) = report["failures"]
    assert failure["status"] == "known"
    assert failure["digest"] == known["digest"]
    assert "fuzz: shrinking" not in done.stderr
    (entry,) = stored(head / ".evalanche").values()
    assert entry["count"] == 2
    assert entry["last"]["seed"] == 2
    human = evalanche(
        "fuzz", "--seed", "3", "--max-examples", "60", "head-empty-list.nix", cwd=head
    )
    assert "known failures, 1 entry" in human.stdout
    assert "   status    known" in human.stdout
    assert f"   repro     {failure['reproducer']['file']}" in human.stdout


def test_change_reports_changed(head: Path):
    assert fuzz(head).returncode == 1
    edit(head, 'throw "no hosts"')
    done, report = replay_json(head)
    assert done.returncode == 1
    (result,) = entries(report)
    assert result["result"] == "changed"
    new = result["new"]
    assert new["components"]["message"] == "no hosts"
    entries_now = stored(head / ".evalanche")
    assert set(entries_now) == {result["digest"], new["digest"]}
    created = entries_now[new["digest"]]
    assert created["first"]["command"] == "replay"
    assert created["definitions"] == entries_now[result["digest"]]["definitions"]
    human = evalanche("replay", cwd=head)
    assert human.returncode == 1
    assert "stored    property=valid-input" in human.stdout
    assert f"now       {new['id']} property=valid-input" in human.stdout


def as_scheme_2(root: Path, digest: str, monkeypatch, keep: bool = False) -> str:
    """Write the entry `digest` as a scheme 2 entry would be stored, and
    return its scheme 2 digest. The entry itself is removed unless `keep`."""
    from evalanche import signature

    (directory,) = (root / "corpus").iterdir()
    entry = json.loads((directory / f"{digest}.json").read_text())
    with monkeypatch.context() as patch:
        patch.setattr(signature, "SCHEME", 2)
        old = Signature.from_stored(entry["components"]).digest
    assert old != digest
    entry["signatureScheme"] = 2
    entry["digest"] = old
    (directory / f"{old}.json").write_text(json.dumps(entry))
    (directory / f"{old}.nix").write_text((directory / f"{digest}.nix").read_text())
    if not keep:
        (directory / f"{digest}.json").unlink()
        (directory / f"{digest}.nix").unlink()
    return old


def test_older_scheme_entry_moves_to_the_new_digest(head: Path, monkeypatch):
    first = json.loads(fuzz(head).stdout)
    ((digest, entry),) = stored(head / ".evalanche").items()
    assert entry["first"]["target"] == {"root": str(head)}
    old = as_scheme_2(head / ".evalanche", digest, monkeypatch)
    done, report = replay_json(head)
    assert done.returncode == 1
    (result,) = entries(report)
    assert (result["result"], result["digest"], result["movedFrom"]) == ("failing", digest, old)
    assert result["id"] == first["failures"][0]["id"]
    (moved,) = stored(head / ".evalanche").values()
    assert (moved["signatureScheme"], moved["digest"], moved["count"]) == (4, digest, 2)
    assert moved["first"] == entry["first"]
    assert moved["definitions"] == entry["definitions"]
    (directory,) = (head / ".evalanche" / "corpus").iterdir()
    assert [p.name for p in directory.glob("*.nix")] == [f"{digest}.nix"]
    _, again = replay_json(head)
    (result,) = entries(again)
    assert (result["result"], result["movedFrom"]) == ("failing", None)


def test_fuzz_moves_an_older_scheme_entry(head: Path, monkeypatch):
    fuzz(head)
    ((digest, _),) = stored(head / ".evalanche").items()
    old = as_scheme_2(head / ".evalanche", digest, monkeypatch)
    done = evalanche(
        "fuzz", "--seed", "2", "--max-examples", "60", "head-empty-list.nix", cwd=head
    )
    assert done.returncode == 1, done.stderr
    assert f", re-signed from {old[:8]}" in done.stdout
    assert "   status    known" in done.stdout
    assert "fuzz: shrinking" not in done.stderr
    assert set(stored(head / ".evalanche")) == {digest}


def test_older_scheme_entry_merges_into_an_existing_digest(head: Path, monkeypatch):
    fuzz(head)
    ((digest, entry),) = stored(head / ".evalanche").items()
    old = as_scheme_2(head / ".evalanche", digest, monkeypatch, keep=True)
    _, report = replay_json(head)
    results = {r["movedFrom"]: r for r in entries(report)}
    assert results[old]["result"] == "failing"
    assert results[None]["result"] == "failing"
    (merged,) = stored(head / ".evalanche").values()
    assert (merged["digest"], merged["count"]) == (digest, 2)
    assert merged["first"] == entry["first"]


def test_older_scheme_entry_with_other_components_is_changed(head: Path, monkeypatch):
    fuzz(head)
    ((digest, _),) = stored(head / ".evalanche").items()
    old = as_scheme_2(head / ".evalanche", digest, monkeypatch)
    edit(head, 'throw "no hosts"')
    _, report = replay_json(head)
    (result,) = entries(report)
    assert (result["result"], result["digest"], result["movedFrom"]) == ("changed", old, None)


# Selection, target errors and flags.


def test_no_corpus_and_clean_runs_leave_no_directory(head: Path):
    done = fuzz(head, "--no-corpus")
    assert done.returncode == 1
    report = json.loads(done.stdout)
    assert report["corpus"] is None
    assert report["failures"][0]["status"] == "new"
    assert report["failures"][0]["reproducer"]["file"] is None
    assert not (head / ".evalanche").exists()
    edit(head, 'builtins.head (cfg.hosts ++ [ "x" ])')
    assert fuzz(head).returncode == 0
    assert not (head / ".evalanche").exists()


def test_corpus_flag_moves_the_corpus(head: Path, tmp_path: Path):
    elsewhere = tmp_path / "elsewhere"
    assert fuzz(head, "--corpus", str(elsewhere)).returncode == 1
    assert not (head / ".evalanche").exists()
    assert len(stored(elsewhere)) == 1
    assert (elsewhere / "fixture" / "file").is_file()
    done, report = replay_json(head, "--corpus", str(elsewhere))
    assert [e["result"] for e in entries(report)] == ["failing"]


def test_replay_selects_by_id_and_target(head: Path):
    assert fuzz(head).returncode == 1
    (digest,) = stored(head / ".evalanche")
    done, report = replay_json(head, digest[:10])
    assert [e["digest"] for e in entries(report)] == [digest]
    done, report = replay_json(head, "--target", "head-empty-list.nix")
    assert len(entries(report)) == 1
    other = head / "other.nix"
    other.write_text("{ }\n")
    done, report = replay_json(head, "--target", "other.nix")
    assert entries(report) == []


def test_missing_target_is_a_target_error(head: Path):
    assert fuzz(head).returncode == 1
    (head / "head-empty-list.nix").unlink()
    done = evalanche("replay", "--json", cwd=head)
    assert done.returncode == 2
    report = json.loads(done.stdout)
    (target,) = report["targets"]
    assert "does not exist" in target["error"]
    assert [e["result"] for e in target["entries"]] == ["target-error"]


def test_refused_fixture_root(tmp_path: Path):
    """A definition that still names the run's fixture root after the
    rewrite is refused, here through Nix text that the rewrite does not
    reach."""
    root = str(tmp_path / "fixture")
    recorder = replay.Recorder(
        corpus=Corpus(tmp_path / "corpus"),
        key="k",
        target={},
        options=(),
        hints={},
        command="fuzz",
        seed=1,
        roots=(root,),
        context=lambda: None,
        placeholders=None,
    )
    stored_path = recorder.definition(Attrs((("p", PathLiteral(f"{root}/file")), ("s", Str(f"{root}/dir")))))
    assert stored_path["text"] == '{\n  p = (/. + "<fixture>/file");\n  s = "<fixture>/dir";\n}'
    assert tree_from_json(map_tree_text(stored_path["value"], lambda t: t.replace("<fixture>", "/x"))) == Attrs(
        (("p", PathLiteral("/x/file")), ("s", Str("/x/dir")))
    )
    with pytest.raises(corpus.CorpusError, match="still names the fixture root"):
        recorder.definition(Attrs((("p", NixText(f'builtins.readFile "{root}/file"')),)))


# Storage rules.


def test_display_ids_lengthen_on_collision():
    a = "abcdef01" + "0" * 56
    b = "abcdef01" + "1" * 56
    c = "12345678" + "2" * 56
    assert display_ids([a, b, c]) == {a: "abcdef010", b: "abcdef011", c: "12345678"}


def test_value_tree_json_is_exact():
    value = Attrs(
        (
            ("n", NearMiss(Int(-1), "intBetween-abc")),
            ("t", NixText("pkgs.hello")),
            ("p", StoreFile("evalanche-package-a")),
        )
    )
    assert tree_from_json(json.loads(json.dumps(tree_to_json(value)))) == value


def test_write_keeps_the_shorter_definitions(tmp_path: Path):
    store = Corpus(tmp_path / "c")

    def entry(text: str, time: str, shrunk: bool = True) -> dict:
        return {
            "format": 1,
            "digest": "f" * 64,
            "definitions": [{"text": text, "value": {}}],
            "sides": None,
            "shrunk": shrunk,
            "first": {"time": time},
            "last": {"time": time},
            "count": 1,
        }

    render = lambda e: e["definitions"][0]["text"]
    store.write("t", {"name": "t"}, entry("long text", "1"), render)
    written = store.write("t", {"name": "t"}, entry("short", "2"), render)
    assert written["definitions"][0]["text"] == "short"
    assert (written["first"]["time"], written["last"]["time"], written["count"]) == ("1", "2", 2)
    written = store.write("t", {"name": "t"}, entry("much longer text", "3"), render, observed=True)
    assert written["definitions"][0]["text"] == "short"
    assert written["count"] == 2
    assert (store.directory("t") / f"{'f' * 64}.nix").read_text() == "short"
    assert (tmp_path / "c" / ".gitignore").read_text() == "*\n"


def test_fixture_is_rewritten(tmp_path: Path):
    store = Corpus(tmp_path / "c")
    store.prepare()
    (store.fixture_path / "file").write_text("tampered")
    (store.fixture_path / "extra").write_text("x")
    (store.fixture_path / "missing").mkdir()
    store.prepare()
    assert (store.fixture_path / "file").read_text() == CONTENT
    assert sorted(p.name for p in store.fixture_path.iterdir()) == ["dir", "file", "with space"]


# Other properties and classes.


STORE_FILE_MODULE = """\
{ config, lib, ... }:
{
  options.p = lib.mkOption {
    type = lib.types.nullOr lib.types.package;
    default = null;
  };
  options.out = lib.mkOption {
    type = lib.types.str;
    default = "";
  };
  config.out =
    if config.p != null && lib.hasPrefix "evalanche-package-" config.p.name then
      throw "store file ${config.p.outPath}"
    else
      "";
}
"""


def test_store_files_replay_and_reproduce(tmp_path: Path):
    """A `package` option draws a store file in fresh private stores on
    both evaluators. The message names its store path, which the signature
    normalises. The stored entry replays, and the reproducer fails the same
    way with its `run` line and its `plain` line."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "package.nix").write_text(STORE_FILE_MODULE)
    done = evalanche(
        "fuzz", "--json", "--seed", "1", "--max-examples", "200", "package.nix", cwd=work
    )
    assert done.returncode == 1, done.stderr
    assert "store seed" not in done.stderr
    report = json.loads(done.stdout)
    (failure,) = report["failures"]
    assert failure["signature"]["message"] == "store file <store-path>"
    root = Path(os.path.realpath(work / ".evalanche"))
    entry = stored(root)[failure["digest"]]
    (definition,) = entry["definitions"]
    assert "builtins.toFile \"evalanche-package-" in definition["text"]
    assert "-evalanche-package-" not in json.dumps(definition)
    text = Path(failure["reproducer"]["file"]).read_text()
    assert "builtins.toFile \"evalanche-package-" in text
    assert catalogue.reproducer_codes(text, report, tmp_path) == {"cppnix": 1, "lix": 1}
    path = tmp_path / "plain.nix"
    path.write_text(text)
    # The plain line reads the caller's store, which a flake check fills
    # only on request.
    reproduce.pinned_store_path()
    for evaluator in EVALUATORS:
        plain = subprocess.run(
            [str(evaluator.bin_dir() / "nix-instantiate"), "--eval", "--strict", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert plain.returncode == 1, plain.stderr
        assert "store file /" in plain.stderr
        assert "-evalanche-package-" in plain.stderr
    done, replayed = replay_json(work)
    assert [e["result"] for e in entries(replayed)] == ["failing"]


def corpus_row(case: str, tmp_path: Path) -> tuple[dict, Path, Path]:
    """Run a catalogue row with a corpus in `tmp_path`."""
    row = ROWS[case]
    root = tmp_path / "corpus"
    run = row.execute(extra=("--corpus", str(root)), workdir=tmp_path / "work")
    assert run.code == 1, run.stderr
    cwd = row.prepare(tmp_path / "work")
    return run.report(), root, cwd


@pytest.mark.parametrize(
    "case", ["unwrap-if-leak-if", "unlisted-divergence", "differs", "out-of-memory"]
)
def test_rows_replay_failing(case: str, tmp_path: Path):
    report, root, cwd = corpus_row(case, tmp_path)
    digests = {f["digest"] for f in report["failures"]}
    assert set(stored(root)) == digests
    for failure in report["failures"]:
        entry = stored(root)[failure["digest"]]
        assert entry["foundBy"] == failure["foundBy"]
        if failure["relation"] is not None or failure["sides"] is not None:
            assert [s["side"] for s in entry["sides"]] == [s["side"] for s in failure["sides"]]
    done, replayed = replay_json(cwd, "--corpus", str(root))
    assert done.returncode == 1
    assert {e["digest"]: e["result"] for e in entries(replayed)} == {d: "failing" for d in digests}


FIXTURE_MODULE = """\
{ config, lib, ... }:
{
  options.p = lib.mkOption {
    type = lib.types.nullOr lib.types.path;
    default = null;
  };
  options.out = lib.mkOption {
    type = lib.types.str;
    default = "";
  };
  config.out =
    if config.p != null && lib.hasSuffix "/file" (toString config.p) then throw "fixture file" else "";
}
"""


def test_fixture_paths_use_the_placeholder(tmp_path: Path):
    """Stored definitions name the fixture as `<fixture>`, and replay and
    the stored reproducer use the corpus fixture."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "paths.nix").write_text(FIXTURE_MODULE)
    done = evalanche(
        "fuzz", "--json", "--seed", "1", "--max-examples", "200", "--jobs", "2", "paths.nix",
        cwd=work,
    )
    assert done.returncode == 1, done.stderr
    report = json.loads(done.stdout)
    (failure,) = report["failures"]
    root = Path(os.path.realpath(work / ".evalanche"))
    entry = stored(root)[failure["digest"]]
    (definition,) = entry["definitions"]
    assert "<fixture>/" in definition["text"]
    assert "<fixture>/" in json.dumps(definition["value"])
    assert "evalanche-fixture-" not in json.dumps(entry)
    text = Path(failure["reproducer"]["file"]).read_text()
    assert f"{root}/fixture/" in text
    codes = catalogue.reproducer_codes(text, report, tmp_path)
    assert codes == {"cppnix": 1, "lix": 1}
    done, replayed = replay_json(work, "--jobs", "2")
    assert [e["result"] for e in entries(replayed)] == ["failing"]


def test_deadline_cuts_replay(tmp_path: Path):
    """A stored timeout costs the eval timeout on each evaluator, so a time
    budget shorter than that cuts the replay. The entry is reported as
    `not-replayed` and left as it is, and nothing is explored."""
    report, root, cwd = corpus_row("timeout", tmp_path)
    # `target.json`, the entry and its reproducer.
    files = {p: p.read_bytes() for p in (root / "corpus").glob("*/*") if p.name != ".lock"}
    assert len(files) == 3
    row = ROWS["timeout"]
    run = row.execute(extra=("--corpus", str(root), "--time-budget", "0.5"), workdir=tmp_path / "work")
    assert run.code == 0, run.stderr
    cut = run.report()
    assert [e["result"] for e in cut["corpus"]] == ["not-replayed"]
    assert cut["failures"] == []
    assert cut["run"]["examples"] == 0
    assert cut["run"]["explored"] is False
    assert {p: p.read_bytes() for p in files} == files
    human = row.execute(
        json=False, extra=("--corpus", str(root), "--time-budget", "0.5"), workdir=tmp_path / "work"
    )
    assert "explored    nothing, the corpus replay used the whole time budget" in human.stdout
    assert "replayed 0 of 1 entries" in human.stdout
    assert "not-replayed" in human.stdout


def test_replay_order_is_oldest_last_first():
    def entry(digest: str, time: str) -> corpus.Entry:
        return corpus.Entry("k", {"digest": digest, "last": {"time": time}})

    a, b, c = entry("a" * 64, "2026-12-02T00:00:00Z"), entry("b" * 64, "2026-12-01T00:00:00Z"), entry("c" * 64, "2026-12-03T00:00:00Z")
    assert replay.replay_order([a, b, c]) == [b, a, c]
