"""Python hints for the `python-pair` target in `targets.nix`."""

from hypothesis import strategies as st

from evalanche.hint_api import UNDEFINED, attrs, lit


def pair(ctx):
    """Draw `range.low` and `range.high` together, with `high` at most 3
    below `low` and at most 20 above it."""

    @st.composite
    def draw(draw):
        low = draw(st.integers(1024, 60000))
        high = low + draw(st.integers(-3, 20))
        return attrs({"low": lit(low), "high": lit(high), "first": UNDEFINED})

    return draw()
