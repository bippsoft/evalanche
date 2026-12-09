# The `differential` property

`evalanche fuzz --property differential TARGET` evaluates every generated
case under each evaluator of the run and reports where they disagree. The
decisions come from #21, with the comparison of N evaluators in #46 and the
catalogue rows in #29. The comparison core lives in
`src/evalanche/comparison.py`, the loop in `src/evalanche/differential.py`,
the wording table in `src/evalanche/wording.py` and the known divergences
in `src/evalanche/divergences.nix`, which
[docs/divergences.md](divergences.md) documents.

In M1 a run has the two pinned evaluators, CppNix and Lix, and `--nix-bin`
keeps the names `cppnix` and `lix`. The core takes any number of
evaluators, each with a name and a family, and names none of them, so the
signature shape stays the same when more evaluators are supported.

## Evaluators

The property follows the Nix language and the module system as documented
in the Nix reference manual, and takes no evaluator as correct. Where the
manuals of the evaluators disagree or are silent, it reports the
difference instead of choosing a side. A case where the evaluators
disagree is signed with the outcome of each of them, unless the wording
table pairs the messages or a known divergence matches. Names, binaries
and families of the evaluators live in `src/evalanche/evaluators.py`, and
the core and the loop work over the evaluator list. The wording table and
the divergence list pair their sides by family, and #65 moves those keys
under `evaluators.py`. `CONTRIBUTING.md` lists the places where CppNix
still acts as the reference.

## The case

A differential case is one draw of generated modules from the
`valid-input` generator, evaluated once under each evaluator. The
evaluations of a batch run concurrently under `--jobs`, isolated as in #39
and with the limits of #16, in the private store of each evaluator. Each
evaluation prints the success value of `src/evalanche/success.nix` with
`--json`, the walker that `merge` uses. A `timeout` from a parallel batch is
rerun once alone, as in the other loops. `run.outcomes` counts every
evaluation under its evaluator, so each evaluator counts every example.

## Agreement and grouping

1. **Resource rule**: an evaluator with `timeout`, `out-of-memory` or
   `output-limit` is taken out first. It is recorded under that class's own
   signature, filed under `differential`, and is never part of a
   differential, since these classes measure cost. With fewer than two
   evaluators left there is no differential.
