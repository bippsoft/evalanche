"""The `merge` property: the printer forms, the relations, the success
walker and the push-down correction from #29.

Relations are checked on hand-written modules against the schema of
`fixtures/fuzz/clean/merge.nix`. The catalogue rows in `tests/catalogue.py`
run the whole loop. The evaluations here run the pinned evaluators, so
`evalanche` and the `EVALANCHE_*` variables come from `nix develop` or the
`fuzz` flake check.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from evalanche import merge, reproducer, success, targets
from evalanche.evaluators import CPPNIX, EVALUATORS, pinned_lib
from evalanche.signature import Placeholders
from evalanche.strategies import Analysis
from evalanche.values import (
    Attrs,
    Bool,
    Int,
    List,
    MkIf,
    MkMerge,
    MkOrder,
    MkOverride,
    Module,
    PathLiteral,
    Str,
    module_text,
    to_nix,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reproduce  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fuzz"
CLEAN = FIXTURES / "clean" / "merge.nix"


@pytest.fixture(scope="module")
def schema() -> dict:
    done = subprocess.run(
        ["evalanche", "schema", str(CLEAN)], capture_output=True, text=True, check=True
    )
    return json.loads(done.stdout)


@pytest.fixture(scope="module")
def relations(schema) -> merge.Relations:
    return merge.Relations(merge.Shape(Analysis(schema)))


def attrs(**items) -> Attrs:
    return Attrs(tuple(items.items()))


def nested(path: str, value) -> Attrs:
    out = value
    for name in reversed(path.split(".")):
        out = Attrs(((name, out),))
    return out


def pick(index: int):
    """A choice function that takes choice `index`."""
    return lambda items: items[index]


# The printer.


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (MkOverride(50, Int(1)), "lib.mkForce 1"),
        (MkOverride(10, Int(1)), "lib.mkVMOverride 1"),
        (MkOverride(60, Int(1)), "lib.mkImageMediaOverride 1"),
        (MkOverride(1000, Int(1)), "lib.mkDefault 1"),
        (MkOverride(1500, Int(1)), "lib.mkOptionDefault 1"),
        (MkOverride(100, Int(1)), "lib.mkOverride 100 1"),
        (MkOverride(7, Int(-1)), "lib.mkOverride 7 (-1)"),
        (MkOrder(500, List((Int(1),))), "lib.mkBefore [ 1 ]"),
        (MkOrder(1500, List((Int(1),))), "lib.mkAfter [ 1 ]"),
        (MkOrder(1000, List((Int(1),))), "lib.mkOrder 1000 [ 1 ]"),
        (MkIf(False, MkOverride(50, Str("x"))), 'lib.mkIf false (lib.mkForce "x")'),
        (MkMerge((Int(1), MkIf(True, Int(1)))), "lib.mkMerge [\n  1\n  (lib.mkIf true 1)\n]"),
    ],
)
def test_wrappers_print_named_forms(value, text):
    assert to_nix(value) == text


def test_module_with_a_wrapper_names_lib():
    text = module_text(attrs(a=MkIf(True, Int(1))), 2)
    assert text.startswith("target:\n{ lib, ... }:\n")
    assert '_file = "<evalanche-generated-2>";' in text


# Success values.


def test_differences_are_sorted_paths():
    a = {"b": [1, 2], "a": {"x": 1, "y": True}, "c": 1}
    b = {"b": [1], "a": {"x": 1, "y": 1}, "d": 1}
    assert success.differences(a, b) == [("a", "y"), ("b", 1), ("c",), ("d",)]
    assert success.differences(a, a) == []
    assert success.at(a, ("b", 1)) == 2
    assert success.at(a, ("b", 5)) is None


def test_walker_marks_functions_and_keeps_derivations(tmp_path):
    expression = success.expression(
        "{ f = x: x; p = /nonexistent/x; d = derivation { name = \"x\"; system = \"x\"; "
        'builder = "/bin/sh"; }; s = { __toString = 1; outPath = 2; _module = 3; }; '
        "t = (import (/. + \"" + str(pinned_lib()) + "\")).toDerivation "
        "(builtins.storeDir + \"/00000000000000000000000000000000-x\"); "
        "storeDir = builtins.storeDir; }"
    )
    for evaluator in EVALUATORS:
        done = subprocess.run(
            [
                str(evaluator.bin_dir() / "nix-instantiate"),
                "--eval",
                "--strict",
                "--json",
                "--option",
                "store",
                "dummy://",
                "-E",
                expression,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        value = json.loads(done.stdout)
        assert value["f"] == {"__function": True}
        assert value["p"] == "/nonexistent/x"
        store = value.pop("storeDir")
        assert value["d"].startswith(f"{store}/")
        assert value["s"] == {"__evalanche:__toString": 1, "__evalanche:outPath": 2}
        assert value["t"] == f"{store}/00000000000000000000000000000000-x"


def test_declared_option_of_a_value_path(schema):
    placeholders = Placeholders(Analysis(schema))
    assert placeholders.declared(("merge", "users", "alice", "groups", 0)) == (
        "merge.users.<name>.groups",
        ("merge", "users", "alice", "groups"),
    )
    assert placeholders.declared(("merge", "tags", 3)) == ("merge.tags", ("merge", "tags"))
    assert placeholders.declared(("merge", "users", "a.b")) == (
        "merge.users.<name>",
        ("merge", "users", "a.b"),
    )
    assert placeholders.declared(("nothing",)) == (None, ())


# Order independence.


def test_order_independence_table(schema):
    analysis = Analysis(schema)
    by_path = {tuple(o["path"]): o["type"] for o in schema["options"]}

    def oi(path):
        return merge.order_independent(analysis, None, by_path[tuple(path.split("."))])

    assert oi("merge.mode")
    assert oi("merge.limit")
    assert oi("merge.server.port")
    assert not oi("merge.tags")
    # `users` holds `groups`, a list, so its whole subtree is order-dependent.
    assert not oi("merge.users")


# Relations.


def test_unwrap_if(relations):
    base = (
        Module(
            0,
            nested(
                "merge",
                attrs(
                    enable=MkIf(True, Bool(True)),
                    mode=MkIf(False, Str("slow")),
                    tags=List((MkIf(True, Str("a")), MkIf(False, Str("b")))),
                    users=attrs(alice=MkIf(False, attrs(shell=Str("x")))),
                    server=MkIf(False, attrs(port=Int(1))),
                ),
            ),
        ),
    )
    (out,) = relations.unwrap_if(base, None)
    assert out.file == 0
    assert out.config == nested(
        "merge", attrs(enable=Bool(True), tags=List((Str("a"),)), users=attrs())
    )


def test_drop_losers_compares_per_position_and_per_key(relations):
    base = (
        Module(0, nested("merge.mode", MkOverride(50, Str("slow")))),
        Module(
            1,
            nested(
                "merge",
                attrs(
                    mode=MkIf(False, MkOverride(10, Str("fast"))),
                    tags=MkMerge((List((Str("a"),)), MkOverride(1000, List((Str("b"),))))),
                    users=attrs(alice=MkMerge((MkOverride(1000, attrs()), attrs(shell=Str("x"))))),
                ),
            ),
        ),
        Module(2, nested("merge.mode", Str("fast"))),
    )
    out = relations.drop_losers(base, None)
    # `mode` keeps its active winner at 50 and the inactive 10, and drops
    # the 100 of module 2.
    assert out[0] == base[0]
    assert out[1].config == nested(
        "merge",
        attrs(
            mode=MkIf(False, MkOverride(10, Str("fast"))),
            tags=MkMerge((List((Str("a"),)),)),
            users=attrs(alice=MkMerge((attrs(shell=Str("x")),))),
        ),
    )
    assert out[2].config == attrs(merge=attrs())


def test_split_merge_orders_by_submodule_depth(relations):
    top = (Module(3, nested("merge.tags", MkMerge((List((Str("a"),)), List((Str("b"),)))))),)
    out = relations.split_merge(top, pick(0))
    # At depth 0 `mkMerge [ a b ]` merges like modules `b a`.
    assert out == (
        Module(3, nested("merge.tags", List((Str("b"),)))),
        Module(3, nested("merge.tags", List((Str("a"),)))),
    )
    deep = (
        Module(
            0,
            nested(
                "merge.users.alice",
                attrs(shell=Str("x"), groups=MkMerge((List((Str("a"),)), List((Str("b"),))))),
            ),
        ),
    )
    out = relations.split_merge(deep, pick(0))
    # One submodule level down it merges like modules `a b`, and the rest of
    # the module stays with the first.
    assert out == (
        Module(0, nested("merge.users.alice", attrs(shell=Str("x"), groups=List((Str("a"),))))),
        Module(0, nested("merge.users.alice.groups", List((Str("b"),)))),
    )


def test_split_merge_skips_wrapped_paths(relations):
    wrapped = (
        Module(0, nested("merge.users.alice", MkIf(True, attrs(groups=MkMerge((List(),)))))),
    )
    assert relations.sites.merges(wrapped) == []


def test_push_down_moves_a_namespace_wrapper(relations):
    base = (Module(0, nested("merge.server", MkOverride(50, attrs(port=Int(1), host=Str("h"))))),)
    out = relations.push_down(base, pick(0))
    assert out == (
        Module(
            0,
            nested(
                "merge.server",
                attrs(port=MkOverride(50, Int(1)), host=MkOverride(50, Str("h"))),
            ),
        ),
    )


@pytest.mark.parametrize(
    "element",
    [
        MkIf(False, attrs(shell=Str("x"))),
        MkOverride(50, attrs(shell=Str("x"))),
        MkOverride(1000, attrs(shell=Str("x"))),
    ],
)
def test_push_down_never_crosses_an_attrs_of_element(relations, element):
    base = (Module(0, nested("merge.users.alice", element)),)
    assert relations.sites.namespace_wrappers(base) == []
    assert relations.apply("push-down", base, pick(0)) is None


def test_permute_moves_only_order_independent_positions(relations):
    base = (
        Module(0, nested("merge", attrs(tags=List((Str("a"),)), mode=Str("slow")))),
        Module(1, nested("merge.mode", MkIf(True, Str("slow")))),
    )
    sites = relations.sites.movable(base)
    assert [s.steps for s in sites] == [("merge", "mode"), ("merge", "mode")]
    out = relations.permute(base, pick(0))
    assert out == (
        Module(0, nested("merge", attrs(tags=List((Str("a"),))))),
        Module(1, nested("merge.mode", MkMerge((MkIf(True, Str("slow")), Str("slow"))))),
    )


def test_permute_variants_give_each_move_once(relations):
    base = (
        Module(0, nested("merge.mode", Str("slow"))),
        Module(1, attrs()),
        Module(2, attrs()),
    )
    out = list(relations.variants("permute", base))
    assert out == [
        (Module(0, attrs()), Module(1, nested("merge.mode", Str("slow"))), Module(2, attrs())),
        (Module(0, attrs()), Module(1, attrs()), Module(2, nested("merge.mode", Str("slow")))),
    ]
    assert list(relations.variants("permute", base[:1])) == []
    assert len(list(relations.variants("unwrap-if", (Module(0, nested("merge.mode", MkIf(True, Str("a")))),)))) == 1


# Simplifying a shrunk case (#62).


def test_simpler_bases_drop_empty_modules_then_spare_wrappers():
    value = MkMerge((MkOverride(100, MkIf(True, Str("a"))),))
    base = (
        Module(0, attrs()),
        Module(1, nested("merge", MkIf(True, attrs(mode=value)))),
        Module(2, attrs()),
    )
    out = list(merge.simpler_bases(base))
    wrapped = nested("merge", MkIf(True, attrs(mode=value)))
    assert out[:2] == [
        (Module(0, wrapped), Module(1, attrs())),
        (Module(0, attrs()), Module(1, wrapped)),
    ]
    configs = [o[1].config for o in out[2:]]
    assert configs == [
        nested("merge", attrs(mode=value)),
        nested("merge", MkIf(True, attrs(mode=MkOverride(100, MkIf(True, Str("a")))))),
        nested("merge", MkIf(True, attrs(mode=MkMerge((MkIf(True, Str("a")),))))),
        nested("merge", MkIf(True, attrs(mode=MkMerge((MkOverride(100, Str("a")),))))),
    ]
    assert all(o[0] == base[0] and o[2] == base[2] for o in out[2:])


def test_simpler_bases_keep_meaningful_wrappers():
    kept = (
        MkIf(False, Str("a")),
        MkOverride(50, Str("a")),
        MkOrder(1000, Str("a")),
        MkMerge((Str("a"), Str("b"))),
    )
    for value in kept:
        assert list(merge.simpler_bases((Module(0, nested("merge.mode", value)),))) == []
    # The only module stays, even when empty.
    assert list(merge.simpler_bases((Module(0, attrs()),))) == []
    # A list element under `mkIf true` is unwrapped in place.
    listed = nested("merge.tags", List((MkIf(True, Str("a")), Str("b"))))
    (out,) = merge.simpler_bases((Module(0, listed),))
    assert out == (Module(0, nested("merge.tags", List((Str("a"), Str("b"))))),)


def test_merge_reproducer_prints_missing_paths_as_text(tmp_path):
    """A side value that holds a missing path prints as its text in the
    thrown comparison on both evaluators, through the walker that both
    sides already pass."""
    module = tmp_path / "paths.nix"
    module.write_text(
        "{ lib, ... }:\n"
        "{\n"
        "  options.files = lib.mkOption { type = lib.types.attrsOf lib.types.path; };\n"
        "}\n"
    )
    loaded = targets.load(CPPNIX, targets.from_paths([str(module)]))
    header = reproducer.Header(
        target=loaded.name,
        lib="pinned",
        property="merge.permute",
        signature="none",
        expected="throws",
        options=(),
    )
    missing = str(tmp_path / "missing")
    sides = [
        ("base", [Module(0, nested("files.a", PathLiteral(missing + "-a")))]),
        ("permuted", [Module(0, nested("files.a", PathLiteral(missing + "-b")))]),
    ]
    text = reproducer.render_merge(
        header, loaded, sides, False, "permute", "files.<name>", ("files", "a")
    )
    want = (
        f'permute: files.<name> is "{missing}-a" for base and "{missing}-b" for permuted'
    )
    for evaluator in EVALUATORS:
        run = reproduce.run(text, tmp_path / "repro.nix", evaluator)
        assert run.returncode == 1, run.stderr
        assert want in run.stderr, run.stderr


# The #29 correction.


def evaluate(modules: list[str]) -> list[str]:
    """`config.merge.users` of `clean/merge.nix` with `modules` added, as
    JSON on each evaluator."""
    lib = f'import (/. + "{pinned_lib()}")'
    expression = (
        f"let lib = {lib}; in (lib.evalModules {{ modules = [ (/. + \"{CLEAN}\") "
        + " ".join(f"({m})" for m in modules)
        + " ]; }).config.merge.users"
    )
    out = []
    for evaluator in EVALUATORS:
        done = subprocess.run(
            [
                str(evaluator.bin_dir() / "nix-instantiate"),
                "--eval",
                "--strict",
                "--json",
                "-E",
                expression,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        out.append(done.stdout)
    return out


OTHER = '{ merge.users.alice.groups = [ "g" ]; }'


@pytest.mark.parametrize(
    ("element", "pushed", "others"),
    [
        ("lib.mkIf false { shell = \"x\"; }", "{ shell = lib.mkIf false \"x\"; }", []),
        ("lib.mkForce { shell = \"x\"; }", "{ shell = lib.mkForce \"x\"; }", [OTHER]),
        ("lib.mkDefault { shell = \"x\"; }", "{ shell = lib.mkDefault \"x\"; }", [OTHER]),
    ],
)
def test_element_wrapper_pushed_down_changes_the_value(element, pushed, others):
    """Pushing a wrapper on an `attrsOf (submodule ...)` element onto its
    options changes the value with the pinned lib, which is why push-down
    never crosses an element. The key survives a pushed `mkIf false`, and a
    pushed `mkForce` or `mkDefault` no longer outranks another definition
    of the key."""
    wrapped = evaluate([f"{{ lib, ... }}: {{ merge.users.alice = {element}; }}", *others])
    moved = evaluate([f"{{ lib, ... }}: {{ merge.users.alice = {pushed}; }}", *others])
    assert wrapped[0] == wrapped[1] and moved[0] == moved[1]
    assert wrapped != moved
