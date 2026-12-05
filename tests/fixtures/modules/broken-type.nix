# A root freeform type whose `functor` cannot be read. The abort falls
# outside the walk of any root option, so the export fails as a whole.
{ lib, ... }:
{
  config._module.freeformType = lib.mkOptionType {
    name = "broken";
    functor = throw "broken functor";
  };
}
