# Shapes the generator has to handle beyond the schema fixtures.
# `tests/test_strategies.py` draws values for every option and checks that
# each passes its type under both evaluators.
{ lib, ... }:
let
  t = lib.types;
  opt = type: lib.mkOption { inherit type; };

  # `users.users.<name>` from `nixos/modules/config/users-groups.nix`, cut
  # down to the options whose types matter here.
  user = t.submodule (
    { name, ... }:
    {
      options = {
        # NixOS declares `passwdEntry str` here. A key with a newline then
        # fails the default, which is a finding about the target and not a
        # generated value, so the fixture keeps the default as a `str`.
        name = lib.mkOption {
          type = t.str;
          default = name;
        };
        home = lib.mkOption {
          type = t.passwdEntry t.path;
          default = "/var/empty";
        };
        shell = lib.mkOption {
          type = t.nullOr (t.either t.shellPackage (t.passwdEntry t.path));
          default = null;
        };
        uid = lib.mkOption {
          type = t.nullOr t.int;
          default = null;
        };
        isNormalUser = lib.mkOption {
          type = t.bool;
          default = false;
        };
        packages = lib.mkOption {
          type = t.listOf t.package;
          default = [ ];
        };
      };
    }
  );

  # No finite value: the required `self` needs at least one `loop`, which
  # needs another, without end.
  loop = t.submodule { options.self = opt (t.nonEmptyListOf loop); };

  # Finite through `nullOr`, so the cap ends it with `null`.
  chain = t.submodule {
    options.next = opt (t.nullOr chain);
    options.label = opt t.nonEmptyStr;
  };

  # Nested lists deep enough that a non-empty list sits at the depth cap.
  deep = t.listOf (t.nonEmptyListOf (t.attrsOf (t.listOf (t.nonEmptyListOf (t.listOf t.int)))));

  # Options named like module keys, which a module reads as structure.
  moduleKeys = t.submoduleWith {
    shorthandOnlyDefinesConfig = false;
    modules = [
      {
        options.imports = opt t.str;
        options.config = opt t.int;
        options.options = lib.mkOption {
          type = t.bool;
          default = false;
        };
      }
    ];
  };
in
{
  options = {
    users.users = lib.mkOption {
      type = t.attrsOf user;
      default = { };
    };
    loop = lib.mkOption {
      type = loop;
      default = { };
    };
    loops = lib.mkOption {
      type = t.listOf loop;
      default = [ ];
    };
    maybeLoop = opt (t.either loop t.int);
    chain = opt chain;
    deep = opt deep;
    moduleKeys = opt moduleKeys;
    shorthand = opt (
      t.submodule {
        options.imports = opt t.str;
        options.options = opt t.int;
      }
    );
    fn = opt (t.functionTo (t.attrsOf t.port));
    fnNested = opt (t.functionTo (t.functionTo t.str));
    coerced = opt (t.coercedTo t.int toString t.singleLineStr);
    storePath = opt t.pathInStore;
    relative = opt (t.pathWith { absolute = false; });
    anyPath = opt (t.pathWith { });
    readOnlyOpt = lib.mkOption {
      type = t.int;
      default = 1;
      readOnly = true;
    };
    lua = opt t.luaInline;
    tagged = opt (
      t.attrTag {
        port = opt t.port;
        path = opt t.path;
        none = opt (t.listOf t.str);
      }
    );
    attrList = opt (t.attrListOf (t.nullOr t.port));
    attrListAsAttrs = opt (
      t.attrListWith {
        elemType = t.submodule { options.v = opt t.str; };
        asAttrs = true;
      }
    );
    customInList = lib.mkOption {
      type = t.listOf (
        lib.mkOptionType {
          name = "odd";
          check = x: builtins.isInt x && lib.mod x 2 == 1;
        }
      );
      default = [ ];
    };
  };
}
