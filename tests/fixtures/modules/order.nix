# Options of one custom type, for the `order-unknown` coverage entry. `listed`
# is order-dependent through `listOf`, so a hint on `odd` would not let
# `merge.permute` move it. `flag` gives `permute` a move without the hint.
{ lib, ... }:
let
  odd = lib.mkOptionType {
    name = "odd";
    check = x: builtins.isInt x && lib.mod x 2 == 1;
    merge = lib.mergeEqualOption;
  };
in
{
  options.order = {
    flag = lib.mkOption {
      type = lib.types.bool;
      default = false;
    };
    single = lib.mkOption {
      type = odd;
      default = 1;
    };
    named = lib.mkOption {
      type = lib.types.attrsOf odd;
      default = { };
    };
    listed = lib.mkOption {
      type = lib.types.listOf odd;
      default = [ ];
    };
  };
}