2. **Agreement key**: the class, plus the JSON success value on `success`,
   or the wording key of the normalised message on a class with a message.
   `stack-overflow` and the classes without a message, which are `crash`
   here, compare by class alone, since `max-call-depth`, the x86_64 stack
   overflow line and a SIGSEGV are one class (#16). Positions and trace
   frames are never compared.
3. **Grouping**: evaluators with equal keys form one group. Equal keys are
   an equivalence relation, so the groups do not depend on the order of the
   evaluators. Names are sorted within a group and groups by their first
   name, as in `cppnix, lix-2.96 | lix-2.95`. `Comparer.grouping` is the one
   function that forms them.

The wording key of a message is the id of the first wording pair that it
fullmatches on either side, or the message itself. A pair therefore folds
two messages of the same family as well as a CppNix and a Lix message, which
replaces the rule of #46 that two evaluators of one family agree only on
equal messages. With that rule, two evaluators of one family whose messages
both pair with a third evaluator would agree with it and not with each
other, so the relation would not be transitive.

| Id | CppNix | Lix |
|---|---|---|
| `list-bounds` | `'builtins.(head\|tail)' called on an empty list`, `'builtins.elemAt' called with index <int> on a list of size <int>` | `list index <int> is out of bounds`, `<name> called on an empty list` |
| `assert` | `assertion <name> failed`, `.* is not equal to .*` | `assertion failed` |
| `compare` | `cannot compare ...; values are ...`, `cannot compare ... (values are ...)` | the same text without the values |
| `regex` | `invalid regular expression <name>` | the same text followed by `: .*` |
| `missing-path` | `path <name> does not exist` | `getting status of <name>: No such file or directory`, `opening file <name>: No such file or directory` |
| `float-to-int` | `NixFloat argument ... is not in the range of NixInt` | `builtins.ceil result <float> is out of range for Nix integer (i64)` |

`float-to-int` was measured on Lix 2.96.0, which rejects
`builtins.ceil 1.0e30` where Lix 2.95.4 saturates it. Parser, `hashString`,
`storePath` and `fetchurl` wording is left out, since a generated module
never reaches it. `tests/test_wording.py` checks every pair with its
measured messages.

## Verdicts

- **One group**: the evaluators agree. A bug-candidate class is recorded
  under `differential` with the ordinary signature of the first evaluator
  by name, as `merge` does for a failure on both sides. An expected class
  discards the case.
- **More than one group**: when every remaining evaluator matches the side
  of its family in one known divergence, the first in file order, the case
  is a matched divergence. It is counted and is never a signature, so it
  does not change the exit code. Any other case records a differential
  signature.

## Signature

A differential signature has the property `differential`, the `outcome`
component, which is the class of each group in group order joined by
` | `, as in `eval-error | success`, and the `grouping` component. The class
of each group is always a component, so `eval-error | success` and
`success | eval-error` are two signatures. The other components come from
one evaluator, chosen in this order.

1. **Every group succeeds** with unequal values: the deepest declared option
   holding the first differing value path, as in `merge`. Other differing
   options are listed in the block and stay out of the signature. When the
   configuration values agree and the derived values of #63 differ, the
   signature has `derived` and `derivation` in place of `option`, as
   [configuration.md](configuration.md#comparison) describes, and each
   evaluator line ends with its value at the derived path.
2. **A group has a class with a message**: the first such group in group
   order, and its first evaluator by name. Its message, option and innermost
   target frame are used, as for `valid-input`. Without a target frame, as
   with a Lix `assert`, the position is `<none>`.
3. **No group has a message**: the declared option paths that the example
   defines.

With the M1 names CppNix sorts first, so the first two rules read as #21
states them, with CppNix first and Lix second. Shrinking keeps a candidate
with the same signature, leaving out the defined paths of rule 3, which
come from the shrunk example.

The cross-check of `valid-input` and `merge` uses the same core with
classes alone, the resource rule and the divergence list, so a disagreement
that the cross-check finds and one that the `differential` property finds
are one signature. `foundBy` is not a component. A cross-check that
matches a known divergence is counted under the property that ran it, and
the `lix` line of its block reads `different outcome, known divergence
<id>`. The `lix` line reads `same` when the messages agree under the
wording table.

## Report

A differential block heads with the class of each group and the id, then
shows the grouping, the chosen components, and one line per evaluator with
its status and class. When every group succeeds the evaluator line ends with
its value at the signature option, and otherwise an evaluator that the
signature does not show ends with its message.

```
1  differential  success | success  a833f766
   groups    cppnix | lix
   same.result differs between groups
   option    same.result
   cppnix    exit 0, success, false
   lix       exit 0, success, true
```

The reproducer is the ordinary reproducer of the shrunk example, and its
`expected` line names the class of each group, as
`success on CppNix 2.36.0, success on Lix 2.95.4`.

Matched divergences add three things.

- **Count line**: `, N cases matched known divergences`.
- **Section**: `known divergences` after the signatures, with one line per
  id, its case count and the property that found it.
- **JSON**: `divergences`, a list of `{ "id", "count", "foundBy" }` in order
  of first match. Each failure's `signature` gains `grouping`, and a
  differential failure lists every evaluator under `evaluators`.

The progress line `fuzz: known divergence <id> at example N` marks the
first match of each id, which `tests/seed_catalogue.py` reads as a first
find.

## Store names

Lix 2.95.4 names a file read from a `local?root=DIR` store at its disk
location, `DIR/nix/store/...`, and CppNix 2.36.0 under `/nix/store`. The
harness rewrites the first form to the second (#49), so this difference
stays in the harness and is not a known divergence. A probe runs with no
private store and could not show it.

## Catalogue rows

| Row | Fixture | Result | Worst first find | `--max-examples` |
|---|---|---|---|---|
| `listed-divergence` | `planted/listed-divergence.nix` | exit 0, `fromjson-int-range` matched | 12 | 50 |
| `unlisted-divergence` | `planted/unlisted-divergence.nix` | `success \| success` for `cppnix \| lix` at `same.result` | 12 | 50 |
| `wording` | `clean/wording.nix` | two `eval-error` signatures under `differential`, `lix` line `same` | 6 | 50 |
| `differential` | `clean/valid-input.nix` | clean | | 200 |

`listed-divergence` parses `builtins.fromJSON "1${lib.fixedWidthNumber 19 n}"`
with `n : ints.unsigned`, which falls in the CppNix rejection window for
every `n` below `8446744073709551616`. `unlisted-divergence` compares a
function with itself, and `function-equality` is probe-only, so the case is
signed.

`tests/test_divergences.py` also runs the core with a third evaluator,
`lixPackageSets.lix_2_96` from the pinned nixpkgs, on the
`float-to-int-range` probe. CppNix and Lix 2.96.0 fail with wording that
`float-to-int` folds, Lix 2.95.4 succeeds, and the grouping is
`cppnix, lix-2.96 | lix-2.95`. No entry matches, since Lix 2.96.0 fails the
Lix side of `float-to-int-range`.
