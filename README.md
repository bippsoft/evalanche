# evalanche

evalanche is a property-based fuzzer for Nix module libraries. It reads the
option types of a target, generates module definitions that those types
accept, and evaluates each case in its own isolated process. A property that
fails is reported as a failure signature with a shrunk example and a
standalone reproducer. The `differential` property evaluates every case under
each evaluator, CppNix and Lix, and reports where they disagree. Standalone
`lib.evalModules` modules are supported now, and NixOS modules, home-manager
and flake-parts entry points follow.

The project is at an early stage. The program reads targets, lists them,
prints their option schema and fuzzes a target with the `valid-input`
property, which reports every generated configuration that passes its types
and still fails to evaluate, and with the `merge` property, which reports
definitions whose outcome changes when they are spread over modules or
wrapped differently ([docs/merge.md](docs/merge.md)), and with the
`differential` property, which evaluates every case under each evaluator
and reports where they disagree ([docs/differential.md](docs/differential.md)).
Known divergences between the evaluators are listed in
[docs/divergences.md](docs/divergences.md). Every failure is stored in a
local corpus, `.evalanche/`, and `replay` evaluates the stored failures
again to confirm a fix ([docs/corpus.md](docs/corpus.md)).

The terms used across the project are defined in the [glossary](docs/glossary.md).
The JSON that describes a target's options is documented in [docs/schema.md](docs/schema.md).

## Running

Both evaluators come from the pinned `nixpkgs` input, so the `nix` on `PATH`
only needs flakes enabled.

```
nix run github:bippsoft/evalanche -- --version
```

From a checkout, `nix run . --` does the same. The development shell provides
Python with `hypothesis`, `pytest` and an editable install of the package.

```
nix develop -c evalanche --version
```

## Targets

A target of the default kind `"modules"` is an attrset with the attributes
`kind`, `modules`, `lib`, `libRoot`, `specialArgs`, `class`, `hints` and
`budget`, evaluated with `lib.evalModules`. Only `modules` is required. `kind` defaults to
`"modules"`, `specialArgs` and `hints` to `{ }`, and `class` to `null`. Any
other attribute is a target error. A target that omits `lib` gets
`inputs.nixpkgs.lib` when it comes from a flake with a `nixpkgs` input, and
the pinned `lib` otherwise. A target that sets `lib` may also set `libRoot`
to the path of its `lib` directory, for a `lib` that evalanche cannot locate
itself. `budget = { maxExamples ? null; timeBudget ? null; }`
sets the run budget of the target.

A target of kind `"configuration"` fuzzes part of an existing `evalModules`
result, such as a NixOS configuration:
`{ kind = "configuration"; configuration; options; exclude ? [ ]; derived ? [ ... ]; hints ? { }; budget ? null; libRoot ? null; }`.
`options` is the option selection, a list of option-path prefixes such as
`[ [ "services" "nginx" ] ]`, and `exclude` lists option paths to leave out. `derived` lists attribute paths of `config`
that every evaluation forces and that `merge` and `differential` compare,
by default `system.build.toplevel` when the configuration has it.
[docs/configuration.md](docs/configuration.md) describes the kind.

The target argument takes four forms.

```
evalanche fuzz .#name                 # evalancheTargets.name of a flake
evalanche fuzz .#nixosConfigurations.web --select services.nginx
                                      # an attribute path of a flake
evalanche fuzz -f targets.nix name    # an attrset of targets in a file
evalanche fuzz a.nix b.nix            # module paths, with the pinned lib
```

`--select PATH` limits generation and evaluation to the options under
`PATH`, written as `lib.showOption` prints it, and replaces the `options` of
a configuration target. It repeats, and a configuration at an attribute path
needs it. `--exclude PATH` leaves the options under `PATH` out, may cross
into a type with `<name>` and `*` steps, and replaces `exclude`. Options
removed with `mkRemovedOptionModule` are always left out, and
`--show-removed` lists them. `--derived PATH` replaces the derived paths in the same form, and
`--no-derived` turns them off.

`evalanche list` prints the target names of the flake in the current
directory, or of `FLAKEREF` or `-f FILE`. With `--json` it prints an array of
`{ name, kind, lib }`.

`evalanche schema TARGET` prints the option tree of a target as JSON. It takes
the same target forms and `--fingerprint-depth N`, which defaults to 3. Every
evaluator exports. A root option whose type metadata aborts the export, or
whose export differs between evaluators, is skipped and listed in the JSON, and `--export-timeout SECONDS` and `--export-heap SIZE` bound each
export pass on `schema`, `fuzz` and `replay`.

