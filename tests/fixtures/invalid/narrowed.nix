{ lib, ... }:
{
  options.narrowed.level = lib.mkOption {
    type = lib.types.int;
    default = 1;
  };
}
