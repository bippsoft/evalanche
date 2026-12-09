"""Run the fuzz loop on the fixture targets and check what it reports.

Every test runs the pinned evaluators, so `evalanche` and the
`EVALANCHE_*` variables come from `nix develop` or the `fuzz` flake check.
The reproducers fetch the pinned nixpkgs by its NAR hash, which
`tests/reproduce.py` adds to their private stores so that no download
happens.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from hypothesis import HealthCheck, Phase, core, given, settings
from hypothesis import strategies as st
from hypothesis.internal import constants_ast
from hypothesis.internal.conjecture import providers

from evalanche import harness, reproducer, signature, targets
from evalanche.evaluators import EVALUATORS, pinned_lib
from evalanche.fixture import CONTENT, FixtureDir
from evalanche.fuzz import derive_limits
from evalanche.hypothesis_internals import (
    fixed_integer_draws,
    integer_draws_skip_min_value,
    without_local_constants,
)
from evalanche.harness import RawResult
from evalanche.outcome import Outcome
from evalanche.stores import PrivateStores, SeedError
from evalanche.strategies import Analysis
from evalanche.targets import Baseline, BaselineResult

import reproduce

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def evalanche(*args: str, cwd: Path = FIXTURES) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["evalanche", "fuzz", *([] if "--corpus" in args else ["--no-corpus"]), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def reproducers(stdout: str) -> list[str]:
    """The reproducer texts printed in the signature blocks."""
    out = []
    for block in re.findall(r"^   reproducer\n((?:     .*\n|\n)+?)(?=\n\S|\Z|\n\d)", stdout, re.M):
        out.append("".join(line[5:] + "\n" for line in block.splitlines()))
    return out


def run_reproducer(text: str, path: Path, evaluator) -> subprocess.CompletedProcess:
    """Run a reproducer with the command on its `run` line, as a user would
    paste it."""
    return reproduce.run(text, path, evaluator)


def block_lines(stdout: str, number: int) -> list[str]:
    lines = stdout.splitlines()
    start = next(
        i
        for i, l in enumerate(lines)
        if re.fullmatch(rf"{number} +\S+ +\S+(?: \| \S+)* +[0-9a-f]{{8}}", l)
    )
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("   reproducer"))
    return lines[start:end]


# The planted bug.


def test_planted_bug_is_found_shrunk_and_reproduced(tmp_path):
    result = evalanche("--max-examples", "200", "--seed", "1", "fuzz/planted/head-empty-list.nix")
    assert result.returncode == 1, result.stderr
    out = result.stdout
    assert "1 failure signature\n" in out
    assert "seed        1\n" in out
    block = block_lines(out, 1)
    assert block[0].split()[1:3] == ["valid-input", "eval-error"]
    assert block[1:6] == [
        "   'builtins.head' called on an empty list",
        "   option    greeter.banner",
        "   at        head-empty-list.nix:20:55",
        "   cppnix    exit 1",
        # The `list-bounds` wording pair folds the Lix message.
        "   lix       same",
    ]
    definitions = block[block.index("   definitions") + 1 :]
    assert definitions == ["     greeter.enable = true;", "     greeter.hosts = [ ];"]
    assert out.endswith("exit 1\n")

    (text,) = reproducers(out)
    assert "# signature " + block[0].split()[3] + " eval-error:" in text
    assert "# options   none\n" in text
    assert "# plain     nix-instantiate --eval --strict THIS_FILE" in text
    assert f"# store     {reproducer.STORE_NOTE}\n" in text
    messages = {
        "cppnix": "'builtins.head' called on an empty list",
        "lix": "list index 0 is out of bounds",
    }
    for evaluator in EVALUATORS:
        run = run_reproducer(text, tmp_path / "repro.nix", evaluator)
        assert run.returncode == 1, run.stderr
        assert messages[evaluator.name] in run.stderr


def test_planted_bug_json():
    result = evalanche(
        "--json", "--max-examples", "100", "--option", "max-call-depth", "5000", "fuzz/planted/head-empty-list.nix"
    )
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["format"] == 1
    assert report["target"]["source"] == "path-shorthand"
    assert report["target"]["root"] == os.path.realpath(FIXTURES / "fuzz" / "planted")
    assert report["lib"]["source"] == "pinned"
    assert report["options"] == [{"name": "max-call-depth", "value": "5000"}]
    assert report["exit"] == 1
    (failure,) = report["failures"]
    assert failure["signature"] == {
        "message": "'builtins.head' called on an empty list",
        "option": "greeter.banner",
        "position": "head-empty-list.nix:20",
        "paths": None,
        "type": None,
        "grouping": None,
        "derived": None,
        "derivation": None,
    }
    assert failure["foundBy"] is None
    assert failure["evaluators"]["lix"]["message"] == "list index 0 is out of bounds"
    assert failure["evaluators"]["cppnix"]["position"] == {
        "file": "head-empty-list.nix",
        "line": 20,
        "column": 55,
    }
    text = failure["reproducer"]["text"]
    assert "# options   --option max-call-depth 5000\n" in text
    assert "--option warn-dirty false --option max-call-depth 5000 THIS_FILE" in text


def test_same_seed_gives_the_same_signatures():
    args = ("--json", "--max-examples", "60", "--jobs", "4", "--seed", "7")
    reports = [
        json.loads(evalanche(*args, "fuzz/planted/head-empty-list.nix", "fuzz/planted/differs.nix").stdout)
        for _ in range(2)
    ]
    found = [
        [(f["id"], f["examples"], f["definitions"]) for f in r["failures"]] for r in reports
    ]
    assert found[0] == found[1]
    assert len(found[0]) == 3
    assert all(r["run"]["seed"] == 7 for r in reports)


# Remote flake targets.


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=evalanche", "-c", "user.email=evalanche@localhost", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_remote_flake_reproducer_reads_the_locked_ref(tmp_path):
    """A `git+file` flake stands in for a remote flake, since it is fetched
    by rev and NAR hash like `github:` and needs no network. The reproducer
    reads the locked original ref and not the `path:` ref of the store copy."""
    repo = tmp_path.resolve() / "remote"
    repo.mkdir()
    shutil.copy(FIXTURES / "fuzz" / "remote-flake" / "flake.nix", repo)
    shutil.copy(FIXTURES / "fuzz" / "planted" / "head-empty-list.nix", repo)
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "fixture")
    rev = git(repo, "rev-parse", "HEAD")

    result = evalanche("--max-examples", "200", "--seed", "1", f"git+file://{repo}#planted")
    assert result.returncode == 1, result.stderr
    (ref,) = re.findall(r"^ref +(\S+)$", result.stdout, re.M)
    assert ref.startswith(f"git+file://{repo}?")
    assert f"rev={rev}" in ref
    assert "narHash=sha256-" in ref
    assert "/nix/store" not in ref and "path:" not in ref

    (text,) = reproducers(result.stdout)
    assert f"(builtins.getFlake {json.dumps(ref)}).evalancheTargets.planted" in text
    messages = {
        "cppnix": "'builtins.head' called on an empty list",
        "lix": "list index 0 is out of bounds",
    }
    for evaluator in EVALUATORS:
        run = run_reproducer(text, tmp_path / "repro.nix", evaluator)
        assert run.returncode == 1, run.stderr
        assert messages[evaluator.name] in run.stderr

    report = json.loads(
        evalanche("--json", "--max-examples", "200", "--seed", "1", f"git+file://{repo}#planted").stdout
    )
    assert report["target"]["ref"] == ref


# The lib root.


def vendored(tmp_path: Path) -> Path:
    """The `vendored` fixture directory with a copy of the pinned `lib` at
    `vendor/lib`, under a fresh directory outside any git tree."""
    directory = tmp_path / "vendored"
    shutil.copytree(FIXTURES / "fuzz" / "vendored", directory)
    shutil.copytree(
        pinned_lib(),
        directory / "vendor" / "lib",
        ignore=shutil.ignore_patterns("tests"),
        copy_function=shutil.copyfile,
    )
    for path in (directory / "vendor").rglob("*"):
        if path.is_dir():
            path.chmod(0o755)
    return directory


def to_int_report(*args: str, cwd: Path) -> dict:
    result = evalanche("--json", "--max-examples", "50", "--seed", "1", *args, cwd=cwd)
    assert result.returncode == 1, result.stderr
    return json.loads(result.stdout)


def to_int_position(report: dict) -> str:
    (failure,) = report["failures"]
    assert failure["signature"]["message"].startswith("toInt: Could not convert")
    return failure["signature"]["position"]


@pytest.mark.parametrize("form", ["flake", "target-file"])
def test_vendored_lib_frames_are_not_target_frames(tmp_path, form):
    directory = vendored(tmp_path)
    if form == "flake":
        report = to_int_report("./vendored#vendored", cwd=tmp_path)
    else:
        report = to_int_report("-f", "targets.nix", "vendored", cwd=directory)
    assert report["signatureScheme"] == 4
    assert to_int_position(report) == "to-int.nix:12"
    root = report["target"]["root"]
    assert report["lib"]["root"] == os.path.join(root, "vendor", "lib")
    assert report["lib"]["rootSource"] == "detected"
    (failure,) = report["failures"]
    for name, evaluator in failure["evaluators"].items():
        files = {frame["file"] for frame in evaluator["trace"]}
        assert files == {"to-int.nix"}, name


def test_lib_without_modules_has_no_lib_root(tmp_path):
    directory = vendored(tmp_path)
    report = to_int_report("-f", "targets.nix", "noModules", cwd=directory)
    assert report["lib"]["root"] is None
    assert report["lib"]["rootSource"] is None
    # Every frame under the target root counts, so the position lies in
    # the copy of `lib`.
    assert to_int_position(report).startswith("vendor/lib/strings.nix:")

    result = evalanche("--max-examples", "1", "-f", "targets.nix", "noModules", cwd=directory)
    assert re.search(r"^lib +\S+, target, root unknown$", result.stdout, re.M)


def test_declared_lib_root_wins(tmp_path):
    directory = vendored(tmp_path)
    report = to_int_report("-f", "targets.nix", "declared", cwd=directory)
    assert report["lib"]["root"] == os.path.join(report["target"]["root"], "vendor", "lib")
    assert report["lib"]["rootSource"] == "declared"
    assert to_int_position(report) == "to-int.nix:12"

    result = evalanche("--max-examples", "1", "-f", "targets.nix", "declared", cwd=directory)
    assert re.search(r"^lib +\S+, target, root vendor/lib$", result.stdout, re.M)


def test_shorthand_inside_nixpkgs_keeps_its_target_frames():
    # The pinned lib's root is its `lib` directory and not the nixpkgs
    # tree, so a module elsewhere in the tree still has target frames.
    cppnix = next(e for e in EVALUATORS if e.name == "cppnix")
    lib = harness.real_path(pinned_lib())
    module = Path(lib).parent / "nixos" / "modules" / "misc" / "assertions.nix"
    loaded = targets.load(cppnix, targets.from_paths([str(module)]))
    assert loaded.root == str(module.parent)
    assert loaded.lib_root == lib
    assert loaded.lib_root_source == "detected"
    roots = signature.Roots(loaded.root, loaded.lib_root)
    frame = harness.Frame("while evaluating", str(module), 3, 1)
    assert roots.relative(frame) == signature.Position("assertions.nix", 3, 1)
    inside = harness.Frame("while evaluating", f"{lib}/modules.nix", 3, 1)
    assert roots.relative(inside) is None


@pytest.mark.parametrize(
    ("printed", "url"),
    [
        ("local://?root=/r", "local?root=/r"),
        ("local:///r", "/r"),
        ("local://", "local"),
        ("local", "local"),
        ("daemon", "daemon"),
        ("unix:///s", "unix:///s"),
    ],
)
def test_store_url_opens_under_both_evaluators(printed, url):
    assert targets.portable_store_url(printed) == url


# A flake on GitHub at a fixed rev. The flake check has no network, so this
# runs only with `EVALANCHE_NETWORK=1`.
GITHUB_REV = "6187023658e45837b64c2b80593cbf5b311469d3"
GITHUB_FLAKE = f"github:bippsoft/evalanche/{GITHUB_REV}?dir=tests/fixtures/flake"


@pytest.mark.skipif(os.environ.get("EVALANCHE_NETWORK") != "1", reason="needs network")
def test_github_flake_reproducer_reads_the_locked_ref(tmp_path):
    cppnix = next(e for e in EVALUATORS if e.name == "cppnix")
    loaded = targets.load(cppnix, targets.from_flake(f"{GITHUB_FLAKE}#service"))
    assert loaded.flake_ref.startswith(f"github:bippsoft/evalanche/{GITHUB_REV}?")
    assert "dir=tests/fixtures/flake" in loaded.flake_ref
    assert "narHash=sha256-" in loaded.flake_ref
    assert loaded.locked.ref.startswith("path:/")

    header = reproducer.Header(
        target=loaded.name,
        lib="pinned",
        property="valid-input",
        signature="none",
        expected="success on both",
        options=(),
    )
    text = reproducer.render(header, loaded, [], assertions=False)
    assert f"(builtins.getFlake {json.dumps(loaded.flake_ref)})" in text
    outputs = set()
    for evaluator in EVALUATORS:
        run = run_reproducer(text, tmp_path / "repro.nix", evaluator)
        assert run.returncode == 0, run.stderr
        outputs.add(run.stdout.strip())
    assert outputs == {"{ port = 8080; }"}


# Clean targets and expected outcomes.


def test_clean_target_exits_0_within_the_budget():
    start = time.monotonic()
    result = evalanche("--time-budget", "5", "fuzz/clean/valid-input.nix")
    elapsed = time.monotonic() - start
    assert result.returncode == 0, result.stderr
    assert "0 failure signatures\n" in result.stdout
    assert "stopped by --time-budget 5s" in result.stdout
    assert result.stdout.endswith("exit 0\n")
    # The budget runs from the end of the baseline, and the baseline and
    # the schema export take a few seconds.
    assert elapsed < 30


def test_failed_assertion_fails_the_baseline():
    result = evalanche("fuzz/failing-assertion.nix")
    assert result.returncode == 2
    assert "baseline evaluation of `fuzz/failing-assertion.nix` failed" in result.stderr
    assert "cppnix: assertion-failed" in result.stderr
    assert "lix: assertion-failed" in result.stderr


def test_option_reaches_both_baselines():
    assert evalanche("--max-examples", "5", "fuzz/warns.nix").returncode == 0
    result = evalanche("--option", "abort-on-warn", "true", "fuzz/warns.nix")
    assert result.returncode == 2
    assert "cppnix: eval-error" in result.stderr
    assert "lix: eval-error" in result.stderr


# Classes beyond `eval-error`.


def test_cross_check_records_a_differential_signature(tmp_path):
    result = evalanche("--max-examples", "100", "fuzz/planted/differs.nix")
    assert result.returncode == 1, result.stderr
    out = result.stdout
    assert "2 failure signatures, 1 found by cross-check\n" in out
    first = block_lines(out, 1)
    second = block_lines(out, 2)
    differential = second[0].split()[-1]
    assert first[0].split()[1:3] == ["valid-input", "eval-error"]
    assert f"   lix       different outcome, see differential {differential}" in first
    assert second[0].split()[1:-1] == ["differential", "eval-error", "|", "success"]
    assert "   found by valid-input" in second
    assert "   groups    cppnix | lix" in second
    assert "   cppnix    exit 1, eval-error" in second
    assert "   lix       exit 0, success" in second
    text = reproducers(out)[1]
    assert "# expected  eval-error on CppNix 2.36.0, success on Lix 2.95.4" in text
    codes = {e.name: run_reproducer(text, tmp_path / "repro.nix", e).returncode for e in EVALUATORS}
    assert codes == {"cppnix": 1, "lix": 0}


# Signatures and limits without an evaluator.


@pytest.mark.parametrize(
    ("raw", "normalised"),
    [
        ("attribute 'a' missing", "attribute <name> missing"),
        ("'builtins.head' called on an empty list", "'builtins.head' called on an empty list"),
        (
            "integer overflow in multiplying 9223372036854775807 * 1000",
            "integer overflow in multiplying <int> * <int>",
        ),
        ("cannot read /nix/store/" + "a" * 32 + "-source/x.nix", "cannot read <store-path>"),
        ("bad value 1.5 for /fix/dir/file", "bad value <float> for <fixture>/file"),
        ("The option `a.b' is used 2 times", "The option `a.b' is used <int> times"),
        ("\x1b[35;1m0\x1b[0m out of \x1b]8;;file://host/x#1\x1b\\a\x1b]8;;\x1b\\", "<int> out of a"),
    ],
)
def test_normalise(raw, normalised):
    assert signature.normalise(raw, "/fix/dir") == normalised


def test_normalise_replaces_the_target_root():
    text = "- In `/src/greeter/mod.nix': 0\n- In `/src/greeterx/b.nix': 1"
    assert signature.normalise(text, None, "/src/greeter") == (
        "- In `<root>/mod.nix': <int>\n- In `/src/greeterx/b.nix': <int>"
    )


HASH = "a" * 32
OTHER = "d" * 32


@pytest.mark.parametrize("store", ["/nix/store", "/tmp/build/store"])
def test_normalise_store_paths_without_the_store_dir(store):
    """A target inside a store and another store entry read the same
    whatever the store directory of the run (#58)."""
    root = f"{store}/{HASH}-source/nixos/modules/testing"
    own = f"module `{root}/service-runner.nix` needs the argument `pkgs`"
    assert signature.normalise(own, None, root) == (
        "module `<root>/service-runner.nix` needs the argument `pkgs`"
    )
    other = f"- In `/nix/store/{OTHER}-source/nixos/modules/misc/x.nix': 1"
    assert signature.normalise(other, None, root) == "- In `<store-path>': <int>"
    flake = f"- In `{store}/{HASH}-source/mod.nix': 1\n- In `{store}/{HASH}-source/b.nix': 2"
    assert signature.normalise(flake, None, f"{store}/{HASH}-source") == (
        "- In `<root>/mod.nix': <int>\n- In `<root>/b.nix': <int>"
    )


def test_normalise_store_path_needs_a_store_name():
    # A segment of 32 digits holds a letter outside nix-base32, or has no `-`.
    assert signature.normalise("/x/" + "e" * 32 + "-y", None) == "/x/" + "e" * 32 + "-y"
    assert signature.normalise("/x/" + "a" * 32, None) == "/x/" + "a" * 32
    url = "see file:///nix/store/" + "a" * 32 + "-source/x.nix"
    assert signature.normalise(url, None) == "see file://<store-path>"


UNIT_TYPE = "is not of type `string matching the pattern [a-z]+'. Definition values:"


@pytest.mark.parametrize(
    ("raw", "normalised"),
    [
        (
            'option `units."unit-a.x".wants."[definition 1-entry 2]"\' ' + UNIT_TYPE,
            "option `units.<name>.wants.*' " + UNIT_TYPE,
        ),
        # A quoted segment holds `'`, a `"` and a number.
        (
            'option `units."it\'s \\"9\\"".wants\' is used 2 times',
            "option `units.<name>.wants' is used <int> times",
        ),
        # A bare name, a keyword and a placeholder in a path.
        ('option `a\'b."in".<name>.*\' failed', "option `a'b.<name>.<name>.*' failed"),
        # A code span that is not an option path stays.
        ("in `string \"x\" 1' and 'y'", "in `string \"x\" 1' and <name>"),
    ],
)
def test_normalise_folds_quoted_option_segments(raw, normalised):
    """A quoted segment of an option path in a code span reads `<name>`, or
    `*` for a list element (#97)."""
    assert signature.normalise(raw, None) == normalised


def test_option_component_folds_concrete_keys():
    schema = {
        "options": [
            {"path": ["hosts", "a.b"], "type": "attrs-x", "hasDefault": True},
        ],
        "types": {
            "attrs-x": {"name": "attrs", "functor": "attrs", "description": "attribute set"},
        },
    }
    placeholders = signature.Placeholders(Analysis(schema))
    option = placeholders.option
    assert option('units."unit-a.x".wants."[definition 1-entry 2]"') == "units.<name>.wants.*"
    assert option("units.unit-a.wants") == "units.unit-a.wants"
    # A declared name stays, and a key below a type without options folds.
    assert option('hosts."a.b"."k.1".v') == 'hosts."a.b".<name>.v'


def test_generated_names_outside_the_selection_give_one_signature(tmp_path):
    """Every host name reaches `units` outside the selection as a derived
    name that `showOption` quotes (#97)."""
    module = tmp_path / "names.nix"
    for wants, message, option in (
        (
            '"${name}!"',
            "A definition for option `units.<name>.wants.*' " + UNIT_TYPE
            + "\n- In `<root>/names.nix': <name>",
            "hosts.<name>.enable",
        ),
        ('(throw "unit failed")', "unit failed", "units.<name>.wants"),
    ):
        module.write_text(GENERATED_NAMES.replace("WANTS", wants))
        result = evalanche(
            "--json", "--seed", "1", "--max-examples", "60", str(module), "--select", "hosts",
            cwd=tmp_path,
        )
        assert result.returncode == 1, result.stderr
        report = json.loads(result.stdout)
        assert report["run"]["outcomes"]["cppnix"]["eval-error"] > 1
        (failure,) = report["failures"]
        assert (failure["signature"]["message"], failure["signature"]["option"]) == (message, option)


# The keys of `hosts` reach `units`, outside the selection, as names that
# `showOption` quotes. Every host reads its unit, whose second `wants`
# entry, WANTS, fails.
GENERATED_NAMES = """{ lib, config, ... }:
{
  options.hosts = lib.mkOption {
    type = lib.types.attrsOf (
      lib.types.submodule (
        { name, ... }:
        {
          options.enable = lib.mkOption {
            type = lib.types.bool;
            default = true;
            apply = enable: builtins.deepSeq config.units."unit-${name}.x".wants enable;
          };
        }
      )
    );
    default = { };
  };
  options.units = lib.mkOption {
    type = lib.types.attrsOf (
      lib.types.submodule {
        options.wants = lib.mkOption { type = lib.types.listOf (lib.types.strMatching "[a-z]+"); };
      }
    );
    default = { };
  };
  config.units = lib.mapAttrs' (
    name: _: lib.nameValuePair "unit-${name}.x" { wants = [ "ok" WANTS ]; }
  ) config.hosts;
}
"""


def test_signature_ids():
    a = signature.Signature("valid-input", "eval-error", "m", "o", "f.nix:1")
    assert a.id == signature.Signature("valid-input", "eval-error", "m", "o", "f.nix:1").id
    assert re.fullmatch(r"[0-9a-f]{8}", a.id)
    assert a.id != signature.Signature("valid-input", "eval-error", "m", "o", "f.nix:2").id
    paths = signature.Signature("valid-input", "timeout", paths=("a", "b"))
    assert paths.components()[-1] == ("paths", "a\nb")


def test_parse_option():
    assert signature.parse_option('a."b.c".d') == ("a", "b.c", "d")
    assert signature.parse_option("users.users.alice.shell") == ("users", "users", "alice", "shell")


def baseline(elapsed: float, rss: int) -> Baseline:
    result = RawResult(
        evaluator="cppnix",
        argv=(),
        exit_code=0,
        signal=None,
        timed_out=False,
        output_limited=False,
        elapsed=elapsed,
        peak_rss=rss,
        stdout="",
        stderr="",
        stdout_truncated=False,
        stderr_truncated=False,
        error=None,
        messages=0,
        line_limit_exceeded=False,
        strays=False,
        pgid=0,
    )
    return Baseline((BaselineResult(result, Outcome.SUCCESS),))


def test_derived_limits():
    assert derive_limits(baseline(0.1, 50 * 2**20)) == harness.Limits(10.0, "256M")
    assert derive_limits(baseline(3.0, 600 * 2**20)) == harness.Limits(30.0, "1216M")
    assert derive_limits(baseline(0.1, 0), 2.5, "none") == harness.Limits(2.5, None)
    assert derive_limits(baseline(0.1, 0), None, "1G").heap == "1G"


def test_run_line_opens_a_new_private_store(tmp_path):
    """The store words of the `run` line, run by `/bin/sh` as pasted,
    write a fixture copy and read it back on both evaluators."""
    line = reproducer.run_line(())
    assert f"nix-instantiate --eval --strict {reproducer.PRIVATE_STORE} --option " in line
    fixture = FixtureDir.create(tmp_path)
    expression = f'builtins.readFile "${{/. + "{fixture.root}/file"}}"'
    for evaluator in EVALUATORS:
        binary = evaluator.bin_dir() / "nix-instantiate"
        run = subprocess.run(
            ["/bin/sh", "-c", f'{binary} --eval {reproducer.PRIVATE_STORE} -E "$0"', expression],
            capture_output=True,
            text=True,
            check=False,
        )
        assert run.returncode == 0, run.stderr
        assert run.stdout == f"{json.dumps(CONTENT)}\n"


def test_private_stores_hold_fixture_copies(tmp_path):
    """Each evaluator writes fixture copies to its own private store, and
    a copy has the same store path whatever the fixture root."""
    stores = PrivateStores.create(tmp_path, EVALUATORS)
    paths = set()
    for parent in (tmp_path / "a", tmp_path / "b"):
        parent.mkdir()
        fixture = FixtureDir.create(parent)
        assert (fixture.root / "with space").read_text() == CONTENT
        for evaluator in EVALUATORS:
            expression = (
                f'let p = "${{/. + "{fixture.root}/file"}}"; in '
                f"[ p (builtins.readFile p) (import p) ]"
            )
            result = harness.evaluate(
                harness.Evaluation(
                    evaluator,
                    harness.Expression(expression),
                    store=stores.store(evaluator),
                    json=True,
                )
            )
            assert result.exit_code == 0, result.stderr
            path, content, imported = json.loads(result.stdout)
            assert (content, imported) == (CONTENT, "file")
            paths.add(path)
            name = os.path.basename(path)
            assert (stores.roots[evaluator.name] / "nix" / "store" / name).is_file()
    assert len(paths) == 1
    stores.remove()
    assert not stores.root.exists()


def test_seeding_with_nothing_runs_no_copy(tmp_path):
    stores = PrivateStores.create(tmp_path, EVALUATORS)
    stores.seed(EVALUATORS, [])
    assert stores.seconds == {}


def test_failed_seed_names_the_evaluator(tmp_path):
    stores = PrivateStores.create(tmp_path, EVALUATORS)
    missing = f"{os.environ.get('NIX_STORE_DIR', '/nix/store')}/{'0' * 32}-absent"
    with pytest.raises(SeedError, match="seeding the cppnix store failed"):
        stores.seed(EVALUATORS[:1], [missing])


def test_run_line_carries_the_heap_cap():
    assert "GC_MAXIMUM_HEAP_SIZE" not in reproducer.run_line(())
    line = reproducer.run_line((), "256M")
    assert "XDG_CONFIG_HOME=/nonexistent GC_MAXIMUM_HEAP_SIZE=256M nix-instantiate " in line
    header = reproducer.Header(
        target="t",
        lib="l",
        property="valid-input",
        signature="s",
        expected="e",
        options=(),
        limits=harness.Limits(10.0, None),
    )
    assert header.limits_line() == "timeout 10 s, output limit 256 MiB, no heap cap"


# Hypothesis internals. `docs/fuzzing.md` lists each private use from
# `evalanche.hypothesis_internals`, and these tests fail by name when a
# Hypothesis update moves one.


def test_hypothesis_reads_the_local_constants_pool_where_fuzz_replaces_it():
    """`without_local_constants` replaces `providers._get_local_constants`
    and clears `providers.CONSTANTS_CACHE`, as Hypothesis 6.168.1 lays
    them out."""
    assert callable(providers._get_local_constants)
    assert isinstance(providers._get_local_constants(), providers.Constants)
    empty = providers.Constants()
    assert all(not empty.set_for_type(t) for t in ("integer", "float", "bytes", "string"))
    assert callable(providers.CONSTANTS_CACHE.cache.clear)
    pool = providers.HypothesisProvider._local_constants
    assert "_get_local_constants()" in inspect.getsource(pool.func)


def test_local_literals_do_not_reach_the_shrink(tmp_path, monkeypatch):
    """A module Hypothesis counts as local adds its literals to the pool,
    and inside `without_local_constants` the draws stay the same."""
    literal = 918273645546372819

    @settings(
        max_examples=2000,
        database=None,
        derandomize=True,
        phases=[Phase.generate],
        suppress_health_check=list(HealthCheck),
    )
    @given(st.integers())
    def collect(value):
        drawn.append(value)

    with without_local_constants():
        drawn: list[int] = []
        collect()
        before = drawn
        assert not providers.HypothesisProvider(None)._local_constants.integers

    (tmp_path / "evalanche_literals.py").write_text(f"VALUE = {literal}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module("evalanche_literals")
    assert constants_ast.is_local_module_file(module.__file__)
    assert literal in providers._get_local_constants().integers

    with without_local_constants():
        drawn = []
        collect()
        assert drawn == before
        assert not providers.HypothesisProvider(None)._local_constants.integers
    assert literal in providers._get_local_constants().integers
    monkeypatch.delitem(sys.modules, "evalanche_literals")


def test_hypothesis_seeds_a_test_from_its_internal_seed_attribute():
    """`Fuzzer.execute` seeds the shrink through
    `_hypothesis_internal_use_seed`, which `get_random_for_wrapped_test`
    reads first."""
    assert "_hypothesis_internal_use_seed" in inspect.getsource(core.get_random_for_wrapped_test)

    def draws(seed: int) -> list[int]:
        out: list[int] = []

        @settings(max_examples=50, database=None, phases=[Phase.generate])
        @given(st.integers())
        def collect(value):
            out.append(value)

        collect._hypothesis_internal_use_seed = seed
        collect()
        return out

    assert draws(1) == draws(1)
    assert draws(1) != draws(2)


def test_hypothesis_has_the_bytestring_integer_draw_fuzz_replaces():
    """`fixed_integer_draws` replaces `BytestringProvider.draw_integer` and
    calls `_draw_bits`, as Hypothesis 6.168.1 lays them out."""
    provider = providers.BytestringProvider
    assert callable(provider.draw_integer)
    assert callable(provider._draw_bits)
    params = inspect.signature(provider.draw_integer).parameters
    assert list(params) == ["self", "min_value", "max_value", "weights", "shrink_towards"]


def test_the_guard_detects_the_missing_min_value_offset():
    """Hypothesis 6.168.1 leaves `min_value` out, which 6.170.0 fixed in
    `7219a20cac`. A Hypothesis update past the fix turns the override off,
    and this test then fails as the reminder to remove it."""
    assert integer_draws_skip_min_value()
    with fixed_integer_draws():
        assert not integer_draws_skip_min_value()
    assert integer_draws_skip_min_value()


def test_fixed_integer_draws_reach_every_bounded_value():
    """Under `fuzz_one_input`, `integers(5, 10)` draws all six values and a
    range below 0 draws, as with the 6.170.0 body."""
    drawn: dict[str, set[int]] = {"pos": set(), "neg": set()}

    @settings(database=None, deadline=None, suppress_health_check=list(HealthCheck))
    @given(st.integers(5, 10), st.integers(-10, -1))
    def collect(pos, neg):
        drawn["pos"].add(pos)
        drawn["neg"].add(neg)

    rng = random.Random(1)
    with fixed_integer_draws():
        for _ in range(500):
            collect.hypothesis.fuzz_one_input(rng.randbytes(8192))
    assert drawn["pos"] == set(range(5, 11))
    assert drawn["neg"] == set(range(-10, 0))
