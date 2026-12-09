"""Run the rows of the fixture catalogue in `tests/catalogue.py` that do
not run `merge`, and check the table itself.

The rows run the pinned evaluators, so `evalanche` and the `EVALANCHE_*`
variables come from `nix develop` or the `catalogue` flake check, which also
adds the pinned nixpkgs to its private store for the reproducers. The
`merge` rows run in `tests/test_catalogue_merge.py`.
"""

from __future__ import annotations

import pytest

import catalogue
import reproduce
from catalogue import (
    CAP_FACTOR,
    FIRST_FIND_LIMIT,
    MAX_EXAMPLES,
    MIN_EXAMPLES,
    ROWS,
    Clean,
    TIMEOUT,
    Row,
    cap,
    reproducer_codes,
)
from evalanche.evaluators import EVALUATORS


ROWS_HERE = tuple(row for row in ROWS if not row.merge)


@pytest.mark.parametrize("row", ROWS_HERE, ids=[row.case for row in ROWS_HERE])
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


def test_reproducer_timeout(tmp_path, monkeypatch):
    """A reproducer expected to time out gets the run's evaluation timeout,
    and any other one that times out fails with the elapsed time and the
    timeout (#107)."""
    monkeypatch.setattr(reproduce, "command", lambda text, path, evaluator: ["sleep", "5"])
    monkeypatch.setattr(catalogue, "REPRODUCER_TIMEOUT", 0.2)
    report = {"limits": {"timeout": 0.1}}
    expected = {evaluator.name: TIMEOUT for evaluator in EVALUATORS}
    assert reproducer_codes("", report, tmp_path, expected) == expected
    message = EVALUATORS[0].name + r" reproducer timed out after 0\.\d s against a timeout of 0\.2 s"
    with pytest.raises(AssertionError, match=message):
        reproducer_codes("", report, tmp_path)
