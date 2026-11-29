# A module with a planted bug. The rendered line multiplies a timeout in
# seconds by 1000, which overflows for a timeout near the `int` maximum.
{ lib, config, ... }:
let
  cfg = config.server;
in
{
  options.server = {
    timeout = lib.mkOption {
      type = lib.types.int;
      default = 30;
    };
    rendered = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.server.rendered = "timeout_ms=${toString (cfg.timeout * 1000)}";
}
