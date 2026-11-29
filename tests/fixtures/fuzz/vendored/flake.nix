# A flake on a copy of the pinned `lib` in its own tree. The tests copy this
# directory and put the copy at `vendor/lib` first.
{
  outputs =
    { self }:
    {
      evalancheTargets.vendored = {
        modules = [ ./to-int.nix ];
        lib = import ./vendor/lib;
      };
    };
}
