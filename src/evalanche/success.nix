# The success value of an evaluation, which `merge` and `differential`
# compare as JSON trees. It is `config` without `_module` at every level,
# with each function replaced by `{ __function = true; }`, since `--json`
# refuses a function. A derivation stays whole, so `--json` prints its
# `outPath`. A path prints as its text, since `--json` copies a path into
# the store and fails when the file is missing, which a generated path can
# be. `--json` also coerces any attrset with `__toString` or `outPath`, so
# those keys of a value that is not a derivation get the prefix
# `__evalanche:`. Reproducers inline this file, so it stays one expression.
let
  coerced = [
    "__toString"
    "outPath"
  ];
  walk =
    value:
    if builtins.isFunction value then
      { __function = true; }
    else if builtins.isPath value then
      toString value
    else if builtins.isList value then
      map walk value
    else if builtins.isAttrs value then
      if value.type or null == "derivation" && value ? outPath then
        value
      else
        builtins.listToAttrs (
          map (name: {
            name = if builtins.elem name coerced then "__evalanche:${name}" else name;
            value = walk value.${name};
          }) (builtins.filter (name: name != "_module") (builtins.attrNames value))
        )
    else
      value;
in
walk
