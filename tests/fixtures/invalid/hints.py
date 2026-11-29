"""Python hints that record `ctx.invalid` and draw from it."""

from hypothesis import strategies as st

SEEN: dict[str, object] = {}


def port(ctx):
    SEEN["port"] = ctx.invalid
    if ctx.invalid is None:
        return ctx.derived
    return st.one_of(ctx.derived, ctx.invalid)


def group(ctx):
    SEEN["group"] = ctx.invalid
    if ctx.invalid is None:
        return ctx.derived
    return st.one_of(ctx.derived, ctx.invalid)
