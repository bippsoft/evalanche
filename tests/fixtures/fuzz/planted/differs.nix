# A module whose bug shows on CppNix alone. `builtins.nixVersion` is
# `2.18.3-lix` on Lix 2.95.4, so the throw is reached only under CppNix and
# the cross-check records a `differential` signature.
{ lib, config, ... }:
{
  options.differs = {
    enable = lib.mkEnableOption "the check";
    result = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
    };
  };

  config.differs.result =
    if config.differs.enable && !(lib.hasSuffix "-lix" builtins.nixVersion) then
      throw "planted failure outside Lix"
    else
      "";
}
