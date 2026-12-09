"""Check hints: the walker, resolution, the load checks, generation,
`expected-error`, the coverage split and the records.

Every test runs the pinned evaluators, so `evalanche` and the
`EVALANCHE_*` variables come from `nix develop` or the `hints` flake check.
The reproducers fetch the pinned nixpkgs by its NAR hash, which
`tests/reproduce.py` adds to their private stores so that no download
happens.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from hypothesis import HealthCheck, Phase, given, settings

from evalanche import cli, harness, hints, merge, targets
from evalanche.evaluators import CPPNIX, EVALUATORS
from evalanche.fixture import FixtureDir
from evalanche.outcome import error_text
from evalanche.strategies import Analysis, Generator
from evalanche.values import Attrs, Bool, HintRef, Int, List, Module, NixText, Str, Value

import reproduce

FIXTURES = Path(__file__).resolve().parent / "fixtures"
HINTS = FIXTURES / "hints"
TARGETS = HINTS / "targets.nix"
BAD = HINTS / "bad"


def evalanche(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["evalanche", "fuzz", "--no-corpus", *args],
        cwd=FIXTURES,
        capture_output=True,
        text=True,
        check=False,
    )


def nix_json(evaluator, text: str):
    result = harness.evaluate(
        harness.Evaluation(
            evaluator,
            harness.Expression(text),
            limits=harness.Limits(timeout=60, heap=None),
            json=True,
        )
    )
    assert result.exit_code == 0, result.stderr
    return json.loads(result.stdout)


def draw(strategy, n: int) -> list:
    out = []

    @settings(
        max_examples=n,
        database=None,
        derandomize=True,
        deadline=None,
        phases=[Phase.generate],
        suppress_health_check=list(HealthCheck),
    )
    @given(strategy)
    def collect(value):
        out.append(value)

    collect()
    return out


def at(config: Value, *path: str) -> Value | None:
    for name in path:
        config = config.get(name) if isinstance(config, Attrs) else None
    return config


# The walker and the `toJSON` facts it relies on.


@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_to_json_facts(evaluator):
    """`toJSON` turns a derivation into its store path string, copies a
    path literal into the store, coerces an attrset with `__toString`, and
    fails on a function, on CppNix 2.36.0 and on Lix 2.95.4 alike."""
    drv = 'derivation { name = "x"; system = "s"; builder = "/bin/sh"; }'
    path = f"(/. + {json.dumps(str(HINTS / 'hints.py'))})"
    got = nix_json(
        evaluator,
        f"map builtins.unsafeDiscardStringContext [ (builtins.toJSON ({drv})) "
        f'(builtins.toJSON {path}) (builtins.toJSON {{ __toString = _: "t"; }}) ]',
    )
    got = [json.loads(text) for text in got]
    assert got[0].startswith("/") and got[0].endswith("-x")
    assert got[1] != str(HINTS / "hints.py") and got[1].endswith("-hints.py")
    assert got[2] == "t"
    failed = harness.evaluate(
        harness.Evaluation(
            evaluator,
            harness.Expression("builtins.toJSON { a = x: x; }"),
            limits=harness.Limits(timeout=60, heap=None),
        )
    )
    assert failed.exit_code == 1
    assert error_text(failed) == "cannot convert a function to JSON"


@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_walker_tags(evaluator):
    path = f"(/. + {json.dumps(str(HINTS / 'hints.py'))})"
    got = nix_json(
        evaluator,
        f"({hints.walker()}.read \"test\" {{ options.x = {{ value = {{ "
        "a = null; b = true; c = 1; d = 0.5; e = \"s\"; f = [ 1 ]; "
        f"g = {path}; h = x: x; i = derivation {{ name = \"x\"; system = \"s\"; builder = \"/bin/sh\"; }}; "
        'j = { nix = "pkgs.hello"; }; k = { __toString = _: "t"; }; '
        'l = "${derivation { name = "y"; system = "s"; builder = "/bin/sh"; }}"; }; }; })',
    )
    walked = got["options"]["x"]["value"]["v"]
    assert {k: v["t"] for k, v in walked.items()} == {
        "a": "null",
        "b": "bool",
        "c": "int",
        "d": "float",
        "e": "string",
        "f": "list",
        "g": "path",
        "h": "ref",
        "i": "ref",
        "j": "nix",
        "k": "ref",
        "l": "ref",
    }
    assert walked["g"]["v"] == str(HINTS / "hints.py")
    assert walked["j"]["v"] == "pkgs.hello"


# Resolution and generation.


@pytest.fixture(scope="module")
def greeter():
    """The `greeter` target with its hints resolved."""
    loaded = targets.load(CPPNIX, targets.from_file(str(TARGETS), "greeter"))
    hint_set = hints.read(CPPNIX, loaded, [], False)
    schema = cli.export_schema(EVALUATORS[:1], loaded, cli.DEFAULT_FINGERPRINT_DEPTH)
    table = hints.resolve(hint_set, schema, CPPNIX, loaded)
    return loaded, schema, table


@pytest.fixture(scope="module")
def configs(greeter):
    _, schema, table = greeter
    with FixtureDir.create() as fixture:
        generator = Generator(schema, fixture, hints=table)
        yield draw(generator.config(), 300)


def test_every_field_kind(configs):
    ports, packages, levels, customs, shells = set(), set(), set(), set(), []
    users_seen = False
    for config in configs:
        port = at(config, "services", "greeter", "port")
        if port is not None:
            assert isinstance(port, Int) and 1 <= port.value <= 1024
            ports.add(port.value)
        hosts = at(config, "services", "greeter", "hosts")
        assert hosts in (None, List((Str("a"),)), List((Str("b"), Str("c"))))
        package = at(config, "services", "greeter", "package")
        if package is not None:
            packages.add(package)
        settings_ = at(config, "services", "greeter", "extraSettings")
        assert settings_ in (None, NixText("{ inherit (config.services.greeter) port; }"))
        assert at(config, "services", "greeter", "legacyName") is None
        assert at(config, "services", "greeter", "alwaysOn") is not None
        level = at(config, "services", "greeter", "level")
        if level is not None:
            assert isinstance(level, Int) and 1 <= level.value <= 10
            levels.add(level.value)
        custom = at(config, "services", "greeter", "custom")
        if custom is not None:
            customs.add(custom)
        users = at(config, "users", "users")
        if users is not None:
            users_seen = True
            assert 1 <= len(users.items) <= 2
            assert {name for name, _ in users.items} <= {"root", "alice"}
            shells += [at(u, "shell") for _, u in users.items if at(u, "shell") is not None]
    assert {80, 443} <= ports
    assert packages == {
        HintRef("target.hints", ("options", "services.greeter.package", "oneOf", 0)),
        NixText("pkgs.hello"),
    }
    assert levels and levels <= set(range(1, 11))
    assert customs == {Str("a"), Str("b"), Str("c")}
    assert users_seen
    assert Str("hint-edge") in shells


def test_python_hint_draws_interdependent_options(configs):
    enabled = 0
    for config in configs:
        pair = at(config, "services", "pair")
        assert pair is not None
        assert at(pair, "rendered") is None
        if at(pair, "enable") == Bool(True):
            enabled += 1
            assert at(pair, "hosts").items
    assert enabled > 0


def test_order_independent_is_exposed(greeter):
    _, schema, table = greeter
    custom = next(i for i, n in schema["types"].items() if n["name"] == "myMergeType")
    assert table.order_independent(custom)
    flag = next(i for i, n in schema["types"].items() if n["name"] == "bool")
    assert not table.order_independent(flag)


def resolved(name: str):
    loaded = targets.load(CPPNIX, targets.from_file(str(TARGETS), name))
    hint_set = hints.read(CPPNIX, loaded, [], False)
    schema = cli.export_schema(EVALUATORS[:1], loaded, cli.DEFAULT_FINGERPRINT_DEPTH)
    return Analysis(schema), hints.resolve(hint_set, schema, CPPNIX, loaded)


def order_sites(analysis, table) -> list[tuple[str, ...]]:
    """The bindings `permute` may move in two modules of `order.nix`."""
    base = (
        Module(0, Attrs((("order", Attrs((("single", Int(1)), ("maybe", Int(1))))),))),
        Module(1, Attrs((("order", Attrs((("named", Attrs((("a", Int(1)),))),))),))),
    )
    relations = merge.Relations(merge.Shape(analysis), table)
    return [s.steps for s in relations.sites.movable(base)]


def test_path_hint_order_independent_lets_permute_move_the_option():
    analysis, table = resolved("order-path")
    assert order_sites(analysis, table) == [("order", "single"), ("order", "named")]
    # Only `maybe` is left, where `nullOr` is the outermost node and the
    # path hint cannot reach `odd`.
    entries = merge.order_unknown(analysis, table)
    assert [(e.path, e.note) for e in entries] == [
        ("order.maybe", "types.odd.orderIndependent = true"),
    ]
    # Without hints, both path forms are offered next to the type form.
    bare = {e.path: e.note for e in merge.order_unknown(analysis, None)}
    assert bare["order.named"] == (
        "types.odd.orderIndependent = true"
        ' or options."order.named.<name>".orderIndependent = true'
    )
    assert bare["order.single"] == (
        'types.odd.orderIndependent = true or options."order.single".orderIndependent = true'
    )


def test_path_hint_order_independent_wins_over_the_type_hint():
    analysis, table = resolved("order-pinned")
    assert order_sites(analysis, table) == [("order", "maybe"), ("order", "named")]
    entries = merge.order_unknown(analysis, table)
    assert [(e.path, e.note) for e in entries] == [
        ("order.single", 'options."order.single".orderIndependent = true'),
    ]


def test_hint_reference_prints_as_an_index():
    ref = HintRef("target.hints", ("options", "a.b", "oneOf", 1))
    from evalanche.values import to_nix

    assert to_nix(ref) == '(builtins.elemAt target.hints.options."a.b".oneOf 1)'
    assert to_nix(List((ref,))) == '[\n  (builtins.elemAt target.hints.options."a.b".oneOf 1)\n]'


# The fuzz command.


def test_fuzz_reports_hints():
    result = evalanche("--max-examples", "100", "--seed", "1", "--json", "-f", str(TARGETS), "greeter")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["failures"] == []
    assert report["coverage"] == []
    section = report["hints"]
    assert section["sources"] == ["target"]
    assert section["python"] == str(HINTS / "hints.py")
    assert len(section["digest"]) == 64
    kinds = {(e["kind"], e["key"]) for e in section["entries"]}
    assert ("path", "services.pair") in kinds
    assert ("type", "intBetween") in kinds
    covered = {(c["path"], c["reason"]) for c in section["coveredByHint"]}
    assert covered == {
        ("services.greeter.level", "constraint-mismatch"),
        ("services.greeter.custom", "unknown-type"),
    }
    assert [e["message"] for e in section["unusedExpect"]] == ["never thrown"]


def test_range_type_hint_clears_constraint_mismatch():
    hinted = evalanche("--strict", "--max-examples", "20", "-f", str(TARGETS), "greeter")
    assert hinted.returncode == 0, hinted.stderr
    assert "coverage, 0 options without full strategy" in hinted.stdout
    assert "  services.greeter.level  intBetween  constraint-mismatch" in hinted.stdout
    bare = evalanche("--strict", "--no-hints", "-f", str(TARGETS), "greeter")
    assert bare.returncode == 3, bare.stderr
    assert "  services.greeter.level  intBetween  constraint-mismatch  left at default" in bare.stderr


def test_expect_entry_silences_the_throw():
    result = evalanche("--max-examples", "200", "--seed", "1", "-f", str(TARGETS), "expect")
    assert result.returncode == 0, result.stderr
    assert "0 failure signatures" in result.stdout
    assert "unused expect" not in result.stdout


def test_no_hints_finds_the_throw():
    result = evalanche(
        "--max-examples", "200", "--seed", "1", "--no-hints", "-f", str(TARGETS), "expect"
    )
    assert result.returncode == 1, result.stderr
    assert "1 failure signature\n" in result.stdout
    assert "   services.greeter: hosts must not be empty" in result.stdout
    assert "hints       " not in result.stdout


def reproducer(stdout: str) -> str:
    lines = stdout.splitlines()
    start = lines.index("   reproducer") + 1
    out = []
    for line in lines[start:]:
        if line and not line.startswith("     "):
            break
        out.append(line[5:])
    return "\n".join(out) + "\n"


@pytest.mark.parametrize("file", ["package-ref.nix", "package-text.nix"])
def test_reproducer_with_hint_values(tmp_path, file):
    result = evalanche(
        "--max-examples", "30", "--seed", "1", "--hints", str(HINTS / file), "-f", str(TARGETS), "greeter"
    )
    assert result.returncode == 1, result.stderr
    assert "   services.greeter: package from hints" in result.stdout
    text = reproducer(result.stdout)
    digest = json.loads(
        evalanche(
            "--json", "--max-examples", "1", "--hints", str(HINTS / file), "-f", str(TARGETS), "greeter"
        ).stdout
    )["hints"]["digest"]
    assert f"# hints     digest {digest[:12]}, sources target, {HINTS / file}, python " in text
    if file == "package-ref.nix":
        assert f'(import (/. + "{HINTS / file}")).options."services.greeter.package".value' in text
    else:
        assert "({ config, lib, pkgs, ... }:" in text
        assert 'pkgs.hello // { name = "from-hints"; }' in text
    path = tmp_path / "repro.nix"
    for evaluator in EVALUATORS:
        run = reproduce.run(text, path, evaluator)
        assert run.returncode == 1, run.stderr
        assert "services.greeter: package from hints" in run.stderr


# Load errors.

LOAD_ERRORS = {
    "unmatched-path.nix": (
        "path hint `services.greeter.prot` from {file}: no option path matches it, "
        "the nearest path is `services.greeter.port`"
    ),
    "unmatched-type.nix": (
        "type hint `intBetwen` from {file}: no type in the schema has this name or id, "
        "the nearest is `intBetween`"
    ),
    "concrete-name.nix": "`alice` is a concrete name at a `<name>` position",
    "below-replacing.nix": (
        "path hint `services.pair.hosts` from {file} lies below the replacing "
        "path hint `services.pair` from target"
    ),
    "two-replacing.nix": "more than one replacing field, `value`, `oneOf`",
    "edges-with-value.nix": "`edges` combines only with `range` or no replacing field",
    "unknown-field.nix": "unknown field `ranges`",
    "failing-literal.nix": "the literal `70000` fails the check of the type",
    "standard-order.nix": "`orderIndependent` on the standard type `str-",
    "group-order.nix": (
        "path hint `services.pair` from {file}: `orderIndependent` does not apply to an "
        "attrset of options. Set it on a type hint, `types.<name>.orderIndependent = true`, "
        "or on a path hint with a replacing field at the option itself, such as "
        '`options."services.pair.enable"`'
    ),
    "read-only.nix": '`define = "always"` on a read-only option',
    "missing-python.nix": "defines no function `nope`",
    "not-attrset.nix": "hints of `{file}`: expected an attrset, got a list",
}


@pytest.mark.parametrize("name", sorted(LOAD_ERRORS))
def test_load_error(name):
    file = str(BAD / name)
    result = evalanche("--max-examples", "1", "--hints", file, "-f", str(TARGETS), "greeter")
    assert result.returncode == 2, result.stderr
    assert "evalanche: target error: " in result.stderr
    assert LOAD_ERRORS[name].format(file=file) in result.stderr
    assert "baseline evaluation" not in result.stderr


def test_missing_hints_file():
    result = evalanche("--hints", "nonexistent.nix", "-f", str(TARGETS), "greeter")
    assert result.returncode == 2
    assert "hints file `nonexistent.nix` does not exist" in result.stderr
