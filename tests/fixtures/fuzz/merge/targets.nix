# The merge rows that need a lib regression. Each runs with the lib from
# `lib.nix`, patched by the row's exact-line patch.
let
  lib = import ./lib.nix;
in
{
  # Keeps losing definitions below priority 1500.
  drop-losers-keep-losers = {
    modules = [ ./keep-losers.nix ];
    inherit lib;
  };

  # Treats `mkIf false` as `mkIf true`.
  unwrap-if-leak-if = {
    modules = [ ./leak-if.nix ];
    inherit lib;
  };

  # Skips the module order flip inside a submodule.
  split-merge-order = {
    modules = [ ./split-order.nix ];
    inherit lib;
  };

  # Applies a namespace `mkOverride` to the first option only.
  push-down-prio = {
    modules = [ ./push-prio.nix ];
    inherit lib;
  };
}
