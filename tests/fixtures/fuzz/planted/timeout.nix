# A module that runs for 2^40 steps once enabled, in constant stack and
# heap, so the evaluation times out.
{ lib, config, ... }:
let
  spin = n: if n == 0 then 1 else spin (n - 1) + spin (n - 1);
in
{
  options.spin = {
    enable = lib.mkEnableOption "the loop";
    result = lib.mkOption {
      type = lib.types.int;
      readOnly = true;
    };
  };

  config.spin.result = if config.spin.enable then spin 40 else 0;
}
