# A target bug inside the selection: a name of more than 30 characters
# reaches a `throw` in a read-only option.
{ lib, config, ... }:
{
  options.service.short = lib.mkOption {
    type = lib.types.str;
    readOnly = true;
    default =
      if builtins.stringLength config.service.name > 30 then
        throw "planted: service name too long"
      else
        config.service.name;
  };
}
