# A module with a planted bug. Enabling it prints 400,000 trace lines of
# about 1 KB each, which passes the 256 MiB output limit.
{ lib, config, ... }:
let
  line = lib.strings.replicate 1024 "x";
in
{
  options.chatty = {
    enable = lib.mkEnableOption "the tracing";
    result = lib.mkOption {
      type = lib.types.int;
      readOnly = true;
    };
  };

  config.chatty.result =
    if config.chatty.enable then
      builtins.foldl' (n: i: builtins.trace line (n + i)) 0 (builtins.genList (i: i) 400000)
    else
      0;
}
