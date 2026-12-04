"""Check `configuration` targets, option selection with `--select`, dotted
flake fragments, and the derivation rule of `force.nix`.

The configurations are `lib.evalModules` results of the modules in
`tests/fixtures/configuration`, built with the pinned lib in a target file
or a flake that each test writes to `tmp_path`, since a fixture file cannot
name the pinned lib. None of these tests needs the network. The NixOS test
evaluates a configuration from the pinned nixpkgs source, which takes about
3 s per evaluation and up to 700 MiB on each evaluator.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import reproduce
from evalanche import corpus, targets
from evalanche.evaluators import CPPNIX, LIX

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CONFIGURATION = FIXTURES / "configuration"


def pinned_lib() -> str:
    return os.environ["EVALANCHE_PINNED_LIB"]


def nixpkgs() -> str:
    return str(Path(pinned_lib()).parent)


def target_file(tmp_path: Path, body: str) -> Path:
    """A target file in `tmp_path` that binds `lib`, `dir` and `base`."""
    path = tmp_path / "targets.nix"
    path.write_text(
        "let\n"
        f"  lib = import {targets.nix_path(Path(pinned_lib()))};\n"
        f"  dir = {targets.nix_path(CONFIGURATION)};\n"
        '  base = lib.evalModules { modules = [ (dir + "/service.nix") (dir + "/planted.nix") ]; };\n'
        f"in\n{body}\n"
    )
    return path


SERVICE = """{
  service = {
    kind = "configuration";
    configuration = base;
    options = [ [ "service" ] ];
  };
}"""


def evalanche(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    if args[:1] == ("fuzz",) and "--corpus" not in args:
        args = ("fuzz", "--no-corpus", *args[1:])
    return subprocess.run(
        ["evalanche", *args], cwd=cwd, capture_output=True, text=True, check=False
    )


def fuzz_json(tmp_path: Path, *args: str) -> tuple[dict, subprocess.CompletedProcess]:
    result = evalanche("fuzz", "--json", "--jobs", "2", *args, cwd=tmp_path)
    assert result.returncode in (0, 1), result.stderr
    return json.loads(result.stdout), result


# Loading.


def test_baseline_forces_only_the_selection(tmp_path):
    # `other.value` throws when forced, so a passing baseline shows the
    # evaluation stayed inside the selection.
    target_file(tmp_path, SERVICE)
    report, result = fuzz_json(tmp_path, "-f", "targets.nix", "service", "--max-examples", "1")
    assert "baseline evaluation passed" in result.stderr
    assert "selection: service (options attribute)" in result.stderr
    assert report["target"]["kind"] == "configuration"
    assert report["target"]["select"] == [["service"]]
    assert report["target"]["selectSource"] == "field"
    assert report["lib"]["source"] == "configuration"
    assert report["lib"]["root"] == str(Path(pinned_lib()).resolve())


def test_list_reads_lib_through_the_probe_module(tmp_path):
    target_file(tmp_path, SERVICE)
    result = evalanche("list", "--json", "-f", "targets.nix", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    [entry] = json.loads(result.stdout)
    assert entry["kind"] == "configuration"
    assert entry["lib"]["source"] == "configuration"
    assert entry["lib"]["version"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            '{ t = { kind = "configuration"; configuration = base; }; }',
            "target `t`: missing attribute `options`",
        ),
        (
            '{ t = { kind = "configuration"; configuration = base; options = [ [ "service" ] ]; lib = lib; }; }',
            "unknown attribute `lib`, expected one of `kind`, `configuration`, `options`, "
            "`hints`, `budget`, `libRoot`. A configuration already fixes its `lib`",
        ),
        (
            '{ t = { kind = "configuration"; configuration = base; options = [ [ "service" ] ]; exclude = [ ]; }; }',
            "unknown attribute `exclude`",
        ),
        (
            '{ t = { kind = "configuration"; configuration = base; options = [ ]; }; }',
            "attribute `options` selects no options",
        ),
        (
            '{ t = { kind = "configuration"; configuration = base; options = [ "service" ]; }; }',
            "attribute `options` must hold option paths written as non-empty lists of strings",
        ),
        (
            '{ t = { kind = "configuration"; configuration = base; options = [ [ "servic" ] ]; }; }',
            "attribute `options` names `servic`, which is not an option or a set of options",
        ),
        (
            '{ t = { kind = "configuration"; configuration = { }; options = [ [ "service" ] ]; }; }',
            "attribute `configuration` has no `extendModules`",
        ),
        (
            '{ t = { kind = "system"; modules = [ ]; }; }',
            'attribute `kind` has the unknown value "system", expected "modules" or "configuration"',
        ),
    ],
)
def test_target_errors(tmp_path, body, message):
    target_file(tmp_path, body)
    result = evalanche("fuzz", "-f", "targets.nix", "t", cwd=tmp_path)
    assert result.returncode == 2
    assert message in result.stderr


def test_select_replaces_the_options_attribute(tmp_path):
    target_file(tmp_path, SERVICE)
    result = evalanche(
        "schema", "-f", "targets.nix", "service", "--select", "service.port", cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr
    paths = [option["path"] for option in json.loads(result.stdout)["options"]]
    assert paths == [["service", "port"]]


def test_select_on_a_modules_target(tmp_path):
    result = evalanche(
        "schema", str(CONFIGURATION / "service.nix"), "--select", "service.port", cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr
    paths = [option["path"] for option in json.loads(result.stdout)["options"]]
    assert paths == [["service", "port"]]


def test_select_names_a_missing_option(tmp_path):
    target_file(tmp_path, SERVICE)
    result = evalanche("fuzz", "-f", "targets.nix", "service", "--select", "service.prot", cwd=tmp_path)
    assert result.returncode == 2
    assert "`--select` names `service.prot`, which is not an option" in result.stderr


@pytest.mark.parametrize("path", ["services.<name>.port", "a..b", 'a."b'])
def test_select_refuses_malformed_paths(tmp_path, path):
    target_file(tmp_path, SERVICE)
    result = evalanche("schema", "-f", "targets.nix", "service", "--select", path, cwd=tmp_path)
    assert result.returncode == 2
    assert "usage error" in result.stderr


def test_parse_attr_path_reads_quoted_names():
    assert targets.parse_attr_path('a."b.c".d', "path") == ("a", "b.c", "d")
    assert targets.show_attr_path(("a", "b.c", "d")) == 'a."b.c".d'
    assert targets.parse_select(["a.b", "a.b", "c"]) == (("a", "b"), ("c",))


# Fuzzing.


def test_fuzz_finds_a_bug_inside_the_selection(tmp_path):
    target_file(tmp_path, SERVICE)
    report, _ = fuzz_json(tmp_path, "-f", "targets.nix", "service", "--seed", "1", "--max-examples", "100")
    messages = [f["signature"]["message"] for f in report["failures"]]
    assert "planted: service name too long" in messages
    assert not any("outside the selection" in m for m in messages)


def test_reproducer_of_a_configuration_target(tmp_path):
    target_file(tmp_path, SERVICE)
    report, _ = fuzz_json(tmp_path, "-f", "targets.nix", "service", "--seed", "1", "--max-examples", "100")
    failure = next(f for f in report["failures"] if f["signature"]["message"] == "planted: service name too long")
    text = failure["reproducer"]["text"]
    assert "target.configuration.extendModules" in text
    assert 'forcing.select result.options [ [ "service" ] ]' in text
    for evaluator in (CPPNIX, LIX):
        result = reproduce.run(text, tmp_path / f"repro-{evaluator.name}.nix", evaluator)
        assert result.returncode == 1
        assert "planted: service name too long" in result.stderr


def test_failed_assertion_rejects_the_case(tmp_path):
    # `service.port = 1` fails the configuration's assertion, which the
    # evaluation checks although `assertions` lies outside the selection.
    target_file(tmp_path, SERVICE)
    hints = tmp_path / "hints.nix"
    hints.write_text('{ options."service.port" = { value = 1; define = "always"; }; }\n')
    report, result = fuzz_json(
        tmp_path, "-f", "targets.nix", "service", "--select", "service.port",
        "--hints", str(hints), "--seed", "1", "--max-examples", "20",
    )
    assert report["failures"] == []
    assert report["run"]["outcomes"]["cppnix"].get("assertion-failed", 0) > 0, result.stderr


def test_target_hints_apply(tmp_path):
    target_file(
        tmp_path,
        """{
  service = {
    kind = "configuration";
    configuration = base;
    options = [ [ "service" "name" ] ];
    hints.options."service.name" = { value = "fixed"; define = "always"; };
  };
}""",
    )
    report, result = fuzz_json(tmp_path, "-f", "targets.nix", "service", "--max-examples", "5")
    assert "hints: 1 in effect from target" in result.stderr
    assert report["failures"] == []


# Dotted fragments.


@pytest.fixture(scope="module")
def flake_dir(tmp_path_factory) -> Path:
    """A flake with configurations and targets at dotted paths, shared by
    the dotted-fragment tests. Its `nixpkgs` input is the pinned source at
    its path in the caller's store, which a lock reads without a copy. The
    tests run with the flake's parent as the working directory, so it reads
    as `./flake`."""
    root = tmp_path_factory.mktemp("dotted") / "flake"
    root.mkdir()
    (root / "flake.nix").write_text(
        "{\n"
        f'  inputs.nixpkgs.url = "path:{reproduce.pinned_store_path()}";\n'
        "  outputs =\n"
        "    { self, nixpkgs }:\n"
        "    let\n"
        f"      dir = {targets.nix_path(CONFIGURATION)};\n"
        '      base = nixpkgs.lib.evalModules { modules = [ (dir + "/service.nix") ]; };\n'
        "    in\n"
        "    {\n"
        "      configs.small = base;\n"
        '      perSystem.targets.small = { kind = "configuration"; configuration = base; options = [ [ "service" "name" ] ]; };\n'
        "      other.value = 1;\n"
        "      other.set = { };\n"
        "    };\n"
        "}\n"
    )
    return root


def test_dotted_fragment_wraps_a_configuration(flake_dir):
    report, result = fuzz_json(
        flake_dir.parent, "./flake#configs.small", "--select", "service.port", "--max-examples", "5"
    )
    assert "baseline evaluation passed" in result.stderr
    assert report["target"]["kind"] == "configuration"
    assert report["target"]["select"] == [["service", "port"]]
    assert report["target"]["selectSource"] == "flag"


def test_dotted_fragment_reads_a_target(flake_dir):
    result = evalanche("schema", "./flake#perSystem.targets.small", cwd=flake_dir.parent)
    assert result.returncode == 0, result.stderr
    paths = [option["path"] for option in json.loads(result.stdout)["options"]]
    assert paths == [["service", "name"]]


@pytest.mark.parametrize(
    ("fragment", "message"),
    [
        ("configs.small", "a configuration needs an option selection, given with `--select PATH`"),
        ("other.value", "`other.value` of flake `./flake` is a int, not a configuration or a target"),
        ("other.set", "`other.set` of flake `./flake` is an attrset with neither"),
        ("other.absent", "flake `./flake` has no attribute `other.absent`"),
    ],
)
def test_dotted_fragment_errors(flake_dir, fragment, message):
    result = evalanche("schema", f"./flake#{fragment}", cwd=flake_dir.parent)
    assert result.returncode == 2
    assert message in result.stderr


# Corpus identity.


def test_identity_of_a_dotted_fragment_with_a_selection(flake_dir):
    root = flake_dir
    target = targets.from_flake(f"{root}#configs.small", (("service", "port"),))
    data = corpus.identity(target)
    assert data["attrPath"] == ["configs", "small"]
    assert data["select"] == [["service", "port"]]
    assert "name" not in data
    again = corpus.from_identity(data)
    assert corpus.identity(again) == data
    plain = targets.from_flake(f"{root}#configs.small")
    assert corpus.target_key(plain) != corpus.target_key(target)


def test_identity_of_a_single_quoted_name_round_trips(flake_dir):
    root = flake_dir
    target = targets.from_flake(f'{root}#"configs"')
    data = corpus.identity(target)
    assert data["attrPath"] == ["configs"]
    assert corpus.identity(corpus.from_identity(data)) == data


def test_corpus_key_follows_the_selection(tmp_path):
    target_file(tmp_path, SERVICE)
    result = evalanche(
        "fuzz", "--corpus", str(tmp_path / "corpus"), "-f", "targets.nix", "service",
        "--select", "service", "--seed", "1", "--max-examples", "100", cwd=tmp_path,
    )
    assert result.returncode == 1, result.stderr
    [directory] = (tmp_path / "corpus" / "corpus").iterdir()
    stored = json.loads((directory / "target.json").read_text())
    assert stored["identity"]["select"] == [["service"]]
    replayed = evalanche(
        "replay", "--corpus", str(tmp_path / "corpus"), "--target", "service",
        "-f", "targets.nix", "--select", "service", cwd=tmp_path,
    )
    assert replayed.returncode == 1, replayed.stderr
    assert "failing" in replayed.stdout
    other = evalanche(
        "replay", "--corpus", str(tmp_path / "corpus"), "--target", "service",
        "-f", "targets.nix", cwd=tmp_path,
    )
    assert other.returncode == 0, other.stderr
    assert "0 entries" in other.stdout


def test_replay_select_needs_a_target(tmp_path):
    result = evalanche("replay", "--corpus", str(tmp_path), "--select", "a", cwd=tmp_path)
    assert result.returncode == 2
    assert "`--select` picks the stored selection of `--target`" in result.stderr


# The derivation rule.


def test_derivation_attributes_are_not_forced(tmp_path):
    # A `modules` target whose option holds a derivation with an attribute
    # that throws. The evaluation forces `outPath` only.
    result = evalanche(
        "fuzz", "--no-corpus", "--max-examples", "1",
        str(CONFIGURATION / "derivation.nix"), cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert "baseline evaluation passed" in result.stderr


# NixOS.


def test_nixos_configuration(tmp_path):
    """A NixOS configuration from the pinned nixpkgs, with nginx enabled.
    Its assertions are checked on every evaluation, and the selection
    holds two options."""
    (tmp_path / "targets.nix").write_text(
        "{\n"
        "  nginx = {\n"
        '    kind = "configuration";\n'
        f'    configuration = import {targets.nix_path(Path(nixpkgs()) / "nixos" / "lib" / "eval-config.nix")} {{\n'
        '      system = "x86_64-linux";\n'
        "      modules = [\n"
        "        {\n"
        "          services.nginx.enable = true;\n"
        "          boot.loader.grub.enable = false;\n"
        '          fileSystems."/" = { device = "/dev/sda1"; fsType = "ext4"; };\n'
        '          system.stateVersion = "26.05";\n'
        "        }\n"
        "      ];\n"
        "    };\n"
        '    options = [ [ "services" "nginx" "enableReload" ] [ "services" "nginx" "recommendedGzipSettings" ] ];\n'
        "  };\n"
        "}\n"
    )
    report, result = fuzz_json(tmp_path, "-f", "targets.nix", "nginx", "--seed", "1", "--max-examples", "10")
    assert "baseline evaluation passed" in result.stderr
    assert report["failures"] == []
    assert report["lib"]["source"] == "configuration"
