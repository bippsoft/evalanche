# `missing-functor.nix` without its broken option, which is what the export
# of that module keeps.
{ lib, ... }:
{
  options = {
    alpha = lib.mkOption {
      type = lib.types.str;
      default = "a";
    };
    gamma.port = lib.mkOption {
      type = lib.types.port;
      default = 80;
    };
  };
}
