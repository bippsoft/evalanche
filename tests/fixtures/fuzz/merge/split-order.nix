# A list one submodule level down, where `mkMerge [ a b ]` gives `a ++ b`
# and split modules keep that order only with the order flip in place.
{ lib, ... }:
{
  options.site = lib.mkOption {
    type = lib.types.submodule {
      options.paths = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
      };
    };
    default = { };
  };
}
