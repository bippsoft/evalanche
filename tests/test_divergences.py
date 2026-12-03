"""The divergence list, the matcher and the comparison core (#21, #46).

The probe tests run every probe under both pinned evaluators, and the
three-evaluator test runs Lix 2.96.0 from `EVALANCHE_LIX_2_96_BIN` beside
them. The `divergences` flake check runs this file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from evalanche import divergences, harness
from evalanche.comparison import Comparer, Side
from evalanche.evaluators import CPPNIX, LIX, Evaluator
from evalanche.harness import Evaluation, Expression, Message, RawResult, ReadOnlyStore
from evalanche.outcome import Outcome, classify
from evalanche.signature import Placeholders, Roots, Signer
from evalanche.strategies import Analysis

DOCS = Path(__file__).resolve().parent.parent / "docs" / "divergences.md"
ENTRIES = divergences.load()


def signer() -> Signer:
    analysis = Analysis({"types": {}, "options": []})
    return Signer(Roots("/nonexistent", None), Placeholders(analysis), "/nix/store", None)


def result(exit_code=1, message=None, stdout="", sig=None, timed_out=False) -> RawResult:
    error = None
    if message is not None:
        error = Message(msg=f"error: {message}", raw_msg=message, file=None, line=None, column=None, trace=())
    return RawResult(
        evaluator="test",
        argv=(),
        exit_code=None if sig is not None else exit_code,
        signal=sig,
        timed_out=timed_out,
        output_limited=False,
        elapsed=0.1,
        peak_rss=0,
        stdout=stdout,
        stderr="",
        stdout_truncated=False,
        stderr_truncated=False,
        error=error,
        messages=0 if error is None else 1,
        line_limit_exceeded=False,
        strays=False,
        pgid=0,
    )


def side(name, family, outcome, message=None, value=None) -> Side:
    if outcome is Outcome.SUCCESS:
        return Side(name, family, outcome, result(0), value, True)
    if outcome is Outcome.TIMEOUT:
        return Side(name, family, outcome, result(sig=9, timed_out=True))
    return Side(name, family, outcome, result(1, message))


# The list and its documentation.


def test_docs_have_one_section_per_id():
    sections = re.findall(r"^## `([a-z0-9-]+)`$", DOCS.read_text(encoding="utf-8"), re.M)
    assert len(sections) == len(set(sections))
    assert set(sections) == {e.id for e in ENTRIES}


def test_entries_are_well_formed():
    for entry in ENTRIES:
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", entry.id), entry.id
        assert entry.source.startswith("https://"), entry.id
        if not entry.intentional:
            assert entry.upstream is None or entry.upstream.startswith("https://"), entry.id
        if entry.match is not None:
            assert set(entry.match) == {"cppnix", "lix"}, entry.id


# The matcher.


def test_first_entry_in_file_order_wins():
    a = divergences.Entry("a", "", "", True, None, "", {"cppnix": divergences.Side("success")})
    b = divergences.Entry("b", "", "", True, None, "", {"cppnix": divergences.Side("success")})
    assert divergences.first_match((a, b), [("cppnix", "success", None)]) is a


def test_probe_only_entries_never_match():
    (entry,) = [e for e in ENTRIES if e.id == "function-equality"]
    assert entry.match is None
    assert not entry.matches([("cppnix", "success", None), ("lix", "success", None)])


def test_matching_strips_ansi_and_keeps_literals():
    (entry,) = [e for e in ENTRIES if e.id == "missing-builtins"]
    coloured = "attribute '\x1b[35;1mconvertHash\x1b[0m' missing"
    lix = result(1, coloured)
    assert entry.matches([("cppnix", "success", None), ("lix", "eval-error", divergences.message(lix))])
    other = result(1, "attribute 'other' missing")
    assert not entry.matches(
        [("cppnix", "success", None), ("lix", "eval-error", divergences.message(other))]
    )


def test_every_evaluator_must_match_its_family():
    (entry,) = [e for e in ENTRIES if e.id == "url-literals"]
    message = "URL literals are deprecated, allow using them with --extra-deprecated-features url-literals"
    lix = ("lix", "eval-error", message)
    assert entry.matches([("cppnix", "success", None), lix])
    assert not entry.matches([("cppnix", "success", None), lix, ("lix", "success", None)])
    assert not entry.matches([("other", "success", None), lix])


# The grouping.


def test_wording_pairs_group_across_families_and_within_one():
    comparer = Comparer(signer())
    verdict = comparer.verdict(
        [
            side("cppnix", "cppnix", Outcome.EVAL_ERROR, "'builtins.head' called on an empty list"),
            side("lix", "lix", Outcome.EVAL_ERROR, "list index 0 is out of bounds"),
            side("lix-2.96", "lix", Outcome.EVAL_ERROR, "'tail' called on an empty list"),
        ]
    )
    assert verdict.agreed
    assert verdict.grouping == "cppnix, lix, lix-2.96"


def test_groups_are_sorted_by_name():
    comparer = Comparer(signer())
    verdict = comparer.verdict(
        [
            side("lix-2.95", "lix", Outcome.SUCCESS, value=1),
            side("lix-2.96", "lix", Outcome.SUCCESS, value=2),
            side("cppnix", "cppnix", Outcome.SUCCESS, value=2),
        ]
    )
    assert verdict.grouping == "cppnix, lix-2.96 | lix-2.95"
    assert verdict.outcomes == "success | success"
    assert verdict.differs


def test_resource_sides_leave_the_grouping():
    comparer = Comparer(signer())
    timeout = side("a", "cppnix", Outcome.TIMEOUT)
    verdict = comparer.verdict(
        [timeout, side("b", "lix", Outcome.SUCCESS, value=1), side("c", "lix", Outcome.EVAL_ERROR, "x")]
    )
    assert verdict.resource == (timeout,)
    assert verdict.grouping == "b | c"
    alone = comparer.verdict([timeout, side("b", "lix", Outcome.EVAL_ERROR, "x")])
    assert alone.groups == () and not alone.differs and not alone.agreed


def test_stack_overflow_compares_by_class():
    comparer = Comparer(signer())
    with_line = side("a", "cppnix", Outcome.STACK_OVERFLOW, "stack overflow; max-call-depth exceeded")
    without = Side("b", "lix", Outcome.STACK_OVERFLOW, result(sig=11))
    other = side("c", "lix", Outcome.STACK_OVERFLOW, "stack overflow (possible infinite recursion)")
    assert comparer.verdict([with_line, without, other]).agreed


def test_agreement_is_an_equivalence():
    """Keys decide agreement, so the groups never depend on the order of
    the sides."""
    comparer = Comparer(signer())
    sides = [
        side("a", "cppnix", Outcome.EVAL_ERROR, "assertion 'c' failed"),
        side("b", "lix", Outcome.EVAL_ERROR, "assertion failed"),
        side("c", "cppnix", Outcome.EVAL_ERROR, "an integer with value '1' is not equal to an integer with value '2'"),
        side("d", "lix", Outcome.EVAL_ERROR, "attribute 'x' missing"),
        side("e", "lix", Outcome.SUCCESS, value={"a": 1}),
        side("f", "cppnix", Outcome.SUCCESS, value={"a": 1}),
    ]
    first = comparer.grouping(sides)
    assert comparer.grouping(list(reversed(sides))) == first
    assert [[s.name for s in g] for g in first] == [["a", "b", "c"], ["d"], ["e", "f"]]


def test_a_matched_case_is_not_a_differential():
    comparer = Comparer(signer(), ENTRIES)
    verdict = comparer.verdict(
        [
            side("cppnix", "cppnix", Outcome.EVAL_ERROR, "unsigned json number 18446744073709551615 outside of Nix integer range"),
            side("lix", "lix", Outcome.SUCCESS, value=1.8446744073709552e19),
        ]
    )
    assert verdict.matched and verdict.divergence.id == "fromjson-int-range"
    assert comparer.keys(verdict, None) == []


# The probes under the pinned evaluators.


def probe(evaluator: Evaluator, text: str) -> Side:
    raw = harness.evaluate(
        Evaluation(evaluator, Expression(text), store=ReadOnlyStore("dummy://"), json=True)
    )
    outcome = classify(raw)
    value = raw.stdout if outcome is Outcome.SUCCESS else None
    return Side(evaluator.name, evaluator.kin, outcome, raw, value, outcome is Outcome.SUCCESS)


@pytest.mark.parametrize("entry", ENTRIES, ids=[e.id for e in ENTRIES])
def test_probe_shows_the_divergence(entry):
    cpp, lix = probe(CPPNIX, entry.probe), probe(LIX, entry.probe)
    if cpp.outcome is lix.outcome:
        if cpp.outcome is Outcome.SUCCESS:
            assert cpp.value != lix.value, entry.id
        else:
            assert divergences.message(cpp.result) != divergences.message(lix.result), entry.id
    if entry.match is not None:
        sides = [(s.family, str(s.outcome), divergences.message(s.result)) for s in (cpp, lix)]
        assert entry.matches(sides), (entry.id, sides)


# A third evaluator.

LIX_2_96 = os.environ.get("EVALANCHE_LIX_2_96_BIN")


@pytest.mark.skipif(LIX_2_96 is None, reason="EVALANCHE_LIX_2_96_BIN is not set")
def test_three_evaluators_split_on_float_to_int_range():
    """Lix 2.96.0 rejects `builtins.ceil 1.0e30` as CppNix does, and the
    `float-to-int` pair folds the wording, so Lix 2.95.4 stands alone and no
    entry matches, since Lix 2.96.0 fails the Lix side of
    `float-to-int-range`."""
    lix_2_95 = Evaluator("lix-2.95", LIX.env_var, family="lix")
    lix_2_96 = Evaluator("lix-2.96", "EVALANCHE_LIX_2_96_BIN", family="lix")
    (entry,) = [e for e in ENTRIES if e.id == "float-to-int-range"]
    sides = [probe(e, entry.probe) for e in (CPPNIX, lix_2_95, lix_2_96)]
    comparer = Comparer(signer(), ENTRIES)
    verdict = comparer.verdict(sides)
    assert verdict.grouping == "cppnix, lix-2.96 | lix-2.95"
    assert verdict.outcomes == "eval-error | success"
    assert verdict.differs
    signature, choice = comparer.signature(verdict, None)
    assert choice.side.name == "cppnix"
    assert signature.message == "NixFloat argument 1e+<int> is not in the range of NixInt"
    assert dict(signature.components())["grouping"] == "cppnix, lix-2.96 | lix-2.95"
    two = comparer.verdict([s for s in sides if s.name != "lix-2.96"])
    assert two.matched and two.divergence.id == "float-to-int-range"
