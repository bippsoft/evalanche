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
`PathLiteral`, `List`, `Attrs`, `Lambda`, `StubDerivation`, `HintRef` and
`NixText` nodes, the wrappers `MkIf`, `MkMerge`, `MkOverride` and `MkOrder`,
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
- **Package store paths**: `types.package` turns a store path string into a
  derivation with `builtins.storePath`. In a writable store a missing path is
  substituted and fails, so a `package` option draws only the store paths
  that exist, and never the fixed nonexistent hash.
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

The consequence follows from the nearest enclosing option. When that option
can never be defined, the consequence is `left at default` or
`no default, configs reading it fail`. When it is still defined with values
that avoid the position, such as `listOf (custom)` drawing only `[ ]`, the
consequence is `only values without it are generated`. A deferred module gets
`consumer options not generated`.

`evalanche fuzz` prints the list on stderr after the baseline. With `--strict`
any entry other than `high-rejection` stops the run with exit code 3 before the
first evaluation. Code 2 stays reserved for usage and target errors, so 3 says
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
