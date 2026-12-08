# Value generation

The generator reads a schema exported by `src/evalanche/schema.nix` and draws
generated modules for the target. The rules come from #17, the built-in table
from #23, and the code is split across four modules.

- **`src/evalanche/values.py`**: the value tree and its single printer.
- **`src/evalanche/strategies.py`**: the classification of type nodes, the
  finite-value analysis and the Hypothesis strategies.
- **`src/evalanche/coverage.py`**: the coverage list and `--strict`.
- **`src/evalanche/fixture.py`**: the fixture directory, whose files all hold `"file"\n`.

## Value tree and printer

A generated value is a tree of `Null`, `Bool`, `Int`, `Float`, `Str`,
`PathLiteral`, `List`, `Attrs`, `Lambda`, `StubDerivation`, `StoreFile`,
`HintRef` and `NixText` nodes, the wrappers `MkIf`, `MkMerge`, `MkOverride` and `MkOrder`,
and `NearMiss`, and
`to_nix` renders it as Nix text. Values never travel as JSON, since JSON has no
path, function or derivation. The same text appears in a fuzzing run and in a
reproducer, so it has to be readable as well as exact.

- **Integers** that are negative print in parentheses, and the minimum int
  prints as `(-9223372036854775807 - 1)` since `-9223372036854775808`
  overflows before the negation.
- **Floats** print with `repr`, and a `.0` is added to a mantissa that has no
  dot, because Nix reads `1e+16` as an error and `1.0e+16` as a float.
- **Strings** escape `\`, `"`, `${`, newline, tab and carriage return. Both
  evaluators read a raw carriage return in a string literal as a newline, so
  it must be escaped. Every other character is written as it is.
- **Attrsets** print each non-attrset value with its full dotted path, as in
  `services.greeter.enable = true;`. An empty attrset stays a leaf, so a dotted
  path never shares a prefix with a `name = { ... };` binding. Names that are
  not identifiers, and the keywords, are quoted.
- **Path literals** print as `(/. + "<path>")`, which survives spaces.
- **Store files** print as
  `(builtins.unsafeDiscardStringContext (builtins.toFile "<name>" ""))`, the
  store path of an empty file that the evaluation writes itself. The text
  never holds the literal store path, since that depends on the store
  directory.
- **Hint references** print as an index into their hint set, such as
  `target.hints.options."services.greeter.package".value`, with a list index
  written as `builtins.elemAt`. A reference into a `--hints` file starts from
  an `import` of the file's canonical path.
- **Nix text** from a `{ nix = "<text>"; }` hint value prints verbatim in
  parentheses.
- **Wrappers** print as `lib.mkIf`, `lib.mkMerge [ ... ]`, `lib.mkOverride`
  and `lib.mkOrder`. A priority or order with a name in lib prints by that
  name, which is `lib.mkVMOverride`, `lib.mkForce`,
  `lib.mkImageMediaOverride`, `lib.mkDefault`, `lib.mkOptionDefault`,
  `lib.mkBefore` and `lib.mkAfter`. A drawn `mkOverride 100` or
  `mkOrder 1000` prints in full, apart from a definition without the
  wrapper. `docs/merge.md` describes how the `merge` property draws them.

A generated module is
`{ ... }: { _file = "<evalanche-generated-N>"; config = { ... }; }`, a function
of its module arguments. When a value holds Nix text the module is written
`{ config, lib, pkgs, ... }:` so that the text can read them, and a module
with a wrapper is written `{ lib, ... }:`. A `Module` node pairs the
definitions of one module with the index of its `_file`, which modules split
by `merge.split-merge` share. Module
arguments are passed lazily, so a target without `pkgs` fails only when the
text uses it. Putting the definitions under `config` keeps an option named
`imports` or `options` an option. A generated file holds `target: <module>`,
and the evaluation applies it to the target, so every generated text is
evaluated where `target` is bound. `write_modules` writes the files of one
candidate as `generated-N.nix` and returns their real paths. Those paths are
the `generated_sources` that `outcome.classify` takes, since a parse error
names the file and not `_file`.

