# Two hand-written types whose checks are looser than they claim. `port`
# copies the `types.port` name and description but lets 65536 through, and
# `label` is a string type whose check also lets `null` through. Invalid
# mode draws 65536 and `null` as near misses and must report both.
{ lib, ... }:
let
  t = lib.types;
  loosePort = t.addCheck t.int (x: x >= 0 && x <= 65536) // {
    name = "unsignedInt16";
    description = "16 bit unsigned integer; between 0 and 65535 (both inclusive)";
  };
  looseLabel = t.str // {
    check = x: x == null || builtins.isString x;
  };
in
{
  options.loose = {
    port = lib.mkOption {
      type = loosePort;
      default = 80;
    };
    label = lib.mkOption {
      type = looseLabel;
      default = "label";
    };
  };
}
