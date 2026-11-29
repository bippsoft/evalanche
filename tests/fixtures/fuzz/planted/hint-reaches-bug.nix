# A module with a planted bug behind a type the generator cannot draw. The
# port table covers `static` and `proxy`, and `redirect` passes the type
# check but has no port. Without hints `kind` stays at its default.
{ lib, config, ... }:
let
  kind = lib.mkOptionType {
    name = "siteKind";
    description = "site kind";
    check = x: builtins.elem x [ "static" "proxy" "redirect" ];
    merge = lib.mergeEqualOption;
  };
  ports = {
    static = 80;
    proxy = 8080;
  };
in
{
  options.site = {
    kind = lib.mkOption {
      type = kind;
      default = "static";
    };
    port = lib.mkOption {
      type = lib.types.port;
      readOnly = true;
    };
  };

  config.site.port = ports.${config.site.kind};
}
