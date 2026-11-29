# A module with a planted bug. Enabling it calls a function that recurses
# without a base case, which passes the evaluator's call depth limit.
{ lib, config, ... }:
let
  f = n: 1 + f (n + 1);
in
{
  options.recurse = {
    enable = lib.mkEnableOption "the recursion";
    result = lib.mkOption {
      type = lib.types.int;
      readOnly = true;
    };
  };

  config.recurse.result = if config.recurse.enable then f 0 else 0;
}
