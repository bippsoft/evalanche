# A module without bugs for the `merge` relations. The configuration reads
# every value, and nothing reads `options`, so each relation must leave the
# result unchanged. `users` is an `attrsOf (submodule ...)` whose elements
# draw `mkIf false`, `mkForce` and `mkDefault`, where a push-down across
# the element would change the value (#29). `server` is a namespace that
# takes `mkIf` and `mkOverride`, and `users.<name>.groups` is a list one
# submodule level down, where `mkMerge` keeps its order.
{ lib, config, ... }:
let
  inherit (lib) mkOption types;
  cfg = config.merge;
in
{
  options.merge = {
    enable = lib.mkEnableOption "the merge fixture";
    mode = mkOption {
      type = types.enum [
        "fast"
        "slow"
      ];
      default = "fast";
    };
    tags = mkOption {
      type = types.listOf types.str;
      default = [ ];
    };
    limit = mkOption {
      type = types.nullOr types.int;
      default = null;
    };
    server = {
      port = mkOption {
        type = types.port;
        default = 80;
      };
      host = mkOption {
        type = types.str;
        default = "localhost";
      };
    };
    users = mkOption {
      type = types.attrsOf (
        types.submodule {
          options.shell = mkOption {
            type = types.str;
            default = "/bin/sh";
          };
          options.groups = mkOption {
            type = types.listOf types.str;
            default = [ ];
          };
        }
      );
      default = { };
    };
    summary = mkOption {
      type = types.str;
      readOnly = true;
    };
  };

  config.merge.summary =
    if cfg.enable then
      lib.concatStringsSep " " [
        cfg.mode
        (lib.concatStringsSep "," cfg.tags)
        (if cfg.limit == null then "none" else toString cfg.limit)
        "${cfg.server.host}:${toString cfg.server.port}"
        (lib.concatMapStringsSep ";" (
          name: "${name}=${cfg.users.${name}.shell}:${lib.concatStringsSep "," cfg.users.${name}.groups}"
        ) (builtins.attrNames cfg.users))
      ]
    else
      "";
}
