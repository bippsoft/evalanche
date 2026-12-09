# Fuzzing

`evalanche fuzz TARGET` runs the `valid-input` property against one target.
The property holds when every generated configuration that passes its option
types evaluates without a bug-candidate outcome. `--property merge` runs the
`merge` property with the same loop, which [docs/merge.md](merge.md)
describes, and `--property differential` runs the `differential` property,
which [docs/differential.md](differential.md) describes. The decisions come from #9
for the loop, #14 for signatures and the report, #16 for outcome classes and
limits, #39 for `--option`, #20 for the seed and #30 for the run budget and
the job count. The code is split across these modules.

- **`src/evalanche/fuzz.py`**: the loop, the derived limits and the rejection
  counts.
- **`src/evalanche/signature.py`**: message normalisation, target frames,
  placeholder paths and signature ids.
- **`src/evalanche/reproducer.py`**: the reproducer file.
- **`src/evalanche/report.py`**: the human report and the JSON report.
- **`src/evalanche/merge.py`**: the `merge` property, a subclass of the loop
  with its own strategy, evaluation of two sides and signatures.
- **`src/evalanche/budget.py`**: the run budget, the memory readers and the
  default job count.
- **`src/evalanche/differential.py`** and **`src/evalanche/comparison.py`**:
  the `differential` property and the comparison core that the cross-check
  shares.

## Run

A run has four stages.

1. The target loads, the private stores are seeded, and the baseline
   evaluates the target with no generated definitions under both evaluators,
   with 60 s and no heap cap. Any class
   other than `success` is a target error with exit 2. When the target
   declares `options.assertions`, the evaluation checks them with
   `lib.asserts.checkAssertWarn`, so a failed assertion also fails the
   baseline. Every evaluation forces the forced value of `force.nix`, which
   replaces each derivation with its `outPath` and keeps only the option
   selection when there is one, as [configuration.md](configuration.md)
   describes.
2. The schema is exported, the coverage list is printed, and `--strict`
   stops here with exit 3 when the list has an entry.
3. Generated modules are evaluated under CppNix until the run budget stops
   generation. Each signature is then shrunk.
4. Each shrunk example runs once under Lix, and the report is printed.

## Budget and jobs

The run budget is a maximum example count, a time budget or both, and it
comes from the first of three sources, following #30.

1. **Flag**: `--max-examples`, `--time-budget` or both. Either flag replaces
   the whole target budget.
2. **Target**: the target's `budget = { maxExamples ? null; timeBudget ? null; }`.
3. **Default**: 1000 examples.

With both limits set, the run stops at whichever it reaches first. Path
shorthand has no attrset, so it takes the flags or the default. A `budget`
that is not an attrset, has another key, sets neither key, sets a value of
zero or below, or sets a `maxExamples` that is not an integer or a
`timeBudget` that is not a number is a target error with exit 2. The time
budget is wall clock from the end of the baseline, so the schema export,
generation, shrinking and the Lix cross-check all count toward it.

Without `--jobs` the job count is computed after the baseline, once the heap
cap is derived.

    max(1, min(CPU count, floor(0.6 * available memory / heap cap)))

With `--heap none`, or when available memory cannot be read, it is the CPU
count. Available memory on Linux is `MemAvailable` from `/proc/meminfo`,
lowered to `memory.max` minus `memory.current` of the process's own cgroup v2
when that is smaller. On darwin it is the free, inactive and speculative
pages from `vm_stat` times the page size. The reason is the job limit reason,
which is `flag`, `cpu`, `memory`, `heap-none` or `memory-unknown`.
`src/evalanche/budget.py` holds the budget rule, the memory readers and the
job count.

The reference figures below are examples per second at `--jobs` 1, 2 and 4,
measured on a 12-core aarch64-darwin host with the pinned evaluators by
`tests/seed_catalogue.py` at each row's seed and `--max-examples`. They
include shrinking and the Lix cross-check, and they are not checked, since
they depend on the hardware.

| Row | 1 | 2 | 4 |
|---|---|---|---|
| `valid-input`, clean | 27 | 48 | 77 |
| `head-empty-list` | 52 | 75 | 118 |
| `target-rejection` | 42 | 62 | 100 |
| `stack-overflow` | 29 | 31 | 31 |
| `output-limit` | 24 | 25 | 25 |
| `permute-reads-definitions` | 12 | 21 | 30 |
| `split-merge-order` | 12 | 21 | 30 |
| `merge/permute`, clean | 12 | 22 | 33 |
| `differential`, clean | 15 | 28 | 43 |
| `wording` | 25 | 45 | 83 |

