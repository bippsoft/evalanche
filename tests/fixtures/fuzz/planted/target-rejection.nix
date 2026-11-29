# A module with a planted bug. `derived` is positive, and the target copies
# it from `a`, which takes any integer. A generated `a` below 1 makes the
# target's own definition fail its type, which is a target bug and not a
# rejection of a generated value.
{ lib, config, ... }:
{
  options.a = lib.mkOption {
    type = lib.types.int;
    default = 1;
  };
  options.derived = lib.mkOption {
    type = lib.types.ints.positive;
    readOnly = true;
  };

  config.derived = config.a;
}
