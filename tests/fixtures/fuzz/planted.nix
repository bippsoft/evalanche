# A module with a planted bug. The banner takes the first host, so enabling
# the greeter with an empty host list calls `head` on an empty list.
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

  config.greeter.banner = if cfg.enable then "hello ${builtins.head cfg.hosts}" else "";
}
