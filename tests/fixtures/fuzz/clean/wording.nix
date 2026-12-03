# A module whose two failures are worded differently by the evaluators. A
# target `assert` and a `head` of an empty generated list fail on both,
# and the `assert` and `list-bounds` wording pairs fold the messages, so
# the `differential` property records each failure under its ordinary
# `eval-error` signature and no differential.
{ lib, config, ... }:
let
  cfg = config.wording;
in
{
  options.wording = {
    strict = lib.mkEnableOption "the strict check";
    hosts = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "localhost" ];
    };
    first = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
    checked = lib.mkOption {
      type = lib.types.bool;
      readOnly = true;
    };
  };

  config.wording = {
    first = builtins.head cfg.hosts;
    checked =
      assert !cfg.strict;
      true;
  };
}