The exit code is `0` when no failure was found, `1` when at least one failure
was found, and `2` for a usage error or a target error. A target whose
baseline evaluation fails under either evaluator is a target error. The exit
code is `3` when the target loads and `fuzz --strict` refuses the coverage
list, which happens when any entry other than `high-rejection` and
`order-unknown` is present.
`fuzz` prints the coverage list on stderr after the baseline, and
`docs/generation.md` describes its reasons and consequences.

## Fuzzing

```
evalanche fuzz --time-budget 120 a.nix
evalanche fuzz --max-examples 500 --seed 1 --json -f targets.nix name
```

`fuzz` generates modules for the target, evaluates each one under CppNix,
shrinks one example per failure signature and runs it once under Lix. The
report goes to stdout and names each signature with its message, option,
position, the outcome on both evaluators, the shrunk definitions and a
standalone reproducer. `--json` prints the same report as one JSON document.
Either `--time-budget` or `--max-examples` replaces the target's `budget`,
and without a flag or a target budget a run stops after 1000 examples.
`--jobs` defaults to the CPU count, lowered when the heap cap of each
evaluation would not fit in 60 percent of the available memory.
`docs/fuzzing.md` describes the loop, the flags, the limits and the report.

`--invalid` turns on invalid mode. Each generated value is replaced by a
near miss, such as a bound plus or minus one or `null` without `nullOr`, at
rate 0.05, and `--invalid-rate RATE` sets another rate. A rejection
of a near miss is expected, and a configuration that accepts one is
reported as `invalid value accepted` with the option path and the type.

A target's `hints` attrset and each repeatable `--hints FILE` shape the
generated values by option path or type, and their `expect` entries mark a
deliberate throw as `expected-error`. `--no-hints` drops the target's own
hints. `docs/hints.md` describes the fields and the load checks.

## Tests

```
nix flake check
nix develop -c pytest tests
```

`src/evalanche/harness.py` runs each evaluation as its own
`nix-instantiate --eval --strict` process with a heap cap, a timeout and an
output limit. It reads no host Nix configuration and passes nine fixed
settings as `--option`. `src/evalanche/outcome.py` assigns each result its
outcome class. `tests/test_harness.py` and `tests/test_outcome.py` run their
cases under both pinned evaluators.

`tests/test_fuzz.py` fuzzes the fixtures in `tests/fixtures/fuzz`, among them
a module with a planted bug, and runs each printed reproducer under both
evaluators.

`tests/test_invalid.py` fuzzes the fixtures in `tests/fixtures/invalid` in
invalid mode, among them a module whose type checks are too loose, and runs
the reproducers of the near misses it accepts.

`tests/test_configuration.py` fuzzes `configuration` targets built from the
modules in `tests/fixtures/configuration`, a dotted fragment of a flake whose
`nixpkgs` input is the pinned source, and a NixOS configuration from that
source, which takes about 3 s per evaluation. It runs a reproducer under both
evaluators and needs no network.

`tests/test_hints.py` loads the hint fixtures in `tests/fixtures/hints`,
checks every load error, fuzzes with and without hints, and runs the
reproducers that carry hint values under both evaluators.

`tests/test_wording.py` and `tests/test_divergences.py` check the wording
table, the known divergence list against `docs/divergences.md` and the
comparison core, and run every divergence probe under both evaluators and
the core under Lix 2.96.0 as a third.

`src/evalanche/constraints.py` holds the built-in table of constrained types
such as `ints.between` and `passwdEntry`, verified at the pinned nixpkgs rev.
`tests/test_constraints.py` exports `tests/constraints/fixture.nix` under both
evaluators, compares the `lib.types` names with the table's type list, and
evaluates `check` at each row's bounds and near misses. After a nixpkgs bump
that changes no row, only `VERIFIED_REV` and the header need the new rev.

`tests/test_host.py` runs only with `EVALANCHE_HOST=1`, since it needs a
real host. It runs both evaluators under `cgroup_wrapper` past a 256 MiB
`MemoryMax`, which needs a systemd user manager on Linux, and checks that a
host `store =` setting and `NIX_REMOTE` reach every evaluation as `--store`.
`CONTRIBUTING.md` describes how CI runs it.

The evaluator `bin` directories are passed in `EVALANCHE_CPPNIX_BIN` and
`EVALANCHE_LIX_BIN`. The development shell and the `divergences` check also
set `EVALANCHE_LIX_2_96_BIN` for the third-evaluator test.

## Systems

`x86_64-linux`, `aarch64-linux` and `aarch64-darwin`. `nixos-unstable` no
longer supports `x86_64-darwin`.
