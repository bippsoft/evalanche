# Hints

Hints change how values are generated or classified for an option path or a
type. The design is settled in #19 and built in #43. The code lives in
`src/evalanche/hints.nix`, which reads hint sets, `src/evalanche/hints.py`,
which merges, resolves and checks them, and `src/evalanche/hint_api.py`,
which a hint set's Python file imports.

## Sources

A target attrset may hold `hints`, and each `--hints FILE` names a Nix file
that evaluates to an attrset of the same shape. The sources merge in order,
the target first and the files in the order given. A later source wins per
key of `options` and `types`, `expect` entries add up, and the last `python`
file wins. `--no-hints` drops the target's own hints, and `--hints` files
still apply. Both flags exist on `fuzz` and `replay`.

```nix
hints = {
  options = {
    "services.greeter.port" = { range = [ 1 1024 ]; edges = [ 80 443 ]; };
    "services.greeter.hosts".oneOf = [ [ "a" ] [ "b" "c" ] ];
    "services.greeter.package".value = { nix = "pkgs.hello"; };
    "services.greeter.legacyName".define = "never";
    "users.users" = { keys = [ "root" "alice" ]; size = [ 1 2 ]; };
    "services.pair".python = "pair";
  };
  types = {
    intBetween.range = [ 1 10 ];
    myMergeType = { python = "my_merge_type"; orderIndependent = true; };
  };
  expect = [
    {
      message = "services\\.greeter: hosts must not be empty";
      option = "services.greeter.rendered";
      at = "greeter.nix";
    }
  ];
  python = ./hints.py;
};
```

`tests/fixtures/hints/targets.nix` holds a target with every field kind.

## Reading

`hints.nix` rebuilds every hint value as a tagged node before it reaches
JSON, since `builtins.toJSON` turns a derivation into its store path string,
copies a path literal into the store, coerces an attrset through `outPath` or
`__toString`, and fails on a function. These facts hold on CppNix 2.36.0 and
Lix 2.95.4, and `tests/test_hints.py` checks them on both.

- `null`, bool, int, float, string, list and plain attrset become value-tree
  literals.
- A path becomes a path literal, read through `toString` so it is not copied.
- A derivation, a function, a string with context, or an attrset with
  `outPath`, `__toString` or `__functor` becomes a hint reference. It prints
  as an index into its source, so the exact Nix value is used.
- `{ nix = "<text>"; }` is Nix text that the printer emits verbatim inside the
  generated module, where `config`, `lib` and `pkgs` are bound.

## Keys

A path key is an option path with the schema placeholders, exactly as the
coverage list prints it, such as `users.users.<name>.shell` or `foo.*.bar`.
`nullOr`, `either`, `coercedTo`, `unique` and `functionTo` add no segment, and
an `attrTag` tag is a concrete segment. The root is `""`. A concrete name at a
`<name>` position is a load error, and `keys` controls the names instead.

A path key may stop at an option, at a type node below one, or at an attrset of
options that is not a type node, such as `services.greeter` or the root. Such
an attrset takes only `value`, `oneOf` and `python`, and the root also takes
`keys` for a root freeform type.

A type key is a type `name`, such as `intBetween`, or a schema id, such as
`intBetween-a5192a525c7f`. An id names one exact node.

A path hint beats an id hint, and an id hint beats a `name` hint. The first
replacing field in that order owns the node, and hints of lower precedence
are beaten. `edges` from the hints above the owner stack, and `keys`, `size`
and `define` come from the first hint that sets them. A path hint applies at
the outermost node of its path. `keys` and `size` apply at the first container
node at the path.

## Fields

| Field | Kind | Meaning |
|---|---|---|
| `value` | replacing | always this value |
| `oneOf` | replacing | one of these values, shrinking toward the first |
| `range` | replacing | `[ lo hi ]` for ints and floats, both inclusive, shrinking toward the bound nearest 0 |
| `python` | replacing | a function in the Python file |
| `define = "never"` | replacing | never define the option |
| `edges` | adding | extra edge values, drawn 1 in 4 |
| `keys` | adding | the key pool for an `attrsOf` or freeform node |
| `size` | adding | `[ min max ]` element count for a list or attrset |
| `define = "always"` | adding | turns off the 1 in 3 undefined draw |
| `orderIndependent` | flag | declares a custom type order-independent for `merge.permute` |

A replacing field owns its node and everything below it, so a type with a
replacing type hint gets a value even when the generator does not know it.

`orderIndependent` goes on a type hint or on a path hint. A type hint sets it
for every node it matches. A path hint sets it for the outermost node of its
path only, which must be the custom type itself, and it needs a replacing
field. `options."order.single" = { oneOf = [ 1 3 ]; orderIndependent = true; }`
lets `merge.permute` move `order.single` and leaves every other use of the
type order-dependent. The flag follows the usual precedence, path over id
over name, so `orderIndependent = false` on a path hint holds at that path
against a type hint that sets it. `HintTable.order_flag` reads the flag for
the `merge` property, and `docs/merge.md` describes its use.

In invalid mode a `range` hint draws `lo-1` and `hi+1` as its near misses,
or the next float outside each bound for a float range, as the built-in
table does. A `range` therefore states bounds the type enforces. A range
narrower than the type, such as `[ 1 10 ]` on a plain `int`, gives
`invalid value accepted` for `0` and `11`. A node that a `value`, `oneOf`,
`define = "never"` or `python` hint owns draws no near miss of its own, and
a node with only adding fields draws the near misses of its type.

