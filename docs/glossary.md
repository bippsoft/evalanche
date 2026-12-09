# Glossary

Terms used in the evalanche issues and documentation. Each entry links to the
issue comment where the term was settled. Configuration targets and root
option selection were built in [#25][i25], and exclusions and removed options
in [#26][i26].

[c14]: https://github.com/bippsoft/evalanche/issues/14#issuecomment-7244564025
[c15a]: https://github.com/bippsoft/evalanche/issues/15#issuecomment-7225554488
[c15b]: https://github.com/bippsoft/evalanche/issues/15#issuecomment-7225965009
[c15c]: https://github.com/bippsoft/evalanche/issues/15#issuecomment-7246833062
[c16]: https://github.com/bippsoft/evalanche/issues/16#issuecomment-7245459354
[c17]: https://github.com/bippsoft/evalanche/issues/17#issuecomment-7225931834
[c18]: https://github.com/bippsoft/evalanche/issues/18#issuecomment-7246808096
[c19]: https://github.com/bippsoft/evalanche/issues/19#issuecomment-7246832744
[c20]: https://github.com/bippsoft/evalanche/issues/20#issuecomment-7247341040
[c21]: https://github.com/bippsoft/evalanche/issues/21#issuecomment-7247335544
[c23]: https://github.com/bippsoft/evalanche/issues/23#issuecomment-7245718693
[c24]: https://github.com/bippsoft/evalanche/issues/24#issuecomment-7248290778
[c29]: https://github.com/bippsoft/evalanche/issues/29#issuecomment-7248239471
[c31]: https://github.com/bippsoft/evalanche/issues/31#issuecomment-7404071741
[c30]: https://github.com/bippsoft/evalanche/issues/30#issuecomment-7250049851
[c39]: https://github.com/bippsoft/evalanche/issues/39#issuecomment-7246255328
[c40]: https://github.com/bippsoft/evalanche/issues/40#issuecomment-7248468242
[c53]: https://github.com/bippsoft/evalanche/issues/53#issuecomment-7250054049
[i25]: https://github.com/bippsoft/evalanche/issues/25
[i26]: https://github.com/bippsoft/evalanche/issues/26
[i35]: https://github.com/bippsoft/evalanche/issues/35
[i42]: https://github.com/bippsoft/evalanche/issues/42
[i43]: https://github.com/bippsoft/evalanche/issues/43
[i45]: https://github.com/bippsoft/evalanche/issues/45
[i46]: https://github.com/bippsoft/evalanche/issues/46
[i49]: https://github.com/bippsoft/evalanche/issues/49
[i52]: https://github.com/bippsoft/evalanche/issues/52
[i58]: https://github.com/bippsoft/evalanche/issues/58
[i60]: https://github.com/bippsoft/evalanche/issues/60
[i62]: https://github.com/bippsoft/evalanche/issues/62
[i63]: https://github.com/bippsoft/evalanche/issues/63
[i64]: https://github.com/bippsoft/evalanche/issues/64
[i78]: https://github.com/bippsoft/evalanche/issues/78
[i83]: https://github.com/bippsoft/evalanche/issues/83
[i85]: https://github.com/bippsoft/evalanche/issues/85
[i97]: https://github.com/bippsoft/evalanche/issues/97

## Adding field

A hint field that adjusts the derived strategy for a node, which is `edges`,
`keys`, `size` or `define = "always"`. Adding fields combine with a replacing
field under fixed rules. Settled in [#19][c19].

## Agreement

Two evaluators agree on a case when their outcome classes are equal and their
agreement keys are equal. On `success` the key is the JSON success value, on a
class with a message it is the wording key of the normalised message, and
`stack-overflow` and the classes without a message compare by class alone.
Equal keys make agreement an equivalence relation. Settled in [#21][c21],
with the keys and the `stack-overflow` rule from [#46][i46].

## Base side

The evaluation of the generated modules as drawn, labelled `base`. A merge case
compares it against the transformed side. Settled in [#18][c18].

## Baseline evaluation

The evaluation of a target with no generated definitions. `fuzz` runs it under
every evaluator of the run before fuzzing, and a baseline that fails under
any one is a target error. Settled in [#15][c15a]. It runs with a 60 s timeout
and no heap cap, and any outcome class other than `success` fails it, as
settled in [#16][c16].

## Budget source

Where the run budget came from, `flag`, `target` or `default`. The report
header prints it beside the budget, and the JSON report records it as
`run.budget.source`. Settled in [#30][c30].

## Bug candidate

An outcome class that forms a failure signature, which is `eval-error`,
`stack-overflow`, `out-of-memory`, `timeout`, `output-limit` or `crash`.
Settled in [#16][c16].

## Built-in table

The rows in `src/evalanche/constraints.py` that map standard constrained
types to bounds or rules, strategy parameters and near misses. It covers
`ints.*`, `port`, `numbers.*`, `nonEmptyListOf`, `nonEmptyStr`,
`singleLineStr`, `passwdEntry`, `shellPackage` and `luaInline`. Settled in
[#17][c17] and [#23][c23].

## Catalogue row

One entry of `tests/catalogue.py`, holding a case's arguments, seed, example
cap, worst first-find count and expected result. Settled in [#29][c29].

## Check job

One `Checks` matrix entry of the `Build` workflow, which builds every flake
check for its runner's system. Settled in [#53][c53].

## Clean case

A fixture module on which the fuzzer must report no signature. Settled in
[#29][c29].

## Co-winner

A generated definition at the winner's priority that holds a copy or a share
of the winner's value, so the position still merges to a valid value. Built
in [#42][i42].

## Configuration isolation

An evaluation reads no host or user Nix configuration, only the evaluator
defaults, the nine fixed settings and any user override. Target loading is the
exception, since it fetches. Settled in [#39][c39].

## Configuration target

A target of kind `"configuration"` that extends an existing `evalModules`
result with `extendModules`. It covers `nixosConfigurations.<name>`,
home-manager configurations and flake-parts. Its fields are `kind`,
`configuration`, `options`, `hints`, `budget` and `libRoot`. Settled in
[#15][c15b] and built in [#25][i25].

## Constraint mismatch

The coverage reason `constraint-mismatch`, for a type node that carries a
table name and fails its row. The option is left at its default. Settled in
[#23][c23].

## Copyable fixture path

A fixture path that exists and whose name is a valid store path name, which
is `file`, `dir` and `dir/file`. Only these are drawn as path literals.
Settled in [#24][c24].

## Corpus

The `.evalanche/corpus/` directory of stored failure signatures, keyed by
target. `--corpus DIR` moves `.evalanche/` and `--no-corpus` turns it off.
Settled in [#20][c20].

## Corpus entry

The `<digest>.json` file for one failure signature of one target, with its
stored definitions and two observation records. Settled in [#20][c20]. Each
stored definition is `{ text, value }`, the value-tree Nix text and the exact
JSON of the value tree that replay rebuilds the example from, as settled in
[#45][i45].

## Corpus fixture

The `fixture/` directory of the corpus, with the layout of the run fixture,
checked and rewritten on every write. Stored reproducers and replay point at
it. Settled in [#24][c24].

## Coverage gap

The expected outcome class `coverage-gap`, for an evaluation that fails because
an option on the coverage list was accessed with no value defined. Settled in
[#16][c16].

## Coverage list

The per-run list of option paths that have no strategy or a high rejection
rate. Each entry carries a path, a type, a reason and a consequence. The list
is printed at the top of every report. Settled in [#17][c17]. Under `--strict`
a target that loads but has a coverage entry stops with exit `3`, as revised in
[#15][c15c]. `high-rejection` and `order-unknown` entries are let through, as
built in [#64][i64]. A skipped option of the schema export is an `eval-error`
or `export-mismatch` entry, as built in [#85][i85].

## Covered by hint

The report list of coverage entries that a replacing hint owns, under a
replacing path hint or on a node with a replacing type hint. The JSON
report records them as `hints.coveredByHint`. Built in [#43][i43].

## Cross-check

The single Lix run of each shrunk reproducer. When Lix gives a different
outcome class, the run records a `differential` signature that carries
`foundBy` with the property that found it. Settled in [#14][c14]. It compares
classes alone, applies the resource rule and the divergence list, and builds
the same signature as the `differential` property, from [#21][c21].

## Default job count

The job count without `--jobs`, the CPU count limited by 60 percent of the
available memory divided by the heap cap, and at least 1. Settled in
[#30][c30].

## Derivation component

The signature component of a derived mismatch that names the deepest
differing derivations, found by walking the input derivations of the two
`.drv` files and pairing them by name. The names lose their hash and pass
through `normalise`, one per line. Built in [#63][i63].

## Derived limits

The fuzzing timeout and heap cap computed from the baseline evaluation. The
timeout is the larger of 10 s and 10 times the slower baseline time, and the
heap cap is the larger of `256M` and twice the larger baseline peak RSS.
`--eval-timeout` and `--heap` replace them. Settled in [#16][c16].

## Derived mismatch

A `merge` or `differential` case whose configuration values agree while a
derived path differs. It signs with `derived` in place of `option`, and
with `derivation` when both sides hold a `drvPath`. Built in [#63][i63].

## Derived path

An attribute path of `config` that every evaluation forces after the
selection and that `merge` and `differential` compare, such as
`system.build.toplevel`, whose derivation is compared by `drvPath`. It comes
from `--derived`, then the `derived` attribute, then the default, which is
`system.build.toplevel` for a configuration that has it. Built in
[#63][i63].

## Differential case

One draw of generated modules evaluated once under each evaluator of the run.
Settled in [#21][c21].

## Differential signature

The property `differential`, the class of each evaluator group, the evaluator
grouping and one evaluator's components, chosen by four rules. Settled in
[#21][c21], with the grouping from [#46][i46].

## Display id

The shortest prefix of the signature digest, at least 8 hex digits, that is
unique within a target's corpus directory. Settled in [#20][c20].

## Divergence probe

The Nix expression of a known divergence that the `divergences` flake check
runs under both pinned evaluators. Settled in [#21][c21].

## Dotted fragment

A `FLAKEREF#a.b` fragment with a dot, read as an attribute path of the flake.
A configuration there is wrapped as a configuration target and needs
`--select`, and an attrset with `kind` is read as a target. Settled in
[#15][c15b] and built in [#25][i25].

## Edge value

A value drawn with extra weight because target code often mishandles it.
An edge value is included only when it exercises the target module's logic,
and scalar draws pick one with weight 1 in 4. Settled in [#17][c17].

## Error line

The `@nix` line a result is classified from. It is the last level 0 `msg` line
with a non-empty `raw_msg`, or else the last one whose `msg` starts with
`error:`. Settled in [#16][c16]. On x86_64 both evaluators print a native
stack overflow as the plain stderr line
`error: stack overflow (possible infinite recursion)`, which counts as a
`msg` with no `raw_msg`, as measured in #28.

## Evaluator family

The code base an evaluator comes from, `cppnix` or `lix`, so that two versions
of one evaluator share it. A known divergence names its sides by family.
Settled in [#46][i46]. An observation record stores it as `kin`, which is the
name for an evaluator without a family, as built in [#45][i45].

## Evaluator grouping

The equivalence classes of agreement among the evaluators of a case, after the
resource rule. It is written with the names sorted within a group and the
groups sorted by their first name, as `cppnix, lix-2.96 | lix-2.95`. Settled in
[#46][i46].

## Expect entry

An item of the `expect` list in a hint set. It matches a normalised message by
full regex, optionally with an option path and a file, and turns a deliberate
throw in target code into `expected-error`. Settled in [#19][c19].

## Expected error

The outcome class `expected-error`, given to a result that a matched expect
entry silences. It is checked in place of `eval-error` and is an expected
outcome. Settled in [#19][c19].

## Expected outcome

An outcome class that never forms a signature and never affects the exit code.
The classes are `success`, `rejected`, `assertion-failed` and `coverage-gap`,
settled in [#16][c16], and `expected-error`, added in [#19][c19].

## Exclusion

An option path left out of the export, of generation and of the forced
value, from the `exclude` attribute of a configuration target or from
`--exclude`. It may cross into a type with `<name>` and `*` steps, and the
walk carries it by path, since type nodes are shared. An exclusion that takes
no option is a target error. Built in [#26][i26].

## Export limits

The limits of one schema export pass. A pass is killed when no trace line
arrives for 60 s, and its heap is capped at `4G`. `--export-timeout` and
`--export-heap` replace them. Settled in [#31][c31] and built in [#85][i85].

## Failure signature

The set of components that groups failures as one bug. These are the property,
the outcome class and further components that depend on the class. Settled in
[#14][c14].

## First-find count

The number of examples a run takes to first reach a case's signature at a
given seed. A catalogue row stores the worst count over seeds 1 to 20.
Settled in [#29][c29].

## First-find limit

The largest worst first-find count a planted row may have, 250 examples over
seeds 1 to 20. Settled in [#30][c30].

## Fixed settings

The nine settings the harness passes as `--option` on every evaluation, each
given explicitly even where it equals the evaluator default. A user override
follows them. Settled in [#39][c39].

## Fixture catalogue

The set of planted and clean fixture modules and the `tests/catalogue.py`
table that drives them. Settled in [#29][c29].

## Fixture content

The fixed text `"file"\n` in every fixture file, which is a Nix expression and
readable text. Settled in [#24][c24].

## Fixture directory

The run-owned directory that generated path values point into. It holds a
file, a subdirectory, a name with a space, and one path that does not exist.
Settled in [#17][c17]. Every file holds the fixture content, as settled in
[#24][c24].

## Fixture placeholder

`<fixture>` in stored definitions, replaced by the corpus fixture on replay.
Settled in [#20][c20].

## Forced value

What an evaluation forces, built by `force.nix`: the configuration without
`_module` at any level, cut to the options of the selection whose
`isDefined` holds, with each derivation replaced by its `outPath`. Every
property and every target kind forces it. Built in [#25][i25]. With derived
paths it is the `value` of `{ value; derived; }` ([#63][i63]).

## Fuzz check budget

The wall time each fuzz check, `fuzz`, `catalogue` and `catalogue-merge`, is
designed to stay under on each CI platform, 5 minutes on `ubuntu-24.04` and
`ubuntu-24.04-arm` and 8 minutes on `macos-15`, counted without installing
Nix or fetching the closure. It is a design limit and not a check failure.
A check over it gets a warning and a row in the job summary. Settled in
[#30][c30], split into three checks in #96.

## Fuzz step timeout

The step `timeout-minutes` on the build of a fuzz check job, twice the
fuzz check budget for its platform, so that only a hang fails the step.
Settled in [#53][c53].

## Generated module

A module that holds generated definitions, marked with
`_file = "<evalanche-generated-N>"` so that a rejection can be traced to it.
Its file path is one of the `generated_sources` of an evaluation, so a parse
error in it is an internal error. Settled in [#16][c16] and built in
[#35][i35]. A case spreads its definitions over 1 to 4 generated modules, each
with its own `_file`, as settled in [#18][c18].

## Group hint

A path hint keyed by an attrset of options that is not a type node, such as
`services.greeter` or the root `""`. It takes only `value`, `oneOf` and
`python`, and `orderIndependent` on it is a load error, since the attrset can
hold standard options whose merge order lib fixes. Built in [#43][i43], with
the `orderIndependent` error from [#78][i78].

## Hint

An entry that changes how values are generated or classified for an option path
or a type. Hints are never signature components. Settled in [#19][c19].

## Hint digest

The sha256 over the canonical export of the declarative hints and the bytes of
the Python file. Reports, reproducers and the corpus record it. Settled in
[#19][c19].

## Hint reference

A value-tree node that prints as an index into `target.hints`, so that a
derivation or a function in a hint is used as the exact Nix value. Settled in
[#19][c19].

## Hint set

The merged hints of a target, its `--hints` files and its Python file. A later
`--hints` file wins per key. Settled in [#19][c19].

## Hint outside selection

A hint skipped because it lies outside the option selection or inside an
excluded part, listed in the report header and in `outsideSelection`.
Settled in [#19][c19] and built in [#26][i26].

## Host daemon

The Nix daemon installed on a runner, CppNix or Lix, that target loading and
read-only evaluations reach when the store is `auto`. Settled in
[#53][c53]. The Lix daemon is `lixPackageSets.lix_2_96.lix`, built from the
nixpkgs rev locked in `flake.lock`, and a job step fails unless the client
and the daemon both report Lix 2.96, as built in [#60][i60].

## Host job

One `Host` matrix entry of the `Build` workflow, which runs the test suite
outside the sandbox against a host daemon. Settled in [#53][c53].

## Host test

A test enabled by `EVALANCHE_HOST=1` that needs a real host, such as a
systemd user manager or a host `store =` setting. Settled in [#53][c53].

## Inactive definition

A generated definition under `mkIf false`, with any priority and a freshly
drawn value. A position with a default may put every definition under
`mkIf false`. Built in [#42][i42].

## Innermost path

The longest `evalanche-path` error context in the trace of an aborted
export pass, which is the option path in placeholder form that the walk was
in. The `eval-error` coverage entry of the skipped root option names it.
Built in [#26][i26].

## Input update pull request

The monthly lock update, opened by the maintenance App. A nixpkgs bump fails
`constraints` until `VERIFIED_REV` moves, and it lands as one signed commit
holding `flake.lock` and `VERIFIED_REV`. Settled in [#53][c53].

## Integer window

The range `[-256, 256]`, clipped to the type's bounds, that half of the
integers other than edge values come from, at the weight in `Bounds.window`.
The fuzz loop reads integers without the small-value weights of
`st.integers`, so without the window most 64-bit draws lie above 2^32. Built
in [#52][i52].

## Internal error

The outcome class `internal-error`, for a result that blames evalanche itself.
It stops the run with exit `2`. Settled in [#16][c16]. A stderr line over the
line limit is caused by the target, and the message names that cause, as
settled in [#29][c29].

## Invalid mode

The optional mode that draws near misses at a set rate and expects their
rejection. The rate is 0 by default, 0.05 with `--invalid`, and set with
`--invalid-rate`. A near miss that evaluates without error produces a finding with the
signature `invalid value accepted`. Settled in [#17][c17].

## Isolated run line

The reproducer `run` command, which applies configuration isolation outside
evalanche. Settled in [#39][c39]. It evaluates in a new private store, as
settled in [#24][c24].

## Job limit reason

The `limitedBy` value that names what set the job count, which is `flag`,
`cpu`, `memory`, `heap-none` or `memory-unknown`. Settled in [#30][c30].

## Known divergence

An entry in `src/evalanche/divergences.nix`, documented in
`docs/divergences.md`, for behaviour that differs between the pinned
evaluators. Settled in [#21][c21].

## Known failure

A corpus entry of the target being fuzzed, replayed before exploration.
Settled in [#20][c20].

## Lib patch

An exact old line and new line applied to a copy of the pinned
`lib/modules.nix` to plant a lib regression for a merge catalogue row. The
row fails unless the old line occurs exactly once. Settled in [#29][c29].

## Lib root

The canonical `lib` directory of the lib in use. Frames under it are never
target frames. Settled in [#40][c40].

## Lib root detection

Reading the lib root as the directory of
`unsafeGetAttrPos "evalModules" lib.modules`. It applies to every lib source.
Settled in [#40][c40].

## Lib root source

`detected`, `declared` or `null`, reported as `lib.rootSource`. Settled in
[#40][c40].

## `libRoot`

The target attribute that declares the lib root as a path, overriding
detection. Settled in [#40][c40].

## Loser

A generated definition whose priority is strictly above the lowest generated
priority at its position. `drop-losers` deletes it. Built in [#42][i42].

## Lowest generated priority

The smallest `mkOverride` priority among the generated definitions at a
position. Validity is enforced at this priority. Settled in [#18][c18].

## Matched divergence

A case whose evaluator groups match a known divergence, every evaluator on the
side of its family. It is counted in the report and never becomes a
signature. Settled in [#21][c21].

## Merge relation

A transformation of the generated modules that must leave the evaluation
outcome unchanged. The relations are `drop-losers`, `permute`, `split-merge`,
`unwrap-if` and `push-down`, and each name is a signature component. Settled in
[#18][c18].

## Namespace level

An attrset of options or a submodule value, where a wrapper applies to every
option below it. It takes `mkIf`, `mkMerge` and `mkOverride` and never
`mkOrder`. Settled in [#18][c18].

## Near miss

A value that invalid mode draws for a slot and that the slot's whole type
refuses, such as a bound plus or minus one, a wrong scalar kind, `null`
without `nullOr` or conflicting definitions. Settled in [#17][c17], with the
table near misses in [#23][c23] and conflicting definitions in [#18][c18].

## Nix text

A hint value `{ nix = "<text>"; }` that the printer writes verbatim into the
generated module, where `config`, `lib` and `pkgs` are bound. It is the
`NixText` node of the value tree. Built in [#43][i43].

## No finite value

The coverage reason `no-finite-value`, for a submodule that requires an
option whose every value contains the submodule again. The generator never
draws it. Built in [#35][i35].

## Normalised message

An evaluator message with ANSI codes stripped and literals replaced by
`<int>`, `<float>`, `<name>`, `<store-path>`, `<fixture>` and `<root>`.
Settled in [#14][c14]. `<root>` replaces the target root, which lib prints in
the definition list of a type check. It goes after `<fixture>` and before
`<store-path>`, which replaces a store-shaped path, as settled in
[#58][i58]. A quoted segment of an option path in a code span reads
`<name>`, or `*` for a list element, as settled in [#97][i97].

## Observation record

The `first` or `last` record of a corpus entry: the time, command, seed,
versions, `lib`, the target root, host, locked ref, and one object per evaluator with its
outcome, message and position. Settled in [#20][c20], with the evaluator
list from [#45][i45].

## Option selection

The `options` and `exclude` prefixes that limit generation, export and the
forced value to part of the option tree. Each prefix is a list of strings such
as `[ "services" "nginx" ]`, and the `--select` and `--exclude` flags override
the fields, since `--option` was already the user override. Settled in
[#15][c15b]. Root prefixes, the `options` field and `--select` were built in
[#25][i25], and `exclude` with paths inside types in [#26][i26].

## Order-independent position

A position whose type, including every nested type, merges to the same value
in any definition order. `permute` moves only definitions at such positions.
Settled in [#18][c18]. A custom type counts as order-independent only through
`orderIndependent`, as built in [#42][i42].

## Order-unknown entry

The coverage reason `order-unknown`, added when a run selects
`merge.permute`, for an option that a custom type without
`orderIndependent` keeps `permute` from moving. Its consequence is
`merge.permute does not move it`, and its note names the type hint and the
path hint that would turn `permute` on there. `--strict` lets it through.
Built in [#64][i64], with the path hint note from [#78][i78].

## `orderIndependent`

The hint flag that declares a custom type order-independent for
`merge.permute`. It goes on a type hint, or on a path hint with a replacing
field whose outermost node is the custom type, and a path hint's value wins
over a type hint's. Settled in [#19][c19], with the path form from
[#78][i78].

## Outcome class

The single class assigned to one raw evaluation result, such as `success`,
`rejected` or `eval-error`. `src/evalanche/outcome.py` checks the classes in a
fixed order. Settled in [#16][c16]. `expected-error` became the twelfth class
in [#19][c19].

## Outcome counts

`run.outcomes` in the JSON report, the number of results of each outcome
class per evaluator. Settled in [#29][c29].

## Output limit

The bound on an evaluation's output, 256 MiB in total and 64 MiB per line. An
evaluator killed for passing it gets the class `output-limit`. Settled in
[#16][c16].

## Path hint

A hint keyed by an option path written with the schema placeholders, as the
coverage list prints it. Settled in [#19][c19]. It applies at the outermost
node of its path, so its `orderIndependent` reaches a custom type only when
that type is the outermost node there, as settled in [#78][i78].

## Path shorthand

Module paths on the command line that stand for a `"modules"` target with the
pinned `lib`. The paths form one target in the order given and also serve as
its name. Settled in [#15][c15a].

## Planted case

A fixture module with one deliberate bug and the exact signature the fuzzer
must report for it. Settled in [#29][c29].

## Position

An option path with concrete keys. Definitions, priorities and `permute` act
on positions. Settled in [#18][c18].

## Primary evaluator

CppNix, which runs every example of `valid-input` and `merge`. Settled in
[#14][c14].

## Private store

A `LocalStore` under the run workdir, one for each evaluator, opened with
`--read-write-mode --store local?root=DIR` and removed with the workdir.
`fuzz`, the shrink pass, the Lix cross-check and the baseline evaluate in
it. Settled in [#24][c24]. The `merge` sides and `replay` evaluate in it
too, as built in [#49][i49] and [#45][i45].

## Probe

A fixed value whose `check` result the exporter records under `probes`, used
where metadata cannot tell two types apart. Settled in [#23][c23].

## Probe module

A module that evalanche adds with `extendModules` to read values such as
`lib.version` from a configuration. It sets `_module.args.evalancheLib`, and
every evaluation of a configuration target adds it. Settled in [#15][c15b]
and built in [#25][i25].

## Probe-only entry

A known divergence without `match`, which documents and checks a difference
but never matches a case. Settled in [#21][c21].

## Property verdict

A result that a property computes over one or more evaluations, which is
`property-violated` or `invalid-accepted`. A verdict is not an outcome class.
Settled in [#16][c16].

## Provisional entry

A corpus entry saved with `shrunk: false` while its signature is still
shrinking, at most once a second per signature, from the primary
evaluator's result alone. The final save replaces it. Settled in
[#45][i45].

## Python hint

A function in the hint set's Python file that takes a context and returns a
strategy for one node. Settled in [#19][c19].

## Re-signing

Moving a corpus entry stored under an older `signatureScheme` to its new
digest when replay finds equal components and `foundBy`. The entry keeps
`first`, `count` and its definitions, and replay reports it as `failing`
with `re-signed from <old id>`. Settled in [#58][i58].

## Rejected

The expected outcome class `rejected`, for a module-system rejection of a
generated definition. A type check or read-only message counts when every file
it lists is a generated module, and a conflict or `uniq` message counts when at
least one is. Settled in [#16][c16].

## Rejection rate

The share of candidates in which a type check rejects the value generated for
an option path. A path whose rate passes a threshold gets a `high-rejection`
entry in the coverage list. Settled in [#17][c17].

## Rejection threshold

The rate above which an option path or an assertion message gets a
`high-rejection` coverage entry. It is 10 percent, counted after 20
candidates, and `--rejection-threshold` overrides it. Settled in [#16][c16].

## Removed option

An option declared by `mkRemovedOptionModule`, recognised by `visible =
false`, `apply`, type `unspecified`, no description and no default. The
export, generation and forcing leave it out at every path, without a
coverage entry, and `--show-removed` lists the paths. Built in [#26][i26].

## Replacing field

A hint field that replaces the derived strategy for a node and everything below
it, which is `value`, `oneOf`, `range`, `python` or `define = "never"`. A hint
holds at most one. Settled in [#19][c19].

## Replay group

The entries of one target that share their options and hint sources. A
group loads the target, reads the hints, seeds the private stores and runs
the baseline once. Settled in [#45][i45].

## Replay result

`failing`, `fixed`, `expected`, `changed` or `target-error`, the outcome of
replaying one corpus entry. Settled in [#20][c20]. `fuzz` adds
`not-replayed` for an entry its deadline cut, and a `differential` entry
whose case now matches a known divergence is `expected`, as settled in
[#45][i45]. A re-signed entry is `failing`, as settled in [#58][i58].

## Reproducer

The standalone Nix file for one signature, runnable with
`nix-instantiate --eval --strict FILE`. Settled in [#14][c14]. Its `run` line
is the isolated command, and a following `plain` line, labelled as reading the
host Nix configuration, gives the plain command, as revised in [#39][c39].

## Resource rule

A `timeout`, `out-of-memory` or `output-limit` on one evaluator is recorded
under that class's own signature and is never a differential, since these
classes measure cost. The evaluator is left out of the grouping. Settled in
[#21][c21], with the grouping from [#46][i46].

## Retire

Delete a corpus entry with `replay --retire` after its result is `fixed`,
`expected` or `changed`. Settled in [#20][c20].

## Row

One entry of the built-in table, matched on `name`, `functor` and a
`description` pattern. Settled in [#23][c23].

## Run budget

The limit that stops generation, a maximum example count, a time budget or
both, from a flag, the target or the default of 1000 examples. With both
limits set, the run stops at whichever it reaches first. Settled in
[#30][c30].

## Run seed

The seed of the `random.Random` that makes the buffers, set with `--seed` or
drawn from `os.urandom`. Settled in [#20][c20].

## Same outcome

The rule for agreement between the base side and the transformed side. Both
sides have the same outcome class, and either equal JSON values on `success` or
equal normalised messages once the location block is removed. Settled in
[#18][c18]. The block removed is the `Definition values` list of files and
values, which `permute` and `split-merge` reorder, as built in [#42][i42].

## Signature block

The part of the human report that describes one signature. Settled in
[#14][c14].

## Signature components

The named fields of a failure signature. The corpus stores them, and replay
matches on them. Settled in [#14][c14].

## Signature digest

The full sha256 over the signature scheme and the signature components. It
names the corpus entry files, and the signature id is a prefix of it.
Settled in [#20][c20].

## Signature id

The first 8 hex digits of the signature digest. It is a display handle only,
and the corpus shows the display id in its place. Settled in [#14][c14].

## Signature scheme

The version number of the signature rules, hashed into every signature id.
Settled in [#14][c14]. It is `4` since [#97][i97], which folds quoted
segments of option paths in messages and in the `option` component.

## Signature status

`new` or `known`, whether a signature found while exploring already had a
corpus entry. Settled in [#20][c20].

## Simplify pass

`MergeFuzzer.simplify`, which runs after the Hypothesis shrink pass on each
shrunk merge case. It removes empty modules and spare wrappers from the base
modules while the case still gives its signature, and draws nothing from
Hypothesis. Built in [#62][i62].

## Skipped option

A root option the schema export leaves out because reading its type
metadata aborted an evaluator or passed the export limits, or because its
entry differs between evaluators. Every evaluator exports, the skipped set is
the union over them, and each skipped option gets a coverage entry that
`--strict` refuses. It is `eval-error` with the error lines after an abort and
`export-mismatch` with the type ids of each group after a difference. Settled
in [#31][c31] and built in [#85][i85].

## Spare wrapper

One `mkIf true`, `mkOverride 100` or `mkMerge` of one element in a generated
module, which leaves the value as it was. The simplify pass removes them
outermost first. Built in [#62][i62].

## Store copy

The store path that coercing a path literal to a string produces, written
to the private store. Settled in [#24][c24].

## Store seed

The `nix copy` of a flake target's source and the locked inputs loading
resolved, from the caller's store into each private store before the first
evaluation. Settled in [#24][c24]. A `package` option seeds nothing, since
it draws store files, as built in [#83][i83].

## Store file

A value tree node for the store path of an empty file that the evaluation
writes with `builtins.toFile`, its string context discarded. It prints as
the expression and never as the literal path. A `package` option draws
`evalanche-package-a`, `-b` and `-c`. Built in [#83][i83].

## Store variables

`NIX_STORE_DIR`, `NIX_STATE_DIR`, `NIX_LOG_DIR`, `NIX_REMOTE` and
`NIX_DAEMON_SOCKET_PATH`, the only `NIX_*` variables an evaluation receives.
Settled in [#39][c39].

## Store-shaped path

A directory path followed by an entry name of 32 nix-base32 digits and `-`,
in any store directory. The normalised message replaces it with
`<store-path>`, after the target root. Settled in [#58][i58].

## Stub derivation

A `derivation` call that passes `package` checks and is never built. It varies
`name` and `outputs` and includes or omits `meta.mainProgram`, and with
`shellPath` set it also passes `shellPackage`. Settled in [#17][c17].

## Success value

The configuration of a successful evaluation walked by `success.nix` and
printed with `--json`, which `merge` compares between sides and
`differential` between evaluators. `_module` is
dropped, a function becomes `{ "__function": true }`, a derivation prints as
its `outPath` and a path as its text. The keys `__toString` and `outPath` of
an attrset that is not a derivation get the prefix `__evalanche:`. Settled in
[#18][c18], with the path and key rules from [#42][i42].

## Target

The attrset that describes one module evaluation to fuzz. Targets come from
the flake output `evalancheTargets.<name>`, from a target file, or from the
path shorthand. Settled in [#15][c15a].

## Target budget

The optional `budget` attribute of a target attrset,
`{ maxExamples ? null; timeBudget ? null; }`. Either budget flag replaces the
whole of it. Settled in [#30][c30].

## Target error

A target that cannot be read or that fails its baseline evaluation. It is
reported with exit code `2` and never as a failure signature. Settled in
[#15][c15a].

## Target file

A Nix file passed with `-f` that holds an attrset of targets by name. Settled
in [#15][c15a].

## Target frame

A trace frame whose canonical file lies under the target root and not under the
lib root. Settled in [#14][c14] and revised in [#40][c40].

## Target key

The corpus directory name of a target, a slug of its name and 8 hex digits of
sha256 over its canonical identity. Settled in [#20][c20].

## Target kind

The value of a target's `kind` attribute, which selects its fields and how it
is evaluated. The kinds are `"modules"` and `"configuration"`. Settled
in [#15][c15a] and [#15][c15b].

## Target root

The directory that report positions are relative to. It is the flake
`outPath`, the directory of the target file, or the common parent of shorthand
modules. Settled in [#14][c14].

## Time budget

The wall-clock bound set by `--time-budget` or `budget.timeBudget`, from the
end of the baseline to the report. It covers generation, shrinking and the Lix cross-check, and when
it expires each signature that is not fully shrunk reports its smallest example
so far. Settled in [#16][c16].

## Timeout confirmation

The single serial rerun of a `timeout` from generation at the same timeout. The
`timeout` is kept only if the rerun times out again. Settled in [#16][c16].

## Transformed side

The evaluation after the drawn merge relation, labelled `dropped`, `permuted`,
`split`, `unwrapped` or `pushed`. Settled in [#18][c18].

## Type hint

A hint keyed by a type `name` or a schema id. An id hint beats a `name` hint,
and a path hint beats both. Settled in [#19][c19].

## Type list

The checked-in classification of every `lib.types` name at the verified rev,
held in `LIB_TYPES`. Settled in [#23][c23].

## Unused expect

The report list of expect entries that matched no example in the run. The
JSON report records them as `hints.unusedExpect`. Built in [#43][i43].

## User override

A `--option NAME VALUE` given to `fuzz`, `replay` or `schema`. It applies after
the fixed settings on every evaluator of the run. Settled in [#39][c39].

## Value tree

The Python representation of a generated value, rendered to Nix text by a
single printer. Its nodes cover `null`, bool, int, float, string, path literal,
list, attrset, lambda and stub derivation. Settled in [#17][c17]. [#42][i42]
added `MkIf`, `MkMerge`, `MkOverride`, `MkOrder` and `Module`, and [#43][i43]
added `HintRef` and `NixText`. [#83][i83] added `StoreFile`.

## Verdict job

A job that passes only when its matrix succeeded, so that branch protection
can require the matrix by one name. Settled in [#53][c53].

## Verified rev

The nixpkgs rev recorded in the header of `src/evalanche/constraints.py` and
checked against `flake.lock`. Settled in [#23][c23].

## Winner

The first generated definition of a position, active and at the lowest
generated priority, which holds the drawn value. Built in [#42][i42].

## Wording key

The pair id of a normalised message that fullmatches either side of a wording
pair, or the normalised message itself. Settled in [#46][i46].

## Wording pair

An entry in `src/evalanche/wording.py` that pairs a CppNix and a Lix
normalised message with the same meaning. Settled in [#21][c21].
