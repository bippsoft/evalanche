"""The private parts of Hypothesis the fuzz loop relies on.

`docs/fuzzing.md` lists each one with its reason, and `tests/test_fuzz.py`
has a test for each that fails by name when a Hypothesis update moves it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

from hypothesis.internal.conjecture import providers


@contextmanager
def without_local_constants() -> Iterator[None]:
    """Shrink without Hypothesis's local constants pool.

    While shrinking, `HypothesisProvider` sometimes draws a literal found in
    a module that Hypothesis counts as local, meaning neither in
    `site-packages` nor in the standard library. Which modules count depends
    on how evalanche is installed. An editable checkout is local, the
    package is not, and in a nixpkgs Python environment so is the standard
    library. A seed would then shrink to different definitions in the dev
    shell and in the package. In Hypothesis 6.168.1 the provider reads the
    pool through `providers._get_local_constants` and caches the values it
    allows per choice type in `providers.CONSTANTS_CACHE`."""
    saved = providers._get_local_constants
    providers._get_local_constants = providers.Constants
    providers.CONSTANTS_CACHE.cache.clear()
    try:
        yield
    finally:
        providers._get_local_constants = saved
        providers.CONSTANTS_CACHE.cache.clear()


def _draw_integer(
    self,
    min_value: int | None = None,
    max_value: int | None = None,
    *,
    weights: dict[int, float] | None = None,
    shrink_towards: int = 0,
) -> int:
    """`BytestringProvider.draw_integer` as Hypothesis 6.170.0 has it, from
    commit `7219a20cac`, which adds `min_value` to the drawn bits."""
    assert self._cd is not None
    if min_value is None and max_value is None:
        min_value = -(2**127)
        max_value = 2**127 - 1
    elif min_value is None:
        assert max_value is not None
        min_value = max_value - 2**64
    elif max_value is None:
        max_value = min_value + 2**64
    if min_value == max_value:
        return min_value
    bits = (max_value - min_value).bit_length()
    value = min_value + self._draw_bits(bits)
    while value > max_value:
        value = min_value + self._draw_bits(bits)
    return value


def integer_draws_skip_min_value() -> bool:
    """Whether the installed `BytestringProvider.draw_integer` leaves out
    `min_value`, as Hypothesis 6.168.1 does. One zero byte drawn for
    `[-3, 20]` gives -3 with the offset and 0 without it."""
    provider = providers.BytestringProvider(SimpleNamespace(), bytestring=b"\x00")
    return provider.draw_integer(-3, 20) == 0


@contextmanager
def fixed_integer_draws() -> Iterator[None]:
    """Draw integers under `fuzz_one_input` with the 6.170.0 body while the
    installed one leaves out `min_value`.

    Without the offset no bounded draw is below 0 under the loop,
    `integers(5, 10)` draws only 5 to 7, and a range below 0 overruns every
    buffer. On Hypothesis 6.170.0 or later the check finds no bug and the
    installed method stays."""
    if not integer_draws_skip_min_value():
        yield
        return
    saved = providers.BytestringProvider.draw_integer
    providers.BytestringProvider.draw_integer = _draw_integer
    try:
        yield
    finally:
        providers.BytestringProvider.draw_integer = saved
