# A module with a planted bug. Enabling it builds a list of 10 million
# strings, which passes the `256M` heap cap of the fuzzing evaluations.
{ lib, config, ... }:
{
  options.memory = {
    enable = lib.mkEnableOption "the allocation";
    result = lib.mkOption {
      type = lib.types.int;
      readOnly = true;
    };
  };

  config.memory.result =
    if config.memory.enable then
      builtins.stringLength (toString (builtins.genList (i: i) 10000000))
    else
      0;
}
