"""Check invalid mode: the flag, the `invalid-accepted` verdict on a module
whose checks are too loose, a correct module that only refuses its near
misses, the `range` hint near misses and `ctx.invalid`.

Every test runs the pinned evaluators, so `evalanche` and the
`EVALANCHE_*` variables come from `nix develop` or the `invalid` flake
check. The reproducers fetch the pinned nixpkgs by its NAR hash, which the
check adds to its private store so that no download happens.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import warnings
from pathlib import Path

import pytest
from hypothesis import HealthCheck, Phase, given, settings

from evalanche import cli, fuzz, hints, targets
from evalanche.evaluators import CPPNIX, EVALUATORS
from evalanche.fixture import FixtureDir
from evalanche.signature import VALID_INPUT, Placeholders
from evalanche.strategies import Generator, confirm_pattern_misses
from evalanche.values import Attrs, Bool, Int, NearMiss, Null

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TARGETS = FIXTURES / "invalid" / "targets.nix"
PORT = "16 bit unsigned integer; between 0 and 65535 (both inclusive)"


def evalanche(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["evalanche", "fuzz", *args],
        cwd=FIXTURES,
        capture_output=True,
        text=True,
        check=False,
    )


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


def run_reproducer(text: str, path: Path, evaluator) -> subprocess.CompletedProcess:
    path.write_text(text)
    line = next(l for l in text.splitlines() if l.startswith("# run"))
    words = shlex.split(line.removeprefix("# run"))
    binary = str(evaluator.bin_dir() / "nix-instantiate")
    words = [binary if w == "nix-instantiate" else str(path) if w == "THIS_FILE" else w for w in words]
    return subprocess.run(words, capture_output=True, text=True, check=False)


# The flag.


def test_flags():
    parse = cli.parser().parse_args
    assert parse(["fuzz", "a.nix"]).invalid == 0.0
    assert fuzz.DEFAULT_INVALID_RATE == 0.05
    # A bare `--invalid` takes no value, so the target after it stays the
    # target.
    args = parse(["fuzz", "--invalid", "a.nix"])
    assert (args.invalid, args.target) == (0.05, ["a.nix"])
    assert parse(["fuzz", "--invalid-rate", "0.2", "a.nix"]).invalid == 0.2
    assert parse(["fuzz", "--invalid-rate=1", "a.nix"]).invalid == 1.0
    for bad in ("1.5", "-0.1", "x"):
        with pytest.raises(SystemExit) as exc:
            parse(["fuzz", "--invalid-rate", bad, "a.nix"])
        assert exc.value.code == 2


def test_both_flags_are_a_usage_error():
    result = evalanche("--invalid", "--invalid-rate", "0.2", "invalid/loose.nix")
    assert result.returncode == 2
    assert "not allowed with argument" in result.stderr


@pytest.mark.parametrize("evaluator", EVALUATORS, ids=lambda e: e.name)
def test_pattern_misses_follow_nix(evaluator):
    """Python `re` reads `[[:alpha:]]` as a set of characters and refuses
    `"x"`, which POSIX matches. Nix decides, so `"x"` is no near miss."""
    pattern = "[[:alpha:]]+"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        assert re.fullmatch(pattern, "x") is None
    misses = confirm_pattern_misses(evaluator, [pattern, "[a-z]+"])
    assert "x" not in misses[pattern]
    assert {"", "0", "a b"} <= misses[pattern]
    assert "x" not in misses["[a-z]+"] and "" in misses["[a-z]+"]


def test_only_valid_input_draws_near_misses():
    assert fuzz.invalid_rate(VALID_INPUT, 0.05) == 0.05
    assert fuzz.invalid_rate("merge", 0.05) == 0.0
    assert fuzz.invalid_rate("merge.permute", 1.0) == 0.0


# A module whose checks are too loose.


def test_loose_checks_are_found(tmp_path):
    result = evalanche("--invalid-rate", "0.5", "--max-examples", "200", "--seed", "1", "invalid/loose.nix")
    assert result.returncode == 1, result.stderr
    out = result.stdout
    assert re.search(r"^invalid     rate 0\.5, \d+ candidates with a near miss, \d+ refused at one$", out, re.M)
    assert "2 failure signatures\n" in out
    blocks = {}
    for match in re.finditer(r"^\d +valid-input  invalid-accepted  [0-9a-f]{8}\n((?:   .*\n)+?)   reproducer", out, re.M):
        lines = match.group(1).splitlines()
        blocks[lines[1].split()[1]] = lines
    assert set(blocks) == {"loose.port", "loose.label"}
    assert blocks["loose.port"][:4] == [
        "   invalid value accepted",
        "   option    loose.port",
        f"   type      {PORT}",
        "   value     65536",
    ]
    assert blocks["loose.label"][:4] == [
        "   invalid value accepted",
        "   option    loose.label",
        "   type      string",
        "   value     null",
    ]
    for lines in blocks.values():
        definitions = lines[lines.index("   definitions") + 1 :]
        assert len(definitions) == 1, lines

    texts = re.findall(r"^   reproducer\n((?:     .*\n|\n)+?)(?=\n\S|\Z|\n\d)", out, re.M)
    assert len(texts) == 2
    wanted = {
        "invalid value accepted: loose.port = 65536 passed",
        "invalid value accepted: loose.label = null passed `string'",
    }
    seen = set()
    for block in texts:
        text = "".join(line[5:] + "\n" for line in block.splitlines())
        assert "# expected  accepted on CppNix" in text
        for evaluator in EVALUATORS:
            run = run_reproducer(text, tmp_path / "repro.nix", evaluator)
            assert run.returncode == 1, run.stderr
            seen |= {w for w in wanted if w in run.stderr}
    assert seen == wanted


def test_loose_checks_json():
    result = evalanche(
        "--json", "--invalid-rate", "0.5", "--max-examples", "200", "--seed", "1", "invalid/loose.nix"
    )
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    invalid = report["run"]["invalid"]
    assert invalid["rate"] == 0.5
    assert 0 < invalid["refused"] < invalid["candidates"]
    by_option = {f["signature"]["option"]: f for f in report["failures"]}
    port = by_option["loose.port"]
    assert port["outcome"] == "invalid-accepted"
    assert port["signature"] == {
        "message": "invalid value accepted",
        "option": "loose.port",
        "position": None,
        "paths": None,
        "type": PORT,
    }
    assert port["nearMiss"] == {"path": "loose.port", "value": "65536"}
    assert port["evaluators"]["cppnix"]["outcome"] == "success"
    assert port["evaluators"]["lix"]["outcome"] == "success"


def test_without_the_flag_no_near_miss_is_drawn():
    result = evalanche("--max-examples", "100", "--seed", "1", "invalid/loose.nix")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "\ninvalid " not in result.stdout
    assert "0 failure signatures\n" in result.stdout


# A correct module refuses every near miss.


def test_strict_module_only_refuses():
    result = evalanche(
        "--json", "--invalid-rate", "0.3", "--max-examples", "300", "--seed", "2", "invalid/strict.nix"
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    report = json.loads(result.stdout)
    assert report["failures"] == []
    invalid = report["run"]["invalid"]
    assert invalid["candidates"] > 100
    assert invalid["refused"] == invalid["candidates"]
    assert not any(e["reason"] == "high-rejection" for e in report["coverage"])


def test_pattern_near_misses_are_confirmed_by_nix():
    """At rate 1 every value of `dialect.word` is a near miss, and only the
    ones Nix refuses are drawn, so none is accepted."""
    result = evalanche(
        "--json", "--invalid-rate", "1", "--max-examples", "50", "--seed", "1", "invalid/dialect.nix"
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    report = json.loads(result.stdout)
    assert report["failures"] == []
    invalid = report["run"]["invalid"]
    assert invalid["candidates"] > 0
    assert invalid["refused"] == invalid["candidates"]


# Hints.


def test_range_hint_near_misses_are_found():
    """A `range` hint draws `lo-1` and `hi+1`, which a plain `int` accepts."""
    result = evalanche(
        "--invalid-rate", "0.5", "--max-examples", "100", "--seed", "1", "-f", str(TARGETS), "narrowed"
    )
    assert result.returncode == 1, result.stderr
    out = result.stdout
    assert "1 failure signature\n" in out
    assert "   option    narrowed.level\n" in out
    assert "   type      signed integer\n" in out
    assert re.search(r"^   value     (0|11)$", out, re.M)


@pytest.fixture(scope="module")
def hinted():
    loaded = targets.load(CPPNIX, targets.from_file(str(TARGETS), "hinted"))
    hint_set = hints.read(CPPNIX, loaded, [], False)
    schema = json.loads(cli.export_schema(CPPNIX, loaded, cli.DEFAULT_FINGERPRINT_DEPTH))
    table = hints.resolve(hint_set, schema, CPPNIX, loaded)
    return schema, table


def at(config, *path):
    for name in path:
        config = config.get(name) if isinstance(config, Attrs) else None
    return config


def test_ctx_invalid_is_none_outside_invalid_mode(hinted):
    schema, table = hinted
    with FixtureDir.create() as fixture:
        generator = Generator(schema, fixture, hints=table)
        configs = draw(generator.config(), 50)
    assert table.module.SEEN == {"port": None, "group": None}
    placeholders = Placeholders(generator.analysis)
    assert not any(placeholders.marks(c) for c in configs)


def test_ctx_invalid_draws_near_misses(hinted):
    schema, table = hinted
    with FixtureDir.create() as fixture:
        generator = Generator(schema, fixture, hints=table, invalid=0.5)
        configs = draw(generator.config(), 300)
    seen = table.module.SEEN
    assert seen["port"] is not None and seen["group"] is not None
    ports, groups = set(), []
    for config in configs:
        port = at(config, "hinted", "port")
        if isinstance(port, NearMiss):
            ports.add(port.value)
        # A `value` hint draws no near miss.
        assert at(config, "hinted", "fixed") in (None, Int(3))
        group = at(config, "hinted", "group")
        if group is not None:
            marked = [(k, v) for k, v in group.items if isinstance(v, NearMiss)]
            if marked:
                groups.append(marked)
    assert {Int(-1), Int(65536), Null()} <= ports
    assert groups and all(len(m) == 1 for m in groups)
    assert {k for m in groups for k, _ in m} == {"enable", "level"}
    assert any(v.value == Int(256) for m in groups for _, v in m)
    assert any(v.value != Bool(True) and v.value != Bool(False) for m in groups for _, v in m)


def test_ctx_invalid_near_misses_are_refused():
    result = evalanche(
        "--json", "--invalid-rate", "0.5", "--max-examples", "150", "--seed", "3", "-f", str(TARGETS), "hinted"
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    report = json.loads(result.stdout)
    assert report["failures"] == []
    invalid = report["run"]["invalid"]
    assert invalid["candidates"] > 0
    assert invalid["refused"] == invalid["candidates"]
