{
  # A `range` hint narrower than the type. The hint states bounds that
  # `types.int` does not enforce, so its near misses 0 and 11 are accepted.
  narrowed = {
    modules = [ ./narrowed.nix ];
    hints.options."narrowed.level".range = [
      1
      10
    ];
  };

  # Python hints that draw from `ctx.invalid`, and a `value` hint, which
  # draws no near miss.
  hinted = {
    modules = [ ./hinted.nix ];
    hints = {
      options = {
        "hinted.port".python = "port";
        "hinted.fixed".value = 3;
        "hinted.group".python = "group";
      };
      python = ./hints.py;
    };
  };
}
