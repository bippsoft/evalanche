# The `merge` property

`evalanche fuzz --property merge TARGET` checks that the module system gives
the same outcome for definitions that differ only in how they are spread
over modules and wrapped. The decisions come from #18, with the corrections
in #42 and the catalogue rows in #29. The code lives in
`src/evalanche/merge.py`, and the success walker it shares with the
`differential` property (#46) lives in `src/evalanche/success.nix` and
`src/evalanche/success.py`.

`--property merge` draws one of five relations per case, and
`--property merge.<relation>` fixes it. Several `merge.<relation>` values
join one loop over the relations they name. With `valid-input` in the same
run, the loops run in `--property` order, each with the full
`--max-examples`, and a `--time-budget` is shared evenly among the loops
still to run.

## Generation

A case starts from one config that `Generator.config()` draws at invalid
rate 0, so every value passes its option type. `Spread` then turns it into a
flat list of 1 to 4 generated modules, each
`{ lib, ... }: { _file = "<evalanche-generated-N>"; config = ...; }`. Draws
favour 1 module, and `merge.permute` draws at least 2, since it moves a
definition between modules.

Each defined position gets 1 to 3 definitions, favouring 1. Under
`merge.permute` it favours 2, since a move changes nothing unless a position
has definitions in two modules. A position is a
declared option, a freeform key, an `attrsOf` key or a submodule option
inside a submodule value.

- **Winner**: the drawn value, active, at the lowest generated priority of
  the position. At a position with a default it never takes priority 1500,
  since it would then merge with the default, which conflicts for a type
  merged by equality.
- **Co-winner**: the winner's priority and a share of its value. A type
  merged by equality takes a copy. A list, an `attrsOf` value and a
  submodule value take a share of the elements, keys or options, so the
  merged value is the drawn one.
- **Loser**: a priority strictly above the winner's and a freshly drawn
  value.
- **Inactive**: under `mkIf false`, with any priority and a fresh value.

A position with a default may put every definition under `mkIf false`, at
one draw in 8. A position without a default and every `lazyAttrsOf` key
keep an active winner, since lib fails when such a position has no value.

Each definition is a chain from the leaf grammar of #18, which is
`mkIf` over `mkOverride` over `mkOrder` over the value, each at most once.
Priorities are drawn from 10, 50, 60, 100, 1000 and 1500 at 1 draw in 3,
from 0 to 9999 at 1 in 6, and left out otherwise. Orders are drawn from 500,
1000 and 1500 or from 0 to 9999. Definitions of one position that land in
the same module are joined under `mkMerge`, so `mkIf` and `mkMerge` nest at
most 2 deep. `mkOrder` is never drawn over a value that a submodule merges,
directly or through `nullOr` or `either`, since the pinned lib fails there
with `function called with unexpected argument 'priority'`, and never over
a custom type.

Inside a value, `attrsOf` and `lazyAttrsOf` elements take the same chains,
`listOf` elements take `mkIf true` and gain `mkIf false` elements, and the
options of a submodule value are positions of their own one submodule level
down.

## Namespace wrappers

A namespace level is an attribute prefix of declared options, at the top of
a module or inside a submodule value. A wrapper on an option value,
including a submodule value or an `attrsOf` element, is never a namespace
wrapper. After the definitions are placed, each namespace in each module may
take one wrapper, at half the draws where one applies.

- **`mkIf true`**, when `mkIf` and `mkMerge` nest less than 2 deep below.
- **`mkIf b`** lifted from every binding below when all share it.
- **`mkOverride p`** lifted from every option below when all share it and
  hold nothing but `mkOrder` under it. It is taken at half the draws where
  it applies, before the others. Lib fails on `mkOverride` over `mkIf` and
  over a second `mkOverride`, which is why the lift needs that form.
- **`mkMerge`** over a partition of the bindings into two groups.

Lifting is the inverse of `push-down`, so the effective priority of every
definition stays as drawn. Each namespace draws one shared winner priority
at 1 draw in 2, which every position below takes, so that a common
`mkOverride` exists to be lifted.

## Relations

| Relation | Transformed side | Label |
|---|---|---|
| `drop-losers` | deletes each generated definition whose priority is above the lowest active generated priority at its position, per option after push-down and again per `attrsOf` key and submodule option | `dropped` |
| `permute` | moves the definition of one order-independent position, reached without a namespace wrapper, into another module, joined under `mkMerge` with a binding already there | `permuted` |
| `split-merge` | turns one `mkMerge`, reached without a wrapper or a list element, into adjacent modules that keep the source module's `_file`, ordered `b a` at an even submodule depth and `a b` at an odd one | `split` |
| `unwrap-if` | replaces `mkIf true d` with `d` and deletes `mkIf false d`, except the only definition of a `lazyAttrsOf` key | `unwrapped` |
| `push-down` | moves one namespace `mkIf` or `mkOverride` onto each option below it | `pushed` |

A relation that does not change the modules rejects the draw, and
Hypothesis draws again. A run whose relations apply to no drawn case stops
with exit 2 and says so.

The depth rule of `split-merge` was checked on CppNix 2.36.0 and Lix 2.95.4
at nixpkgs `2786a2a`. Modules `[ a b ]` give a top-level list `b ++ a`,
since `evalModules` reverses the collected modules, and `mkMerge [ a b ]`
gives `a ++ b`. One submodule level down the order flips again. An
`attrsOf` element adds no level.

`push-down` never crosses an `attrsOf` or `lazyAttrsOf` element, which
corrects #18 as #29 found. With the pinned lib,
`users.alice = mkIf false { shell = "x"; }` gives `{ }`, and the pushed form
`users.alice.shell = mkIf false "x"` gives
`{ alice.shell = "/bin/sh"; }`, because the key survives. `mkForce` and
`mkDefault` on the element differ once another definition of the key sets a
further option. `tests/test_merge.py` checks all three on both evaluators.

## Order independence

`permute` moves a definition only when the whole subtree of its type merges
to the same value in any definition order.

- **Leaves**: `bool`, `boolByOr`, `int` and the bounded ints, `float`,
  `numbers.*`, `str` and its restricted forms, `strMatching`, `enum`,
  `path`, `pathWith`, `luaInline`, `package`, `shellPackage`, `raw`, `uniq`,
  `unique` and `anything`.
- **Containers** when every nested type is order-independent: `attrsOf`,
  `lazyAttrsOf`, `nullOr`, `either`, `oneOf`, `coercedTo`, `functionTo`,
  `submodule` and `attrTag`.
- **Order-dependent**: `listOf`, `nonEmptyListOf`, `separatedString`,
  `lines`, `commas`, `envVar`, `attrListOf`, `attrs`, `unspecified` and
  `deferredModule`.

A custom type is order-dependent unless a hint sets `orderIndependent`. A
type hint sets it wherever the type occurs. A path hint sets it at the
outermost node of its path, so the walk carries each node's placeholder path
as the hint resolver does: an `attrsOf` element adds its placeholder, a
submodule or `attrTag` option adds its path, and `nullOr`, `either`,
`coercedTo` and `functionTo` keep the path without being its outermost node.
The path hint wins over an id hint and an id hint over a `name` hint, which
`HintTable.order_flag` applies, as `docs/hints.md` describes. A run that
selects `permute` adds an `order-unknown` coverage entry for each option such
a type keeps in place, naming the hints to add, as `docs/generation.md`
describes under "Coverage list".

## Comparing the sides

Each case evaluates the base side and the transformed side under CppNix.
Each side is its own set of generated files, so a rejection names files of
that side only. The evaluation passes `--json` and wraps the configuration
in the walker from `success.nix`.

- `_module` is dropped at every level.
- A function becomes `{ "__function": true }`, since `--json` refuses one.
- A derivation, an attrset with `type = "derivation"` and an `outPath`, stays
  whole, so `--json` prints its `outPath`. `lib.toDerivation` gives an
  attrset without `drvPath` that refers to itself, so the test does not ask
  for `drvPath`.
- A path prints as its text. `--json` copies a path into the store and fails
  on a missing file, and the generator draws a missing fixture path.
- The keys `__toString` and `outPath` of any other attrset get the prefix
  `__evalanche:`, since `--json` would coerce the attrset through them.

Two sides agree when they have the same class and, on `success`, equal JSON
trees, or on a class with a message, equal normalised messages once the
`Definition values` block is removed. That block lists files and values,
which `permute` and `split-merge` reorder.

- A `rejected` base side discards the case.
- A `timeout`, `out-of-memory`, `output-limit` or `crash` on either side is
  signed under its class with property `merge`, and never as
  `property-violated`.
- Sides that disagree are the verdict `property-violated`.
- When both sides give the same bug-candidate class, the base failure is
  also signed under `merge` with its class signature.

Each case counts once in `run.outcomes`, under the class of its base side.

## Shrinking

The Hypothesis pass shrinks each merge signature as for `valid-input`. A
case can still keep structure the failure does not need, since one choice
early in the draw moves every draw after it. A namespace `mkIf true` that
Hypothesis drops changes which modules `permute` can move into, for
example, so an empty target module stays with it.

A second pass then works on the base modules of each shrunk case, in the
order the signatures were found. It tries these removals, in this order.

- **Empty module**: a generated module with no definitions, while another
  module remains. The modules left are numbered from 0 again.
- **Spare wrapper**: one `mkIf true`, `mkOverride 100` or `mkMerge` of one
  element anywhere in a module, outermost first. Each leaves the value as
  it was.

Each simpler base is paired with every transformed side its relation
gives, one per choice of site and target, and the first case that still
gives the signature replaces the shrunk case. The pass repeats until no
removal keeps the signature. It draws nothing from Hypothesis, so the
result depends on the shrunk case alone and is the same in the dev shell
and the built package. A smaller case found here is saved to the corpus as
a provisional entry, like one the Hypothesis pass finds.

## Signatures

A `property-violated` signature has the components `property` `merge`,
`relation`, `outcome` `property-violated` and `option`. Adding a component
kind leaves every other id as it was, so the signature scheme stays at `2`.

- **Both sides succeed**: the option is the deepest declared option holding
  the first differing value path in sorted order, in `<name>` form. An
  `attrsOf` key counts as an option level, so a difference under
  `services.greeter.rendered.allowedLine` signs as
  `services.greeter.rendered.<name>`. A list element counts only through a
  submodule option below it. Further differing options are listed on the
  `also` line and stay out of the signature.
- **A side fails**: the option comes from the innermost
  `while evaluating the option` frame of the failing side, or of the base
  side when both fail.
- **No frame**: the option is `null`.
- **Derived mismatch**: when both sides succeed with equal values and a
  derived path of #63 differs, the signature has `derived` and
  `derivation` in place of `option`, as
  [configuration.md](configuration.md#comparison) describes. Both sides
  evaluate in the CppNix store, so the walk reads both `.drv` files there.
  The block reads `<path> differs between base and <label>`, followed by
  the `derived` and `derivation` lines.

When Lix gives a different class than CppNix on either side of the shrunk
case, the cross-check of that side records a `differential` signature with
`foundBy` `merge`, by the rules in [docs/differential.md](differential.md).

## Report

A merge block heads with `merge.<relation>`. Its second line reads
`<option> differs between base and <label>`, followed by the `option`
line, one `observed` line per side and the `lix` line. An `observed` line
shows the side's value at the option as JSON, or its class and message.
The definitions list each module of each side under `<side>, module N`,
with `file N` added where a split module keeps another module's `_file`.

In `--json` each failure carries `relation`, `observed` as a list of
`{ side, outcome, value, message }`, and `sides` as a list of
`{ side, definitions, files }`. A corpus entry stores the same sides with
the exact value tree of each module, and replay evaluates both sides again
([corpus.md](corpus.md)).
`definitions` holds the base modules. A class signature recorded under
`merge` has `relation` `null`.

## Reproducers

A `property-violated` reproducer binds `target`, one list of modules per
side under its label, the walker inlined from `success.nix` as `walk`, and
an `eval` helper that evaluates the configuration the way `targets.nix`
does. It selects the option on each side with `or null` and returns the
base value when they are equal. Otherwise it throws
`<relation>: <option> is <v1> for base and <v2> for <label>`, with each
value through `builtins.toJSON`. Each value is selected from the walked
configuration, so a path prints as its text and a missing path file does
not stop the throw. `tests/test_merge.py` checks this on both evaluators.
A failing side fails the comparison with its own error, so the reproducer
exits 1 under both evaluators either way.

With derived paths each side evaluates to `{ value; derived; }`, and the
reproducer selects `.value.<path>` for an option and `.derived."<path>"`
for a derived mismatch.

A class signature recorded under `merge` gets the `valid-input` form of
reproducer over the modules of the side that hit the class.

## Catalogue rows

`tests/catalogue.py` holds five planted merge rows and `merge/<relation>`,
which runs `clean/merge.nix` under each relation. That fixture has a
`listOf`, an `attrsOf (submodule ...)` whose elements draw `mkIf false`,
`mkForce` and `mkDefault`, a `nullOr`, an `enum`, a namespace that takes
`mkIf` and `mkOverride`, and a list one submodule level down.

| Row | Bug | Relation |
|---|---|---|
| `permute-reads-definitions` | target code reads `attrNames (head options.tally.counts.definitions)` on an `attrsOf int` | `permute` |
| `drop-losers-keep-losers` | lib keeps losing definitions below priority 1500 | `drop-losers` |
| `unwrap-if-leak-if` | lib treats `mkIf false` as `mkIf true` | `unwrap-if` |
| `split-merge-order` | lib skips the module order flip inside a submodule | `split-merge` |
| `push-down-prio` | lib applies a namespace `mkOverride` to the first option only | `push-down` |

The last four carry a lib patch, an exact old line and new line for the
pinned `lib/modules.nix`. The row copies `tests/fixtures/fuzz/merge/` into
its working directory, writes the patched copy to `lib/modules.nix` there
and writes `pinned.nix`, which imports the real path of the pinned lib.
`merge/lib.nix` extends the pinned lib with the patched `modules`, so
`evalModules` and the `mk*` functions follow it, and its lib root is the
`lib/` directory, apart from the target files. The row fails unless the old
line occurs exactly once.

| Row | Old line | New line |
|---|---|---|
| `drop-losers-keep-losers` | `values = concatMap (def: if getPrio def == highestPrio then [ (strip def) ] else [ ]) defs;` | adds `\|\| getPrio def < 1500` to the condition |
| `unwrap-if-leak-if` | `if def.condition == true then` | `if def.condition == true \|\| def.condition == false then` |
| `split-merge-order` | `merged = mergeModules prefix (reverseList (doCollect { }).modules);` | reverses only when `prefix == [ ]` |
| `push-down-prio` | `pushDownContent (_: mkOverride cfg.priority) cfg.content` | wraps only `builtins.head (builtins.attrNames cfg.content)` |

`push-down-prio` sets `server.port = lib.mkDefault 8080` in the target. A
pushed `mkOverride` of 1000 or more then conflicts with it or loses to it,
while the patched lib leaves `port` at 100, where it wins.
