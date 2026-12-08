# Options for exclusions and removed options (#26). `drop.value` and the
# `inner` option of each `items` entry throw when they are forced, so a
# passing baseline shows that an exclusion kept them out of forcing. The
# type of `nest.<name>.bad` reads a missing attribute, as the type of
# `services.autorandr.profiles` does at the pinned nixpkgs, so the export
# aborts in `nest` unless `nest.<name>.bad` is excluded. `old` is removed
# with `mkRemovedOptionModule`, and `legacy` inside `items` is declared the
# same way, without the assertion a submodule has no option for.
# `keep.flag = true` is a planted bug that gives a reproducer.
{ lib, ... }:
let
  t = lib.types;
  removed = lib.mkOption {
    visible = false;
    apply = _: throw "The option `legacy' can no longer be used since it's been removed.";
  };
in
{
  imports = [ (lib.mkRemovedOptionModule [ "old" ] "Use `keep.value` instead.") ];

  options = {
    assertions = lib.mkOption {
      type = t.listOf t.unspecified;
      internal = true;
      default = [ ];
    };
    warnings = lib.mkOption {
      type = t.listOf t.str;
      internal = true;
      default = [ ];
    };
    keep.value = lib.mkOption {
      type = t.str;
      default = "kept";
    };
    keep.flag = lib.mkOption {
      type = t.bool;
      default = false;
      apply = v: if v then throw "exclusions: planted flag" else v;
    };
    drop.value = lib.mkOption {
      type = t.str;
      default = throw "exclusions: drop.value was forced";
    };
    items = lib.mkOption {
      type = t.attrsOf (
        t.submodule {
          options = {
            ok = lib.mkOption {
              type = t.bool;
              default = true;
            };
            inner = lib.mkOption {
              type = t.str;
              default = throw "exclusions: items inner was forced";
            };
            legacy = removed;
          };
        }
      );
      default = {
        first = { };
      };
    };
    list = lib.mkOption {
      type = t.listOf (
        t.submodule {
          options = {
            x = lib.mkOption {
              type = t.int;
              default = 1;
            };
            y = lib.mkOption {
              type = t.int;
              default = 2;
            };
          };
        }
      );
      default = [ ];
    };
    nest = lib.mkOption {
      type = t.attrsOf (
        t.submodule {
          options = {
            good = lib.mkOption {
              type = t.str;
              default = "good";
            };
            bad = lib.mkOption {
              type = lib.mkOptionType {
                name = "bad";
                functor = lib.types.noSuchFunctor "bad" { };
              };
              default = { };
            };
          };
        }
      );
      default = { };
    };
  };
}