## Classification

Each type node gets one of three kinds.

1. A node that a row of the built-in table claims gets that row, or a
   `constraint-mismatch` gap when it fails the row.
2. A node whose `name` and `functor` are those of a standard type gets that
   type's strategy. `pkgs`, `fileset`, `optionType` and `optionDeclaration` are
   `opaque-type` gaps, and so is an `enum` with no value the schema can write.
3. Anything else, such as a custom `mkOptionType`, is an `unknown-type` gap.

`attrListOf` and `attrListWith` draw a list of 0 to 4 single-key attrsets,
with keys from the attribute-name strategy and values from the element type.
The list form passes the check whether or not `asAttrs` is set. The merge
keeps definition order, so the property tests in #36 can exercise it.

## Finite values and the depth cap

A node has a finite value when one can be drawn from strategies alone. The
analysis is a least fixed point over the type graph. Containers, `nullOr` and
deferred modules always have one. `nonEmptyListOf`, `unique` and `functionTo`
have one when their element does, `either`, `coercedTo` and `attrTag` when any
branch does, and a submodule when every option it requires does.

A required option whose type has no strategy anywhere is left undefined, as at
the top level, and does not make its submodule non-finite. A submodule that
requires an option whose every value contains the submodule again has no
finite value. The analysis tells the two apart with a second fixed point that
assumes every submodule is finite. A node that is finite under that assumption
and not without it gets `no-finite-value`. An `either` drops such a branch, a
list of such a node stays empty, and an option of such a type is never
defined.

Lists, attribute lists, attrsets, submodules, `attrTag` and deferred modules
nest at most 4 deep. At the cap a node draws its smallest valid value. A
container is empty, `nullOr` is `null`, a submodule defines only the options
without a default, and `nonEmptyListOf` holds one element at that element's
own smallest value.
The round of the fixed point in which a node became finite is its rank, and at
the cap a node only draws children of a lower rank. That ends generation on
every recursive type, since each step at the cap lowers the rank.

## Strategies

The strategies follow the tables in #17. Each node becomes one `st.deferred`
strategy keyed on its id and depth. Weighted choices put the simple choice
first, so shrinking moves toward undefined options, empty containers, `null`
and the first edge value.

