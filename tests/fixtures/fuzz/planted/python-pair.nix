# A module with a planted bug that needs two options drawn together. Both
# bounds have a custom type the generator cannot draw, so without hints they
# stay at their defaults. The Python hint in `hints.py` draws `high` relative
# to `low`, and a range with `low` above `high` is empty, so its first port
# is `head` of an empty list.
{ lib, config, ... }:
let
  cfg = config.range;
  bound = lib.mkOptionType {
    name = "rangeBound";
    description = "range bound";
    check = x: builtins.isInt x && x >= 1024 && x <= 65535;
    merge = lib.mergeEqualOption;
  };
in
{
  options.range = {
    low = lib.mkOption {
      type = bound;
      default = 8000;
    };
    high = lib.mkOption {
      type = bound;
      default = 8010;
    };
    first = lib.mkOption {
      type = lib.types.int;
      readOnly = true;
    };
  };

  config.range.first = builtins.head (lib.range cfg.low cfg.high);
}
