# A module that declares `assertions` the way NixOS does. A port outside
# 0 to 99 fails the assertion, which is an expected outcome and not a bug.
{ lib, config, ... }:
{
  options.assertions = lib.mkOption {
    type = lib.types.listOf lib.types.unspecified;
    internal = true;
    default = [ ];
  };
  options.port = lib.mkOption {
    type = lib.types.int;
    default = 1;
  };

  config.assertions = [
    {
      assertion = config.port >= 0 && config.port < 100;
      message = "port must be below 100";
    }
  ];
}
