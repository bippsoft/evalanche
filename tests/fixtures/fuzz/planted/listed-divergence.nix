# A module that reaches a known divergence. `builtins.fromJSON` of an
# integer from 2^63 to 2^64 - 1 fails on CppNix and gives a float on Lix,
# which the `fromjson-int-range` entry matches. Every `n` below
# 8446744073709551616 lands in that range, so the case is counted and not
# signed.
{ lib, config, ... }:
let
  cfg = config.parsed;
in
{
  options.parsed = {
    enable = lib.mkEnableOption "the parse";
    n = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 0;
    };
    result = lib.mkOption {
      type = lib.types.either lib.types.int lib.types.float;
      readOnly = true;
    };
  };

  config.parsed.result =
    if cfg.enable then builtins.fromJSON "1${lib.fixedWidthNumber 19 cfg.n}" else 0;
}
