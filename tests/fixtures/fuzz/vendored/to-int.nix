# `lib.toInt` throws inside `lib/strings.nix` for a string that is not an
# integer. The innermost target frame is the call on line 12.
{ lib, config, ... }:
let
  cfg = config.svc;
in
{
  options.svc = {
    count = lib.mkOption { type = lib.types.str; default = "1"; };
    out = lib.mkOption { type = lib.types.int; readOnly = true; };
  };
  config.svc.out = lib.toInt cfg.count;
}
