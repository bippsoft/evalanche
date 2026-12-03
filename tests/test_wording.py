"""The wording table, checked with the messages measured on CppNix 2.36.0
and Lix 2.95.4 at nixpkgs `2786a2a` (#21), and the `float-to-int` pair
measured on Lix 2.96.0 (#46). No evaluator runs here."""

import pytest

from evalanche import wording
from evalanche.signature import normalise

STORE = "/nix/store"

# Each pair with the raw CppNix and Lix messages that a probe gave.
MEASURED = [
    ("list-bounds", "'builtins.head' called on an empty list", "list index 0 is out of bounds"),
    ("list-bounds", "'builtins.tail' called on an empty list", "'tail' called on an empty list"),
    (
        "list-bounds",
        "'builtins.elemAt' called with index 5 on a list of size 2",
        "list index 5 is out of bounds",
    ),
    ("assert", "assertion 'c' failed", "assertion failed"),
    (
        "assert",
        "an integer with value '1' is not equal to an integer with value '2'",
        "assertion failed",
    ),
    (
        "assert",
        "list of size '1' is not equal to list of size '2', left hand side is '[ 1 ]', "
        "right hand side is '[ 1 2 ]'",
        "assertion failed",
    ),
    (
        "compare",
        'cannot compare an integer with a string; values are 1 and "a"',
        "cannot compare an integer with a string",
    ),
    (
        "compare",
        "cannot compare a set with a set; values of that type are incomparable "
        "(values are { } and { })",
        "cannot compare a set with a set; values of that type are incomparable",
    ),
    (
        "regex",
        "invalid regular expression '('",
        "invalid regular expression '(': An empty regex is not allowed in the POSIX grammar.",
    ),
    (
        "missing-path",
        "path '/src/missing.nix' does not exist",
        "getting status of '/src/missing.nix': No such file or directory",
    ),
    (
        "missing-path",
        "path '/src/missing' does not exist",
        "opening file '/src/missing': No such file or directory",
    ),
    (
        "float-to-int",
        "NixFloat argument 1e+30 is not in the range of NixInt",
        "builtins.ceil result 1000000000000000019884624838656.000000 is out of range "
        "for Nix integer (i64)",
    ),
]


@pytest.mark.parametrize(("id", "cppnix", "lix"), MEASURED, ids=[m[0] for m in MEASURED])
def test_pair_folds_the_measured_messages(id, cppnix, lix):
    cpp, lx = normalise(cppnix, STORE, None), normalise(lix, STORE, None)
    (found,) = [p for p in wording.PAIRS if p.id == id]
    assert found.cppnix.fullmatch(cpp), cpp
    assert found.lix.fullmatch(lx), lx
    assert wording.key(cpp) == wording.key(lx) == ("pair", id)
    assert wording.same(cpp, lx)


def test_every_pair_is_measured():
    assert {p.id for p in wording.PAIRS} == {m[0] for m in MEASURED}


def test_other_messages_key_on_their_text():
    message = normalise("attribute 'convertHash' missing", STORE, None)
    assert wording.key(message) == ("message", "attribute <name> missing")
    assert wording.same(message, message)
    assert not wording.same(message, "list index <int> is out of bounds")


def test_pairs_do_not_fold_each_other():
    """Each measured message keys on its own pair, so two pairs never
    agree."""
    for id, cppnix, lix in MEASURED:
        for text in (cppnix, lix):
            assert wording.pair(normalise(text, STORE, None)).id == id
