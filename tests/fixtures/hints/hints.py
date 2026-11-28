"""Python hints for `greeter.nix`."""

from hypothesis import strategies as st

from evalanche.hint_api import UNDEFINED, attrs, lit


def pair(ctx):
    """Draw `services.pair` so that an enabled pair always has a host. The
    host list is drawn after `enable` and depends on it."""

    @st.composite
    def draw(draw):
        enable = draw(ctx.child("enable"))
        hosts = ctx.child("hosts")
        if enable == lit(True):
            hosts = hosts.filter(lambda h: len(h.items) > 0)
        return attrs({"enable": enable, "hosts": draw(hosts), "rendered": UNDEFINED})

    return draw()


def my_merge_type(ctx):
    return st.sampled_from(["a", "b", "c"]).map(lit)
