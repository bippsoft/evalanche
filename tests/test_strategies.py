"""Check the value tree, the printer, the strategies and the coverage list.

The main check draws many generated modules for each fixture schema and
evaluates them through the harness under both pinned evaluators, with the
modules written to real paths. Every value is meant to pass its type, so
every evaluation has to succeed. `EVALANCHE_*` come from `nix develop` or
the `strategies` flake check, and `EVALANCHE_STRATEGY_EXAMPLES` sets the
number of modules per fixture.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
from pathlib import Path

import pytest
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st

import evalanche
from evalanche import coverage, harness, outcome
from evalanche.constraints import INT_MAX, INT_MIN, Paths
from evalanche.evaluators import CPPNIX, EVALUATORS, pinned_lib
from evalanche.fixture import FixtureDir
from evalanche.hypothesis_internals import fixed_integer_draws
from evalanche.signature import Placeholders
from evalanche.strategies import (
    INT_EDGES,
    INT_WINDOW,
    NAME_EDGES,
    PACKAGE_FILES,
    Analysis,
    Bounds,
    Generator,
    confirm_pattern_misses,
    defined_paths,
    existing_store_path,
    patterns,
    read_store_dir,
)
from evalanche.values import (
    Attrs,
    Bool,
    Float,
    Int,
    Lambda,
    List,
    MkMerge,
    Null,
    PathLiteral,
    StoreFile,
    Str,
    StubDerivation,
    Value,
    attr_name,
    module_text,
    string,
    to_nix,
    to_python,
    write_modules,
)

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_NIX = Path(evalanche.__file__).resolve().parent / "schema.nix"

FIXTURES = {
    "scalars": ROOT / "tests" / "schema" / "fixtures" / "scalars.nix",
    "constructors": ROOT / "tests" / "schema" / "fixtures" / "constructors.nix",
    "submodules": ROOT / "tests" / "schema" / "fixtures" / "submodules.nix",
    "constraints": ROOT / "tests" / "constraints" / "fixture.nix",
    "strategies": ROOT / "tests" / "strategies" / "fixture.nix",
}

# Options whose type carries a hidden `addCheck`. The generator draws from
# the base type, so their values may be refused, which #17 counts as
# `high-rejection` and not as a generator error.
HIDDEN_CHECKS = {
    "scalars": {("addCheck",)},
    "constraints": {("betweenAddCheck",)},
}

ANSI = re.compile(r"\x1b\[[0-9;]*m")

EXAMPLES = int(os.environ.get("EVALANCHE_STRATEGY_EXAMPLES", "300"))
BATCH = 50


def run(evaluator, source, *, as_json=False) -> harness.RawResult:
    return harness.evaluate(
        harness.Evaluation(
            evaluator,
            source,
            limits=harness.Limits(timeout=300, heap=None),
            json=as_json,
            output_limit=2**28,
        )
    )


def nix_json(evaluator, text: str):
    result = run(evaluator, harness.Expression(text), as_json=True)
    assert result.exit_code == 0, result.stderr
    return json.loads(result.stdout)


def draw(strategy, n: int) -> list:
    """`n` values from `strategy`, deterministic across runs."""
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


def loop_draw(strategy, n: int) -> list:
    """`n` values from `strategy` drawn the way the fuzz loop draws them,
    from random 8192-byte buffers through `fuzz_one_input` with the integer
    draw from `fixed_integer_draws`."""
    out = []

    @settings(database=None, deadline=None, suppress_health_check=list(HealthCheck))
    @given(strategy)
    def collect(value):
        out.append(value)

    rng = random.Random(1)
    with fixed_integer_draws():
        for _ in range(50 * n):
            if len(out) >= n:
                break
            collect.hypothesis.fuzz_one_input(rng.randbytes(8192))
    return out


@pytest.fixture(scope="session")
def fixture_dir():
    with FixtureDir.create() as fixture:
        yield fixture


@pytest.fixture(scope="session")
def store_dir() -> str:
    return read_store_dir(CPPNIX)


@pytest.fixture(scope="session")
def store_paths(store_dir) -> tuple[str, ...]:
    path = existing_store_path(store_dir, pinned_lib())
    return () if path is None else (path,)


@pytest.fixture(scope="session")
def schemas() -> dict[str, dict]:
    out = {}
    for name, path in FIXTURES.items():
        expr = (
            f"import {SCHEMA_NIX} {{ target = {{ modules = [ {os.path.realpath(path)} ]; "
            f"lib = import {pinned_lib()}; }}; }}"
        )
        exports = [nix_json(e, expr) for e in EVALUATORS]
        assert exports[0] == exports[1], name
        out[name] = exports[0]
    return out


def generator(schema, fixture_dir, store_dir, store_paths, **kwargs) -> Generator:
    return Generator(
        schema,
        fixture_dir,
        store_dir=store_dir,
        existing_store_paths=store_paths,
        **kwargs,
    )


# The printer.


def test_store_files_print_as_expressions():
    value = List((StoreFile("evalanche-package-a"), Int(1)))
    assert to_nix(value) == (
        "[\n"
        '  (builtins.unsafeDiscardStringContext (builtins.toFile "evalanche-package-a" ""))\n'
        "  1\n"
        "]"
    )


def test_scalars_print_as_nix():
    assert to_nix(Null()) == "null"
    assert to_nix(Bool(True)) == "true"
    assert to_nix(Int(-1)) == "(-1)"
    assert to_nix(Int(INT_MIN)) == "(-9223372036854775807 - 1)"
    assert to_nix(Int(INT_MAX)) == "9223372036854775807"
    assert to_nix(Float(1e16)) == "1.0e+16"
    assert to_nix(Float(-0.5)) == "(-0.5)"
    assert to_nix(Float(2.2250738585072014e-308)) == "2.2250738585072014e-308"
    assert to_nix(Str('a"${b}\\\r\n\t$')) == '"a\\"\\${b}\\\\\\r\\n\\t$"'
    assert to_nix(PathLiteral("/a b")) == '(/. + "/a b")'
    with pytest.raises(ValueError):
        Int(INT_MAX + 1)
    with pytest.raises(ValueError):
        Str("\x00")


def test_attrsets_print_dotted_paths():
    value = Attrs(
        (
            ("services", Attrs((("a", Attrs((("enable", Bool(True)),))), ("b", Attrs())))),
            ("if", Int(1)),
            ("a.b", List((Int(-1), Str("x")))),
        )
    )
    assert to_nix(value) == (
        "{\n"
        "  services.a.enable = true;\n"
        "  services.b = { };\n"
        '  "if" = 1;\n'
        '  "a.b" = [ (-1) "x" ];\n'
        "}"
    )
    assert attr_name("foo-bar'") == "foo-bar'"
    assert attr_name("") == '""'


def test_lambdas_and_stubs_print_in_parentheses_in_lists():
    stub = StubDerivation("foo-1.0", ("out", "bin"), "foo", "/bin/sh")
    value = List((Lambda(Int(1)), Lambda(Lambda(Int(2)), if_null=Int(3)), stub))
    assert to_nix(value) == (
        "[\n"
        "  (_: 1)\n"
        "  (x: if x == null then 3 else (_: 2))\n"
        '  (derivation { name = "foo-1.0"; system = builtins.currentSystem; '
        'builder = "/bin/sh"; outputs = [ "out" "bin" ]; } // '
        '{ meta.mainProgram = "foo"; shellPath = "/bin/sh"; })\n'
        "]"
    )


def test_module_text_marks_the_file(tmp_path):
    text = module_text(Attrs((("a", Int(1)),)), 3)
    assert text == (
        'target:\n{ ... }:\n{\n  _file = "<evalanche-generated-3>";\n'
        "  config = {\n    a = 1;\n  };\n}\n"
    )
    paths = write_modules(tmp_path, [Attrs(), Attrs()])
    assert [Path(p).name for p in paths] == ["generated-0.nix", "generated-1.nix"]
    assert all(p == os.path.realpath(p) for p in paths)
    assert '"<evalanche-generated-1>"' in Path(paths[1]).read_text()


def plain_data(names) -> st.SearchStrategy[Value]:
    """Plain data trees for the round trip through `toJSON`. Names that
    change how `toJSON` reads an attrset are left out."""
    special = {"__toString", "outPath", "__functor"}
    leaves = st.one_of(
        st.just(Null()),
        st.booleans().map(Bool),
        st.integers(INT_MIN, INT_MAX).map(Int),
        st.sampled_from((0, 1, -1, INT_MIN, INT_MAX)).map(Int),
        st.floats(allow_nan=False, allow_infinity=False, allow_subnormal=False).map(Float),
        st.text(st.characters(exclude_categories=("Cs",), exclude_characters="\x00")).map(Str),
    )
    keys = names.filter(lambda n: n not in special)
    return st.recursive(
        leaves,
        lambda inner: st.one_of(
            st.lists(inner, max_size=4).map(lambda xs: List(tuple(xs))),
            st.dictionaries(keys, inner, max_size=4).map(lambda d: Attrs(tuple(d.items()))),
        ),
        max_leaves=12,
    )


def same(got, want) -> bool:
    if isinstance(want, float) or isinstance(got, float):
        return isinstance(got, (int, float)) and math.isclose(got, want, rel_tol=1e-15)
    if isinstance(want, list):
        return isinstance(got, list) and len(got) == len(want) and all(map(same, got, want))
    if isinstance(want, dict):
        return isinstance(got, dict) and got.keys() == want.keys() and all(
            same(got[k], want[k]) for k in want
        )
    return got == want


@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_printed_values_read_back(evaluator, fixture_dir, tmp_path):
    names = Generator({"options": [], "types": {}}, fixture_dir).names
    values = draw(plain_data(names), EXAMPLES)
    values.append(Str("x" * 4096))
    values += [Str(e) for e in ("${", "''", "\\", '"', "\r", "\r\n", "$${x}", "$")]
    source = tmp_path / "values.nix"
    source.write_text(to_nix(List(tuple(values))) + "\n", encoding="utf-8")
    result = run(evaluator, harness.File(source), as_json=True)
    assert result.exit_code == 0, result.stderr
    got = json.loads(result.stdout)
    bad = [(v, g) for v, g in zip(values, got, strict=True) if not same(g, to_python(v))]
    assert bad == []


# Classification and coverage.


def entries(schema) -> dict[str, tuple[str, str]]:
    return {e.path: (e.reason, e.consequence) for e in coverage.build(Analysis(schema))}


def test_coverage_of_the_schema_fixtures(schemas):
    assert entries(schemas["scalars"]) == {
        "custom": ("unknown-type", coverage.NO_DEFAULT),
        "fileset": ("opaque-type", coverage.NO_DEFAULT),
        "optionType": ("opaque-type", coverage.NO_DEFAULT),
        "pkgs": ("opaque-type", coverage.NO_DEFAULT),
    }
    assert entries(schemas["constructors"]) == {}
    assert entries(schemas["submodules"]) == {
        "deferred": ("partial-deferred", coverage.CONSUMERS),
        "deferredStatic": ("partial-deferred", coverage.CONSUMERS),
    }


def test_coverage_of_constraint_mismatches(schemas):
    built = coverage.build(Analysis(schemas["constraints"]))
    mismatches = {
        "betweenOverride",
        "betweenReversed",
        "betweenFloatBound",
        "betweenCustom",
        "u8Override",
        "numBetweenReversed",
        "passwdInt",
        "nonEmptyListOverride",
        "shellPackageOverride",
    }
    assert {e.path for e in built} == mismatches
    for e in built:
        assert e.reason == "constraint-mismatch"
        assert e.consequence == coverage.NO_DEFAULT
        assert e.note
        node = next(
            schemas["constraints"]["types"][o["type"]]
            for o in schemas["constraints"]["options"]
            if o["path"] == [e.path]
        )
        assert (e.name, e.functor, e.description) == (
            node["name"],
            node["functor"],
            node["description"],
        )
        assert e.to_json()["type"]["functor"] == node["functor"]
    assert coverage.blocking(built) == built


def test_no_finite_value_is_reported(schemas, fixture_dir, store_dir, store_paths):
    schema = schemas["strategies"]
    assert entries(schema) == {
        "customInList.*": ("unknown-type", coverage.AVOIDED),
        "loop": ("no-finite-value", coverage.LEFT_AT_DEFAULT),
        "loops.*": ("no-finite-value", coverage.AVOIDED),
        "maybeLoop": ("no-finite-value", coverage.AVOIDED),
    }
    built = coverage.build(Analysis(schema))
    high = coverage.Entry("x", "int", "int", "signed integer", "high-rejection", "left at default")
    assert coverage.blocking([*built, high]) == built
    g = generator(schema, fixture_dir, store_dir, store_paths)
    for config in draw(g.config(), 200):
        assert config.get("loop") is None
        assert config.get("loops") in (None, List())
        assert isinstance(config.get("maybeLoop"), Int)


def test_paths_follow_the_store_dir(fixture_dir):
    schema = {
        "options": [{"path": ["p"], "type": "path-x", "hasDefault": False}],
        "types": {
            "path-x": {
                "name": "path",
                "functor": "path",
                "description": "path in the Nix store",
                "payload": {"absolute": None, "inStore": True},
                "nested": {},
                "probes": {},
            }
        },
    }
    g = Generator(schema, fixture_dir, store_dir="/tmp/other-store")
    rule = Paths(None, True, store_dir="/tmp/other-store")
    seen = {c.get("p") for c in draw(g.config(), 50)}
    assert seen and all(v.value.startswith("/tmp/other-store/") for v in seen)
    assert all(rule.accepts(to_python(v)) for v in seen)
    assert not Paths(None, True).accepts(next(iter(seen)).value)


def path_values(value: Value) -> list[Value]:
    """Every path literal and string leaf in `value`."""
    if isinstance(value, (PathLiteral, Str)):
        return [value]
    if isinstance(value, Attrs):
        return [v for _, child in value.items for v in path_values(child)]
    if isinstance(value, List):
        return [v for child in value.items for v in path_values(child)]
    return []


def test_path_literals_are_copyable(fixture_dir):
    """Path literals name only `file`, `dir` and `dir/file`, at a `path`
    option and inside `anything`, while `missing` and `with space` are
    drawn as strings. No fixture store path is drawn."""
    node = {"functor": None, "nested": {}, "probes": {}, "payload": {}}
    schema = {
        "options": [
            {"path": ["p"], "type": "path-x", "hasDefault": False},
            {"path": ["a"], "type": "anything-x", "hasDefault": False},
        ],
        "types": {
            "path-x": dict(
                node,
                name="path",
                functor="path",
                description="path",
                payload={"absolute": None, "inStore": None},
            ),
            "anything-x": dict(node, name="anything", functor="anything", description="anything"),
        },
    }
    g = Generator(schema, fixture_dir, store_dir="/nix/store")
    values = [v for c in draw(g.config(), 300) for v in path_values(c)]
    literals = {v.path for v in values if isinstance(v, PathLiteral)}
    strings = {v.value for v in values if isinstance(v, Str)}
    assert literals == set(fixture_dir.copyable)
    assert {fixture_dir.missing, str(fixture_dir.root / "with space")} <= strings
    assert not any(s.startswith("/nix/store/") and s.endswith(("-file", "-dir")) for s in strings)


def depth_of_children(value: Value) -> int:
    children = value.get("children") if isinstance(value, Attrs) else None
    if not isinstance(children, List) or not children.items:
        return 0
    return 1 + max(depth_of_children(c) for c in children.items)


def test_depth_cap(schemas, fixture_dir, store_dir, store_paths):
    g = generator(schemas["submodules"], fixture_dir, store_dir, store_paths)
    configs = draw(g.config(), 300)
    assert max(depth_of_children(c.get("tree") or Attrs()) for c in configs) == 2
    # `deep` nests list, non-empty list, attrset, list, non-empty list and
    # list. The second non-empty list sits at depth 4, the cap, and holds
    # one element at its smallest value, which is the empty list.
    s = generator(schemas["strategies"], fixture_dir, store_dir, store_paths)
    capped = []
    for c in draw(s.config(), 300):
        for outer in c.get("deep").items:
            for attrs in outer.items:
                for _, inner in attrs.items:
                    capped += inner.items
    assert capped
    assert all(inner == List((List(),)) for inner in capped)
    shallow = generator(
        schemas["submodules"], fixture_dir, store_dir, store_paths, bounds=Bounds(max_depth=2)
    )
    assert max(depth_of_children(c.get("tree") or Attrs()) for c in draw(shallow.config(), 100)) == 1


def test_definedness(schemas, fixture_dir, store_dir, store_paths):
    g = generator(schemas["scalars"], fixture_dir, store_dir, store_paths)
    configs = draw(g.config(), 300)
    defined = [set(defined_paths(c, g.analysis.options)) for c in configs]
    assert not any(("readOnly",) in d for d in defined)
    assert all(("int",) in d for d in defined)
    assert not any(("custom",) in d or ("pkgs",) in d for d in defined)
    assert any(("withDefault",) in d for d in defined)
    assert not all(("withDefault",) in d for d in defined)


def test_weights_per_draw(fixture_dir):
    """The weights from #17 hold per draw. Hypothesis runs each distinct
    example once and draws the simplest choice more often in examples with
    many options, so the weights are measured over a schema of twenty
    options with defaults and a share of tolerance."""
    schema = {
        "options": [
            {"path": [f"o{i}"], "type": "int-x", "hasDefault": True} for i in range(20)
        ],
        "types": {
            "int-x": {"name": "int", "functor": "int", "description": "signed integer"},
        },
    }
    configs = draw(Generator(schema, fixture_dir).config(), 500)
    slots = [c.get(f"o{i}") for c in configs for i in range(20)]
    undefined = sum(v is None for v in slots) / len(slots)
    assert 0.25 < undefined < 0.5
    values = [v.value for v in slots if v is not None]
    edges = sum(v in INT_EDGES for v in values) / len(values)
    assert 0.18 < edges < 0.4


def test_package_draws_stubs_and_store_files(fixture_dir):
    """A `package` option draws stub derivations and the three store files,
    and never a literal store path, so no store needs a seed."""
    schema = {
        "options": [{"path": ["p"], "type": "package-x", "hasDefault": False}],
        "types": {
            "package-x": {"name": "package", "functor": "package", "description": "package"},
        },
    }
    values = [c.get("p") for c in draw(Generator(schema, fixture_dir).config(), 300)]
    files = {v.name for v in values if isinstance(v, StoreFile)}
    assert files == set(PACKAGE_FILES)
    assert all(isinstance(v, (StoreFile, StubDerivation)) for v in values)


def test_int_window_under_the_loop(fixture_dir):
    """Under the fuzz loop a wide range is uniform over its bits, so small
    integers come from the window near zero at the weight in `Bounds`."""
    schema = {
        "options": [{"path": ["o"], "type": "int-x", "hasDefault": False}],
        "types": {
            "int-x": {"name": "int", "functor": "int", "description": "signed integer"},
        },
    }
    configs = loop_draw(Generator(schema, fixture_dir).config(), 2000)
    values = [c.get("o").value for c in configs]
    others = [v for v in values if v not in INT_EDGES]
    near = sum(abs(v) <= INT_WINDOW for v in others) / len(others)
    assert 0.4 < near < 0.6


def test_loop_draws_negative_bounded_ints():
    """`fuzz_one_input` draws the negative part of a bounded range."""
    values = loop_draw(st.integers(-3, 20), 2000)
    assert any(v < 0 for v in values)


# Every generated value passes its type under both evaluators.


def forcer(analysis: Analysis, config: Attrs, path: tuple[str, ...]) -> str:
    """A Nix function that forces the option at `path` of a config. A
    function is called, and a deferred module that defines options is
    evaluated so that its definitions meet their types. An empty deferred
    module defines nothing, and reading a required option of it would fail
    as the coverage list says."""
    option = next(o for o in analysis.options if o.path == path)
    select = "c." + ".".join(attr_name(n) for n in path)
    kind = analysis.kinds[option.type]
    value = config
    for name in path:
        value = value.get(name)
    if kind == "functionTo":
        return f"(c: [ ({select} null) ({select} 1) ])"
    if kind == "deferredModule" and value != Attrs():
        return f"(c: (lib.evalModules {{ modules = [ {select} ]; }}).config)"
    return f"(c: {select})"


def check_expression(fixture: Path, candidates: list[tuple[str, list[str]]], catch: bool) -> str:
    calls = []
    for module, forcers in candidates:
        call = f"check {string(module)} [ {' '.join(forcers)} ]"
        calls.append(f"(builtins.tryEval ({call})).success" if catch else f"({call})")
    return (
        f"let\n  lib = import {pinned_lib()};\n"
        "  check = m: fs: let\n"
        f"    e = lib.evalModules {{ modules = [ {os.path.realpath(fixture)} (import (/. + m) null) ]; }};\n"
        "  in builtins.deepSeq (map (f: f e.config) fs) true;\n"
        "in [\n" + "".join(f"  {c}\n" for c in calls) + "]\n"
    )


@pytest.mark.parametrize("name", sorted(FIXTURES))
@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_generated_values_pass_their_types(
    name, evaluator, schemas, fixture_dir, store_dir, store_paths, tmp_path
):
    g = generator(schemas[name], fixture_dir, store_dir, store_paths)
    analysis = g.analysis
    skip = HIDDEN_CHECKS.get(name, set())
    candidates = []
    for index, config in enumerate(draw(g.config(), EXAMPLES)):
        (module,) = write_modules(tmp_path / str(index), [config])
        forcers = [
            forcer(analysis, config, p)
            for p in defined_paths(config, analysis.options)
            if p not in skip
        ]
        candidates.append((module, forcers))
    assert len(candidates) > EXAMPLES // 2
    failed = []
    for start in range(0, len(candidates), BATCH):
        batch = candidates[start : start + BATCH]
        driver = tmp_path / f"check-{start}.nix"
        driver.write_text(check_expression(FIXTURES[name], batch, catch=True))
        result = run(evaluator, harness.File(driver), as_json=True)
        sources = [module for module, _ in batch]
        if outcome.classify(result, generated_sources=sources) is outcome.Outcome.SUCCESS:
            failed += [c for c, ok in zip(batch, json.loads(result.stdout), strict=True) if not ok]
        else:
            # An error that `tryEval` cannot catch aborts the batch, so each
            # candidate runs alone.
            failed += batch
    messages = []
    for module, forcers in failed:
        driver = tmp_path / "single.nix"
        driver.write_text(check_expression(FIXTURES[name], [(module, forcers)], catch=False))
        result = run(evaluator, harness.File(driver), as_json=True)
        if outcome.classify(result, generated_sources=[module]) is not outcome.Outcome.SUCCESS:
            error = result.error
            message = error.msg if error else result.stderr
            messages.append(f"{Path(module).read_text()}{ANSI.sub('', message)}")
    assert not messages, f"{len(messages)} of {len(candidates)} failed\n\n" + messages[0]


# In invalid mode every near miss is refused under both evaluators.

INVALID_RATE = 0.2


def mark_forcer(mark) -> str:
    """A Nix function that forces the config value holding a near miss,
    cut at the first list element."""
    path = []
    for name in mark.concrete:
        if name == "*":
            break
        path.append(name)
    return "(c: c." + ".".join(attr_name(n) for n in path) + ")"


@pytest.mark.parametrize("name", sorted(FIXTURES))
@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_near_misses_are_refused(
    name, evaluator, schemas, fixture_dir, store_dir, store_paths, tmp_path
):
    analysis = Analysis(schemas[name])
    g = generator(
        schemas[name],
        fixture_dir,
        store_dir,
        store_paths,
        invalid=INVALID_RATE,
        pattern_misses=confirm_pattern_misses(CPPNIX, patterns(analysis)),
    )
    placeholders = Placeholders(g.analysis)
    candidates = []
    for index, config in enumerate(draw(g.config(), EXAMPLES)):
        marks = placeholders.marks(config)
        if not marks:
            continue
        for mark in marks:
            # A conflict is refused by the merge, which `rejects` does not
            # model, and every other near miss by the check.
            assert isinstance(mark.value, MkMerge) or g.rejects(mark.type_id, mark.value), mark
        (module,) = write_modules(tmp_path / str(index), [config])
        candidates.append((module, [mark_forcer(m) for m in marks]))
    assert len(candidates) > EXAMPLES // 4
    accepted = []
    for start in range(0, len(candidates), BATCH):
        batch = candidates[start : start + BATCH]
        driver = tmp_path / f"check-{start}.nix"
        driver.write_text(check_expression(FIXTURES[name], batch, catch=True))
        result = run(evaluator, harness.File(driver), as_json=True)
        sources = [module for module, _ in batch]
        if outcome.classify(result, generated_sources=sources) is outcome.Outcome.SUCCESS:
            accepted += [c for c, ok in zip(batch, json.loads(result.stdout), strict=True) if ok]
        else:
            # An error that `tryEval` cannot catch aborts the batch, and it
            # refuses a near miss as well as a caught one does, unless the
            # candidate evaluates alone.
            for candidate in batch:
                single = tmp_path / "single.nix"
                single.write_text(check_expression(FIXTURES[name], [candidate], catch=False))
                alone = run(evaluator, harness.File(single), as_json=True)
                if outcome.classify(alone, generated_sources=[candidate[0]]) is outcome.Outcome.SUCCESS:
                    accepted.append(candidate)
    assert not accepted, f"{len(accepted)} of {len(candidates)} accepted\n\n" + Path(
        accepted[0][0]
    ).read_text()


def test_near_miss_kinds(schemas, fixture_dir, store_dir, store_paths):
    """The strategies fixture draws each kind of near miss from #17 and #18."""
    g = generator(
        schemas["strategies"], fixture_dir, store_dir, store_paths, invalid=INVALID_RATE
    )
    placeholders = Placeholders(g.analysis)
    values = [m.value for c in draw(g.config(), EXAMPLES) for m in placeholders.marks(c)]
    assert any(isinstance(v, MkMerge) for v in values)
    assert Null() in values
    assert any(isinstance(v, Str) for v in values)
    assert any(isinstance(v, Int) for v in values)


