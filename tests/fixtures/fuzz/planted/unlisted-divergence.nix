# A module that reaches a divergence the list holds only as a probe. A
# function compared with itself is `false` on CppNix and `true` on Lix, so
# both evaluators succeed with different values. `function-equality` is
# probe-only, so the case records a differential signature.
{ lib, config, ... }:
let
  cfg = config.same;
in
{
  options.same = {
    enable = lib.mkEnableOption "the comparison";
    result = lib.mkOption {
      type = lib.types.bool;
      readOnly = true;
    };
  };

  config.same.result =
    if cfg.enable then
      (
        let
          f = x: x;
        in
        f == f
      )
    else
      false;
}
