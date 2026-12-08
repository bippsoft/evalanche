# Option schema

`src/evalanche/schema.nix` turns the option tree of a target into
JSON. The generator reads this JSON to choose a strategy for each option, and
`evalanche schema TARGET` prints it. The exporter was settled in #13 against
nixpkgs `2786a2a` and gives byte-identical output on CppNix 2.36.0 and Lix
2.95.4.

## Running it

`evalanche schema` takes any of the target forms from #15 and prints the JSON
on stdout.

```
evalanche schema module.nix
evalanche schema -f targets.nix name
evalanche schema --fingerprint-depth 4 .#name
evalanche schema .#nixosConfigurations.web --select services.nginx
```

It loads the target with `src/evalanche/targets.nix` and runs the exporter
under every evaluator in parallel through `src/evalanche/export.py`, as
described under [Skipped root options](#skipped-root-options). It prints the
schema of the first evaluator in the list, and one stderr line per skipped
option. A target that cannot be loaded, or whose export fails outside
the walk of a root option, is a target error and exits with code `2`. The
export does not evaluate `config`, so a target whose baseline evaluation fails
can still export. `fuzz` and `replay` export the schema the same way.

The exporter can also be run directly. It takes the target attrset from #15
and two optional arguments. A `modules` target is
`{ modules; lib; specialArgs ? { }; class ? null; }`, and a `configuration`
target is `{ kind = "configuration"; configuration; lib; }`, whose option tree
is that of the `evalModules` result in `configuration`.

```
nix-instantiate --eval --strict --json -E \
  'import ./src/evalanche/schema.nix { target = { modules = [ ./module.nix ]; lib = import <nixpkgs/lib>; }; }'
```

- **`fingerprintDepth`**, default `3`: how many levels the repeat key looks
  down. It is described under [Ids](#ids), and `--fingerprint-depth` sets it.
- **`select`**, default `null`: a list of option-path prefixes such as
  `[ [ "services" "nginx" ] ]`. Only the selected subtrees are forced. A prefix
  stops at an option or at an attrset of options and does not reach into a
  type. `evalanche schema` passes the target's selection, from the `options`
  attribute of a configuration target or from `--select`.
- **`exclude`**, default `[ ]`: option paths left out of the export, each a
  list of strings from the option root. A path may cross into a type with
  `<name>` and `*` steps, as described under
  [Exclusions and removed options](#exclusions-and-removed-options).
  `evalanche schema` passes the target's `exclude` attribute or `--exclude`.
- **`skip`**, default `[ ]`: root option paths left out of the export.
- **`after`**, default `null`: a root option path. The export walks only the
  root options after it in path order. The driver sets it to resume after a
  skipped option.

`tests/schema/run.sh` exports every fixture in `tests/schema/fixtures/` under
both pinned evaluators, compares the two outputs, and compares each with
`tests/schema/expected/`. `tests/schema/run.sh --update` rewrites the expected
files. The flake check `checks.<system>.schema` runs the same comparison.

## Shape

The top level holds `schemaVersion`, `fingerprintDepth`, `options`,
`freeformType`, `skipped`, `removed`, `excluded` and `types`.
`schemaVersion` is `4`. It rose from `1` to `2` when type nodes gained
`probes`, to `3` with `skipped`, and to `4` with `removed`, `excluded` and
`innermost`. `skipped` lists the root options the driver skipped in path
order, each as
`{ "path": [...], "hasDefault": <bool>, "errors": {...}, "innermost": {...}, "differs": [...] }`.
`errors` maps each evaluator that aborted on the option to its error line.
`innermost` maps each evaluator that aborted to the innermost option path the
walk was in, when the error trace names one.
`differs` is empty for an abort. For an option whose export differs between
evaluators it holds the groups of evaluators that gave the same entry, each as
`{ "evaluators": [...], "type": "<id>" }`, with `type` set to `null` for an
evaluator that did not export the option. The exporter run directly always
gives `[]`. `options` is the list of root options sorted by
path. `freeformType` is the id of the root freeform type or `null`.
`removed` lists the root options left out as removed, and `excluded` the
exclusions that took at least one root option. `types` maps each id to a type
node.

An option entry has exactly these fields.

| Field | Meaning |
|---|---|
| `path` | The option path relative to the enclosing node, with `*` and `<name>` placeholders. |
| `type` | The id of the option's type node. |
| `hasDefault` | Whether the declaration sets `default`. |
| `readOnly`, `internal`, `visible` | The declaration's values, defaulting to `false`, `false` and `true`. |

A type node carries `name`, `description`, `descriptionClass`,
`deprecationMessage`, `functor`, `payload`, `hasEmptyValue`,
`reachesTypeCycle`, `probes` and `nested`. `functor` is `functor.name`. `payload` keeps
the scalars and lists of scalars from `functor.payload`, while `elemType`,
`modules` and `staticModules` are dropped since types reach the schema through
`nested`. An enum value that is not a JSON value becomes
`{ "unserialisable": "<typeOf>" }`. `hasEmptyValue` tells `nonEmptyListOf`
apart from `listOf` without forcing the empty value.

`probes` holds the results of calling `check` on fixed values, for types that
share all their metadata and differ only in `check`. It is `{}` except on
nodes with `functor = "package"`, where it is
`{ "derivationWithoutShellPath": <bool> }`. The bool is the result of
`builtins.tryEval (type.check value)`, and a caught throw counts as `false`.
The value is `{ type = "derivation"; name = "probe"; outPath = ...; }` with a
store path under `builtins.storeDir`. It carries `name` and `outPath` because a
custom package type can read them in `check`, as the NetworkManager plugin type
in nixpkgs does, and a missing attribute is an error that `tryEval` does not
catch. `package` accepts that value and `shellPackage` rejects
it, which is the only way the export tells them apart. `probes` enters the id,
so the two types get different ids.

`nested` maps each edge of `nestedTypes` to an id. `either` keeps its `left`
and `right` edges as `lib` builds them, so `oneOf [ a b c ]` appears as
`either (either a b) c`, and the generator flattens the chain as #17 describes.
A freeform submodule has `nested.freeformType`.

Nodes for `submodule`, `deferredModuleWith` and `attrTag` also carry
`options`, a list of option entries read from `getSubOptions [ ]`. The internal
`_module` options and the `_freeformOptions` key are dropped. For every other
type `getSubOptions` only forwards to a nested type, so the options are found
through `nested`. A node with `options` also carries `removed` and
`excluded`, with paths relative to the node, when either is not empty. Every
other node lacks both, so their ids are unchanged.

## Ids

An id is the type `name` up to its first space, a hyphen, and 12 hex digits of
a SHA-256, as in `listOf-a5192a525c7f`. The hash covers the node unrolled until
it repeats one of its ancestors, with each repeat written as the number of
levels up to the node it repeats. An id therefore depends only on the type and
not on where it appears, which keeps it stable across runs and evaluators and
makes identical nodes share one entry. The generator keys its deferred
strategies on these ids.

A repeat is found with a key that covers the node's fields, nested types and
sub-options `fingerprintDepth` levels deep. The walk does not expand a node
whose id equals the id of one of its ancestors, and this is what ends the walk
on recursive submodules. Two different nodes that would receive the same id
make the export fail with both nodes in the message, and raising the depth is
the remedy.

On the pinned NixOS option tree, without `services.autorandr`,
`specialisation` and `virtualisation`, the export held 17,005 options and
3,737 types when the default was set. Depth 3 took 49 seconds and depth 4 took
83 seconds with the same output, while depth 2 took 28 seconds and wrongly
marked the settings type of `services.pgadmin` as recursive. The default is
therefore 3. The
depth is the flag `--fingerprint-depth` on both `schema` and `fuzz`, since
`fuzz` exports the schema internally and has to produce the same ids.

## Descriptions on recursive types

A type can contain itself through `nestedTypes` alone. The settings types of
`pkgs.formats` and `lib.types.json` do this and set a fixed `description` on
one node of the cycle. When no node on the cycle sets one, reading
`description` recurses forever inside `lib`. `services.forgejo-runner` at the
pinned revision has such a type, and an infinite recursion cannot be caught by
`builtins.tryEval`.

The exporter first looks for these cycles with a key that leaves
`description` out. A node that reaches a cycle gets `description = null` and
`reachesTypeCycle = true`, and every other node keeps its description. The
types in the built-in table, which are `ints.*`, `port`, `numbers.*`,
`nonEmptyStr`, `singleLineStr`, `passwdEntry`, `shellPackage` and `luaInline`,
are not recursive, so they keep the description that the table is checked
against. `nonEmptyListOf` keeps its description only when its element does,
and `nonEmptyListOf json` exports `description = null` with
`reachesTypeCycle = true`. The table matches it on `hasEmptyValue` instead. The cost falls on the recursive types, since
`json`, `toml` and the `pkgs.formats` types lose texts such as `"JSON value"`.
Recovering them would need `builtins.unsafeGetAttrPos`, which the exporter does
not use.

## Fields left out

Each field of an option entry is read from every option, so a field belongs
there only when the generator or the report needs it and reading it is safe.

- **Default value**: reading it forces the default expression, which in NixOS
  typically reads `config` or `pkgs`. A function default aborts `toJSON`
  without a catchable error, and a path default is copied into the store. The
  generator uses a default by leaving the option undefined, which needs only
  `hasDefault`.
- **`defaultText` and `example`**: documentation only, and `example` can hold
  functions or derivations.
- **Option `description`**: Markdown for the manual and the largest field in a
  NixOS tree. Neither the generator nor the report reads it.
- **`declarations`**: store or checkout paths, which would make the same
  target export differently on two machines. A report looks up the
  declarations of a failing path when it needs them.
- **`isDefined`, `highestPrio` and `definitionsWithLocations`**: these force
  the target's own definitions and therefore `config`. The baseline evaluation
  already covers that.
- **`apply`**: a function. An `apply` that throws on a generated value is a
  target bug that the fuzzer finds without a flag in the schema. The exporter
  reads only whether an option has one, to find removed options.

## Exclusions and removed options

An exclusion is an option path that the export leaves out, from the
`exclude` attribute of a configuration target or from `--exclude` (#26). Its
steps follow path hints (docs/hints.md). A name selects an option or a set of
options, `<name>` or the type's own placeholder steps into the element of an
`attrsOf` or `lazyAttrsOf`, `*` into the element of a `listOf`, and `*` then
`<name>` into an `attrListOf`. `either`, `coercedTo`, `nullOr`, `unique`,
`functionTo` and a freeform type add no step. No exclusion passes any other
nested type. An option goes when an exclusion is a prefix of its path, so
`services.autorandr` drops every option below it.

The walk carries the exclusions by path, since type nodes are shared. Each
option keeps the rest of every exclusion that its path starts, and each
nested edge consumes its step. A node whose options lost one to an exclusion
lists that exclusion, relative to the node, in `excluded`, so its content and
its id differ from the node without the exclusion. An exclusion that takes no
option anywhere is a target error, which names it, unless it lies below a
root option the driver skipped. The export, the generator and the forced
value all leave the excluded options out.

An embedded module list repeats its nested copies. `specialisation`,
`virtualisation.vmVariant` and `virtualisation.vmVariantWithBootLoader` each
embed the NixOS module list, which holds all three again. A pruned copy never
repeats an unpruned one, so the walk descends into the nested copies, and
keeping an embedded list needs its nested embeddings excluded as well.

A removed option is one declared by `mkRemovedOptionModule`, which every
definition fails by design. The exporter recognises it as an option with
`visible = false` and `apply`, of type `unspecified`, without a description
and without a default. Renamed options from `doRename` keep a description and
stay. Removed options are left out at the root and in every set of options
the walk reaches, and each set lists their paths in `removed`. At the pinned
revision a bare NixOS configuration has 929 of them among 17,207 root
options, and `systemd.network.networks.<name>.dhcpConfig` is one inside a
type. A removed option gets no coverage entry, and evaluations leave the
removed paths out of the forced value, since forcing one throws. The report
gives their count, `--show-removed` on `fuzz` and `replay` lists them, and
the JSON report always holds the full list as `removed`.

## Skipped root options

A type whose metadata fails with an error that `tryEval` cannot catch aborts
the evaluation. At the pinned revision `services.autorandr.profiles` calls
`lib.types.elemTypeFunctor`, which `lib.types` does not export, so reading its
`functor` fails with `attribute 'elemTypeFunctor' missing`. `specialisation`,
`virtualisation.vmVariant` and `virtualisation.vmVariantWithBootLoader` embed
the full NixOS module list and reach the same type.

The exporter walks the root options in path order, one at a time. Before each
walk it writes a trace line `evalanche-schema {"start": <path>, "hasDefault": <bool>}`,
and after it a line `evalanche-schema {"done": <path>, "entry": <entry>, "types": <nodes>}`
holding the option's entry and the type nodes new to that pass. The harness
hands trace lines to the driver as they arrive.

The walk also forces each type node inside an error context
`evalanche-path <path>`, where the path is the node's option path in
placeholder form as a JSON list. An abort's error trace therefore names the
option paths the walk was in, and the longest is the innermost. A timeout or
a heap exhaustion leaves no trace, and the path is then unknown.

When a pass fails and its last trace line is a `start` line, the driver
skips that option with the pass's error line. It keeps the entries and types
of the `done` lines and runs a further pass with `after` set to the skipped
option, so no option is walked twice. When the last line is a `done` line, or
there is none, the failure lies outside the walk of a root option, such as in
`evalModules` or the root freeform type, and it is a target error as before.

Each pass runs under the export limits. The harness kills a pass when no
stderr line arrives for 60 seconds, and `GC_MAXIMUM_HEAP_SIZE` caps the heap
at `4G`. Both count like an abort, so the option of the last `start` line is
skipped with the error line `timed out` or `out of memory`.
`--export-timeout SECONDS` and `--export-heap SIZE` replace the two, and
`--export-heap none` drops the cap. They are accepted by `schema`, `fuzz` and
`replay`.

Every evaluator of the run exports in parallel with its own passes. The
skipped set is the union over the evaluators, and each evaluator's schema is
pruned to it by dropping the skipped entries and every type node no longer
reachable from the remaining options and the root freeform type. That gives
the export a pass with those options in `skip` would give.

The driver then compares the pruned schemas. A root option whose entry
differs between evaluators, or which only some of them export, is skipped for
every evaluator as well, with the groups of evaluators that agree in
`differs`. The entry holds the type id, and the id hashes the whole type
below it, so any difference in the type shows in the entry. All schemas are
pruned again with the larger set. A root freeform type that differs cannot be
skipped, and it is a target error. The first evaluator's pruned schema is the
result. Skipping is by whole root option. A path inside a type, such as
`services.autorandr.profiles.<name>.config.<name>.transform`, is left out
only by an exclusion, which the user writes. A bounded retry that excluded
the innermost path after each abort did not converge on `specialisation`,
since every nested copy of the module list aborts again.

An option skipped after an abort is an `eval-error` entry on the coverage
list, whose note carries the error lines and, when it lies below the root
option, the innermost path, which `--exclude` can leave out instead. An option skipped because its export
differs is an `export-mismatch` entry, whose note carries each group and its
type id. `fuzz --strict` refuses both. `docs/generation.md`
describes the entry.

On the pinned NixOS module list with `nixpkgs.hostPlatform = "x86_64-linux"`,
both evaluators skip exactly those four options in five passes and give
identical pruned schemas of 17,212 options and 3,773 types, so no option is
skipped for a mismatch. A single pass
with the four options in `skip` took 48 seconds on each evaluator at a peak
RSS of 606 MB on CppNix and 628 MB on Lix. The driver run took 131 seconds
with both evaluators in parallel beside another test suite, at a peak RSS of
1.7 GB per evaluator. Each of the walks that aborts inside an embedded NixOS
module list costs about 13 seconds before it fails.

A recursive `attrTag` with no submodule on the cycle fails with infinite
recursion in `lib` itself on plain evaluation, so no working target contains
one.
