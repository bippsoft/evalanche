# One custom type, `odd`, for `orderIndependent` on path hints. `maybe`
# wraps it in `nullOr`, so `odd` is not the outermost node at its path and
# only a type hint reaches it.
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
    single = lib.mkOption {
      type = odd;
      default = 1;
    };
    named = lib.mkOption {
      type = lib.types.attrsOf odd;
      default = { };
    };
    maybe = lib.mkOption {
      type = lib.types.nullOr odd;
      default = null;
    };
  };
}
