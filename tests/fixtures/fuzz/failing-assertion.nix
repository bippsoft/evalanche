# A module whose assertion fails with no generated definitions, so the
# baseline fails.
{ lib, ... }:
{
  options.assertions = lib.mkOption {
    type = lib.types.listOf lib.types.unspecified;
    internal = true;
    default = [ ];
  };

  config.assertions = [
    {
      assertion = false;
      message = "planted assertion";
    }
  ];
}