def test_invalid_mode_off_draws_no_mark(schemas, fixture_dir, store_dir, store_paths):
    g = generator(schemas["strategies"], fixture_dir, store_dir, store_paths)
    placeholders = Placeholders(g.analysis)
    assert g.plain is g
    assert not any(placeholders.marks(c) for c in draw(g.config(), 100))


def test_name_edges_are_drawn(fixture_dir):
    names = set(draw(Generator({"options": [], "types": {}}, fixture_dir).names, 400))
    assert set(NAME_EDGES) <= names


@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_generated_sources_classify_parse_errors(evaluator, tmp_path):
    """A parse error in a generated module blames evalanche, and a rejected
    generated value names `_file`."""
    (module,) = write_modules(tmp_path / "ok", [Attrs((("a", Str("x")),))])
    broken = Path(module).with_name("broken.nix")
    broken.write_text(Path(module).read_text().replace("config = {", "config = {{"))
    option = "{ lib, ... }: { options.a = lib.mkOption { type = lib.types.int; }; }"
    target = tmp_path / "target.nix"
    target.write_text(option + "\n")

    def evaluate(path: str):
        driver = tmp_path / "driver.nix"
        driver.write_text(
            f"((import {pinned_lib()}).evalModules {{ modules = [ {target} (import (/. + {string(path)}) null) ]; }})"
            ".config.a\n"
        )
        result = run(evaluator, harness.File(driver))
        return outcome.classify(result, generated_sources=[str(broken), module])

    assert evaluate(str(broken)) is outcome.Outcome.INTERNAL_ERROR
    assert evaluate(module) is outcome.Outcome.REJECTED


def test_attribute_lists(schemas, fixture_dir, store_dir, store_paths):
    """`attrListOf` draws single-key attrsets, and the coverage list stays
    clear of it."""
    g = generator(schemas["strategies"], fixture_dir, store_dir, store_paths)
    lists = [c.get(name) for c in draw(g.config(), 300) for name in ("attrList", "attrListAsAttrs")]
    assert any(v.items for v in lists)
    assert all(isinstance(v, List) and len(v.items) <= 4 for v in lists)
    assert all(isinstance(e, Attrs) and len(e.items) == 1 for v in lists for e in v.items)
    assert not any(e.path.startswith("attrList") for e in coverage.build(g.analysis))
