# Custom package types whose `check` reads the value. The `package` probe
# calls `check` on a fixed value, so that value needs every attribute such a
# check reads, or the export aborts.
{ lib, ... }:
let
  t = lib.types;
  opt = type: lib.mkOption { inherit type; };
in
{
  options = {
    # The shape of the NetworkManager plugin type in nixpkgs, whose
    # rejection message reads `name`.
    plugin = opt (
      t.package
      // {
        description = "plugin package";
        check = p: lib.assertMsg (t.package.check p && p ? plugin) "Package ${p.name} is not a plugin.";
      }
    );
    # A check that reads `name` and `outPath` and accepts the probe value.
    named = opt (
      t.package
      // {
        check = p: t.package.check p && lib.isString p.name && p.outPath != "";
      }
    );
  };
}
