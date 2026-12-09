# Configuration targets

A `configuration` target fuzzes part of an existing `evalModules` result, such
as `nixosConfigurations.<name>`. The kind was settled in #15 and built in #25,
which also added `--select` and the forcing rule for derivations. Derived
paths, such as `system.build.toplevel`, come from #63. Exclusions, removed
options and hints outside the selection come from #26.

## Fields

```nix
{
  kind = "configuration";
  configuration = nixosConfigurations.web;
  options = [ [ "services" "nginx" ] ];
  exclude ? [ ];
  derived ? [ [ "system" "build" "toplevel" ] ];
  hints ? { };
  budget ? null;
  libRoot ? null;
}
```

- **`configuration`**: an `evalModules` result. evalanche checks that it has
  `extendModules` and evaluates `configuration.extendModules { modules = [ probe ] ++ generated; }`.
- **`options`**: the option selection, a non-empty list of option-path
  prefixes, each a non-empty list of strings. It is required, since NixOS,
  home-manager and flake-parts each declare hundreds of options.
- **`exclude`**: option paths left out of export, generation and forcing,
  each a non-empty list of strings. A path may cross into a type with
  `<name>` and `*` steps, as
  [Exclusions](#exclusions) describes. The list may be empty.
- **`derived`**: the derived paths, a list of attribute paths of `config`,
  each a non-empty list of strings. The list may be empty, which turns
  derived paths off. Without the field the default applies, as
  [Derived paths](#derived-paths) describes.
- **`hints`**, **`budget`** and **`libRoot`**: as on a `modules` target.

`lib`, `specialArgs`, `class` and `modules` are target errors, since the
configuration already fixes them. Any other attribute is a target error as
well.

## The probe module

evalanche adds a probe module with `extendModules`, which sets
`_module.args.evalancheLib` to the `lib` the configuration passes its modules.
Loading reads `lib.version` and the lib root from it, so the report shows the
lib source `configuration`. Every evaluation adds the same module, and the
assertion check takes `lib.asserts.checkAssertWarn` from it.

## Option selection

A selection prefix names a root option or a set of options. It stops at the
first option it reaches, so it never crosses into an option value. A prefix
that names nothing in the option tree is a target error at loading, which
names the prefix in `lib.showOption` form.

`--select PATH` replaces the `options` attribute. It is repeatable, works on
`fuzz`, `schema` and `replay`, and takes the `lib.showOption` form, with a
name holding a dot or a space in double quotes, as in
`services.nginx.virtualHosts."example.org"`. `<name>` and `*` steps are a
usage error, since they name parts of an option value. `--select` also works
on a `modules` target, which keeps all options without it.

The selection limits three things.

- **Export**: the exporter walks only the selected subtrees, so generation
  draws only selected options.
- **Evaluation**: the evaluation keeps every option under the selection
  whose `isDefined` holds, which is any option with a definition or a
  default, and reads it from the configuration at its path. An option whose
  `isDefined` is false is left out, since reading it throws by design. In
  the pinned nixpkgs `mkRemovedOptionModule` declares
  `services.nginx.stateDir` with no default and an `apply` that throws, so
  plain forcing of `services.nginx` fails on every configuration, including
  the baseline. An option without a default that nothing defines throws the
  same way. A default that throws is still forced. Removed options are never
  generated, and forcing leaves them out at every path, as
  [Removed options](#removed-options) describes.
- **Assertions**: when the configuration declares `options.assertions`,
  every evaluation checks `config.assertions` with `checkAssertWarn`, which
  forces whatever the assertions read, inside the selection or not. Loading
  reads the declaration, so a selection without `assertions` still checks
  them.

The report prints the selection on a `selection` line after the target, and
the JSON report has `target.select` and `target.selectSource`, which is
`field` for the `options` attribute and `flag` for `--select`.

Overlapping prefixes are allowed and the wider one wins. On the pinned
NixOS tree, `networking` with `networking.firewall` and
`networking.firewall.enable` exported the same bytes as `networking` alone,
and the forced values agreed as well.

## Exclusions

An exclusion is an option path left out of the export, of generation and of
the forced value. `--exclude PATH` replaces the `exclude` attribute. It is
repeatable, works on `fuzz`, `schema` and `replay` and on every target kind,
with or without a selection, and takes the `lib.showOption` form. Unlike a
selection prefix it may cross into a type with `<name>` and `*` steps, as in
`specialisation.<name>.configuration.services.autorandr`. The steps match as
path hints do, and [schema.md](schema.md) describes how the export carries
them. An exclusion that takes no option in the export is a target error that
names it.

The forced value drops each excluded path after the selection. A name
removes that attribute, `<name>` steps into every attribute of an attrset,
and `*` into every element of a list. A step that meets any other value,
such as `null` under `nullOr`, leaves it as it is. Reproducers inline the same
step as `forcing.exclude`.

The report prints the exclusions on an `exclude` line after the selection,
and the JSON report has `target.exclude` and `target.excludeSource`, which is
`field` for the attribute, `flag` for `--exclude`, and `null` without either.
`--exclude` enters the corpus identity, as `--select` does, and the attribute
stays out of it. `replay --target TARGET --exclude PATH` finds those entries,
and `--exclude` without `--target` is a usage error.

An embedded module list is the case exclusions inside types exist for.
`specialisation`, `virtualisation.vmVariant` and
`virtualisation.vmVariantWithBootLoader` each embed the NixOS module list and
reach the type of `services.autorandr.profiles.<name>.config.<name>.transform`,
whose metadata aborts the export at the pinned revision. The export skips the
root option, and its `eval-error` coverage entry names that innermost path,
which `--exclude` can leave out instead. Keeping an embedded list also needs
its nested copies excluded, since each holds all three options again.

## Removed options

The export leaves out every option declared by `mkRemovedOptionModule`, at
the root and inside types, since every definition of one fails by design.
Evaluations leave the same paths out of the forced value, since a forced
submodule value that holds one throws. At the pinned revision forcing
`systemd.network.networks` with one entry failed on
`systemd.network.networks.*.dhcpConfig` before this rule. The schema is
therefore exported before the baseline. A removed option gets no coverage
entry. The report gives the count on a `removed` line, `--show-removed` on
`fuzz` and `replay` lists every path, and the JSON report always holds the
list as `removed`.

## Forcing

Every property forces values the same way, by `src/evalanche/force.nix`.
The evaluation replaces each derivation with its `outPath` and does not
descend into it, and drops `_module` at every level. `valid-input` then
prints the result with `--strict`, and `merge` and `differential` print it
with `--json` through the success walker, which prints a derivation as its
`outPath` too. This applies to `modules` targets as well. Inside a
selection, only options whose `isDefined` holds are forced, as the
evaluation rule under option selection describes. Excluded and removed paths
are never forced. A target with derived
paths forces them after the selection, as
[Derived paths](#derived-paths) describes.

Plain `--strict` forces every attribute of a derivation. On a NixOS
`services.nginx` subtree, which holds the `nginx` package, it ran 15 s and
reached 2.5 GB before CppNix 2.36.0 stopped abnormally, while
`services.nginx.package.outPath` alone took 1 s and 250 MB.

Forcing `outPath` instantiates the derivation, which writes `.drv` files
into the private store of the evaluator. A NixOS selection with a package
option therefore needs the nixpkgs source in the private store. A flake
target seeds its `nixpkgs` input, as [fuzzing.md](fuzzing.md) describes.

## Derived paths

A derived path names an attribute of `config` that no option value prints,
such as the final system derivation `system.build.toplevel`. Every property
forces the derived paths of a target, `valid-input` and the baseline
included, and `merge` and `differential` compare them (#63).

- **Default**: a `configuration` target whose `config.system.build` has
  `toplevel`, as a NixOS or nix-darwin configuration has, gets
  `[ [ "system" "build" "toplevel" ] ]`. Any other target gets none. The
  home-manager default, `home.activationPackage`, is #91.
- **Field**: `derived` replaces the default. A `modules` target may declare
  it too, with an empty default.
- **Flags**: `--derived PATH` replaces the field and the default. It is
  repeatable and takes the `lib.showOption` form, as `--select` does.
  `--no-derived` turns derived paths off. The two exclude each other, and
  both work on `fuzz` and `replay`. `schema` takes neither, since the export
  never reads `config`.
- **Loading**: a derived path that names nothing in `config` is a target
  error, which names the path in `lib.showOption` form.

The report prints the paths on a `derived` line after the selection, with
the source `default`, `derived attribute`, `--derived` or `--no-derived`,
and the JSON report has `target.derived` and `target.derivedSource`, which
is `default`, `field` or `flag`. The line is left out when a target has no
derived paths and no flag.

### Evaluation

With derived paths an evaluation returns `{ value; derived; }`. `value` is
the forced selection as before. `derived` has one attribute per path, named
by the path in `lib.showOption` form, which `forcing.derive` in
`src/evalanche/force.nix` builds. A derivation there is its `drvPath`, and
any other value is forced as `force` forces it. The evaluation forces
`value` with `builtins.deepSeq` before it builds the attrset, so an error in
the selection shows before an error in a derived path, although `--json`
prints `derived` first. A target without derived paths evaluates to the
forced selection, as before #63.

`drvPath` is compared rather than `outPath`, since a fixed-output
derivation keeps its `outPath` when its URL changes. Forcing `drvPath`
writes the `.drv` files of the whole closure into the private store of the
evaluator, which #49 opens read-write, and the walk below reads them there.

### Comparison

`merge` and `differential` compare `value` first, with the rules of
[merge.md](merge.md) and [differential.md](differential.md). When the values
agree and `derived` differs, the case is a derived mismatch. It signs with
the first differing derived key in sorted order as the `derived` component,
in place of `option`. For a value that is not a derivation, the first
differing value path below the key is appended, as in
`system.build.etc.a.0`.

When both sides hold a `drvPath` at that key, the signature has a
`derivation` component as well. `src/evalanche/derived.py` reads the two
`.drv` files from the private stores and walks their input derivations,
pairing inputs by the name after the hash. It follows each differing pair
until it reaches the deepest derivations that differ while every paired
input agrees, and their names, without the hash and passed through
`normalise`, form the component, one per line. A name present on one side
only, a name with several differing inputs and a `.drv` file that cannot be
read end the walk at their parent. The walk does not check whether a
derivation it passes through differs in its own attributes as well.

```
1  differential  success | success  6785f485
   groups    cppnix | lix
   build.out differs between groups
   derived   build.out
   derivation evalanche-derived-inner
   cppnix    exit 0, success, "/nix/store/8hps…-evalanche-derived-out.drv"
   lix       exit 0, success, "/nix/store/7fzf…-evalanche-derived-out.drv"
```

Neither component appears on any other signature shape, so every earlier
digest was unchanged and the signature scheme did not move.

## Dotted flake fragments

`FLAKEREF#name` without a dot reads `evalancheTargets.<name>`, as before. A
fragment with a dot, or a quoted name, is an attribute path of the flake.

- A value with `_type = "configuration"` is wrapped as
  `{ kind = "configuration"; configuration = value; }` and needs `--select`.
- An attrset with `kind` is read as a target of that kind. A `modules`
  target there gets the same default `lib` as one under `evalancheTargets`.
- Anything else is a target error that names the type found. A missing
  attribute is a target error that names the path.

```
evalanche fuzz .#nixosConfigurations.web --select services.nginx
evalanche schema .#legacyPackages.x86_64-linux.evalancheTargets.web
```

## Corpus identity

A dotted fragment's identity holds `attrPath` in place of `name`. A
selection from `--select` adds `select` to the identity of any target, since
stored definitions evaluate differently under another selection. The
`options` attribute of a target is part of the target, like its `modules`,
and does not enter the identity. `replay --target TARGET --select PATH`
finds the entries of a run with that selection, and `replay` without
`--target` replays every target with its stored selection. `--select`
without `--target` is a usage error.

`--derived` and `--no-derived` add `derived` to the identity, empty for
`--no-derived`, since derived paths decide whether an error inside them is
reached. The `derived` attribute and the default stay out of the identity,
as `options` does, so no corpus key moved with #63. `replay --target TARGET
--derived PATH` finds the entries of such a run, and either flag without
`--target` is a usage error.

## Reproducers

A reproducer of a configuration target binds `target` to the target attrset,
or to `{ configuration = ...; }` for a configuration at a dotted fragment.
It extends the configuration with the probe module and the generated
modules, inlines `force.nix` as `forcing`, and returns
`forcing.force (forcing.select result.options [ ... ] checked)`. Reproducers
of `modules` targets inline `forcing` too and force through it.

With derived paths the reproducer returns `{ value; derived; }` the way the
evaluation does, with `value` forced first. The `valid-input` reproducer
forces both before its `throw`, and the `merge` reproducer compares
`.derived."<path>"` for a derived mismatch. The header of a derived
mismatch has a `derivation` line with the names the walk found, and the
`.drv` files stay in the temporary store of the `run` line for a reader to
compare.

## Cost

These figures come from an aarch64-darwin host with the pinned evaluators.

- A NixOS configuration with nginx enabled took 2.5 to 2.9 s for its
  baseline, which checks every assertion. The derived limits were a 26 to
  29 s timeout and a `1344M` heap cap. At `--jobs 2` a run of 30 examples
  over the whole `services.nginx` subtree took 5 min 26 s with shrinking.
- A flake target seeds the flake and its `nixpkgs` input, which took 17 to
  24 s for each evaluator, both at once.
- The default job count divides 60 percent of available memory by the heap
  cap, so a `1344M` cap gives about 9 jobs with 20 GiB free.
- `system.build.toplevel.drvPath` of the same configuration added 0.5 to
  0.7 s to each evaluation on a warm store, on a baseline of 0.85 to 1.42 s,
  and raised the peak RSS from 530 to 682 MB on CppNix and from 653 to
  690 MB on Lix. The first evaluation in an empty store writes 3,323 `.drv`
  files and 584 sources, 51 MB, and took 2.9 to 3.6 s. These figures come
  from a host under other load, so they are rough.
