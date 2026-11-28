# One option per row of the built-in table in `src/evalanche/constraints.py`,
# with the variants the drift check covers. `tests/test_constraints.py` holds
# the row and bounds that each option is meant to match.
{ lib, ... }:
let
  t = lib.types;
  opt = type: lib.mkOption { inherit type; };
  minInt = -9223372036854775807 - 1;
  maxInt = 9223372036854775807;
in
{
  options = {
    # `ints.between`, with negative, equal and extreme bounds, and a hidden
    # extra check that keeps the row.
    between = opt (t.ints.between 1 10);
    betweenNegative = opt (t.ints.between (-10) (-1));
    betweenEqual = opt (t.ints.between 5 5);
    betweenExtreme = opt (t.ints.between minInt maxInt);
    betweenAddCheck = opt (t.addCheck (t.ints.between 1 10) (x: x != 5));

    u8 = opt t.ints.u8;
    u16 = opt t.ints.u16;
    u32 = opt t.ints.u32;
    s8 = opt t.ints.s8;
    s16 = opt t.ints.s16;
    s32 = opt t.ints.s32;
    port = opt t.port;
    unsigned = opt t.ints.unsigned;
    positive = opt t.ints.positive;

    # `numbers.between`, with int, float, negative, equal and extreme bounds.
    numBetween = opt (t.numbers.between 0 1.5);
    numBetweenNegative = opt (t.numbers.between (-2.5) (-1));
    numBetweenEqualInt = opt (t.numbers.between 2 2);
    numBetweenEqualFloat = opt (t.numbers.between 1.0 1.0);
    numBetweenFloatsOnly = opt (t.numbers.between 0.1 0.12345678901234568);
    numBetweenSmall = opt (t.numbers.between 1.0e-7 1.0e20);
    numBetweenExtreme = opt (t.numbers.between minInt maxInt);
    numNonnegative = opt t.numbers.nonnegative;
    numPositive = opt t.numbers.positive;

    nonEmptyStr = opt t.nonEmptyStr;
    singleLineStr = opt t.singleLineStr;

    # Every inner type that `passwdEntry` accepts.
    passwdStr = opt (t.passwdEntry t.str);
    passwdNonEmptyStr = opt (t.passwdEntry t.nonEmptyStr);
    passwdSingleLineStr = opt (t.passwdEntry t.singleLineStr);
    passwdStrMatching = opt (t.passwdEntry (t.strMatching "[a-z/]+"));
    passwdPath = opt (t.passwdEntry t.path);
    passwdPathAny = opt (t.passwdEntry (t.pathWith { }));
    passwdPathInStore = opt (t.passwdEntry t.pathInStore);
    passwdExternalPath = opt (t.passwdEntry t.externalPath);

    nonEmptyList = opt (t.nonEmptyListOf t.str);
    # `json` reaches a type cycle, so this node exports `description = null`.
    nonEmptyListCyclic = opt (t.nonEmptyListOf t.json);

    shellPackage = opt t.shellPackage;
    luaInline = opt t.luaInline;

    # Nodes that carry a table name and fail their row.
    betweenOverride = opt (t.ints.between 1 10 // { description = "a number from 1 to 10"; });
    betweenReversed = opt (
      t.ints.between 1 10 // { description = "integer between 10 and 1 (both inclusive)"; }
    );
    betweenFloatBound = opt (t.ints.between 0.5 3);
    betweenCustom = opt (
      lib.mkOptionType {
        name = "intBetween";
        description = "integer between 1 and 10 (both inclusive)";
        check = builtins.isInt;
      }
    );
    u8Override = opt (t.ints.u8 // { description = "byte"; });
    numBetweenReversed = opt (
      t.numbers.between 0 1
      // {
        description = "integer or floating point number between 1 and 0 (both inclusive)";
      }
    );
    passwdInt = opt (t.passwdEntry t.int);
    nonEmptyListOverride = opt (t.nonEmptyListOf t.str // { description = "some strings"; });
    shellPackageOverride = opt (t.shellPackage // { description = "shell"; });

    # Nodes outside the table.
    package = opt t.package;
    list = opt (t.listOf t.str);
    int = opt t.int;
  };
}
