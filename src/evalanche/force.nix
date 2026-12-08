# The value an evaluation forces, which every property shares.
#
# `select` keeps the parts of a configuration that an option selection
# names. Each prefix is a list of attribute names, cut at the first option
# it reaches, so a prefix never crosses into an option value. The value
# holds every option under the prefixes whose `isDefined` holds, which is
# any option with a definition or a default, read from the configuration
# at its path. An option whose `isDefined` is false is left out, since
# reading it throws by design: an option made by `mkRemovedOptionModule`
# throws, and so does an option without a default that nothing defines. A
# default that throws and a generated definition of a removed option are
# still forced. Overlapping prefixes keep the wider one.
#
# `exclude` drops the excluded option paths from a value before it is
# forced (#26). A path is a list of names from the option root, where a
# `<name>` step, or any step in angle brackets, matches every attribute of an
# attrset and a `*` step every element of a list. A step that meets any
# other value leaves it as it is, such as `null` under `nullOr`.
#
# `force` replaces each derivation with its `outPath` and does not descend
# into it, so `--strict` forces a derivation as `--json` prints one. A
# derivation is an attrset with `type = "derivation"` and `outPath`. It
# drops `_module` at every level, as `success.nix` does.
#
# `derive` reads the derived paths of a target from its configuration
# (#63). The result has one attribute per path, named by the path in
# `lib.showOption` form. A derivation at a path gives its `drvPath`, and any
# other value is forced as `force` forces it.
#
# All three use builtins only. Reproducers inline this file, so it stays one
# expression.
let
  isOption = value: builtins.isAttrs value && (value._type or null) == "option";
  cut =
    options: prefix:
    if prefix == [ ] || isOption options || !(builtins.isAttrs options) then
      [ ]
    else
      let
        name = builtins.head prefix;
      in
      [ name ] ++ cut (options.${name} or { }) (builtins.tail prefix);
  # The option paths under `node`, which sits at `path`, that have a value.
  defined =
    node: path:
    if isOption node then
      (if node.isDefined then [ path ] else [ ])
    else if builtins.isAttrs node then
      builtins.concatMap (name: defined node.${name} (path ++ [ name ])) (builtins.attrNames node)
    else
      [ ];
  at =
    node: path:
    if path == [ ] then
      node
    else if builtins.isAttrs node && node ? ${builtins.head path} then
      at node.${builtins.head path} (builtins.tail path)
    else
      null;
  pick =
    paths: value:
    if builtins.elem [ ] paths then
      value
    else
      let
        names = builtins.attrNames (
          builtins.listToAttrs (
            map (path: {
              name = builtins.head path;
              value = null;
            }) paths
          )
        );
      in
      builtins.listToAttrs (
        map (name: {
          inherit name;
          value = pick (map builtins.tail (
            builtins.filter (path: builtins.head path == name) paths
          )) value.${name};
        }) (builtins.filter (name: value ? ${name}) names)
      );
  isPlaceholder = name: builtins.match "<[^>]*>" name != null;
  drop =
    path: value:
    let
      name = builtins.head path;
      rest = builtins.tail path;
    in
    if name == "*" then
      (if builtins.isList value && rest != [ ] then map (drop rest) value else value)
    else if !(builtins.isAttrs value) then
      value
    else if isPlaceholder name then
      (if rest == [ ] then value else builtins.mapAttrs (_: drop rest) value)
    else if !(value ? ${name}) then
      value
    else if rest == [ ] then
      builtins.removeAttrs value [ name ]
    else
      value // { ${name} = drop rest value.${name}; };
  force =
    value:
    if builtins.isList value then
      map force value
    else if builtins.isAttrs value then
      if value.type or null == "derivation" && value ? outPath then
        value.outPath
      else
        builtins.mapAttrs (_: force) (builtins.removeAttrs value [ "_module" ])
    else
      value;
  # A name in `lib.showOption` form, quoted unless it is an identifier.
  showName =
    name:
    if builtins.match "[A-Za-z_][A-Za-z0-9_'-]*" name != null then
      name
    else
      "\"" + builtins.replaceStrings [ "\\" "\"" "\${" ] [ "\\\\" "\\\"" "\\\${" ] name + "\"";
in
{
  select =
    options: prefixes: config:
    pick (builtins.concatMap (
      prefix:
      let
        path = cut options prefix;
      in
      defined (at options path) path
    ) prefixes) config;
  exclude = paths: value: builtins.foldl' (v: path: drop path v) value paths;
  inherit force;
  derive =
    config: paths:
    builtins.listToAttrs (
      map (
        path:
        let
          value = at config path;
        in
        {
          name = builtins.concatStringsSep "." (map showName path);
          value =
            if builtins.isAttrs value && value.type or null == "derivation" && value ? drvPath then
              value.drvPath
            else
              force value;
        }
      ) paths
    );
}
