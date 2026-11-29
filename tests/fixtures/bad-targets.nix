{
  prefixed = {
    modules = [ ./modules/port.nix ];
    prefix = [ "services" ];
  };

  configuration = {
    kind = "configuration";
    modules = [ ./modules/port.nix ];
  };

  noModules.specialArgs = { };

  # Each `libRoot` error is raised before the baseline, so a stand-in `lib`
  # with `evalModules` is enough.
  libRootString = {
    modules = [ ./modules/port.nix ];
    lib.evalModules = _: { };
    libRoot = "./modules";
  };

  libRootWithoutLib = {
    modules = [ ./modules/port.nix ];
    libRoot = ./modules;
  };

  libRootMissing = {
    modules = [ ./modules/port.nix ];
    lib.evalModules = _: { };
    libRoot = ./absent;
  };

  libRootFile = {
    modules = [ ./modules/port.nix ];
    lib.evalModules = _: { };
    libRoot = ./modules/port.nix;
  };
}
