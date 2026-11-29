# Planted merge bug: reads the first definition of an `attrsOf int`, which
# depends on the module that holds it. `merge.permute` moves a definition
# between modules and finds it.
{ lib, options, ... }:
{
  options.tally = {
    counts = lib.mkOption {
      type = lib.types.attrsOf lib.types.int;
      default = { };
    };
    firstKeys = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      readOnly = true;
    };
  };

  config.tally.firstKeys = builtins.attrNames (builtins.head options.tally.counts.definitions);
}
