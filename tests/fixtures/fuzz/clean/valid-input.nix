# A module without bugs. Every value the generator draws passes its type,
# and the configuration reads each of them without failing.
{ lib, config, ... }:
let
  cfg = config.clean;
in
{
  options.clean = {
    enable = lib.mkEnableOption "the clean service";
    name = lib.mkOption {
      type = lib.types.str;
      default = "clean";
    };
    port = lib.mkOption {
      type = lib.types.port;
      default = 80;
    };
    tags = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
    };
    users = lib.mkOption {
      type = lib.types.attrsOf (
        lib.types.submodule {
          options.shell = lib.mkOption {
            type = lib.types.str;
            default = "/bin/sh";
          };
        }
      );
      default = { };
    };
    summary = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.clean.summary =
    if cfg.enable then
      "${cfg.name}:${toString cfg.port} ${lib.concatStringsSep "," cfg.tags} ${
        lib.concatMapStringsSep "," (user: user.shell) (lib.attrValues cfg.users)
      }"
    else
      "";
}