## Load checks

Each check is a target error with exit `2`, raised before the baseline, and
the schema is exported before the baseline as well.

- A path, type name or id that matches nothing, named with the nearest
  existing path or type. Under a selection or exclusions some of these are
  skipped instead, as [Hints outside the selection](#hints-outside-the-selection)
  describes.
- A path hint at an option that `mkRemovedOptionModule` removed, which the
  export leaves out and no definition passes. The error quotes the
  replacement text that the option's `apply` throws, as in
  `` which says "The option `old' can no longer be used since it's been removed. Use `keep.value` instead." ``.
  This holds inside and outside the selection.
- A hint below a replacing hint, by path or through a type with a replacing
  type hint.
- More than one replacing field, `edges` with a replacing field other than
  `range`, or `keys` or `size` with `value` or `define = "never"`, within one
  hint or across the hints that meet at a node.
- An unknown field, or a field of the wrong shape.
- A `value`, `oneOf`, `edges` or `range` literal that fails the type's `check`,
  evaluated once per literal with `tryEval`. A literal holding Nix text is
  skipped, since the text reads module arguments.
- `orderIndependent` on a standard `lib.types` type. Only a node the generator
  reports as `unknown-type` counts as custom.
- `orderIndependent` on a path hint without a replacing field.
- `orderIndependent` on a path hint at an attrset of options. Such an
  attrset can hold standard options whose merge order lib fixes, so the error
  names the two forms that apply: a type hint,
  `types.<name>.orderIndependent = true`, and a path hint at the option itself.
- `define` on anything other than an option, or `define = "always"` on a
  `readOnly` option.
- `keys` on a node without an attrset or freeform, or `size` on a node without
  a list or attrset.
- A `python` name that the Python file does not define, or a `python` field
  without a Python file.
- An `expect` entry whose `option` matches no option path.

## Hints outside the selection

Under an option selection or exclusions (#26), a hint that lies outside them
is skipped rather than refused, so one hint set serves several selections.

- **Type keys**: a type name or id that matches no type in the selected
  schema is skipped, since the type can exist outside the selection and the
  export does not reach it. Without a selection or exclusions it stays an
  error.
- **Path keys**: a path inside an excluded part is skipped. A path outside
  every selected prefix is checked in full against a partial export, which
  exports only the root options such paths name, with the same driver and
  limits as the main export. The path is skipped when the partial export has
  it, or has it inside an excluded part. Any other path that matches nothing
  stays an error, so a typo inside or outside the selection is still
  refused.

The report header lists each skipped hint on a `hint outside selection` line
with its kind, key and source, and the JSON report lists them in
`hints.outsideSelection`, each as `{ kind, key, source }`. `expect` entries
are not skipped.

## Python hints

A function takes a `Context` and returns a Hypothesis strategy for the value
tree at its node.

- `ctx.child(name)`: the strategy a child would get, derived or hinted by a
  type hint. `name` is a relative path in placeholder form. An option child
  always draws a value.
- `ctx.derived`: the strategy the node would get without the hint.
- `ctx.path`, `ctx.type` and `ctx.type_id`: the node's path, its schema node
  and its id. The last two are None at an attrset of options.
- `ctx.invalid`: None outside invalid mode. In invalid mode it draws the
  near misses of the node's type, marked so that the run expects their
  rejection, or nothing when the type has none. At an attrset of options it
  draws an attrset that defines one of the options at a near miss. The
  function decides how often to draw from it. `ctx.derived` and
  `ctx.child(name)` draw no near miss in either mode, so the hint owns every
  near miss below its node.
- `lit`, `attrs` and `UNDEFINED` from `evalanche.hint_api` wrap plain data,
  build an attrset, and leave an option undefined.

Interdependent options are drawn by one hint at their common ancestor, as
`tests/fixtures/hints/hints.py` does for `services.pair`.

## Expected errors

An `expect` entry turns a deliberate `throw`, `abort` or `assert` into the
class `expected-error`, which is checked in place of `eval-error`.

- `message` is a full regex over the normalised message from #14, so a quoted
  token reads `<name>` and a number `<int>`.
- `option` is a path in placeholder form, matched against the innermost
  `while evaluating the option` frame. A quoted key outside the declared
  options reads `<name>` there, as in the signature (#97).
- `at` is a file relative to the target root, matched against the innermost
  target frame.

Each entry counts its matches over the run's examples, and one above the
rejection threshold gets a `high-rejection` coverage entry. An entry that
never matched is listed under `unused expect`.

## Records

- **Report**: the header lists the digest, the sources, the Python file and
  each hint with its kind, key, fields and source. Coverage entries a
  replacing hint covers move to `covered by hint`. The JSON report gains a
  `hints` field with the same data, `coveredByHint`, `unusedExpect` and
  `outsideSelection`, which lists the hints skipped outside the selection.
- **Digest**: sha256 over the canonical JSON of the declarative hints and the
  bytes of the Python file.
- **Signatures**: hints are never signature components.
- **Reproducer**: definitions stay concrete. The header gains a `hints` line,
  and a hint reference reaches `target.hints` through the `target` binding or
  imports its `--hints` file by canonical path.
- **Corpus and replay**: a corpus entry records the `--hints` files by
  canonical path, `--no-hints`, the source labels and the digest. `replay`
  reads the recorded files again unless `--hints` is given, classifies with
  the current hints, and prints a changed digest. A moved hints file is a
  target error. See [corpus.md](corpus.md).
