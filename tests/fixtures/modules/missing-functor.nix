# One root option whose type metadata reads a missing attribute, as the type
# of `services.autorandr.profiles` does at the pinned nixpkgs. `tryEval`
# cannot catch the error, so it aborts the export.
{ lib, ... }:
{
  options = {
    alpha = lib.mkOption {
      type = lib.types.str;
      default = "a";
    };
    broken = lib.mkOption {
      type = lib.mkOptionType {
        name = "broken";
        functor = lib.types.noSuchFunctor "broken" { };
      };
      default = { };
    };
    gamma.port = lib.mkOption {
      type = lib.types.port;
      default = 80;
    };
  };
}
