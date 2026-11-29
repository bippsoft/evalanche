# A namespace of two options, where a namespace `mkOverride` that reaches
# only `host` leaves `port` at priority 100. The module's own `mkDefault`
# for `port` then loses to a generated `port` that it beats once the
# override reaches `port` too.
{ lib, ... }:
{
  options.server = {
    host = lib.mkOption {
      type = lib.types.str;
      default = "localhost";
    };
    port = lib.mkOption { type = lib.types.int; };
  };

  config.server.port = lib.mkDefault 8080;
}
