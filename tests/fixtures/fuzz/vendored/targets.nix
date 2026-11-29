# Targets on a copy of the pinned `lib` under the target root. The tests copy
# this directory and put the copy at `vendor/lib` first.
{
  vendored = {
    modules = [ ./to-int.nix ];
    lib = import ./vendor/lib;
  };

  # A lib without `lib.modules`, so detection finds no lib root.
  noModules = {
    modules = [ ./to-int.nix ];
    lib = builtins.removeAttrs (import ./vendor/lib) [ "modules" ];
  };

  declared = {
    modules = [ ./to-int.nix ];
    lib = builtins.removeAttrs (import ./vendor/lib) [ "modules" ];
    libRoot = ./vendor/lib;
  };
}
