# An option whose default is a derivation with an attribute that throws.
# Every property forces a derivation as its `outPath` and does not descend
# into it, so the attribute is never forced.
{ lib, ... }:
{
  options.service.package = lib.mkOption {
    type = lib.types.unspecified;
    default =
      derivation {
        name = "evalanche-fixture-service";
        builder = "/bin/sh";
        system = builtins.currentSystem;
      }
      // {
        broken = throw "a derivation attribute was forced";
      };
  };
}
