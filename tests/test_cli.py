"""Run the `evalanche` command against the fixture targets.

Every test runs the pinned evaluators, so `evalanche` and the
`EVALANCHE_*` variables come from `nix develop` or the flake check.
"""

import json
import subprocess
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
MODULES = FIXTURES / "modules"
TARGET_FILE = FIXTURES / "targets.nix"
BAD_TARGET_FILE = FIXTURES / "bad-targets.nix"
BUDGET_TARGET_FILE = FIXTURES / "budget-targets.nix"
FLAKE = FIXTURES / "flake"
FLAKE_NIXPKGS = FIXTURES / "flake-nixpkgs"
SCHEMA = FIXTURES.parent / "schema"

# Examples per `fuzz` run in these tests, which check target handling and
# not the loop. `tests/test_fuzz.py` covers the loop.
EXAMPLES = "20"


def evalanche(*args: str, cwd: Path = FIXTURES) -> subprocess.CompletedProcess:
    # `fuzz` runs without a corpus here, since the fixtures are read-only in
    # the build sandbox. `tests/test_corpus.py` covers the corpus.
    if args[:1] == ("fuzz",) and "--corpus" not in args:
        args = ("fuzz", "--no-corpus", *args[1:])
    return subprocess.run(
        ["evalanche", *args], cwd=cwd, capture_output=True, text=True, check=False
    )


def fuzz(*args: str) -> subprocess.CompletedProcess:
    return evalanche("fuzz", "--max-examples", EXAMPLES, *args)


def assert_baseline_passed(result: subprocess.CompletedProcess) -> None:
    """The baseline passed and the run found no failure."""
    assert result.returncode == 0, result.stderr
    assert "baseline evaluation passed" in result.stderr
    assert "cppnix: evaluated" in result.stderr
    assert "lix: evaluated" in result.stderr
    assert "0 failure signatures" in result.stdout


def test_version():
    result = evalanche("--version")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith("evalanche ")
    assert lines[1].startswith("cppnix: nix (Nix) ")
    assert lines[2].startswith("lix: nix (Lix, like Nix) ")


def test_no_command_is_a_usage_error():
    result = evalanche()
    assert result.returncode == 2
    assert "usage error: no command given" in result.stderr


def test_unknown_flag_is_a_usage_error():
    result = evalanche("fuzz", "--no-such-flag", "x.nix")
    assert result.returncode == 2


