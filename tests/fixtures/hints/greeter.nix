# A module for hints of every field kind. Without its hints the greeter
# throws on an empty host list, and `services.pair` throws when it is
# enabled with no hosts. A package named `from-hints` throws too, which only
# a `--hints` file reaches, since the generator draws no such name. The `level` type overrides the `ints.between`
# description, so it is a `constraint-mismatch`, and `custom` is a custom
# type the generator does not know.
{ lib, config, ... }:
let
  t = lib.types;
  cfg = config.services.greeter;
  pair = config.services.pair;
  custom = lib.mkOptionType {
    name = "myMergeType";
    description = "a string merged by equality";
    check = builtins.isString;
    merge = lib.options.mergeEqualOption;
  };
in
{
  options.services.greeter = {
    enable = lib.mkEnableOption "the greeter";
    port = lib.mkOption {
      type = t.port;
      default = 80;
    };
    hosts = lib.mkOption {
      type = t.listOf t.str;
      default = [ "localhost" ];
    };
    package = lib.mkOption {
      type = t.package;
      default = derivation {
        name = "default";
        system = "x";
        builder = "/bin/sh";
      };
    };
    extraSettings = lib.mkOption {
      type = t.attrs;
      default = { };
    };
    legacyName = lib.mkOption {
      type = t.str;
      default = "legacy";
    };
    alwaysOn = lib.mkOption {
      type = t.bool;
      default = false;
    };
    level = lib.mkOption {
      type = t.ints.between 1 10 // {
        description = "a greeting level";
      };
      default = 1;
    };
    custom = lib.mkOption {
      type = custom;
      default = "a";
    };
    rendered = lib.mkOption {
      type = t.str;
      readOnly = true;
    };
  };

  options.services.pair = {
    enable = lib.mkEnableOption "the pair";
    hosts = lib.mkOption {
      type = t.listOf t.str;
      default = [ ];
    };
    rendered = lib.mkOption {
      type = t.str;
      readOnly = true;
    };
  };

  options.users.users = lib.mkOption {
    type = t.attrsOf (
      t.submodule {
        options.shell = lib.mkOption {
          type = t.str;
          default = "/bin/sh";
        };
      }
    );
    default = { };
  };

  config.services.greeter.rendered =
    if cfg.package.name == "from-hints" then
      throw "services.greeter: package from hints"
    else if cfg.enable then
      if cfg.hosts == [ ] then
        throw "services.greeter: hosts must not be empty"
      else
        "${builtins.head cfg.hosts}:${toString cfg.port} ${cfg.package.name} ${toString cfg.level}"
    else
      "";

  config.services.pair.rendered =
    if pair.enable then
      if pair.hosts == [ ] then throw "services.pair: no hosts" else builtins.head pair.hosts
    else
      "";
}
