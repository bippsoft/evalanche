"""Run every row of the fixture catalogue in `tests/catalogue.py`.

The rows run the pinned evaluators, so `evalanche` and the `EVALANCHE_*`
variables come from `nix develop` or the `fuzz` flake check, which also
adds the pinned nixpkgs to its private store for the reproducers.
"""

from __future__ import annotations

import pytest

from catalogue import (
    CAP_FACTOR,
    FIRST_FIND_LIMIT,
    MAX_EXAMPLES,
    MIN_EXAMPLES,
    ROWS,
    Clean,
    Row,
    cap,
)


@pytest.mark.parametrize("row", ROWS, ids=[row.case for row in ROWS])
def test_row(row: Row, tmp_path):
    row.expect.check(row, row.execute(workdir=tmp_path / "work"), tmp_path)


def test_rows_are_measured():
    """Every row that finds something has its measured count within the
    first-find limit and the cap derived from it, and clean rows run the
    fixed count."""
    assert len({row.case for row in ROWS}) == len(ROWS)
    for row in ROWS:
        if isinstance(row.expect, Clean):
            assert row.first_find is None, row.case
            assert row.max_examples == 200, row.case
        else:
            assert row.first_find is not None, row.case
            assert row.first_find <= FIRST_FIND_LIMIT, row.case
            assert row.max_examples == cap(row.first_find), row.case
    assert cap(1) == MIN_EXAMPLES and cap(1000) == MAX_EXAMPLES
    assert cap(20) == CAP_FACTOR * 20


def test_hint_rows_come_in_pairs():
    """A hints case runs as it is and with `--no-hints` at the same seed."""
    for row in ROWS:
        if row.case.endswith("/no-hints"):
            (base,) = [r for r in ROWS if r.case == row.case.removesuffix("/no-hints")]
            assert base.target == row.target
            assert base.seed == row.seed
            assert row.args == (*base.args, "--no-hints")