def test_shared_flags_are_accepted():
    result = evalanche(
        "fuzz",
        "--time-budget",
        "60",
        "--max-examples",
        "5",
        "--jobs",
        "2",
        "--eval-timeout",
        "20",
        "--heap",
        "512M",
        "--rejection-threshold",
        "50",
        "--option",
        "max-call-depth",
        "5000",
        "--json",
        "--property",
        "valid-input",
        "modules/port.nix",
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["run"]["examples"] == 5
    assert report["limits"] == {"timeout": 20.0, "heap": "512M"}
    assert report["options"] == [{"name": "max-call-depth", "value": "5000"}]


def test_heap_needs_a_size():
    result = evalanche("fuzz", "--heap", "lots", "modules/port.nix")
    assert result.returncode == 2
    assert "expected a size such as 512M" in result.stderr


def test_unknown_property_is_a_usage_error():
    result = evalanche("fuzz", "--property", "nope", "modules/port.nix")
    assert result.returncode == 2
    assert "unknown property `nope`" in result.stderr


def test_unknown_merge_relation_is_a_usage_error():
    result = evalanche("fuzz", "--property", "merge.order-independence", "modules/port.nix")
    assert result.returncode == 2
    assert "unknown merge relation `order-independence`" in result.stderr
    assert "`permute`" in result.stderr


def test_nix_bin_override(tmp_path):
    result = evalanche("fuzz", "--nix-bin", f"lix={tmp_path}", "modules/port.nix")
    assert result.returncode == 2
    assert "lix: eval-error" not in result.stderr
    assert str(tmp_path / "nix-instantiate") in result.stderr


def test_nix_bin_needs_a_known_name():
    result = evalanche("fuzz", "--nix-bin", "guix=/bin", "modules/port.nix")
    assert result.returncode == 2
    assert "expected NAME=DIR" in result.stderr


# Path shorthand.


def test_shorthand_single_module():
    result = fuzz("modules/port.nix")
    assert_baseline_passed(result)
    assert "target modules/port.nix: kind modules, lib pinned" in result.stderr


def test_fuzz_prints_the_coverage_list():
    result = fuzz("modules/port.nix", "modules/custom.nix")
    assert_baseline_passed(result)
    assert "coverage, 1 option without full strategy" in result.stderr
    assert "  odd  odd  unknown-type  left at default" in result.stderr


def test_strict_exits_before_the_first_evaluation():
    result = evalanche("fuzz", "--strict", "modules/custom.nix")
    assert result.returncode == 3, result.stderr
    assert "baseline evaluation passed" in result.stderr
    assert "evalanche: strict: 1 coverage entries, stopping before the first evaluation" in result.stderr
    clean = fuzz("--strict", "modules/port.nix")
    assert_baseline_passed(clean)
    assert "coverage, 0 options without full strategy" in clean.stderr


ORDER_TARGET_FILE = FIXTURES / "order-targets.nix"
ORDER_HINT = "hint types.odd.orderIndependent = true"


def test_order_unknown_names_the_hint_and_passes_strict():
    result = fuzz("--strict", "--property", "merge.permute", "-f", str(ORDER_TARGET_FILE), "unknown")
    assert result.returncode == 0, result.stderr
    assert "coverage, 2 options without full strategy" in result.stderr
    for path in ("order.named", "order.single"):
        assert f"  {path}  odd  order-unknown  merge.permute does not move it  {ORDER_HINT}" in (
            result.stderr
        )
    # `listOf` keeps `order.listed` order-dependent whatever the hint says.
    assert "order.listed  odd  order-unknown" not in result.stderr
    assert "covered by hint: order.listed.*  odd  unknown-type" in result.stderr


def test_order_unknown_needs_permute():
    result = fuzz("-f", str(ORDER_TARGET_FILE), "unknown")
    assert result.returncode == 0, result.stderr
    assert "order-unknown" not in result.stderr
    result = fuzz("--property", "merge.drop-losers", "-f", str(ORDER_TARGET_FILE), "unknown")
    assert result.returncode == 0, result.stderr
    assert "order-unknown" not in result.stderr


def test_order_independent_hint_removes_order_unknown():
    result = fuzz(
        "--strict", "--property", "merge.permute", "--json", "-f", str(ORDER_TARGET_FILE), "known"
    )
    assert result.returncode == 0, result.stderr
    assert "coverage, 0 options without full strategy" in result.stderr
    assert json.loads(result.stdout)["coverage"] == []


def test_order_unknown_in_the_json_report():
    result = fuzz("--property", "merge.permute", "--json", "-f", str(ORDER_TARGET_FILE), "unknown")
    assert result.returncode == 0, result.stderr
    reasons = [(e["path"], e["reason"], e["note"]) for e in json.loads(result.stdout)["coverage"]]
    note = "types.odd.orderIndependent = true or options.{}.orderIndependent = true"
    assert reasons == [
        ("order.named", "order-unknown", note.format('"order.named.<name>"')),
        ("order.single", "order-unknown", note.format('"order.single"')),
    ]


def test_shorthand_several_modules_form_one_target():
    result = fuzz("modules/port.nix", "modules/name.nix")
    assert_baseline_passed(result)
    assert "target modules/port.nix modules/name.nix:" in result.stderr


def test_shorthand_module_order_is_kept():
    # `name.nix` reads `config.port`, which only `port.nix` declares, so the
    # target evaluates in either order. The name lists the paths as given.
    result = fuzz("modules/name.nix", "modules/port.nix")
    assert_baseline_passed(result)
    assert "target modules/name.nix modules/port.nix:" in result.stderr


def test_shorthand_missing_path():
    result = evalanche("fuzz", "modules/absent.nix")
    assert result.returncode == 2
    assert "target error: module `modules/absent.nix` does not exist" in result.stderr


def test_shorthand_module_needing_another_argument():
    result = evalanche("fuzz", "modules/needs-pkgs.nix")
    assert result.returncode == 2
    assert "baseline evaluation of `modules/needs-pkgs.nix` failed" in result.stderr
    for evaluator in ("cppnix", "lix"):
        assert f"{evaluator}: eval-error" in result.stderr
    assert "needs the argument `pkgs`" in result.stderr
    assert "sets `specialArgs.pkgs`" in result.stderr


def test_shorthand_baseline_failure():
    result = evalanche("fuzz", "modules/broken.nix")
    assert result.returncode == 2
    assert "baseline evaluation of `modules/broken.nix` failed" in result.stderr
    assert "cppnix: eval-error" in result.stderr
    assert "lix: eval-error" in result.stderr
    assert "is not of type" in result.stderr


# Target files.


def test_file_target():
    result = fuzz("-f", str(TARGET_FILE), "service")
    assert_baseline_passed(result)
    assert "target service: kind modules, lib pinned" in result.stderr


def test_file_target_with_special_args():
    result = fuzz("-f", str(TARGET_FILE), "greeting")
    assert_baseline_passed(result)


def test_file_baseline_failure():
    result = evalanche("fuzz", "-f", str(TARGET_FILE), "broken")
    assert result.returncode == 2
    assert "target error: baseline evaluation of `broken` failed" in result.stderr


def test_file_unknown_target_name():
    result = evalanche("fuzz", "-f", str(TARGET_FILE), "absent")
    assert result.returncode == 2
    assert "has no target `absent`. Available: broken, greeting, service" in (
        result.stderr
    )


def test_file_takes_one_name():
    result = evalanche("fuzz", "-f", str(TARGET_FILE), "service", "greeting")
    assert result.returncode == 2
    assert "usage error: `-f FILE` takes exactly one target name" in result.stderr


def test_unknown_attribute_is_a_target_error():
    result = evalanche("fuzz", "-f", str(BAD_TARGET_FILE), "prefixed")
    assert result.returncode == 2
    assert "target error: target `prefixed`: unknown attribute `prefix`" in (
        result.stderr
    )


def test_configuration_kind_without_configuration_is_a_target_error():
    result = evalanche("fuzz", "-f", str(BAD_TARGET_FILE), "configuration")
    assert result.returncode == 2
    assert "target `configuration`: unknown attribute `modules`" in result.stderr


def test_missing_modules_is_a_target_error():
    result = evalanche("fuzz", "-f", str(BAD_TARGET_FILE), "noModules")
    assert result.returncode == 2
    assert "target `noModules`: missing attribute `modules`" in result.stderr


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("libRootString", "attribute `libRoot` must be a path, got a string"),
        ("libRootWithoutLib", "attribute `libRoot` is set without `lib`"),
        ("libRootMissing", f"attribute `libRoot` names `{FIXTURES}/absent`, which does not exist"),
        (
            "libRootFile",
            f"attribute `libRoot` names `{MODULES}/port.nix`, which is not a directory",
        ),
    ],
)
def test_lib_root_errors_are_target_errors(name, message):
    result = evalanche("fuzz", "-f", str(BAD_TARGET_FILE), name)
    assert result.returncode == 2
    assert f"target error: target `{name}`: {message}" in result.stderr
    assert "baseline" not in result.stderr