A `stack-overflow` or `output-limit` example runs until the evaluator stops
it, so those rows gain little from more jobs. A `merge` case costs two
evaluations, so the merge rows run at about half the `valid-input` rate. A
`differential` case costs one evaluation per evaluator, with the success
walker and `--json`, so it runs at about the merge rate.

## Private stores

Generated definitions copy fixture paths into the store, and reading a copy
back fails in a read-only store that does not already hold it. `fuzz`
therefore evaluates in private stores, following #24. The run workdir holds
one store root for each evaluator, and the baseline, the fuzz loop, the
shrink pass and the Lix cross-check all evaluate with
`--read-write-mode --store local?root=DIR` in the store of their evaluator.
CppNix and Lix never share a store database. The workdir and the stores are
removed when the command ends. `schema`, hint reading and target loading
keep the caller's store.

A private store reads the host `/nix/store` as a filesystem, so the pinned
lib imports. It does not hold the sources that loading fetched. Before the
baseline, loading's store paths are copied into each private store with
`nix copy --no-check-sigs` under the caller configuration, both at once. For
a flake target they are the store copy of the flake and every locked input
that `nix flake archive --dry-run` names and the caller's store holds. An
input that loading did not read stays out, so the evaluation fetches it
under configuration isolation and fails as before when it needs credentials.
Path shorthand and target files seed nothing. A `package` option draws
store files that the evaluation writes itself, as
[generation.md](generation.md) describes, so it seeds nothing either. The
progress line `store seed:` gives the number of paths and the time each copy
took.

Both evaluators name the paths of a private store under the store directory
of `NIX_STORE_DIR`, or `/nix/store`, and write them under `DIR/nix/store`.
Lix 2.95.4 reports positions in files it read from the store at that
location, and CppNix 2.36.0 under the store directory. The harness rewrites
the first form to the second in the error line, its trace and the plain
stderr, so that positions in a flake source match on both.

## Loop

Hypothesis stops generating soon after its first failure, so the loop does
not use the `@given` engine for exploration. It draws random 8192-byte
buffers from a `random.Random` seeded with the run seed and passes each to
`fuzz_one_input`. Each buffer is drawn once without evaluating, the drawn
candidates are evaluated `--jobs` at a time, and results are consumed in
buffer order. A buffer whose candidate is a bug candidate goes through
`fuzz_one_input` once more, and this time the test body raises, so
Hypothesis saves the choice sequence in the in-memory example database.
`.hypothesis/` is never written.

A second call of the same test with `Phase.reuse` and `Phase.shrink` replays
the saved failures and shrinks one example per signature. Hypothesis groups
failures by exception class and raise site, so each signature gets one
exception class, created once, and every class is raised from the same line
outside any `except`. Shrinking runs one evaluation at a time. Classes with
a message shrink on the full signature, and classes without one shrink on
the class alone.

Every result is cached by its generated text. A case that Hypothesis replays
never runs twice, and a replay always fails the same way. The shrink pass
takes its random generator from the run seed too, so the same seed with
`--max-examples`, no `--time-budget`, and the same corpus state or
`--no-corpus` gives the same signatures and the same shrunk examples.
`--seed N` sets the seed, and without it the seed comes from `os.urandom`.
The report prints it either way.

Each generated file is `target: { ... }: { _file = ...; config = ...; }`, and
the evaluation applies it to the normalised target, so generated text is
evaluated where `target` is bound. The file paths are passed to `classify`
as `generated_sources`.

When the target declares `options.assertions`, the generator draws no value
for `assertions` and `warnings`, since they are the inputs of the check and
random values there would only test `checkAssertWarn`.

## Hypothesis internals

The loop relies on three private parts of Hypothesis 6.168.1. The code is in
`src/evalanche/hypothesis_internals.py`, and each part has a test in
`tests/test_fuzz.py` that fails by name when an update moves it.

- **`_hypothesis_internal_use_seed`**: `Fuzzer.execute` sets it on the
  shrink test, since `@seed` and `derandomize` both drop the example
  database the loop filled. `get_random_for_wrapped_test` reads it before
  anything else. The guard test checks that it still does and that a seed
  set there repeats its draws.
