# A module with a planted bug. The summary reads `home` from each user, and
# the user submodule declares only `shell`.
{ lib, config, ... }:
let
  cfg = config.accounts;
in
{
  options.accounts = {
    users = lib.mkOption {
      type = lib.types.attrsOf (
        lib.types.submodule {
          options.shell = lib.mkOption {
            type = lib.types.str;
            default = "/bin/sh";
          };
        }
      );
      default = { };
    };
    summary = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.accounts.summary = lib.concatMapStringsSep "," (user: user.home) (lib.attrValues cfg.users);
}
