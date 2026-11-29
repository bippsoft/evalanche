# A module whose types are all standard, so every near miss invalid mode
# draws is refused. It covers the table rows, wrong kinds, `null` without
# `nullOr`, a second `attrTag` key, `[]` for `nonEmptyListOf`, a string
# that fails `strMatching`, conflicting definitions, and near misses inside
# lists, attrsets and submodules.
{ lib, config, ... }:
let
  t = lib.types;
  cfg = config.strict;
in
{
  options.strict = {
    enable = lib.mkEnableOption "the strict service";
    port = lib.mkOption {
      type = t.port;
      default = 80;
    };
    level = lib.mkOption {
      type = t.ints.between 1 10;
      default = 1;
    };
    ratio = lib.mkOption {
      type = t.numbers.between 0 1;
      default = 0.5;
    };
    name = lib.mkOption {
      type = t.nonEmptyStr;
      default = "strict";
    };
    mode = lib.mkOption {
      type = t.enum [
        "fast"
        "slow"
      ];
      default = "fast";
    };
    id = lib.mkOption {
      type = t.strMatching "[a-z]+";
      default = "a";
    };
    timeout = lib.mkOption {
      type = t.nullOr t.ints.positive;
      default = null;
    };
    either = lib.mkOption {
      type = t.either t.int t.str;
      default = 0;
    };
    hosts = lib.mkOption {
      type = t.nonEmptyListOf t.str;
      default = [ "localhost" ];
    };
    tags = lib.mkOption {
      type = t.listOf t.ints.u8;
      default = [ ];
    };
    listen = lib.mkOption {
      type = t.attrTag {
        tcp = lib.mkOption { type = t.port; };
        unix = lib.mkOption { type = t.str; };
      };
      default = {
        tcp = 80;
      };
    };
    users = lib.mkOption {
      type = t.attrsOf (
        t.submodule {
          options = {
            uid = lib.mkOption {
              type = t.ints.unsigned;
              default = 1000;
            };
            shell = lib.mkOption {
              type = t.singleLineStr;
              default = "/bin/sh";
            };
          };
        }
      );
      default = { };
    };
    summary = lib.mkOption {
      type = t.str;
      readOnly = true;
    };
  };

  config.strict.summary =
    if cfg.enable then
      "${cfg.name}:${toString cfg.port}:${toString cfg.level}:${cfg.mode}:${cfg.id}:${toString (builtins.length cfg.hosts)}"
    else
      "";
}