- **`providers._get_local_constants`**: while shrinking, `HypothesisProvider`
  sometimes draws a literal from the modules that Hypothesis counts as
  local, meaning neither in `site-packages` nor in the standard library.
  Which modules count depends on the installation. An editable checkout is
  local, the package is not, and in a nixpkgs `python3.withPackages`
  environment the standard library is local as well. The same seed then
  shrank `permute-reads-definitions` to different definitions in the dev
  shell and in the flake check. `without_local_constants`
  replaces the function with an empty pool and clears
  `providers.CONSTANTS_CACHE` for the shrink pass, and restores both after.
  The guard tests check the function, the cache and the provider property
  that reads them, and that importing a local module with a new literal
  leaves the draws inside the helper unchanged.
- **`BytestringProvider.draw_integer`**: `fuzz_one_input` draws every
  choice through it, and in 6.168.1 it never adds `min_value` to the drawn
  bits. No bounded draw is then below 0, `integers(5, 10)` draws only 5 to
  7, and a range below 0 overruns every buffer (#51). Upstream fixed it in
  6.170.0, commit `7219a20cac`. `fixed_integer_draws` puts the 6.170.0 body
  in place for the exploration, and only while a draw of one zero byte for
  `[-3, 20]` gives 0 instead of -3. On 6.170.0 or later the installed method
  stays, and `test_the_guard_detects_the_missing_min_value_offset` fails as
  the reminder to remove the override. The other guard tests check the
  method's signature and that the fixed draw reaches all of `[5, 10]` and
  `[-10, -1]`.

## Limits

The fuzzing timeout is the larger of 10 s and 10 times the slower baseline.
The heap cap is the larger of `256M` and twice the larger baseline peak RSS,
rounded up to 64 MiB. `--eval-timeout SECONDS` and `--heap SIZE` replace the
derived values, and `--heap none` drops the cap. The Lix cross-check uses the
same limits.

A `timeout` from a parallel batch is rerun once alone at the same timeout and
kept only when it times out again. Otherwise the rerun's result stands.
Shrinking runs alone and needs no rerun.

When the budget is nearly spent, the next evaluation gets the remaining time
as its timeout. If that shortened evaluation times out it is discarded and
the run stops generating. A signature whose shrinking was cut short reports
its smallest example so far and is marked `not fully shrunk`.

## Outcomes in the loop

`success`, `rejected`, `assertion-failed`, `coverage-gap` and
`expected-error` are expected and never form a signature. `classify` assigns
`expected-error` when an `expect` hint entry matches an error that would
otherwise be `eval-error`, and the loop treats it like `rejected`.
`docs/hints.md` describes the entries. Every other class forms a
signature, except `internal-error`.

`internal-error` stops the run with exit 2 and prints the generated module
that caused it. A stderr line over the 64 MiB line limit comes from the
target, through `builtins.trace` or a warning, so the message names the
limit. An unknown generated option, a parse error in generated text and an
interrupt blame the generated module. `interrupted by the user` counts as an
interrupt only when the innermost trace frame is not a `throw` from Nix
code, which CppNix 2.36.0 prints as `while calling the 'throw' builtin` and
Lix 2.95.4 as `caused by explicit throw`. A target that throws that text
gets an `eval-error`.

The coverage paths passed to `classify` are the entries whose consequence is
`no default, configs reading it fail`. The option in the error is turned into
placeholder form with the schema before it is compared.

A `high-rejection` entry is added after the run for each declared path that
more than `--rejection-threshold` percent of the candidates defining it got
refused, once 20 candidates defined it. The default is 10 percent. The refused
path is the one named in the type-check, read-only, conflict or `uniq`
message. Each failed assertion message gets an entry with the path
`assertions` in the same way, counted against the candidates that reached the
check. With `--strict`, a `high-rejection` entry makes the run exit 3 at the
end unless a failure was found, which exits 1.

## Invalid mode

`--invalid` turns on invalid mode from #17 for `valid-input` at rate 0.05,
and `--invalid-rate RATE` turns it on at any rate from 0 to 1. Each value
slot draws a near miss at that rate, and without either flag the rate is 0.
`--invalid` takes no value, and giving both flags is a usage error with exit
`2`. Only `valid-input` draws near misses. `fuzz.invalid_rate`
gives 0 for any other property, so the `merge` loop draws at rate 0 as #18
decided.

A slot is a position the module system checks on its own, which is an
option, a list or attrset element, a freeform value or an `attrTag` tag
value. `docs/generation.md` lists the near misses. The drawn value is
wrapped in a `NearMiss` node that prints as its value, and
`Placeholders.marks` finds every near miss of a candidate with its option
path in placeholder form, its concrete path and its type.

The outcome classes do not change. A rejection whose option leads to a near
miss, or that a near miss leads to, is the expected outcome. Both paths are
cut at the first list element first, since a `listOf` location names the
definition and not the index. Such a rejection is counted as refused at a
near miss and is left out of the rejection rate of its path, so invalid mode
does not raise `high-rejection` entries. A rejection elsewhere in a
candidate with a near miss counts as it does outside invalid mode.

A candidate with a near miss whose class is `success` is the property
verdict `invalid-accepted` from #16. It signs with property `valid-input`,
outcome `invalid-accepted`, the message `invalid value accepted`, the
option path of the first near miss in path order and its type, which is the
type `description`, or the `name` when the description is null. The verdict
shrinks and cross-checks like a bug candidate, and shrinking moves every
other slot back to its valid value. An `eval-error` from target code that
read an accepted near miss stays an `eval-error`.

The block of an `invalid-accepted` signature shows `type` and `value` in
place of `at`. The header gains an `invalid` line with the rate, the
candidates with a near miss and the rejections at one. In `--json`,
`run.invalid` holds `rate`, `candidates` and `refused`, every
`signature` gains `type`, and each failure gains `nearMiss` with the
concrete `path` and the Nix `value`, or `null`.

The reproducer forces the configuration with `builtins.deepSeq` and then
throws `invalid value accepted: <path> = <value> passed `<type>'`, so it
exits 1 while the type accepts the value. Once the check refuses it, the
reproducer fails with the rejection instead.

## Signatures

A class with a message signs with the normalised CppNix message, the option
from the innermost `while evaluating the option` frame in placeholder form,
and the innermost target frame as `file:line`. `timeout`, `out-of-memory`,
`output-limit`, `crash`, and `stack-overflow` without an error line sign with
the sorted declared option paths that the shrunk example defines.

Normalisation strips colour codes and OSC 8 hyperlinks, which Lix 2.95.4 puts
around attribute names in printed values and which carry the host name. It
then replaces the fixture directory with `<fixture>`, the target root with
`<root>`, store paths with `<store-path>`, quoted tokens with `<name>`, and
numbers with `<float>` and `<int>`. The target root appears where a type
check lists a definition from a target file, so without it the signature
would change with the checkout location. The target root goes before store
paths, so a file of a target inside a store reads `<root>/...` as well, and
two target files stay apart. A store path is any path whose entry name is
32 nix-base32 digits and `-`, in any store directory, so a run with another
`NIX_STORE_DIR` signs the same way (#58). A quoted builtin name such as
`'builtins.head'` and a code span such as a type in `` `signed integer' ``
stay as they are.

In a code span that holds an option path, every quoted segment becomes
`<name>`, and a list element such as `"[definition 1-entry 2]"` becomes
`*` (#97). The `option` component does the same for each key that the
schema walk leaves concrete, which is a key outside every declared option
or below a type without options, while a declared option name stays. A
generated attribute name that reaches an option path outside the selection
then gives one signature for every name, and a derived name such as
`acme-<name>` folds because the whole segment is replaced. A segment holding
`'` stays inside its code span. `showOption` prints a name bare when it is
a Nix identifier and not a keyword, so a generated key such as `abc` stays
concrete and still gives a signature of its own.

A target frame is a frame whose canonical file lies under the target root
and not under the lib root. The target root is the flake directory in the
store, the directory of a target file, or the common parent of shorthand
modules. The lib root is the canonical `lib` directory of the lib in use.
Loading reads it as the directory of
`builtins.unsafeGetAttrPos "evalModules" lib.modules` for the pinned lib,
`inputs.nixpkgs.lib` and a target `lib` alike, so a copy of `lib` under the
target root is not target code. Frames are never classified by file names
such as `lib/modules.nix`, since other projects have files of that name.

A target may declare the lib root with `libRoot`, a path that wins over
detection. It is read with `toString`, so a flake's `./nixpkgs/lib` stays
inside the flake's store copy. A `libRoot` that is not a path, a `libRoot`
without `lib`, and a path that does not exist or is not a directory are
target errors. A lib without `lib.modules` and no `libRoot` has no lib root,
and every frame under the target root counts.

The id is the first 8 hex digits of sha256 over the scheme version and the
components, each written `name=value` and joined by NUL bytes. The scheme is
`4` since #97, which folds quoted segments of option paths. Scheme `3` came
with #58, which replaces the target root before store paths and finds
store paths in any store directory. Scheme `2` came with the lib root rule
of #40, which moved positions for targets with a copy of `lib` under the
root.

A derived mismatch of #63, where the configuration values agree and a
derived path differs, signs with `derived` and `derivation` in place of
`option`, as [configuration.md](configuration.md#comparison) describes.
Neither component appears on any other signature, so adding them changed
no id. A corpus entry stores them only when they
are set, so an entry stored before #63 still compares equal on a scheme
migration.

When Lix gives a different class for a shrunk example, the cross-check
records a `differential` signature with `foundBy` set to `valid-input`. It
compares classes alone through the core of the `differential` property, so
the signature has the class of each group, the grouping `cppnix | lix` and
the CppNix components, as [docs/differential.md](differential.md) describes.
A resource class on either side records nothing, and a case that a known
divergence matches is counted under `known divergences` instead.

## Report

The human report goes to stdout after the run, and progress goes to stderr.
The header names the target, root, lib, evaluators, host, properties,
`--option` overrides, limits, the budget, the jobs, the run, the seed and
the corpus directory, or `off` with `--no-corpus`.
The budget line names its source, as in `budget      300 examples or 2m (target)`,
and the jobs line names the reason, as in
`jobs        4 (memory: 8.0 GiB available, heap cap 1 GiB)` or
`jobs        12 (cpu)`. The `run` line names the limit that stopped
generation, such as `--max-examples 50`, `budget.timeBudget 2m` or
`the default of 1000 examples`. The `lib` line ends with
`root <path>`, relative to the target root when the lib root lies under it,
or `root unknown`. The JSON report has the same in `lib.root`, absolute or
`null`, and `lib.rootSource`, which is `detected`, `declared` or `null`. The coverage list follows,
then one block per signature in order of first appearance, with cross-check
signatures last. The `lix` line of a block reads `same` when Lix gives the
same class and a message that agrees under the wording table of
[docs/differential.md](differential.md), shows the Lix message when only
the wording differs, and names the differential signature or the known
divergence when the class differs. The count line ends with `, N cases matched known
divergences` when a case matched one, and a `known divergences` section
after the blocks gives each id with its case count and the property that
found it. The JSON report has the same in `divergences`.

With a corpus, each block ends with a `repro` line naming the stored
reproducer, as [corpus.md](corpus.md) describes. With `--no-corpus`, each
block prints its reproducer text in place of the `repro` path, indented by
five spaces. The text can be pasted into a file as it is. `--json` prints one document with `format: 1`, which follows #14
and adds `options`, `limits`, `run.seed`, `run.outcomes`, `run.budget`,
`run.jobs` and `shrunk` on each failure. `run.budget` holds `maxExamples`,
`timeBudget` and `source`, and `run.jobs` holds `count` and `limitedBy`. `reproducer.file` is the stored
reproducer path, or `null` with `--no-corpus`.

`run.outcomes` maps each evaluator to the number of results of each outcome
class, for example `{"cppnix": {"success": 187, "expected-error": 13},
"lix": {}}`. CppNix counts every example of the run, and Lix counts the
cross-check evaluations of the shrunk examples. Under `differential` every
evaluator counts every example. Classes with no result are
left out. Progress on stderr names the example at which each signature first
appeared.

## Reproducers

A reproducer binds `target`, binds the generated modules with their `_file`
names, and evaluates the configuration without `_module`, with
`checkAssertWarn` when the target declares assertions. It inlines
`force.nix` as `forcing` and returns the forced value, cut to the selection
when there is one. A target with derived paths returns `{ value; derived; }`
with `value` forced first, and the header of a derived mismatch gains a
`derivation` line, as [configuration.md](configuration.md#reproducers)
describes. The `run` line is the
isolated command from #39 with the nine fixed settings and the user
overrides, and the `plain` line reads the host configuration. The `run`
line evaluates in a new private store,
`--read-write-mode --store "local?root=$(realpath "$(mktemp -d)")"`, so a
generated path reads back as it did in the run. Nix refuses a store root
below a symlink, and `mktemp -d` gives one under `/var` on macOS, hence the
`realpath`. The `store` header line notes that the empty store downloads
the pinned lib and any flake inputs once.

The `run` line sets `GC_MAXIMUM_HEAP_SIZE` to the heap cap the run used, and
leaves it out when the run had no cap. The `limits` header line records the
timeout, the output limit and the heap of the run. The timeout and the
output limit have no portable form on a command line, so the `expected` line
names the one that applies, such as `timeout after 10 s` or `output-limit at
256 MiB`. The `plain` line carries no limit.

- **Path shorthand**: the module paths, with the pinned lib fetched by
  `builtins.fetchTarball` from the pinned rev and its NAR hash. The `plain`
  line downloads nothing when the host store already holds that source, and
  the `run` line downloads it into its new store.
- **Target file**: `(import /abs/targets.nix).<name>`, with the pinned lib
  as fallback when the target sets no `lib`.
- **Configuration target**: the configuration extended with the probe module
  and the generated modules, with `checkAssertWarn` taken from the probe.
- **Flake target**: `(builtins.getFlake "<ref>").evalancheTargets.<name>`,
  or the attribute path of a dotted fragment. A
  local ref is the absolute canonical path. A remote ref is the locked
  original ref, such as `github:owner/repo/<rev>?narHash=...`, which the
  report also prints on its `ref` line and as `target.ref`.

Loading locks a remote ref with `nix flake metadata` under the caller
configuration and reads the flake from the locked ref. The locked `url`
carries the rev, and the NAR hash is added when the evaluator leaves it out,
which CppNix 2.36.0 does for `git` inputs and Lix 2.95.4 for `github` inputs.
CppNix 2.36.0 gives a remote flake it has not fetched before a store path
without writing it to the store, so loading runs `nix flake prefetch` on the
locked ref. Evaluations still read the `path:` ref of the store copy.

Loading also reads the `store` setting of the caller configuration with the
pinned CppNix client, and the schema export and hint reading get it as
`--store` unless it is `auto`. CppNix 2.36.0 prints `local?root=X` back as `local://?root=X` and a
bare path as `local:///path`, and Lix 2.95.4 opens neither, so loading turns
both back into the forms that it opens.

## Checks

Three checks run the fuzz loop, each with a private store.
`checks.<system>.fuzz` runs `tests/test_fuzz.py`, `tests/test_merge.py` and
`tests/test_corpus.py`. `checks.<system>.catalogue` runs
`tests/test_catalogue.py`, which holds every catalogue row except the merge
rows and the tests of the table itself. `checks.<system>.catalogue-merge`
runs `tests/test_catalogue_merge.py`, which holds the rows whose
`--property` is `merge` or one of its relations. The split keeps each check
within the fuzz check budget on every platform (#96). `tests/reproduce.py`
runs each `run` line under `/bin/sh` as pasted, except that the new store is
one store for each evaluator. Once per session, each evaluator adds the
pinned nixpkgs source from the host store to its own store under the name
`source`, which is the path `fetchTarball` looks for, so the reproducers run
offline in the sandbox. The evaluators add it in parallel, and the checks
keep no copy in their own store (#108).

The `Build` workflow runs the three checks as their own jobs on each
platform, in parallel. Each job times its build step against the budget
for its platform, writes the time and the budget to the job summary, and
adds a warning when the check is over budget. The step timeout is twice
the budget, so only a hang fails the job.

`tests/test_fuzz.py` covers the report around the signatures: the reproducer
header, `--option`, the same seed giving the same signatures, a clean run
under `--time-budget`, a failing assertion in the baseline, and a baseline
warning that `--option abort-on-warn true` turns into an error.

`checks.<system>.divergences` runs `tests/test_wording.py` and
`tests/test_divergences.py`. They check each wording pair with its measured
messages, the ids of `divergences.nix` against the sections of
`docs/divergences.md`, the matcher and the grouping, and they run every
divergence probe under both pinned evaluators with `--store dummy://`. One
test adds Lix 2.96.0 from `lixPackageSets.lix_2_96` as a third evaluator.

`checks.<system>.invalid` runs `tests/test_invalid.py` with a private store
in the same way. `tests/fixtures/invalid/loose.nix` has a hand-written
`port` type whose check lets 65536 through and a string type whose check
lets `null` through, and the test expects both `invalid-accepted`
signatures and runs their reproducers. `strict.nix` uses standard types
only, and every near miss it draws must be refused. `targets.nix` holds a
`range` hint narrower than its type and Python hints that draw from
`ctx.invalid`.

A remote flake target is tested with a `git+file` repository that the test
commits from `tests/fixtures/fuzz/remote-flake`. It is locked by rev and NAR
hash like a `github:` ref and needs no network. A second test reads a flake
on GitHub at a fixed rev and runs only with `EVALANCHE_NETWORK=1`, since the
sandbox has no network.

## Fixture catalogue

The catalogue follows #29. Planted modules live in
`tests/fixtures/fuzz/planted/` and clean modules in
`tests/fixtures/fuzz/clean/`. The cases that carry hints are targets in
`planted/targets.nix`, with the Python hint in `planted/hints.py`.

`tests/catalogue.py` holds one row per case, and `tests/test_catalogue.py`
and `tests/test_catalogue_merge.py` run every row at its fixed seed from the
JSON report.

- **Planted row**: exit 1 and exactly the listed signatures, each with its
  exact components and id, its shrunk definitions, and the exit code of its
  reproducer on each evaluator. A reproducer that the row expects to time out
  runs with the evaluation timeout and is recorded as `timeout`. Every
  other reproducer runs with a timeout of 120 s, and one that reaches it
  fails with its elapsed time and the timeout (#107).
- **Clean row**: exit 0, no signature, the exact coverage list, and the
  listed classes in `run.outcomes`. Clean rows run 200 examples.
- **Stopping row**: exit 2 with the listed text on stderr.
- **Every row**: the CppNix counts add up to the examples, no result is
  `internal-error`, and the hint records match.

One planted row per class also checks its block in the human report. A
hints case runs as it is and with `--no-hints`, at the same seed.

The `valid-input` rows are `head-empty-list`, `int-overflow`,
`target-rejection`, `missing-attr`, `timeout`, `stack-overflow`,
`out-of-memory`, `output-limit`, `differs`, `interrupt-throw`,
`nixpkgs-module` and `internal-error`. The clean rows are `valid-input`, `coverage-gap` and
`assertion`. The hints rows are `hint-reaches-bug`, `expect-silences`,
`unused-expect` and `python-pair`. The merge rows are
`permute-reads-definitions`, `drop-losers-keep-losers`, `unwrap-if-leak-if`,
`split-merge-order`, `push-down-prio`, and `merge/<relation>` for each of the
five relations, and `docs/merge.md` lists them with their lib patches. The
differential rows are `listed-divergence`, `unlisted-divergence`, `wording`
and `differential`, and `docs/differential.md` lists them. A matched row
exits 0 with no signature and lists the known divergences it must report.

Each row that finds something stores `first_find`, the worst first-find
count over seeds 1 to 20, and `max_examples`, 4 times that count kept
between 50 and 500. The first-find limit holds every planted row to a worst
count of 250, a quarter of the default run length. `tests/seed_catalogue.py`
measures both and exits 1 when a row differs or a worst count is above the
limit. It also prints examples per second at `--jobs` 1, 2 and 4. A
repeated candidate costs no evaluation, so rows whose candidates repeat read
faster than the evaluator. The script is not part of `nix flake check`.

    nix develop -c python3 tests/seed_catalogue.py [CASE ...]

`nixpkgs-module` fuzzes `nixos/modules/testing/service-runner.nix` of the
pinned nixpkgs as path shorthand, so its root lies inside the nixpkgs tree
and outside the lib root. A `systemd.services` entry makes the module read
`pkgs`, which shorthand does not provide. The signature is at
`service-runner.nix:9`, and the frames in `lib/modules.nix` are left out.

The `out-of-memory` reproducer runs under the heap cap from its `run` line,
so CppNix aborts with SIGABRT and Lix exits 1. The output limit and the
timeout stay in the header only, so the `output-limit` reproducer exits 0
on both evaluators and the `timeout` one runs past the timeout. The rows
record these codes, with a signal as minus its number.
