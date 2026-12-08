# Read a hint set into JSON-safe data, in the way `schema.nix` reads types.
#
# `builtins.toJSON` turns a derivation into its store path string, copies a
# path literal into the store, and fails on a function, so hint values are
# rebuilt as tagged nodes before they reach JSON. Each node is an attrset
# `{ t; v; }`:
#
# - `null`, `bool`, `int`, `float` and `string` carry the value.
# - `path` carries the path read through `toString`, so it is not copied.
# - `list` and `attrs` carry walked elements.
# - `nix` carries the text of a `{ nix = "<text>"; }` attrset.
# - `ref` carries nothing. It stands for a derivation, a function, a string
#   with context, or an attrset that `toJSON` would coerce through `outPath`
#   or `__toString`. The Python side prints it as an index into the source,
#   so the exact Nix value is used.
#
# The facts above hold on CppNix 2.36.0 and Lix 2.95.4.
let
  errorMarker = "evalanche target error: ";

  inherit (builtins)
    attrNames
    filter
    head
    isAttrs
    isFunction
    isList
    isPath
    isString
    mapAttrs
    typeOf
    ;

  fail = source: message: throw "${errorMarker}hints of ${source}: ${message}";

  ref = {
    t = "ref";
    v = null;
  };

  coerced = v: (v.type or null) == "derivation" || v ? outPath || v ? __toString || v ? __functor;

  walk =
    v:
    if isFunction v then
      ref
    else if isPath v then
      {
        t = "path";
        v = toString v;
      }
    else if isAttrs v then
      if coerced v then
        ref
      else if attrNames v == [ "nix" ] && isString v.nix then
        {
          t = "nix";
          v = v.nix;
        }
      else
        {
          t = "attrs";
          v = mapAttrs (_: walk) v;
        }
    else if isList v then
      {
        t = "list";
        v = map walk v;
      }
    else if isString v && builtins.hasContext v then
      ref
    else
      {
        t = typeOf v;
        inherit v;
      };

  topFields = [
    "options"
    "types"
    "expect"
    "python"
  ];

  # A table of hints, `options` or `types`. Each hint is an attrset of fields
  # and each field value is walked.
  table =
    source: name: set:
    if !isAttrs set then
      fail source "`${name}` must be an attrset, got a ${typeOf set}"
    else
      mapAttrs (
        key: hint:
        if isAttrs hint && !coerced hint then
          mapAttrs (_: walk) hint
        else
          fail source "`${name}.\"${key}\"` must be an attrset of fields, got a ${typeOf hint}"
      ) set;

  expectList =
    source: list:
    if !isList list then
      fail source "`expect` must be a list, got a ${typeOf list}"
    else
      map (
        entry:
        if isAttrs entry && !coerced entry then
          mapAttrs (_: walk) entry
        else
          fail source "each `expect` entry must be an attrset, got a ${typeOf entry}"
      ) list;

  python =
    source: value:
    if isPath value || isString value then
      toString value
    else
      fail source "`python` must be a path, got a ${typeOf value}";

  # The type that `steps` lead to from the root of `ev`, the evaluated
  # target, as `check` describes.
  typeAt =
    lib: ev: steps:
    let
      step =
        type: s:
        if s ? option then
          (lib.attrByPath s.option null (if builtins.isNull type then ev.options else type.getSubOptions [ ]))
          .type
        else if s ? nested then
          type.nestedTypes.${s.nested}
        else
          ev._module.freeformType;
    in
    builtins.foldl' step null steps;
in
{
  inherit errorMarker;

  # The walked hint set `hints`. `source` names it in messages.
  read =
    source: hints:
    let
      unknown = filter (n: !(builtins.elem n topFields)) (attrNames hints);
    in
    if !isAttrs hints || coerced hints then
      fail source "expected an attrset, got a ${typeOf hints}"
    else if unknown != [ ] then
      fail source "unknown attribute `${head unknown}`, expected one of ${
        builtins.concatStringsSep ", " (map (n: "`${n}`") topFields)
      }"
    else
      {
        options = table source "options" (hints.options or { });
        types = table source "types" (hints.types or { });
        expect = expectList source (hints.expect or [ ]);
        python = if hints ? python then python source hints.python else null;
      };

  # Whether each literal passes the `check` of the type it is written for.
  # `steps` lead from the root to the type: `{ option = [ ... ]; }` selects
  # an option from the root options or from `getSubOptions`, `{ nested =
  # edge; }` follows `nestedTypes`, and `{ freeform = true; }` takes the
  # root freeform type. A throw inside `check` counts as a failed check.
  check =
    target: items:
    let
      ev = target.extend [ ];
      ok =
        type: value:
        let
          r = builtins.tryEval (type.check value);
        in
        r.success && r.value;
    in
    map (item: ok (typeAt target.lib ev item.steps) item.value) items;

  # The `apply` of a removed option, which throws the replacement text that
  # `mkRemovedOptionModule` was given. `steps` lead to the type that declares
  # the option, or are empty for a root option.
  removedApply =
    target: steps: option:
    let
      ev = target.extend [ ];
      parent = typeAt target.lib ev steps;
      options = if builtins.isNull parent then ev.options else parent.getSubOptions [ ];
    in
    (target.lib.attrByPath option null options).apply null;
}
