# A pattern that POSIX and Python `re` read differently. POSIX reads
# `[[:alpha:]]` as a character class, and Python reads a set of characters
# followed by `]`, so Python takes `"x"` for a near miss that Nix accepts.
{ lib, ... }:
{
  options.dialect.word = lib.mkOption {
    type = lib.types.strMatching "[[:alpha:]]+";
    default = "a";
  };
}
