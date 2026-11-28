{
  # `flake.lock` pins `private` to a path that does not exist. Loading never
  # reads the input, and the baseline evaluation fails to fetch it.
  inputs.private.url = "path:/nonexistent/evalanche-private-input";

  outputs =
    { self, private }:
    {
      evalancheTargets.service.modules = [ "${private}/module.nix" ];
    };
}
