# One root option whose type differs between evaluators, since its enum
# holds `builtins.nixVersion`, which each pinned evaluator reports
# differently.
{ lib, ... }:
{
  options = {
    kept = lib.mkOption {
      type = lib.types.str;
      default = "a";
    };
    version = lib.mkOption {
      type = lib.types.enum [ builtins.nixVersion ];
      default = builtins.nixVersion;
    };
  };
}
