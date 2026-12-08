"""Check `configuration` targets, option selection with `--select`, dotted
flake fragments, the derivation rule of `force.nix`, and derived paths.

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
from evalanche import corpus, coverage, derived, targets
from evalanche.evaluators import CPPNIX, EVALUATORS, LIX
from evalanche.signature import DIFFERENTIAL, SCHEME, Signature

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
            "`exclude`, `hints`, `budget`, `libRoot`, `derived`. A configuration already fixes its `lib`",
        ),
        (
            '{ t = { kind = "configuration"; configuration = base; options = [ [ "service" ] ]; exclude = [ "service" ]; }; }',
            "attribute `exclude` must hold option paths written as non-empty lists of strings",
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
    # The NixOS system derivation is the default derived path.
    assert report["target"]["derived"] == [["system", "build", "toplevel"]]
    assert report["target"]["derivedSource"] == "default"
    assert "derived: system.build.toplevel (default)" in result.stderr


# Derived paths.

DERIVED = """let
  derived = lib.evalModules { modules = [ (dir + "/derived.nix") ]; };
  mk = extra: { kind = "configuration"; configuration = derived; options = [ [ "same" ] ]; } // extra;
in
{
  default = mk { };
  out = mk { derived = [ [ "build" "out" ] ]; };
  count = mk { derived = [ [ "build" "count" ] ]; };
  broken = mk { derived = [ [ "build" "broken" ] ]; };
  order = mk { options = [ [ "order" ] ]; derived = [ [ "build" "fail" ] ]; };
  service = { kind = "configuration"; configuration = base; options = [ [ "service" ] ]; };
}"""


def derived_targets(tmp_path: Path) -> Path:
    return target_file(tmp_path, DERIVED)


def test_derived_default(tmp_path):
    # A configuration with `system.build.toplevel` compares it by default,
    # and one without has no derived paths.
    derived_targets(tmp_path)
    report, result = fuzz_json(tmp_path, "-f", "targets.nix", "default", "--max-examples", "1")
    assert report["target"]["derived"] == [["system", "build", "toplevel"]]
    assert report["target"]["derivedSource"] == "default"
    assert "derived: system.build.toplevel (default)" in result.stderr
    report, result = fuzz_json(tmp_path, "-f", "targets.nix", "service", "--max-examples", "1")
    assert report["target"]["derived"] == []
    assert report["target"]["derivedSource"] == "default"
    assert "derived:" not in result.stderr


def test_modules_target_has_no_default(tmp_path):
    report, _ = fuzz_json(tmp_path, str(CONFIGURATION / "derivation.nix"), "--max-examples", "1")
    assert report["target"]["derived"] == []


def test_derived_field_and_flags(tmp_path):
    derived_targets(tmp_path)
    report, result = fuzz_json(tmp_path, "-f", "targets.nix", "out", "--max-examples", "1")
    assert report["target"]["derived"] == [["build", "out"]]
    assert report["target"]["derivedSource"] == "field"
    assert "derived: build.out (derived attribute)" in result.stderr
    report, result = fuzz_json(
        tmp_path, "-f", "targets.nix", "out", "--derived", "build.count",
        "--derived", "system.build.toplevel", "--max-examples", "1",
    )
    assert report["target"]["derived"] == [["build", "count"], ["system", "build", "toplevel"]]
    assert report["target"]["derivedSource"] == "flag"
    report, result = fuzz_json(tmp_path, "-f", "targets.nix", "default", "--no-derived", "--max-examples", "1")
    assert report["target"]["derived"] == []
    assert report["target"]["derivedSource"] == "flag"
    assert "derived: none (--no-derived)" in result.stderr


def test_derived_on_a_modules_target(tmp_path):
    # A `modules` target may declare derived paths with the flag as well.
    report, _ = fuzz_json(
        tmp_path, str(CONFIGURATION / "derived.nix"), "--select", "same",
        "--derived", "build.inner", "--max-examples", "1",
    )
    assert report["target"]["derived"] == [["build", "inner"]]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--derived", "build.nope"), "`--derived` names `build.nope`, which is not an attribute of the configuration"),
        (("--derived", "a..b"), "usage error"),
        (("--derived", "build.out", "--no-derived"), "not allowed with argument"),
    ],
)
def test_derived_flag_errors(tmp_path, args, message):
    derived_targets(tmp_path)
    result = evalanche("fuzz", "-f", "targets.nix", "out", *args, cwd=tmp_path)
    assert result.returncode == 2
    assert message in result.stderr


@pytest.mark.parametrize(
    ("derived", "message"),
    [
        ('"build"', "attribute `derived` must be a list of attribute paths, got a string"),
        ('[ "build" ]', "attribute `derived` must hold attribute paths written as non-empty lists of strings"),
        ('[ [ ] ]', "attribute `derived` must hold attribute paths written as non-empty lists of strings"),
        ('[ [ "build" "nope" ] ]', "attribute `derived` names `build.nope`, which is not an attribute"),
    ],
)
def test_derived_field_errors(tmp_path, derived, message):
    target_file(
        tmp_path,
        f'{{ t = {{ kind = "configuration"; configuration = lib.evalModules {{ modules = [ (dir + "/derived.nix") ]; }}; options = [ [ "same" ] ]; derived = {derived}; }}; }}',
    )
    result = evalanche("fuzz", "-f", "targets.nix", "t", cwd=tmp_path)
    assert result.returncode == 2
    assert message in result.stderr


@pytest.mark.parametrize("flag", [("--derived", "a"), ("--no-derived",)])
def test_replay_derived_needs_a_target(tmp_path, flag):
    result = evalanche("replay", "--corpus", str(tmp_path), *flag, cwd=tmp_path)
    assert result.returncode == 2
    assert f"`{flag[0]}` picks the stored derived paths of `--target`" in result.stderr


def test_identity_holds_derived_from_a_flag(tmp_path):
    path = derived_targets(tmp_path)
    plain = targets.from_file(str(path), "out")
    flagged = targets.from_file(str(path), "out", derived=(("build", "count"),))
    none = targets.from_file(str(path), "out", derived=())
    assert "derived" not in corpus.identity(plain)
    assert corpus.identity(flagged)["derived"] == [["build", "count"]]
    assert corpus.identity(none)["derived"] == []
    keys = {corpus.target_key(t) for t in (plain, flagged, none)}
    assert len(keys) == 3
    for target in (plain, flagged, none):
        data = corpus.identity(target)
        assert corpus.identity(corpus.from_identity(data)) == data


def test_corpus_key_follows_derived_flags(tmp_path):
    derived_targets(tmp_path)
    store = tmp_path / "corpus"
    result = evalanche(
        "fuzz", "--corpus", str(store), "-f", "targets.nix", "broken",
        "--derived", "build.broken", "--seed", "1", "--max-examples", "30", cwd=tmp_path,
    )
    assert result.returncode == 1, result.stderr
    [directory] = (store / "corpus").iterdir()
    stored = json.loads((directory / "target.json").read_text())
    assert stored["identity"]["derived"] == [["build", "broken"]]
    replayed = evalanche(
        "replay", "--corpus", str(store), "--target", "broken", "-f", "targets.nix",
        "--derived", "build.broken", cwd=tmp_path,
    )
    assert replayed.returncode == 1, replayed.stderr
    assert "failing" in replayed.stdout
    other = evalanche(
        "replay", "--corpus", str(store), "--target", "broken", "-f", "targets.nix", cwd=tmp_path
    )
    assert other.returncode == 0, other.stderr
    assert "0 entries" in other.stdout


def test_valid_input_forces_derived_paths(tmp_path):
    derived_targets(tmp_path)
    report, _ = fuzz_json(tmp_path, "-f", "targets.nix", "broken", "--seed", "1", "--max-examples", "30")
    [failure] = report["failures"]
    assert failure["signature"]["message"] == "planted: derived path broken"
    text = failure["reproducer"]["text"]
    assert 'derived = forcing.derive result.config [ [ "build" "broken" ] ]' in text
    for evaluator in (CPPNIX, LIX):
        result = reproduce.run(text, tmp_path / f"repro-{evaluator.name}.nix", evaluator)
        assert result.returncode == 1
        assert "planted: derived path broken" in result.stderr
    report, _ = fuzz_json(
        tmp_path, "-f", "targets.nix", "broken", "--no-derived", "--seed", "1", "--max-examples", "30"
    )
    assert report["failures"] == []


def test_selection_error_shows_before_a_derived_error(tmp_path):
    derived_targets(tmp_path)
    result = evalanche("fuzz", "-f", "targets.nix", "order", "--max-examples", "1", cwd=tmp_path)
    assert result.returncode == 2
    assert "planted: selection error" in result.stderr
    assert "planted: derived error" not in result.stderr
    result = evalanche(
        "fuzz", "-f", "targets.nix", "order", "--select", "same", "--max-examples", "1", cwd=tmp_path
    )
    assert result.returncode == 2
    assert "planted: derived error" in result.stderr


def test_differential_signs_a_derived_mismatch(tmp_path):
    # `same.enable` changes `build.inner` on Lix only, so the option values
    # agree and `build.out` differs.
    derived_targets(tmp_path)
    report, _ = fuzz_json(
        tmp_path, "-f", "targets.nix", "out", "--property", "differential",
        "--seed", "1", "--max-examples", "30",
    )
    [failure] = report["failures"]
    signature = failure["signature"]
    assert signature["grouping"] == "cppnix | lix"
    assert signature["derived"] == "build.out"
    assert signature["derivation"] == ["evalanche-derived-inner"]
    assert signature["option"] is None
    text = failure["reproducer"]["text"]
    assert "# derivation evalanche-derived-inner" in text
    outputs = {}
    for evaluator in (CPPNIX, LIX):
        result = reproduce.run(text, tmp_path / f"repro-{evaluator.name}.nix", evaluator)
        assert result.returncode == 0, result.stderr
        assert "value = { same = {" in result.stdout
        assert '"build.out" = "' in result.stdout
        outputs[evaluator.name] = result.stdout
    assert outputs["cppnix"] != outputs["lix"]


def test_merge_signs_a_derived_mismatch(tmp_path):
    # `merge.permute` moves a definition of `same.label` to another module,
    # which changes `build.count` while the value stays.
    derived_targets(tmp_path)
    report, _ = fuzz_json(
        tmp_path, "-f", "targets.nix", "count", "--property", "merge.permute",
        "--seed", "1", "--max-examples", "60",
    )
    [failure] = report["failures"]
    signature = failure["signature"]
    assert signature["derived"] == "build.count"
    assert signature["derivation"] == ["evalanche-derived-count"]
    text = failure["reproducer"]["text"]
    assert '.derived."build.count"' in text
    for evaluator in (CPPNIX, LIX):
        result = reproduce.run(text, tmp_path / f"repro-{evaluator.name}.nix", evaluator)
        assert result.returncode == 1
        assert "permute: build.count is" in result.stderr


def test_walk_reads_real_drv_files(tmp_path):
    # Two labels give two `build.out` derivations that differ only through
    # `build.inner`, instantiated into a private store.
    root = tmp_path / "store"
    root.mkdir()
    lib = targets.nix_path(Path(pinned_lib()))
    module = targets.nix_path(CONFIGURATION / "derived.nix")

    def drv(label: str) -> str:
        expression = (
            f"((import {lib}).evalModules {{ modules = [ {module} "
            f'{{ same.label = "{label}"; }} ]; }}).config.build.out.drvPath'
        )
        result = subprocess.run(
            [str(CPPNIX.bin_dir() / "nix-instantiate"), "--eval", "--read-write-mode",
             "--store", f"local?root={os.path.realpath(root)}", "-E", expression],
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    a, b = drv("a"), drv("b")
    read = derived.reader(Path(os.path.realpath(root)))
    assert read(a) is not None
    assert derived.walk(read, a, read, b) == ("evalanche-derived-inner",)
    assert derived.walk(read, a, read, a) == ()
    # A `.drv` file that cannot be read is a leaf.
    missing = derived.reader(tmp_path / "empty")
    assert derived.walk(missing, a, missing, b) == ("evalanche-derived-out",)


def test_aterm_and_names():
    text = 'Derive([("out","/nix/store/x","","")],[("/nix/store/0123456789abcdfghijklmnpqrsvwxyz-dep-1.2.drv",["out"])],[],"x","/bin/sh",[],[("a","b\\"c")])'
    assert derived.input_drvs(text) == ["/nix/store/0123456789abcdfghijklmnpqrsvwxyz-dep-1.2.drv"]
    assert derived.name_of("/nix/store/0123456789abcdfghijklmnpqrsvwxyz-dep-1.2.drv") == "dep-1.2"
    assert derived.shown("system.build.etc", ("a", 0)) == "system.build.etc.a.0"
    assert derived.differences({"a": 1, "b": {"c": 1}}, {"a": 1, "b": {"c": 2}}) == [("b", ("c",))]


def test_derived_components_keep_older_digests():
    # A signature without derived paths keeps the components and the
    # digest it had before #63, and the stored form has no new keys.
    plain = Signature(DIFFERENTIAL, "success | success", option="same.result", grouping="cppnix | lix")
    assert plain.id == "cba684a8"
    assert "derived" not in plain.stored()
    mismatch = Signature(
        DIFFERENTIAL, "success | success", grouping="cppnix | lix",
        derived="build.out", derivation=("evalanche-derived-inner",),
    )
    assert ("derived", "build.out") in mismatch.components()
    assert ("derivation", "evalanche-derived-inner") in mismatch.components()
    assert all(name != "option" for name, _ in mismatch.components())
    assert Signature.from_stored(mismatch.stored()) == mismatch
    assert SCHEME == 3


# Exclusions and removed options (#26).


EXCLUSIONS = CONFIGURATION / "exclusions.nix"
# The exclusions under which the fixture exports without a skip and its
# baseline forces nothing that throws.
CLEAN = ("--exclude", "drop", "--exclude", "items.<name>.inner", "--exclude", "nest.<name>.bad")
REMOVED = [["items", "<name>", "legacy"], ["old"]]


def exclusions_schema(tmp_path: Path, *args: str) -> tuple[dict, subprocess.CompletedProcess]:
    result = evalanche("schema", str(EXCLUSIONS), *args, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result


def test_exclusions_prune_the_export_at_the_root_and_inside_types(tmp_path):
    schema, _ = exclusions_schema(tmp_path, *CLEAN, "--exclude", "list.*.x")
    assert schema["schemaVersion"] == 4
    assert schema["skipped"] == []
    assert schema["excluded"] == [["drop"]]
    assert [o["path"] for o in schema["options"]] == [
        ["assertions"], ["items"], ["keep", "flag"], ["keep", "value"], ["list"], ["nest"], ["warnings"],
    ]
    pruned = sorted(n["excluded"] for n in schema["types"].values() if "excluded" in n)
    assert pruned == [[["bad"]], [["inner"]], [["x"]]]
    assert coverage.excluded_paths(schema) == [
        ("drop",), ("items", "<name>", "inner"), ("list", "*", "x"), ("nest", "<name>", "bad"),
    ]


def test_removed_options_are_left_out_of_the_export(tmp_path):
    schema, _ = exclusions_schema(tmp_path, "--exclude", "nest.<name>.bad")
    assert schema["removed"] == [["old"]]
    assert [list(p) for p in coverage.removed_paths(schema)] == REMOVED
    assert all(o["path"] != ["old"] for o in schema["options"])


def test_an_abort_inside_a_type_names_the_innermost_path(tmp_path):
    schema, result = exclusions_schema(tmp_path)
    [item] = schema["skipped"]
    assert item["path"] == ["nest"]
    assert item["innermost"] == {e.name: ["nest", "<name>", "bad"] for e in EVALUATORS}
    assert "missing at nest.<name>.bad" in result.stderr


def test_an_exclusion_that_matches_nothing_is_a_target_error(tmp_path):
    result = evalanche(
        "schema", str(EXCLUSIONS), "--exclude", "nest.<name>.bad", "--exclude", "items.<key>.ok",
        cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "`--exclude` names `items.<key>.ok`, which matches no option in the export" in result.stderr


def test_exclusions_and_removed_options_limit_forcing(tmp_path):
    # `drop.value` throws when it is forced.
    plain = evalanche(
        "fuzz", str(EXCLUSIONS), "--exclude", "nest.<name>.bad", "--max-examples", "1", cwd=tmp_path
    )
    assert plain.returncode == 2
    assert "exclusions: drop.value was forced" in plain.stderr
    # `items.first.inner` throws when it is forced, and so do `old` and
    # `items.first.legacy`, which the export found removed.
    report, result = fuzz_json(
        tmp_path, str(EXCLUSIONS), *CLEAN, "--seed", "1", "--max-examples", "100"
    )
    assert "baseline evaluation passed" in result.stderr
    assert report["removed"] == REMOVED
    assert report["target"]["exclude"] == [["drop"], ["items", "<name>", "inner"], ["nest", "<name>", "bad"]]
    assert report["target"]["excludeSource"] == "flag"
    messages = [f["signature"]["message"] for f in report["failures"]]
    assert messages == ["exclusions: planted flag"]
    text = report["failures"][0]["reproducer"]["text"]
    assert "forcing.exclude" in text
    for evaluator in EVALUATORS:
        run = reproduce.run(text, tmp_path / f"repro-{evaluator.name}.nix", evaluator)
        assert run.returncode == 1
        assert "exclusions: planted flag" in run.stderr


def test_show_removed_lists_every_removed_path(tmp_path):
    args = ("fuzz", "--no-corpus", str(EXCLUSIONS), *CLEAN, "--seed", "1", "--max-examples", "5")
    plain = evalanche(*args, cwd=tmp_path)
    assert "removed     2 options declared by mkRemovedOptionModule left out" in plain.stdout
    assert "removed, 2 options" not in plain.stdout
    shown = evalanche(*args, "--show-removed", cwd=tmp_path)
    assert "removed, 2 options\n  items.<name>.legacy\n  old\n" in shown.stdout


EXCLUDE_TARGET = """{
  t = {
    kind = "configuration";
    configuration = lib.evalModules { modules = [ (dir + "/exclusions.nix") ]; };
    options = [ [ "keep" ] [ "drop" ] ];
    exclude = [ [ "drop" ] ];
  };
}"""


def test_exclude_flag_replaces_the_exclude_attribute(tmp_path):
    target_file(tmp_path, EXCLUDE_TARGET)
    field = evalanche("schema", "-f", "targets.nix", "t", cwd=tmp_path)
    assert field.returncode == 0, field.stderr
    assert [o["path"] for o in json.loads(field.stdout)["options"]] == [["keep", "flag"], ["keep", "value"]]
    flag = evalanche("schema", "-f", "targets.nix", "t", "--exclude", "keep", cwd=tmp_path)
    assert flag.returncode == 0, flag.stderr
    assert [o["path"] for o in json.loads(flag.stdout)["options"]] == [["drop", "value"]]


def test_identity_holds_exclude_from_a_flag(tmp_path):
    path = target_file(tmp_path, EXCLUDE_TARGET)
    plain = targets.from_file(str(path), "t")
    flagged = targets.from_file(str(path), "t", exclude=(("items", "<name>", "inner"),))
    assert "exclude" not in corpus.identity(plain)
    assert corpus.identity(flagged)["exclude"] == [["items", "<name>", "inner"]]
    assert corpus.target_key(plain) != corpus.target_key(flagged)
    for target in (plain, flagged):
        data = corpus.identity(target)
        assert corpus.identity(corpus.from_identity(data)) == data


def test_replay_exclude_needs_a_target(tmp_path):
    result = evalanche("replay", "--corpus", str(tmp_path), "--exclude", "a", cwd=tmp_path)
    assert result.returncode == 2
    assert "`--exclude` picks the stored exclusions of `--target`" in result.stderr


def test_parse_exclude_keeps_placeholder_steps():
    assert targets.parse_exclude(["a.<name>.b", "c.*.d", "a.<name>.b"]) == (
        ("a", "<name>", "b"),
        ("c", "*", "d"),
    )
    assert targets.parse_exclude([]) is None


def hints_file(tmp_path: Path, body: str) -> str:
    path = tmp_path / "hints.nix"
    path.write_text(body)
    return str(path)


def test_hints_outside_the_selection_are_listed(tmp_path):
    hints = hints_file(
        tmp_path, '{ options."items.<name>.ok".value = true; types.bool.value = true; }\n'
    )
    report, _ = fuzz_json(
        tmp_path, str(EXCLUSIONS), "--select", "keep.value", "--hints", hints,
        "--seed", "1", "--max-examples", "5",
    )
    outside = report["hints"]["outsideSelection"]
    assert [(o["kind"], o["key"]) for o in outside] == [("type", "bool"), ("path", "items.<name>.ok")]


def test_a_hint_inside_an_excluded_part_is_outside(tmp_path):
    hints = hints_file(tmp_path, '{ options."items.<name>.inner".value = "x"; }\n')
    report, result = fuzz_json(
        tmp_path, str(EXCLUSIONS), "--select", "items", "--exclude", "items.<name>.inner",
        "--hints", hints, "--seed", "1", "--max-examples", "5",
    )
    outside = report["hints"]["outsideSelection"]
    assert [(o["kind"], o["key"]) for o in outside] == [("path", "items.<name>.inner")]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('{ options."itemz.<name>.ok".value = true; }', "no option path matches it"),
        ('{ options."keep.valeu".value = "x"; }', "no option path matches it"),
        # The partial export of `items` has no `okk` below it.
        ('{ options."items.<name>.okk".value = true; }', "no option path matches it"),
        (
            "{ options.old.value = 1; }",
            "names an option removed with `mkRemovedOptionModule`, which says \"The option "
            "`old' can no longer be used since it's been removed. Use `keep.value` instead.\"",
        ),
        (
            '{ options."items.<name>.legacy".value = 1; }',
            "which says \"The option `legacy' can no longer be used since it's been removed.\"",
        ),
    ],
)
def test_hints_that_exist_nowhere_stay_errors(tmp_path, body, message):
    # Every key lies outside `--select keep`, so each is checked against a
    # partial export of the root options it names.
    hints = hints_file(tmp_path, body + "\n")
    result = evalanche(
        "fuzz", str(EXCLUSIONS), "--select", "keep", "--hints", hints, "--max-examples", "1",
        cwd=tmp_path,
    )
    assert result.returncode == 2
    assert message in result.stderr


def test_force_exclude_follows_placeholder_steps(tmp_path):
    force = Path(targets.__file__).resolve().parent / "force.nix"
    expression = (
        f"(import {targets.nix_path(force)}).exclude "
        '[ [ "a" "<name>" "b" ] [ "l" "*" "x" ] [ "c" ] [ "n" "<n>" "z" ] ] '
        "{ a = { p = { b = 1; k = 2; }; q = { b = 3; }; }; l = [ { x = 1; y = 2; } 5 ]; "
        "c = 1; d = 2; n = null; }"
    )
    for evaluator in EVALUATORS:
        result = subprocess.run(
            [str(evaluator.bin_dir() / "nix-instantiate"), "--eval", "--strict", "--json", "-E", expression],
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {
            "a": {"p": {"k": 2}, "q": {}}, "d": 2, "l": [{"y": 2}, 5], "n": None,
        }
