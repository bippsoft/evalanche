"""Check the built-in table in `evalanche.constraints` against the pinned lib.

The checks export `tests/constraints/fixture.nix` and evaluate `check` under
both pinned evaluators, so `EVALANCHE_*` come from `nix develop` or the
`constraints` flake check. They fail when a nixpkgs bump changes a row, adds
or removes a `lib.types` name, or moves a bound.
"""

import json
import os
import subprocess
from pathlib import Path, PurePosixPath

import pytest

import evalanche
from evalanche.constraints import (
    INT_MAX,
    INT_MIN,
    LIB_TYPES,
    ROWS,
    STORE_DIR,
    VERIFIED_REV,
    Constraint,
    Mismatch,
    Paths,
    StubDerivation,
    lookup,
)
from evalanche.evaluators import EVALUATORS, pinned_lib

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "constraints" / "fixture.nix"
SCHEMA_NIX = Path(evalanche.__file__).resolve().parent / "schema.nix"

MISMATCH = "mismatch"

# The row and bounds each fixture option is meant to match. `None` marks a
# node outside the table.
EXPECTED = {
    "between": ("ints.between", (1, 10)),
    "betweenNegative": ("ints.between", (-10, -1)),
    "betweenEqual": ("ints.between", (5, 5)),
    "betweenExtreme": ("ints.between", (INT_MIN, INT_MAX)),
    "betweenAddCheck": ("ints.between", (1, 10)),
    "u8": ("ints.u*", (0, 255)),
    "u16": ("ints.u*", (0, 65535)),
    "u32": ("ints.u*", (0, 2**32 - 1)),
    "s8": ("ints.s*", (-128, 127)),
    "s16": ("ints.s*", (-32768, 32767)),
    "s32": ("ints.s*", (-(2**31), 2**31 - 1)),
    # `port` exports exactly as `ints.u16`.
    "port": ("ints.u*", (0, 65535)),
    "unsigned": ("ints.unsigned", (0, INT_MAX)),
    "positive": ("ints.positive", (1, INT_MAX)),
    "numBetween": ("numbers.between", (0, 1.5)),
    "numBetweenNegative": ("numbers.between", (-2.5, -1)),
    "numBetweenEqualInt": ("numbers.between", (2, 2)),
    "numBetweenEqualFloat": ("numbers.between", (1.0, 1.0)),
    "numBetweenFloatsOnly": ("numbers.between", (0.1, 0.12345678901234568)),
    "numBetweenSmall": ("numbers.between", (1e-07, 1e20)),
    "numBetweenExtreme": ("numbers.between", (INT_MIN, INT_MAX)),
    "numNonnegative": ("numbers.nonnegative", (0, None)),
    "numPositive": ("numbers.positive", (2.2250738585072014e-308, None)),
    "nonEmptyStr": ("nonEmptyStr", None),
    "singleLineStr": ("singleLineStr", None),
    "passwdStr": ("passwdEntry", None),
    "passwdNonEmptyStr": ("passwdEntry", None),
    "passwdSingleLineStr": ("passwdEntry", None),
    "passwdStrMatching": ("passwdEntry", None),
    "passwdPath": ("passwdEntry", None),
    "passwdPathAny": ("passwdEntry", None),
    "passwdPathInStore": ("passwdEntry", None),
    "passwdExternalPath": ("passwdEntry", None),
    "nonEmptyList": ("nonEmptyListOf", None),
    "nonEmptyListCyclic": ("nonEmptyListOf", None),
    "shellPackage": ("shellPackage", None),
    "luaInline": ("luaInline", None),
    "betweenOverride": MISMATCH,
    "betweenReversed": MISMATCH,
    "betweenFloatBound": MISMATCH,
    "betweenCustom": MISMATCH,
    "u8Override": MISMATCH,
    "numBetweenReversed": MISMATCH,
    "passwdInt": MISMATCH,
    "nonEmptyListOverride": MISMATCH,
    "shellPackageOverride": MISMATCH,
    "package": None,
    "list": None,
    "int": None,
}


