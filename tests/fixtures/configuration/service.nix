# A small configuration for `configuration` targets. `service` holds the
# options a selection picks, and `other` holds an option that throws when it
# is forced, so a run that forces it has left the selection.
{ lib, config, ... }:
{
  options = {
    assertions = lib.mkOption {
      type = lib.types.listOf lib.types.unspecified;
      internal = true;
      default = [ ];
    };
    warnings = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      internal = true;
      default = [ ];
    };
    service = {
      port = lib.mkOption {
        type = lib.types.port;
        default = 8080;
      };
      name = lib.mkOption {
        type = lib.types.str;
        default = "service";
      };
      label = lib.mkOption {
        type = lib.types.str;
        readOnly = true;
        default = "${config.service.name}:${toString config.service.port}";
      };
    };
    other.value = lib.mkOption {
      type = lib.types.str;
      default = throw "other.value is outside the selection";
    };
  };

  config.assertions = [
    {
      assertion = config.service.port != 1;
      message = "service.port must not be 1";
    }
  ];
}