# Run budgets and the job count.


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("budgetList", "attribute `budget` must be an attrset, got a list"),
        (
            "budgetUnknownKey",
            "attribute `budget` has the unknown key `examples`, "
            "expected `maxExamples` or `timeBudget`",
        ),
        ("budgetEmpty", "attribute `budget` sets neither `maxExamples` nor `timeBudget`"),
        ("budgetNulls", "attribute `budget` sets neither `maxExamples` nor `timeBudget`"),
        ("budgetFloatExamples", "attribute `budget.maxExamples` must be an integer, got a float"),
        ("budgetZeroExamples", "attribute `budget.maxExamples` must be above zero, got 0"),
        ("budgetStringTime", "attribute `budget.timeBudget` must be a number, got a string"),
        ("budgetNegativeTime", "attribute `budget.timeBudget` must be above zero, got -0.5"),
    ],
)
def test_budget_errors_are_target_errors(name, message):
    result = evalanche("fuzz", "-f", str(BAD_TARGET_FILE), name)
    assert result.returncode == 2
    assert f"target error: target `{name}`: {message}" in result.stderr
    assert "baseline" not in result.stderr


def budget_run(name: str, *flags: str) -> tuple[dict, str]:
    result = evalanche("fuzz", "--json", *flags, "-f", str(BUDGET_TARGET_FILE), name)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["run"], result.stderr