Under the fuzz loop the weights hold as declared, since `sampled_from` and
`booleans` read their choice straight from the buffer. In the `scalars`
fixture an option with a default is undefined in 33.0 percent of 2,000
modules, against a weight of one in three (#51). `@given` draws the first
choice more often in examples with many choices, since its generate phase
copies one span over another with the same label and fills a choice that no
longer fits with the first choice of its type. The same option is then
undefined in about 56 percent of modules. `tests/test_strategies.py` draws
through `@given`, so it checks the weights on a schema with twenty options
and a share of tolerance.

Integers other than the edge values come from `[-256, 256]`, clipped to the
type's bounds, at the weight in `Bounds.window`, which is one in two. The
loop reads integers from the buffer without the weights that `st.integers`
gives small values, so without the window 85 percent of 64-bit draws lie
above 2^32. The loop draws integers with the corrected
`BytestringProvider.draw_integer` that `docs/fuzzing.md` describes under
Hypothesis internals, so a bounded range below or across 0 draws its
negative values.

Four rules come from evaluation and are not in #17.

- **Path literals**: coercing a path literal to a string copies it into the
  store, as `passwdEntry` and string interpolation do. Both evaluators abort
  without a catchable error when the path is missing or its name is not a
  valid store path name, such as `with space`. Path literals are therefore
  drawn only for `file`, `dir` and `dir/file`, at every position, including
  `anything`, `attrs` and `passwdEntry path`. `missing` and `with space` are
  drawn as strings only, since interpolating a string never copies. No
  fixture store path is drawn, and the `inStore` candidates stay as they
  were, built from the pinned lib store path and a fixed nonexistent hash.
  Evaluations run in private stores (#24), so a copy reads back.
- **Package store files**: `types.package` turns a store path string into a
  derivation with `builtins.storePath`. In a writable store a missing path is
  substituted and fails, so a `package` option never draws the fixed
  nonexistent hash. It draws a stub derivation, or one time in eight a store
  file named `evalanche-package-a`, `evalanche-package-b` or
  `evalanche-package-c` (#83). The evaluation writes the file into the store
  it opens, so no private store needs a seed for `package` options. A target
  that needs real derivations names them with `oneOf` or `value` hints.
- **`__toString` and `outPath` beside a coercing check**: `either` and
  `coercedTo` run each branch's check on the same value. The `path` and
  `package` checks call `toString` on an attrset. An attrset whose
  `__toString` is not a function fails with
  `attempt to call something which is not a function`, and one with
  `outPath = { }` fails with `cannot coerce a set to a string`. `tryEval`
  catches neither. `lib.types.json` meets this, since its `path` branch is
  checked before `attrsOf`. Attrsets on a branch beside a `path`, `package` or
  `passwdEntry path` check draw neither key.
- **Store directory**: store path strings and the `inStore` rule use
  `builtins.storeDir` as the evaluator reports it, read once per run by
  `read_store_dir`.

## Near misses

Invalid mode (#17) draws a near miss at each slot at the run's rate.
`Generator(..., invalid=RATE)` builds the slot strategies, and a second
generator at rate 0 serves the subtrees where no near miss is drawn. The
valid value is the simplest choice of a slot, so shrinking keeps a near
miss only where the failure needs it. A near miss is a value the whole type
of the slot refuses, which `Generator.rejects` decides from the type. A
type it cannot decide, such as an unknown or hinted type, gets none.

- **Table rows**: the near misses of the row in `constraints.py` from #23,
  such as `lo-1` and `hi+1`, `[]` for `nonEmptyListOf`, `""` for
  `nonEmptyStr` and a stub without `shellPath` for `shellPackage`.
- **Wrong kinds**: `null`, `false`, `1`, `1.5` and `"x"`, kept where the type
  refuses them. This gives a wrong scalar kind and `null` without `nullOr`.
- **`strMatching`**: a fixed list of short strings, kept where Nix refuses
  them. Nix matches with POSIX extended regex and Python `re` reads some
  patterns otherwise. `[[:alpha:]]+` matches `"x"` in Nix and not in Python,
  where `[[:alpha:]]` is a set of characters followed by `]`. So
  `confirm_pattern_misses` runs `builtins.match` under CppNix once per
  distinct pattern at the start of a run, and only the strings it refuses are
  near misses. A pattern Nix cannot compile gets none.
- **`enum`**: a string no `enum` holds.
- **`path`**: a relative string, an absolute path outside the store and a
  store path, kept by the `pathWith` rule.
- **`attrTag`**: a value with two tags.
- **Conflicting definitions**: at an option of type `bool`, `int`, `float`,
  `str`, `enum`, `strMatching` or a bounded int row, two different values
  under `lib.mkMerge`, which `mergeEqualOption` refuses (#18). The generated
  module then names `lib` in its arguments.
- **Wrappers**: `nullOr`, `unique`, `either` and `coercedTo` offer the near
  misses of their inner types, kept where the whole type refuses them.

No near miss is drawn below `either` or `coercedTo`, since the branch the
module system picks by its shallow check can differ from the one the value
came from, and the coercion can change the value. None is drawn below
`functionTo`, whose body is checked only when the function is called, or
below `deferredModule`, whose definitions are checked only where the module
is used. `tests/test_strategies.py` draws every schema fixture in invalid
mode and checks under both evaluators that forcing each near miss fails.

The pinned lib checks `listOf`, `attrsOf`, `nullOr`, `either`, `coercedTo`
and `addCheck` through `merge.v2`, and its rejection reads
``A definition for option `P' is not of type `T'. TypeError: `` followed by
the head error and the `Definition values` block. `outcome.py` reads both
forms as a type-check rejection.

## Coverage list

`coverage.build` walks the option tree from the root and emits one entry per
position without a full strategy. The path uses `*` for list elements and the
`attrsOf` placeholder, such as `<name>`, for attrset values. The walk stops at
a node already on its path, so a recursive type is reported once.

| Reason | Position |
|---|---|
| `unknown-type` | a node of an unknown type |
| `opaque-type` | a node whose check reads data the schema does not export |
| `constraint-mismatch` | a node that carries a table name and fails its row |
| `no-finite-value` | a submodule with no finite value |
| `partial-deferred` | every `deferredModule` |
| `high-rejection` | added by the run for a path refused too often |
| `order-unknown` | added when the run selects `merge.permute`, for an option a custom type keeps `permute` from moving |
| `eval-error` | a root option the schema export skipped after an abort |
| `export-mismatch` | a root option the schema export skipped since its entry differs between evaluators |

The consequence follows from the nearest enclosing option. When that option
can never be defined, the consequence is `left at default` or
`no default, configs reading it fail`. When it is still defined with values
that avoid the position, such as `listOf (custom)` drawing only `[ ]`, the
consequence is `only values without it are generated`. A deferred module gets
`consumer options not generated`.

An `order-unknown` entry comes from `merge.order_unknown`, which walks each
option's type subtree as `merge.permute` does. It names one custom type
without `orderIndependent`, and its consequence is
`merge.permute does not move it`. The line ends with the hints that turn
`permute` on for that type in that option, and the JSON report carries them
as the entry's `note`:
`hint types.odd.orderIndependent = true or options."order.single".orderIndependent = true`.
The type hint key is the type's name when every node of that name is custom,
and its id otherwise. The path form is offered when the type is the
outermost node at each of its paths in the option, and names every such
path, joined by `and`. Under `nullOr` it is not, and only the type form is
offered. The type form is left out when a path hint pins `orderIndependent`
to `false` at one of those paths, since the path hint wins there.
An `eval-error` entry is a root option that the schema export skipped after
an abort, as
`docs/schema.md` describes. Its type was never read, so the line shows the
error line of each evaluator that skipped it in place of the type name, as in
`broken  eval-error  left at default  cppnix: attribute 'noSuchFunctor' missing, lix: attribute 'noSuchFunctor' missing`.
When the abort lies below the root option, each error line ends with the
innermost option path the walk was in, as in
`attribute 'elemTypeFunctor' missing at services.autorandr.profiles.<name>.config.<name>.transform`
after the evaluator name,
which `--exclude` can leave out instead of the whole root option.
The JSON report carries the same text as the entry's `note`. An
`export-mismatch` entry shows each group of evaluators that agree and the type
id they gave, as in
`version  export-mismatch  left at default  cppnix: enum-3fc6bcbc1520, lix: enum-1f0cfc6406a5`.

An option whose subtree is order-dependent for another reason, such as a
`listOf`, gets no entry, since no hint would let `permute` move it. An option
with two such custom types gets one entry per type, and needs both hints.

`evalanche fuzz` prints the list on stderr after the baseline. With `--strict`
any entry other than `high-rejection` and `order-unknown` stops the run with
exit code 3 before the first evaluation. Code 2 stays reserved for usage and target errors, so 3 says
that the target loaded and the coverage list was refused.

## Checks

`checks.<system>.strategies` runs `tests/test_strategies.py` under CppNix and
Lix. It exports the three schema fixtures, the constraint table fixture and
`tests/strategies/fixture.nix`, draws 300 modules for each, writes them to real
paths and evaluates them through the harness. Every defined option is forced,
functions are called with `null` and `1`, and a deferred module that defines
options is evaluated. Every evaluation must classify as `success`. The two
options with a hidden `addCheck` are not forced, since #17 counts their
rejections as `high-rejection`. `EVALANCHE_STRATEGY_EXAMPLES` raises the count.

`tests/strategies/fixture.nix` holds the `users.users.<name>.shell` type
`nullOr (either shellPackage (passwdEntry path))`, a submodule with no finite
value, options named like module keys, functions, `attrTag` and nesting that
puts a `nonEmptyListOf` at the cap. The test also reads printed values back
through `toJSON`, checks the depth cap and the weights, and checks that a parse
error in a generated file classifies as `internal-error`.
