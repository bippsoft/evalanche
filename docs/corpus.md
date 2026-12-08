# Corpus and replay

`fuzz` stores every failure signature it finds in a local corpus, and
`evalanche replay` evaluates the stored definitions against the current
target. The design was settled in #20, with the fixture directory from #24,
the option list from #39, the hint record from #19 and #43, and merge sides
from #42. It was built in #45.

## Location

The corpus is `.evalanche/` in the working directory. `--corpus DIR` moves it
and `--no-corpus` turns it off for one run, on `fuzz` and on `replay`. It is
local state and is not meant to be committed. Reproducers carry absolute
canonical paths, and stored definitions point into a fixture directory of the
corpus itself.

evalanche creates the directory on its first write only, together with
`.gitignore` holding `*`. A run that finds nothing leaves no directory.

```
.evalanche/
  .gitignore
  fixture/
  corpus/<target-key>/
    target.json
    .lock
    <digest>.json
    <digest>.nix
```

`<target-key>` is a slug of the target name followed by 8 hex digits of
sha256 over the canonical target identity, which `target.json` holds beside
the name.

| Source | Identity |
|---|---|
| flake | the ref as given, a local path made canonical, and the name, or `attrPath` for a dotted fragment |
| target file | the canonical file path and the name |
| path shorthand | the canonical module paths in the order given |

