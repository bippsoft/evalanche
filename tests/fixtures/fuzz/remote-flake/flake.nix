# The planted bug as a flake target. The test commits this file and a copy of
# `../planted.nix` to a git repository and reads it as a `git+file` ref.
{
  outputs =
    { self }:
    {
      evalancheTargets.planted.modules = [ ./planted.nix ];
    };
}
