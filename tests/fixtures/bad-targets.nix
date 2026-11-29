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

  # Each `budget` error is raised by loading, before the baseline.
  budgetList = {
    modules = [ ./modules/port.nix ];
    budget = [ 100 ];
  };

  budgetUnknownKey = {
    modules = [ ./modules/port.nix ];
    budget.examples = 100;
  };

  budgetEmpty = {
    modules = [ ./modules/port.nix ];
    budget = { };
  };

  budgetNulls = {
    modules = [ ./modules/port.nix ];
    budget = {
      maxExamples = null;
      timeBudget = null;
    };
  };

  budgetFloatExamples = {
    modules = [ ./modules/port.nix ];
    budget.maxExamples = 10.5;
  };

  budgetZeroExamples = {
    modules = [ ./modules/port.nix ];
    budget.maxExamples = 0;
  };

  budgetStringTime = {
    modules = [ ./modules/port.nix ];
    budget.timeBudget = "60";
  };

  budgetNegativeTime = {
    modules = [ ./modules/port.nix ];
    budget.timeBudget = -0.5;
  };
}
