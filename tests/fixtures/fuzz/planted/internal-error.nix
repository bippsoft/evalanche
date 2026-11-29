# A module that prints one trace line of 65 MiB once enabled, which passes
# the 64 MiB line limit. The harness cannot read that line, so the run stops
# with an internal error that names the limit.
{ lib, config, ... }:
let
  mib = lib.strings.replicate 1024 (lib.strings.replicate 1024 "x");
  line = lib.concatStrings (builtins.genList (_: mib) 65);
in
{
  options.noisy = {
    enable = lib.mkEnableOption "the trace";
    result = lib.mkOption {
      type = lib.types.int;
      readOnly = true;
    };
  };

  config.noisy.result = if config.noisy.enable then builtins.trace line 1 else 0;
}
