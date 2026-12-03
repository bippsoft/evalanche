# Known divergences

`src/evalanche/divergences.nix` lists behaviour that differs between the
pinned evaluators, CppNix 2.36.0 and Lix 2.95.4, as decided in #21. Each
entry has an `id`, a `description`, a `source` that explains the
difference, `intentional`, `upstream`, a `probe` expression and an optional
`match`. This file has one section per id, and `tests/test_divergences.py`
checks that the two hold the same set.

A case whose evaluators fall into more than one group is a matched
divergence when every evaluator matches the side of its family in one
entry. A side matches when its class is equal and, when the side sets a
`message`, the pattern fullmatches the message with ANSI and OSC 8 codes
removed and no literal replaced. Entries are tried in file order and the
first match wins, whatever the evaluator versions. A matched case is
counted in the report, is not a signature and does not change the exit
code. An entry without `match` is probe-only and never matches a case.
[docs/differential.md](differential.md) describes the property and the
report.

The `divergences` flake check runs every probe under both pinned
evaluators. It fails when a probe gives the same class and the same value
or message on both, and when an entry with `match` does not match its own
probe. A difference that the pinned evaluators stop showing therefore
fails the check by name, as `float-to-int-range` will when the Lix pin
moves to 2.96.

The probes below were run on aarch64-darwin with the isolated harness.

## `url-literals`

Lix rejects URL literals such as `http://example.com` by default with
`URL literals are deprecated, allow using them with
--extra-deprecated-features url-literals`. CppNix accepts them as strings.
The Lix 2.92 release notes deprecate them. Each evaluator reports the
other's setting, `lint-url-literals` on CppNix and `deprecated-features` on
Lix, as an unknown setting, so the harness cannot align them (#39).

## `ancient-let`

Lix rejects `let { body = 1; }` by default and names `ancient-let` in the
message. CppNix evaluates it to `1`. The Lix 2.92 release notes deprecate
the syntax.

## `rec-set-overrides`

Lix rejects `__overrides` in a recursive attrset by default and names
`rec-set-overrides` in the message. CppNix applies the overrides, so
`rec { a = 1; __overrides = { a = 2; }; }` has `a = 2`. The Lix 2.92
release notes deprecate it.

## `fromjson-nul`

`builtins.fromJSON "\"\\u0000\""` gives a string with a NUL byte on Lix.
CppNix fails with `input string '␀' cannot be represented as Nix string
because it contains null bytes`. The Lix 2.94 release notes allow NUL
bytes in strings. Generated values travel as Nix text, so the generator
does not reach this path (#17).

## `function-equality`

`let f = x: x; in f == f` is `true` on Lix and `false` on CppNix. Two
distinct lambda texts compare `false` on both. The Lix 2.94 release notes
change function equality and keep it undefined. The entry is probe-only,
since a difference between two success values has no message to match, so
a case that reaches it is signed. The `unlisted-divergence` catalogue row
shows that.

## `missing-builtins`

Lix 2.95.4 has no `builtins.convertHash`, and a call fails with
`attribute 'convertHash' missing`. The pattern names the builtin and is not
normalised, so it does not match every missing attribute. The difference
is not intentional and is tracked upstream as
https://git.lix.systems/lix-project/lix/issues/602.

## `print-call-depth`

A list nested 12000 deep fails on CppNix with `stack overflow;
max-call-depth exceeded` while it is forced for printing, and Lix prints
it. CppNix applies its documented `max-call-depth` setting here, and
`builtins.deepSeq` on the same list fails the same way. Lix does not bound
deep forcing. The entry is intentional on the CppNix side.

## `float-to-int-range`

`builtins.ceil 1.0e30` fails on CppNix with `NixFloat argument 1e+30 is
not in the range of NixInt`, and Lix 2.95.4 saturates it to
`9223372036854775807`. Lix 2.96.0 rejects it as well, with `builtins.ceil
result ... is out of range for Nix integer (i64)`, and the `float-to-int`
wording pair folds the two messages. The divergence exists only at the
pinned Lix 2.95.4, so the probe fails, as intended, when the pin moves to
2.96.

## `fromjson-int-range`

CppNix `builtins.fromJSON` rejects integers from 2^63 to 2^64 - 1 with
`unsigned json number ... outside of Nix integer range`, and Lix returns
them as floats. Outside that window both return the same float. Lix 2.96.0
and 2.97.0-dev behave as 2.95.4. No upstream report exists yet. The
`listed-divergence` catalogue row reaches it through
`builtins.fromJSON "1${lib.fixedWidthNumber 19 n}"`.
