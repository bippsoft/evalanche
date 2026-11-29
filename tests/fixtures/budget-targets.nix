{
  examples = {
    modules = [ ./modules/port.nix ];
    budget.maxExamples = 7;
  };

  # The example count is reached long before the time budget.
  both = {
    modules = [ ./modules/port.nix ];
    budget = {
      maxExamples = 5;
      timeBudget = 600;
    };
  };

  timed = {
    modules = [ ./modules/port.nix ];
    budget.timeBudget = 1.5;
  };
}