def nix_eval(evaluator, expr: str):
    # `--store dummy://` keeps evaluation away from the store database and
    # the daemon. Path literals are still hashed, so they must exist.
    result = subprocess.run(
        [
            str(evaluator.bin_dir() / "nix-instantiate"),
            "--store",
            "dummy://",
            "--eval",
            "--strict",
            "--json",
            "-E",
            expr,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def nix_string(s: str) -> str:
    escaped = (
        s.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def nix_value(v) -> str:
    """Nix text for a probe value. The value tree printer belongs to the
    generator, and this one covers only what the probes use."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        if v == INT_MIN:
            return "(-9223372036854775807 - 1)"
        return f"({v})" if v < 0 else str(v)
    if isinstance(v, float):
        text = repr(v)
        mantissa, _, exponent = text.partition("e")
        if "." not in mantissa:
            mantissa += ".0"
        text = mantissa + (f"e{exponent}" if exponent else "")
        return f"({text})" if v < 0 else text
    if isinstance(v, str):
        return nix_string(v)
    if isinstance(v, PurePosixPath):
        return f"(/. + {nix_string(str(v))})"
    if isinstance(v, list):
        return "[ " + " ".join(f"({nix_value(x)})" for x in v) + " ]"
    if isinstance(v, dict):
        body = "".join(f"{nix_string(k)} = {nix_value(x)}; " for k, x in v.items())
        return "{ " + body + "}"
    if isinstance(v, StubDerivation):
        stub = 'derivation { name = "stub"; system = builtins.currentSystem; builder = "/bin/sh"; }'
        return f'({stub} // {{ shellPath = "/bin/sh"; }})' if v.shell_path else f"({stub})"
    raise TypeError(v)


@pytest.fixture(scope="session")
def fixture_dir(tmp_path_factory) -> Path:
    """A real directory for path values. Its path is resolved, since CppNix
    misreports positions in files reached through a symlink."""
    root = Path(os.path.realpath(tmp_path_factory.mktemp("fixture")))
    (root / "file").write_text("file\n")
    return root


@pytest.fixture(scope="session")
def exports() -> dict:
    expr = (
        f"import {SCHEMA_NIX} {{ target = {{ modules = [ {FIXTURE} ]; "
        f"lib = import {pinned_lib()}; }}; }}"
    )
    return {e.name: nix_eval(e, expr) for e in EVALUATORS}


def option_nodes(export: dict) -> dict:
    return {
        ".".join(o["path"]): export["types"][o["type"]] for o in export["options"]
    }


def test_verified_rev_matches_flake_lock():
    lock = json.loads((ROOT / "flake.lock").read_text())
    node = lock["nodes"][lock["nodes"]["root"]["inputs"]["nixpkgs"]]
    assert node["locked"]["rev"] == VERIFIED_REV
    assert VERIFIED_REV in Path(evalanche.constraints.__file__).read_text().split('"""')[1]


def test_table_has_fifteen_rows():
    keys = [row.key for row in ROWS]
    assert len(keys) == 15
    assert len(set(keys)) == 15


def test_evaluators_export_the_fixture_identically(exports):
    assert exports["cppnix"] == exports["lix"]


@pytest.mark.parametrize("evaluator", [e.name for e in EVALUATORS])
def test_fixture_matches_intended_rows(exports, evaluator):
    nodes = option_nodes(exports[evaluator])
    assert sorted(nodes) == sorted(EXPECTED)
    for path, node in nodes.items():
        result = lookup(node)
        expected = EXPECTED[path]
        if expected is None:
            assert result is None, path
        elif expected == MISMATCH:
            assert isinstance(result, Mismatch), (path, result)
            assert result.reason == "constraint-mismatch"
            assert (result.name, result.functor, result.description) == (
                node["name"],
                node["functor"],
                node["description"],
            )
        else:
            assert isinstance(result, Constraint), (path, result)
            assert (result.row, result.bounds) == expected, path


def test_every_row_is_covered(exports):
    nodes = option_nodes(exports["cppnix"])
    hit = {lookup(nodes[p]).row for p, e in EXPECTED.items() if isinstance(e, tuple)}
    # `port` exports exactly as `ints.u16`, so the `ints.u*` row always wins.
    assert hit == {row.key for row in ROWS} - {"port"}
    port = next(row for row in ROWS if row.key == "port")
    sized = lookup(nodes["u16"])
    via_port = port.match(nodes["port"])
    assert (via_port.strategy, via_port.bounds, via_port.near_misses) == (
        sized.strategy,
        sized.bounds,
        sized.near_misses,
    )


def test_cyclic_element_keeps_the_row(exports):
    node = option_nodes(exports["cppnix"])["nonEmptyListCyclic"]
    assert node["description"] is None
    assert node["reachesTypeCycle"] is True


def test_shell_package_probe(exports):
    nodes = option_nodes(exports["cppnix"])
    assert nodes["package"]["probes"] == {"derivationWithoutShellPath": True}
    assert nodes["shellPackage"]["probes"] == {"derivationWithoutShellPath": False}
    assert nodes["int"]["probes"] == {}


@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_type_list_matches_lib(evaluator):
    expr = (
        f"let t = (import {pinned_lib()}).types; in "
        'builtins.attrNames t ++ map (n: "ints." + n) (builtins.attrNames t.ints) '
        '++ map (n: "numbers." + n) (builtins.attrNames t.numbers)'
    )
    names = nix_eval(evaluator, expr)
    assert sorted(names) == sorted(LIB_TYPES)
    assert set(LIB_TYPES.values()) <= {"row", "described", "constructor", "opaque", "helper"}


def samples(constraint: Constraint, fixture_dir: Path) -> list:
    """Values beyond the edges and near misses that probe the rule."""
    row = constraint.row
    if row in ("nonEmptyStr", "singleLineStr", "passwdEntry") and not isinstance(
        constraint.strategy, Paths
    ):
        return ["", "a", "abc", " ", "\r", "a\n", "a b", "a:b"]
    if isinstance(constraint.strategy, Paths):
        file = fixture_dir / "file"
        store = f"{STORE_DIR}/{'a' * 32}-x"
        return [PurePosixPath(file), str(file), "relative", store, f"{store}:b"]
    if row == "nonEmptyListOf":
        return [["a"], ["a", "b"]]
    if row == "shellPackage":
        return [StubDerivation(shell_path=True), StubDerivation(shell_path=False)]
    if row == "luaInline":
        return [{"_type": "lua-inline", "expr": "return 1"}, "x"]
    return ["1", 0, 1, -1, 0.0, 1.0]


def probe_values(constraint: Constraint, fixture_dir: Path) -> list[tuple]:
    """`(value, expected)` pairs. Bounds and edges pass and near misses fail.
    `lo-1` and `hi+1` fail unless they overflow 64 bits."""
    pairs = [(v, True) for v in constraint.edges]
    pairs += [(v, False) for v in constraint.near_misses]
    if constraint.bounds is not None:
        lo, hi = constraint.bounds
        pairs += [(b, True) for b in (lo, hi) if b is not None]
        for b, step in ((lo, -1), (hi, 1)):
            if isinstance(b, int) and INT_MIN <= b + step <= INT_MAX:
                pairs.append((b + step, False))
    for v in samples(constraint, fixture_dir):
        pairs.append((v, constraint.accepts(v)))
    return pairs


@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_boundary_probes(exports, evaluator, fixture_dir):
    nodes = option_nodes(exports["cppnix"])
    cases = []
    for path, node in sorted(nodes.items()):
        constraint = lookup(node)
        if not isinstance(constraint, Constraint):
            continue
        for value, expected in probe_values(constraint, fixture_dir):
            # The Python rule and the expected result must agree before Nix
            # is asked.
            assert constraint.accepts(value) == expected, (path, value)
            cases.append((path, value, expected))
    probes = " ".join(
        f"(probe {nix_string(path)} {nix_value(value)})" for path, value, _ in cases
    )
    expr = (
        f"let lib = import {pinned_lib()}; "
        f"options = (lib.evalModules {{ modules = [ {FIXTURE} ]; }}).options; "
        "probe = path: v: let r = builtins.tryEval (options.${path}.type.check v); "
        "in r.success && r.value; "
        f"in [ {probes} ]"
    )
    results = nix_eval(evaluator, expr)
    failed = [
        (path, value, expected)
        for (path, value, expected), got in zip(cases, results, strict=True)
        if got != expected
    ]
    assert failed == []
