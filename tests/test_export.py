"""Pruning and the union of skips in `evalanche.export`, without an evaluator."""

import pytest

from evalanche import targets
from evalanche.export import EvaluatorExport, Skip, mismatches, prune, union


def node(nested=None, options=None):
    out = {"name": "t", "nested": nested or {}}
    if options is not None:
        out["options"] = options
    return out


SCHEMA = {
    "schemaVersion": 3,
    "fingerprintDepth": 3,
    "freeformType": None,
    "skipped": [],
    "options": [
        {"path": ["a"], "type": "shared", "hasDefault": True},
        {"path": ["b"], "type": "sub", "hasDefault": True},
        {"path": ["c"], "type": "only-c", "hasDefault": True},
    ],
    "types": {
        "shared": node(),
        "sub": node(options=[{"path": ["x"], "type": "shared"}], nested={"e": "only-b"}),
        "only-b": node(),
        "only-c": node(),
    },
}


def run(name, *paths):
    return EvaluatorExport(
        name,
        SCHEMA,
        [Skip(tuple(p), True, name, f"{name} error") for p in paths],
        passes=len(paths) + 1,
        elapsed=0.0,
        peak_rss=0,
    )


def test_prune_drops_the_types_only_skipped_options_reach():
    skipped = [{"path": ["b"], "hasDefault": True, "errors": {"one": "e"}}]
    pruned = prune(SCHEMA, skipped)
    assert [o["path"] for o in pruned["options"]] == [["a"], ["c"]]
    assert set(pruned["types"]) == {"shared", "only-c"}
    assert pruned["skipped"] == skipped


def test_prune_without_skips_keeps_every_type():
    assert prune(SCHEMA, []) == SCHEMA


def test_union_covers_every_evaluator_in_path_order():
    skipped = union([run("one", ["c"]), run("two", ["b"], ["c"]), run("three")])
    assert skipped == [
        {
            "path": ["b"],
            "hasDefault": True,
            "errors": {"two": "two error"},
            "innermost": {},
            "differs": [],
        },
        {
            "path": ["c"],
            "hasDefault": True,
            "errors": {"one": "one error", "two": "two error"},
            "innermost": {},
            "differs": [],
        },
    ]


def with_type(path, type_id):
    out = {**SCHEMA, "options": [dict(o) for o in SCHEMA["options"]]}
    for o in out["options"]:
        if o["path"] == path:
            o["type"] = type_id
    return out


def test_mismatches_group_the_evaluators_that_agree():
    schemas = {"one": SCHEMA, "two": with_type(["c"], "other"), "three": SCHEMA}
    assert mismatches(schemas, "t") == [
        {
            "path": ["c"],
            "hasDefault": True,
            "errors": {},
            "innermost": {},
            "differs": [
                {"evaluators": ["one", "three"], "type": "only-c"},
                {"evaluators": ["two"], "type": "other"},
            ],
        }
    ]


def test_mismatches_count_a_missing_option():
    missing = {**SCHEMA, "options": SCHEMA["options"][:2]}
    [item] = mismatches({"one": SCHEMA, "two": missing}, "t")
    assert item["differs"] == [
        {"evaluators": ["one"], "type": "only-c"},
        {"evaluators": ["two"], "type": None},
    ]


def test_mismatches_without_differences():
    assert mismatches({"one": SCHEMA, "two": SCHEMA}, "t") == []


def test_differing_root_freeform_type_is_a_target_error():
    other = {**SCHEMA, "freeformType": "shared"}
    with pytest.raises(targets.TargetError, match="root freeform type differs"):
        mismatches({"one": SCHEMA, "two": other}, "t")
