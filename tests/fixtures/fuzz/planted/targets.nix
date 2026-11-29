# The catalogue cases that carry hints. Each row runs once as it is and
# once with `--no-hints`, at the same seed.
{
  # A `oneOf` type hint reaches the value that `siteKind` accepts and the
  # port table lacks.
  hint-reaches-bug = {
    modules = [ ./hint-reaches-bug.nix ];
    hints.types.siteKind.oneOf = [
      "static"
      "proxy"
      "redirect"
    ];
  };

  # The `expect` entry turns the deliberate throw into `expected-error`.
  expect-silences = {
    modules = [ ./expect-silences.nix ];
    hints.expect = [
      {
        message = "greeter: hosts must not be empty";
        option = "greeter.banner";
        at = "expect-silences.nix";
      }
    ];
  };

  # An `expect` entry that no example matches.
  unused-expect = {
    modules = [ ../clean/valid-input.nix ];
    hints.expect = [
      {
        message = "clean: never thrown";
        option = "clean.summary";
      }
    ];
  };

  # One Python hint at `range` draws both bounds.
  python-pair = {
    modules = [ ./python-pair.nix ];
    hints = {
      options.range.python = "pair";
      python = ./hints.py;
    };
  };
}
