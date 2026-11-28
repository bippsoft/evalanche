# An option whose type has no strategy, so it goes on the coverage list.
{ lib, ... }:
{
  options.odd = lib.mkOption {
    type = lib.mkOptionType {
      name = "odd";
      check = x: builtins.isInt x && lib.mod x 2 == 1;
    };
    default = 1;
  };
}