A `--select` selection adds `select`, the list of prefixes, to the identity
of any source, since stored definitions evaluate differently under another
selection. The `options` attribute of a configuration target is not part of
the identity. `--derived` and `--no-derived` add `derived`, the list of
derived paths, empty for `--no-derived` (#63). The `derived` attribute and
its default are not part of the identity. `--exclude` adds `exclude`, the
list of excluded paths, since excluded paths are neither generated nor
forced (#26), and the `exclude` attribute is not part of the identity. The
lib root is not part of the identity.

`<digest>` is the full sha256 that the signature id is cut from. File names
never change, except when replay moves an entry signed under an older
signature scheme, described under [Replay](#replay). The display id is computed when the corpus is read, as the
shortest prefix of 8 or more hex digits that is unique within the target
directory, so a collision lengthens the id and never renames a file.

## Fixture directory

Evaluations in `fuzz` use a temporary fixture under the run workdir. The
first corpus write creates `fixture/` with the same layout and content, and
every later write checks and rewrites it: each file gets its content again
and anything else is removed. `--corpus DIR` moves it with the corpus.

Stored definitions name the fixture only through `(/. + "<fixture>/...")`
literals and `"<fixture>/..."` strings, since no fixture store path is ever
generated. The writer replaces each run fixture root with `<fixture>` and
refuses a definition that still holds a run fixture root after the rewrite.
Replay and the stored `.nix` reproducers put the corpus `fixture/` in its
place.

With `--no-corpus`, a printed reproducer names the temporary fixture, and
its header has a `fixture` line saying that the directory is removed when
the run ends.

## Entry

`<digest>.json` holds these fields.

- `format` is `1`.
- `signatureScheme`, `digest` and `components`. The components are
  `property`, `relation`, `outcome`, `grouping`, `message`, `option`,
  `position`, `paths` and `type`, each `null` where the class has none.
- `foundBy`, the property whose cross-check found a `differential`
  signature, stored and not a component.
- `definitions`, a list with one `{ text, value }` object. `text` is the
  shrunk generated definitions as value-tree Nix text, and `value` is the
  exact JSON of the value tree, from which replay rebuilds the example with
  its near misses and `_file` indexes. A merge entry stores `sides` instead,
  a list of `{ side, definitions }` with base first, where each definition
  also carries its `file` index.
- `shrunk`, `false` for an example stored before its shrink finished.
- `target`, a copy of `target.json`.
- `options`, the user `--option` list.
- `hints`, with `files` (the canonical `--hints` paths), `noHints`,
  `sources`, `digest` and `python`.
- `first` and `last`, one observation record each.
- `count`, the number of runs that observed the signature.

An observation record holds `time` in UTC, `command` (`fuzz` or `replay`),
`seed` (`null` for `replay`), the `evalanche` version, `target` with `root`,
the canonical target root as in the JSON report, `lib` with `version`,
`source`, `rev`, `root` and `rootSource`, `host`, `ref` (the locked ref of a
flake target, else `null`), and `evaluators`. `evaluators` is a list with
one object per evaluator of the run, each with `name`, `kin`, `version`,
`outcome`, `message` and `position`. An evaluator the failure did not run
on has `null` there.

When a run observes an existing digest it updates `last` and counts the run
once in `count`. It replaces `definitions` or `sides` only when the new
example prints shorter, or prints as long and is shrunk where the stored one
is not, so the entry keeps the smallest example seen. `<digest>.nix` is
rendered from the stored definitions with the corpus fixture and written
again on every write.

The corpus stores no Hypothesis data. Each run uses an
`InMemoryExampleDatabase`, so `.hypothesis/` is never written.

## Fuzz and the corpus

`fuzz` runs the baseline, then replays every entry of its target, then
explores.

- Replay results form a `known failures` group in the human report, with
  the display id, result and signature of each entry, and the JSON report
  has a `corpus` array with `id`, `digest`, `target`, `result`, `detail`,
  `components`, `foundBy`, `movedFrom`, `new` and `retired`. With `--no-corpus` the
  array is `null`.
- `failing` and `changed` entries count toward exit `1`. A deliberate
  failure is silenced with an `expect` hint.
- `fixed` and `expected` entries are reported and left in place.
- Entries replay oldest `last` record first, so the entries a deadline cut
  in one run go first in the next.
- The time budget runs from the end of the baseline, so replay time counts
  against `--time-budget`, and replay stops at the deadline. Each entry not
  reached, or whose evaluations the deadline cut, is reported as
  `not-replayed` in the known-failures group and the `corpus` array and is
  left unchanged in the corpus. It does not count toward the exit code.
  Replayed entries do not count toward `--max-examples`.
- Exploring gets the time left after the replay, which may be none. The
  `corpus` header line gives the entries replayed and the time they took,
  and when no time was left the header has the line
  `explored    nothing, the corpus replay used the whole time budget`. The
  JSON report has `run.replaySeconds` and `run.explored`.
- Each signature found while exploring has a `status` of `new` or `known`,
  on a `status` line of its block after the `lix` line and in JSON
  `failures[]`. `known` means
  its digest had an entry before exploring started.
- A known signature whose entry replayed as `failing` is not shrunk again.
  Exploring counts the examples that reach it, and the block shows the
  stored example. A signature found with the digest of a `not-replayed`
  entry is `known` too and is not shrunk again. Its block shows the example
  that found it, and its entry is updated as for any known signature that
  fails. Since replay stops only at the deadline, which also ends
  exploring, this needs a deadline that falls inside an evaluation.
- Each block has a `repro` line with the path of `<digest>.nix`, and JSON
  `reproducer.file` holds the path. With `--no-corpus` the block prints the
  reproducer text in its place, and `reproducer.file` is `null`.

With `--no-corpus` the replay step is skipped and every status is `new`.

### Kept current while shrinking

The corpus is kept current while shrinking. The shrink pass stays one
Hypothesis pass over every signature, followed for `merge` by the pass in
[merge.md](merge.md) that removes spare structure, so the shrink results
are the same as without a corpus. Whenever shrinking finds a smaller
example for a signature, the entry is saved as provisional, with
`shrunk: false`, at most once a second per signature. A provisional save signs the example from the
primary evaluator's result, which the pass already has, and runs no other
evaluator and no cross-check. When the pass ends, each final entry is
saved with `shrunk: true`, the other evaluators' outcomes and the
cross-check. A save draws nothing from Hypothesis, so it changes neither
the shrink pass nor `without_local_constants`, which empties the local
constants pool around the pass. Replay builds each example from the stored
value tree without Hypothesis, so the pool does not reach it either.

A class without a message signs with the option paths the example defines,
so its digest can change as the example shrinks. A provisional entry that
this run created and that a later save of the same signature replaces with
another digest is removed, and when the pass ends every provisional entry
that no final signature has is removed.

A signature that was never shrunk, because the budget ran out or the run
was interrupted, is saved with its smallest example. A signature with a
provisional entry keeps that entry, so an interrupt loses at most the last
second of shrinking. A later `fuzz` or `replay` treats a provisional entry
that still fails like any other `failing` entry.

The stderr line `corpus: N provisional saves in S s` gives the count and the
time those saves took in one loop.

## Cost

One stored entry costs one evaluation per evaluator, or two per evaluator
for a merge entry. A stored `timeout` or `out-of-memory` entry runs to its
limit, so it costs up to the eval timeout on each evaluator. A corpus with
several such entries can use a short `--time-budget` before exploring
starts, and the entries the deadline cuts are not checked in that run.
`replay` takes no budget and checks the whole corpus.

## Replay

```
evalanche replay [ID ...]
```

- With no ID, every entry in the corpus is replayed, across all targets.
  Each entry loads its target from the stored identity.
- An `ID` is a prefix of a display id. A prefix that matches entries of more
  than one target is a usage error that lists the matches, and a prefix
  that matches nothing is a usage error.
- `--target TARGET`, with `-f FILE` as in `fuzz`, limits the replay to one
  target. `--target` repeats for path shorthand with several modules.
  `--select` picks the target's entries recorded with that selection, and
  without `--target` it is a usage error. `--exclude` does the same for
  exclusions.
- `--option` replaces the stored option list. `--hints` replaces the stored
  `--hints` files, and `--no-hints` drops the target's own hints. Without
  them the stored values apply. A moved hints file is a target error unless
  `--hints` is given.
- `--corpus`, `--nix-bin`, `--json`, `--jobs`, `--eval-timeout`, `--heap`,
  `--export-timeout` and `--export-heap` work as in `fuzz`. `--no-corpus` is a usage error, since replay
  reads the corpus.
- `--retire` deletes retired entries, described below.
- `--seed`, `--max-examples`, `--time-budget` and `--property` are usage
  errors, since nothing is generated.

Entries of one target that share their options and hint sources replay in
one group, which loads the target, reads the hints, seeds the private
stores and runs the baseline once.

A flake ref is resolved again from the ref as given, so replay tests the
current code. Each target section prints the stored locked ref, from the
newest `last` record, and the newly locked ref. A changed hint digest is
printed as well. Stored definitions evaluate with the corpus fixture in
place of `<fixture>`.

Each entry is evaluated by the fuzz loop of the property that found it, on
the primary evaluator and cross-checked on the others as in `fuzz`, then
classified with the current hints. The result is one of these.

- `failing`: a new signature has the stored digest, so its components are
  equal.
- `fixed`: the case gives no failure. The line names its class, `success`,
  `rejected`, `assertion-failed` or `coverage-gap`.
- `expected`: the case gives `expected-error` through an `expect` hint, or
  a `differential` case now matches a known divergence, which the line
  names.
- `changed`: the definitions now give a different failure signature. Both
  component sets are printed.
- `target-error`: the target fails to load, its hints fail to load, or its
  baseline fails. Every entry of that group gets this result, and the
  target error is printed once.

`not-replayed` occurs only in `fuzz`, since `replay` has no deadline.

An entry stored under an older `signatureScheme` has a digest that no new
signature can have, since the scheme is part of the digest. Replay compares
the stored components and `foundBy` with those of each new signature
instead. When they are equal, the result is `failing` and the entry moves
to the new digest under the target lock, keeping `first`, `count` and its
definitions. Its `.json` and `.nix` files under the old digest are removed,
and when the new digest already has an entry, the observation merges into
that entry as for `changed`. The human line ends with
`re-signed from <old id>`, and the `corpus` array has `movedFrom` with the
old digest, else `null`. An entry whose normalised text changed with the
scheme comes out `changed` once, and `replay --retire` clears the old entry.

An entry with `foundBy` set is a cross-check signature. It compares against
the new cross-check signature, and when the evaluators now agree on a bug
candidate the new signature is the ordinary one of that class, so the
result is `changed`.

The exit code is `0` when every entry is `fixed` or `expected`, `1` when any
entry is `failing` or `changed`, and `2` for a usage error or any
`target-error`. `replay` does not use `3`.

A plain `replay` updates `last` and `count` on `failing` entries and deletes
nothing. A `changed` result records the new signature as an entry built from
the same definitions, with `first.command` set to `replay`, or merges it into
an existing entry with that digest. Replay does not shrink it. The old entry
stays and reports `changed`, and the report names the new id beside it.

`replay --json` prints one document with `format`, `evalanche`, `command`,
`corpus`, `targets` and `exit`. Each target has `key`, `name`, `options`,
`ref` with `stored` and `now`, `hints` with the stored and current digest,
`error`, and `entries` in the shape of the fuzz report's `corpus` array.

## Retiring entries

A user confirms a fix by running `replay` and then `replay --retire`.
`--retire` deletes the `.json` and `.nix` files of every entry whose result
is `fixed`, `expected` or `changed`, and prints each retired id. Deleting
the files by hand is also valid. `fuzz` never deletes an entry, apart from
the provisional entries of its own run described above.

## Concurrency

Every write takes an `fcntl.flock` on `corpus/<target-key>/.lock`, reads the
entry, merges into it, writes a temporary file in the same directory and
renames it into place. The `.nix` file is written the same way under the same
lock, and `--retire` takes the lock to delete. Readers take no lock, since a
rename is atomic. `flock` is advisory and not reliable on NFS, so two runs
writing one corpus over NFS can lose an update.

## Seeds

A seed fixes the findings only with the same corpus state or `--no-corpus`,
besides the conditions in [fuzzing.md](fuzzing.md), because a known signature
is not shrunk again. A run that reproduces exactly is
`fuzz --seed N --max-examples M --no-corpus`.
