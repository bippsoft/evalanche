# A module whose only failure is a deliberate throw on an empty host list,
# which an `expect` entry in `targets.nix` silences.
{ lib, config, ... }:
let
  cfg = config.greeter;
in
{
  options.greeter = {
    enable = lib.mkEnableOption "the greeter";
    hosts = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "localhost" ];
    };
    banner = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.greeter.banner =
    if cfg.enable && cfg.hosts == [ ] then
      throw "greeter: hosts must not be empty"
    else
      "hello ${lib.concatStringsSep " " cfg.hosts}";
}
