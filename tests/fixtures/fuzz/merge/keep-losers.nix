# A list option, where a losing definition that lib keeps adds elements.
{ lib, ... }:
{
  options.service.hosts = lib.mkOption {
    type = lib.types.listOf lib.types.str;
    default = [ ];
  };
}
