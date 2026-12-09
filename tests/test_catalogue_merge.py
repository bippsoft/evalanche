"""Run the rows of the fixture catalogue in `tests/catalogue.py` that run
`merge` or one of its relations.

They run in the `catalogue-merge` flake check, apart from the other rows in
`tests/test_catalogue.py`, so that each check fits its budget (#96).
"""

from __future__ import annotations

import pytest

from catalogue import ROWS, Row

MERGE_ROWS = tuple(row for row in ROWS if row.merge)


@pytest.mark.parametrize("row", MERGE_ROWS, ids=[row.case for row in MERGE_ROWS])
def test_row(row: Row, tmp_path):
    row.expect.check(row, row.execute(workdir=tmp_path / "work"), tmp_path)


def test_merge_rows_are_selected_by_property():
    """A row runs here when its `--property` is `merge` or a relation."""
    assert MERGE_ROWS
    for args, merge in (
        ((), False),
        (("--property", "valid-input"), False),
        (("--property", "differential"), False),
        (("--property", "merge"), True),
        (("--property", "merge.permute"), True),
    ):
        assert Row("case", (), None, args=args).merge is merge