def test_target_budget_applies_without_a_flag():
    run, stderr = budget_run("examples")
    assert run["examples"] == 7
    assert run["stopped"] == "max-examples"
    assert run["budget"] == {"maxExamples": 7, "timeBudget": None, "source": "target"}
    assert "budget: 7 examples (target)" in stderr


def test_target_budget_stops_at_the_first_limit():
    run, _ = budget_run("both")
    assert run["examples"] == 5
    assert run["budget"] == {"maxExamples": 5, "timeBudget": 600, "source": "target"}


def test_target_time_budget():
    run, _ = budget_run("timed")
    assert run["stopped"] == "time-budget"
    assert run["budget"] == {"maxExamples": None, "timeBudget": 1.5, "source": "target"}


def test_budget_flag_replaces_the_target_budget():
    run, stderr = budget_run("both", "--time-budget", "1")
    assert run["stopped"] == "time-budget"
    assert run["budget"] == {"maxExamples": None, "timeBudget": 1.0, "source": "flag"}
    assert "budget: 1s (flag)" in stderr


def test_default_budget_for_shorthand():
    result = evalanche("fuzz", "--json", "--heap", "none", "modules/port.nix")
    assert result.returncode == 0, result.stderr
    run = json.loads(result.stdout)["run"]
    assert run["examples"] == 1000
    assert run["budget"] == {"maxExamples": 1000, "timeBudget": None, "source": "default"}
    assert run["jobs"]["limitedBy"] == "heap-none"


def test_header_names_the_budget_and_the_jobs():
    result = evalanche("fuzz", "--jobs", "2", "-f", str(BUDGET_TARGET_FILE), "examples")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "budget      7 examples (target)" in lines
    assert "jobs        2 (flag)" in lines
    assert any(
        line.startswith("run         7 examples in ")
        and line.endswith("stopped by budget.maxExamples 7")
        for line in lines
    ), result.stdout
    assert "jobs: 2 (flag)" in result.stderr


def test_default_jobs_come_from_cpu_or_memory():
    run, stderr = budget_run("examples")
    assert run["jobs"]["limitedBy"] in ("cpu", "memory", "memory-unknown")
    assert run["jobs"]["count"] >= 1
    assert f"jobs: {run['jobs']['count']} (" in stderr


# Flakes.


def test_flake_target():
    result = fuzz(f"{FLAKE}#service")
    assert_baseline_passed(result)
    assert "kind modules, lib pinned" in result.stderr


def test_flake_relative_reference():
    result = fuzz("./flake#service")
    assert_baseline_passed(result)


def test_flake_baseline_failure():
    result = evalanche("fuzz", "./flake#broken")
    assert result.returncode == 2
    assert "baseline evaluation of `./flake#broken` failed" in result.stderr


def test_flake_input_fetch_failure_names_the_input():
    # Loading does not read the input `private`, so the schema export, which
    # runs before the baseline, fetches it and fails.
    result = evalanche("fuzz", "./flake-missing-input#service")
    assert result.returncode == 2
    assert "schema export of `./flake-missing-input#service` failed" in result.stderr
    assert any(f"{name}: opening file" in result.stderr for name in evaluator_names())
    assert (
        "while fetching the flake input `path:/nonexistent/evalanche-private-input?"
        in result.stderr
    )


def test_flake_unknown_target_name():
    result = evalanche("fuzz", "./flake#absent")
    assert result.returncode == 2
    assert "flake `./flake` has no target `absent`" in result.stderr


def test_flake_nixpkgs_input_supplies_lib():
    result = evalanche("list", "--json", "./flake-nixpkgs")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        {
            "name": "service",
            "kind": "modules",
            "lib": {"source": "inputs.nixpkgs", "version": "fixture-input"},
        }
    ]


