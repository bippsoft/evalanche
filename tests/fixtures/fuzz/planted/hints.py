"""Python hints for the `python-pair` target in `targets.nix`."""

from hypothesis import strategies as st

from evalanche.hint_api import UNDEFINED, attrs, lit


def pair(ctx):
    """Draw `range.low` and `range.high` together, with `high` at most 3
    below `low` and at most 20 above it. The offset is drawn from 0 up and
    moved down by 3, since a draw from a range that starts below 0 gave no
    negative offset in 200 examples."""

    @st.composite
    def draw(draw):
        low = draw(st.integers(1024, 60000))
        high = low + draw(st.integers(0, 23)) - 3
        return attrs({"low": lit(low), "high": lit(high), "first": UNDEFINED})

    return draw()
