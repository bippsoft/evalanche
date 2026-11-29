# Options for the Python hints in `hints.py`. Every type is standard, so
# each near miss the hints draw from `ctx.invalid` is refused.
{ lib, ... }:
let
  t = lib.types;
in
{
  options.hinted = {
    port = lib.mkOption {
      type = t.port;
      default = 80;
    };
    fixed = lib.mkOption {
      type = t.ints.between 1 10;
      default = 1;
    };
    group = {
      enable = lib.mkEnableOption "the group";
      level = lib.mkOption {
        type = t.ints.u8;
        default = 0;
      };
    };
  };
}
