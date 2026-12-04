# Derived paths (#63). The tests select `same`, and every derivation here
# lies outside that selection under `build`, so only a derived path reaches
# it.
#
# - `build.out` depends on `build.inner`, whose environment holds
#   `same.label` and, with `same.enable`, a function compared with itself.
#   CppNix gives `false` there and Lix `true`, so the evaluators agree on
#   every option value and differ on `build.out.drvPath`, and the walk ends
#   at `evalanche-derived-inner`.
# - `build.count` holds the number of definitions and the files of
#   `same.label`, which `merge.permute` changes by moving a definition to
#   another module while the merged value stays.
# - `build.broken` throws when `same.enable` is set.
# - `build.fail` throws always, and `order.fail` is an option whose default
#   throws, for the forcing order.
# - `system.build.toplevel` makes the default derived path apply.
{
  lib,
  config,
  options,
  ...
}:
let
  plain =
    name: env:
    derivation (
      {
        inherit name;
        builder = "/bin/sh";
        system = "x86_64-linux";
      }
      // env
    );
  inner = plain "evalanche-derived-inner" {
    label = config.same.label;
    same =
      if config.same.enable then
        (
          let
            f = x: x;
          in
          f == f
        )
      else
        false;
  };
  out = plain "evalanche-derived-out" { inherit inner; };
in
{
  options = {
    same = {
      enable = lib.mkEnableOption "the comparison";
      label = lib.mkOption {
        type = lib.types.str;
        default = "label";
      };
    };
    order.fail = lib.mkOption {
      type = lib.types.str;
      default = throw "planted: selection error";
    };
    build = lib.mkOption {
      type = lib.types.lazyAttrsOf lib.types.unspecified;
      default = { };
    };
    system.build = lib.mkOption {
      type = lib.types.lazyAttrsOf lib.types.unspecified;
      default = { };
    };
  };

  config = {
    build = {
      inherit inner out;
      count = plain "evalanche-derived-count" {
        definitions = toString (builtins.length options.same.label.definitions);
        files = builtins.concatStringsSep "," (map toString options.same.label.files);
      };
      broken = plain "evalanche-derived-broken" {
        broken = if config.same.enable then throw "planted: derived path broken" else "";
      };
      fail = throw "planted: derived error";
    };
    system.build.toplevel = out;
  };
}
