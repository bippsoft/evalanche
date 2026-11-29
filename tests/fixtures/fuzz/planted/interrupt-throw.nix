# A module with a planted bug. Enabling it throws the text that the
# evaluators print when the user interrupts them. A throw of that text is
# a target error and not an interrupt.
{ lib, config, ... }:
{
  options.interrupt = {
    enable = lib.mkEnableOption "the throw";
    result = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.interrupt.result = if config.interrupt.enable then throw "interrupted by the user" else "";
}
