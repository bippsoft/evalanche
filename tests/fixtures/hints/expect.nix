# A module whose only failure is a deliberate throw on an empty host list.
{ lib, config, ... }:
let
  cfg = config.services.greeter;
in
{
  options.services.greeter = {
    enable = lib.mkEnableOption "the greeter";
    hosts = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "localhost" ];
    };
    package = lib.mkOption {
      type = lib.types.package;
      default = derivation {
        name = "default";
        system = "x";
        builder = "/bin/sh";
      };
    };
    rendered = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.services.greeter.rendered =
    if cfg.enable && cfg.hosts == [ ] then
      throw "services.greeter: hosts must not be empty"
    else
      cfg.package.name;
}