def test_dotted_fragment_needs_a_configuration_or_kind():
    # A dotted fragment is an attribute path, and a value without `kind` or
    # `_type = "configuration"` is neither a target nor a configuration.
    result = evalanche("fuzz", "./flake#evalancheTargets.service")
    assert result.returncode == 2
    assert (
        "`evalancheTargets.service` of flake `./flake` is an attrset with neither"
        in result.stderr
    )


def test_flake_without_flake_nix():
    result = evalanche("fuzz", "./modules#service")
    assert result.returncode == 2
    assert "flake `./modules` has no `flake.nix`" in result.stderr


# list.


def test_list_flake():
    result = evalanche("list", "./flake")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["broken", "service"]


def test_list_defaults_to_the_current_flake():
    result = evalanche("list", cwd=FLAKE)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["broken", "service"]


def test_list_file():
    result = evalanche("list", "-f", str(TARGET_FILE))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["broken", "greeting", "service"]


def test_list_json():
    result = evalanche("list", "--json", "-f", str(TARGET_FILE))
    assert result.returncode == 0, result.stderr
    entries = json.loads(result.stdout)
    assert [entry["name"] for entry in entries] == ["broken", "greeting", "service"]
    for entry in entries:
        assert entry["kind"] == "modules"
        assert entry["lib"]["source"] == "pinned"
        assert isinstance(entry["lib"]["version"], str)


def test_list_bad_target_is_a_target_error():
    result = evalanche("list", "-f", str(BAD_TARGET_FILE))
    assert result.returncode == 2
    assert "target error" in result.stderr


@pytest.mark.parametrize(
    "flags",
    [("--seed", "1"), ("--max-examples", "5"), ("--time-budget", "1"), ("--property", "merge")],
)
def test_replay_refuses_generation_flags(flags, tmp_path):
    result = evalanche("replay", "--corpus", str(tmp_path), *flags)
    assert result.returncode == 2
    assert f"usage error: `replay` takes no `{flags[0]}`" in result.stderr


def test_replay_without_corpus_is_a_usage_error():
    result = evalanche("replay", "--no-corpus")
    assert result.returncode == 2
    assert "usage error" in result.stderr


def test_replay_of_an_empty_corpus(tmp_path):
    result = evalanche("replay", "--corpus", str(tmp_path / "none"))
    assert result.returncode == 0, result.stderr
    assert "0 entries" in result.stdout
    assert not (tmp_path / "none").exists()


def test_replay_unknown_id_is_a_usage_error(tmp_path):
    result = evalanche("replay", "--corpus", str(tmp_path), "deadbeef")
    assert result.returncode == 2
    assert "no corpus entry matches `deadbeef`" in result.stderr


# Schema export.


@pytest.mark.parametrize("name", ["scalars", "constructors", "submodules"])
def test_schema_matches_expected(name):
    result = evalanche("schema", f"fixtures/{name}.nix", cwd=SCHEMA)
    assert result.returncode == 0, result.stderr
    expected = json.loads((SCHEMA / "expected" / f"{name}.json").read_text())
    assert json.loads(result.stdout) == expected


def test_schema_fingerprint_depth():
    result = evalanche("schema", "--fingerprint-depth", "4", "modules/port.nix")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["fingerprintDepth"] == 4


def test_schema_fingerprint_depth_must_be_positive():
    result = evalanche("schema", "--fingerprint-depth", "0", "modules/port.nix")
    assert result.returncode == 2
    assert "expected a positive integer" in result.stderr


def test_schema_file_target():
    result = evalanche("schema", "-f", str(TARGET_FILE), "service")
    assert result.returncode == 0, result.stderr
    schema = json.loads(result.stdout)
    assert [option["path"] for option in schema["options"]] == [["name"], ["port"]]


def test_schema_file_target_with_special_args():
    result = evalanche("schema", "-f", str(TARGET_FILE), "greeting")
    assert result.returncode == 0, result.stderr


def test_schema_flake_target():
    result = evalanche("schema", "./flake#service")
    assert result.returncode == 0, result.stderr
    schema = json.loads(result.stdout)
    assert [option["path"] for option in schema["options"]] == [["port"]]


