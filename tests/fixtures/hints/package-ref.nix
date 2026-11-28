# A package that the reproducer reaches as an import of this file.
{
  options."services.greeter.package".value = derivation {
    name = "from-hints";
    system = "x";
    builder = "/bin/sh";
  };
}
