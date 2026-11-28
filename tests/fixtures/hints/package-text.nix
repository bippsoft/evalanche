# A package written as Nix text that reads the `pkgs` module argument.
{
  options."services.greeter.package".value.nix = ''pkgs.hello // { name = "from-hints"; }'';
}