def test_schema_does_not_evaluate_config():
    result = evalanche("schema", "modules/broken.nix")
    assert result.returncode == 0, result.stderr


def test_schema_export_failure_is_a_target_error():
    result = evalanche("schema", "modules/broken-type.nix")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "target error: schema export of `modules/broken-type.nix` failed" in (
        result.stderr
    )
    assert "cppnix: broken functor" in result.stderr
    assert "broken-type.nix:7:15" in result.stderr


def evaluator_names() -> list[str]:
    """The names of the evaluators a run uses, in order, as `--version`
    prints them after the evalanche line."""
    result = evalanche("--version")
    assert result.returncode == 0, result.stderr
    return [line.split(":", 1)[0] for line in result.stdout.splitlines()[1:]]


MISSING = "attribute 'noSuchFunctor' missing"


def test_schema_skips_a_root_option_whose_type_aborts():
    """`missing-functor.nix` exports on every evaluator as its two intact
    options, with the third in `skipped`."""
    names = evaluator_names()
    result = evalanche("schema", "modules/missing-functor.nix")
    assert result.returncode == 0, result.stderr
    schema = json.loads(result.stdout)
    kept = evalanche("schema", "modules/missing-functor-kept.nix")
    assert kept.returncode == 0, kept.stderr
    expected = json.loads(kept.stdout)
    assert schema["skipped"] == [
        {
            "path": ["broken"],
            "hasDefault": True,
            "errors": {name: MISSING for name in names},
            "innermost": {name: ["broken"] for name in names},
            "differs": [],
        }
    ]
    assert {**schema, "skipped": []} == expected
    note = ", ".join(f"{name}: {MISSING}" for name in names)
    assert f"skipped broken  eval-error  left at default  {note}\n" in result.stderr


def test_skipped_root_option_is_a_coverage_entry():
    names = evaluator_names()
    result = fuzz("--strict", "modules/missing-functor.nix")
    assert result.returncode == 3, result.stderr
    assert "coverage, 1 option without full strategy" in result.stderr
    note = ", ".join(f"{name}: {MISSING}" for name in names)
    assert f"  broken  eval-error  left at default  {note}\n" in result.stderr


def test_schema_skips_a_root_option_whose_export_differs():
    """`version-enum.nix` declares an enum of `builtins.nixVersion`, so its
    type differs between the evaluators and every one of them skips it."""
    names = evaluator_names()
    result = evalanche("schema", "modules/version-enum.nix")
    assert result.returncode == 0, result.stderr
    schema = json.loads(result.stdout)
    assert [o["path"] for o in schema["options"]] == [["kept"]]
    assert list(schema["types"]) == [schema["options"][0]["type"]]
    [item] = schema["skipped"]
    assert item["path"] == ["version"]
    assert item["errors"] == {}
    assert [group["evaluators"] for group in item["differs"]] == [[name] for name in names]
    types = [group["type"] for group in item["differs"]]
    assert len(set(types)) == len(names)
    assert all(t.startswith("enum-") for t in types)
    note = ", ".join(f"{name}: {t}" for name, t in zip(names, types))
    assert f"skipped version  export-mismatch  left at default  {note}\n" in result.stderr


def test_export_mismatch_is_a_coverage_entry():
    result = fuzz("--strict", "modules/version-enum.nix")
    assert result.returncode == 3, result.stderr
    assert "coverage, 1 option without full strategy" in result.stderr
    assert f"  version  export-mismatch  left at default  {evaluator_names()[0]}: enum-" in (
        result.stderr
    )


def test_export_flags():
    result = evalanche(
        "schema", "--export-timeout", "30", "--export-heap", "none", "modules/port.nix"
    )
    assert result.returncode == 0, result.stderr
    result = evalanche("schema", "--export-heap", "lots", "modules/port.nix")
    assert result.returncode == 2
    assert "expected a size such as 512M" in result.stderr


def test_schema_bad_target_is_a_target_error():
    result = evalanche("schema", "-f", str(BAD_TARGET_FILE), "prefixed")
    assert result.returncode == 2
    assert "target `prefixed`: unknown attribute `prefix`" in result.stderr
