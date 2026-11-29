# A module without bugs whose site type the generator cannot draw. Each site
# has a `kind` of a custom type with no default, so a generated site leaves
# it undefined, and reading it is a coverage gap and not a bug.
{ lib, config, ... }:
let
  kind = lib.mkOptionType {
    name = "siteKind";
    description = "site kind";
    check = x: builtins.isString x && builtins.elem x [ "static" "proxy" ];
    merge = lib.mergeEqualOption;
  };
in
{
  options.sites = {
    hosts = lib.mkOption {
      type = lib.types.attrsOf (
        lib.types.submodule {
          options.kind = lib.mkOption { type = kind; };
        }
      );
      default = { };
    };
    summary = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.sites.summary = lib.concatMapStringsSep "," (site: site.kind) (
    lib.attrValues config.sites.hosts
  );
}
