# A module whose baseline prints a warning, which `abort-on-warn` turns into
# an error on both evaluators.
{ lib, ... }:
{
  options.greeting = lib.mkOption {
    type = lib.types.str;
    default = lib.warn "planted warning" "hello";
  };
}
