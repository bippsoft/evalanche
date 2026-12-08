# Export the option tree of a target as JSON-safe data. A `modules` target
# is `{ kind ? "modules"; modules; lib; specialArgs ? { }; class ? null; }`
# and a `configuration` target is `{ kind = "configuration"; configuration; lib; }`,
# where `configuration` is an `evalModules` result.
#
# Every distinct type node is emitted once in `types` under an id and is
# referenced by that id. The id hashes the node unrolled until it repeats an
# ancestor, so a recursive type gets a finite id. A repeat is found with a key
# that looks `fingerprintDepth` levels deep. The walk does not expand a node
# whose id equals the id of one of its ancestors. Two different nodes that
# would get the same id make the export fail.
#
# Usage:
#   nix-instantiate --eval --strict --json src/evalanche/schema.nix --arg target 'import ./target.nix'
#
# `evalanche schema TARGET` runs it on a target loaded by `targets.nix`.
#
# docs/schema.md describes the output, the ids and the fields left out.
{
  target,
  fingerprintDepth ? 3,
  # Option-path prefixes to export, such as `[ [ "services" "nginx" ] ]`.
  # `null` exports every option. Only the selected subtrees are forced.
  select ? null,
  # Root option paths left out of the export, and the root option after
  # which the export resumes. The driver in `export.py` sets both after an
  # abort.
  skip ? [ ],
  after ? null,
  # Option paths left out of the export, each a list of strings from the
  # option root in placeholder form, such as
  # `[ "specialisation" "<name>" "configuration" "services" "autorandr" ]`.
  # A path may cross into a type through `<name>` and `*` steps, which
  # match as path hints do (docs/hints.md).
  exclude ? [ ],
}:
let
  inherit (target) lib;
  inherit (builtins)
    attrNames
    attrValues
    concatMap
    filter
    foldl'
    hashString
    head
    isAttrs
    isList
    mapAttrs
    substring
    toJSON
    typeOf
    ;

  configurationKind = (target.kind or "modules") == "configuration";

  checkTarget =
    let
      known =
        if configurationKind then
          [
            "kind"
            "configuration"
            "lib"
          ]
        else
          [
            "kind"
            "modules"
            "lib"
            "specialArgs"
            "class"
          ];
      unknown = filter (n: !(lib.elem n known)) (attrNames target);
    in
    if unknown != [ ] then
      throw "target has unknown attribute `${head unknown}'"
    else if
      !(lib.elem (target.kind or "modules") [
        "modules"
        "configuration"
      ])
    then
      throw "target kind `${target.kind}' is not supported"
    else
      true;

  # A `configuration` target is an `evalModules` result already. A `modules`
  # target passes `class` only when set, as `targets.nix` does, so that a
  # `lib` without the argument still works.
  ev =
    if configurationKind then
      target.configuration
    else
      lib.evalModules (
        {
          inherit (target) modules;
          specialArgs = target.specialArgs or { };
        }
        // lib.optionalAttrs ((target.class or null) != null) { inherit (target) class; }
      );

  isScalar =
    v:
    lib.elem (typeOf v) [
      "null"
      "bool"
      "int"
      "float"
      "string"
    ];

  # A payload value is kept when it is a scalar or a list. A list element that
  # is not a scalar becomes a marker naming its Nix type. Attrsets, functions
  # and types are dropped. Types reach the schema through `nested` instead.
  payloadValue =
    v:
    if isScalar v then
      v
    else
      map (
        x:
        if isScalar x then
          x
        else
          {
            unserialisable = typeOf x;
          }
      ) v;

  payloadOf =
    t:
    let
      p = t.functor.payload or null;
    in
    if !isAttrs p then
      { }
    else
      mapAttrs (_: payloadValue) (
        lib.filterAttrs (
          n: v:
          !(lib.elem n [
            "elemType"
            "modules"
            "staticModules"
          ])
          && (isScalar v || isList v)
        ) p
      );

  # Types whose sub-options are part of the node. For every other type
  # `getSubOptions` only forwards to a nested type.
  hasOptions =
    t:
    lib.elem t.functor.name [
      "submodule"
      "deferredModuleWith"
      "attrTag"
    ];

  # `attrTag` keeps its tags as option declarations in `nestedTypes`, and
  # they are walked as options.
  nestedOf =
    t: if t.functor.name == "attrTag" then { } else lib.filterAttrs (_: lib.isOptionType) t.nestedTypes;

  # Options below a nested attrset of declarations, as a list sorted by path.
  # `_module` and `_freeformOptions` are dropped. The freeform type is
  # reached through `nestedTypes.freeformType`.
  collectOptions =
    path: set:
    concatMap (
      n:
      let
        v = set.${n};
      in
      if
        lib.elem n [
          "_module"
          "_freeformOptions"
        ]
      then
        [ ]
      else if lib.isOption v then
        [
          {
            path = path ++ [ n ];
            option = v;
          }
        ]
      else if isAttrs v then
        collectOptions (path ++ [ n ]) v
      else
        [ ]
    ) (attrNames set);

  isPrefix = p: q: builtins.length p <= builtins.length q && lib.take (builtins.length p) q == p;

  # An option declared by `mkRemovedOptionModule`, which every definition
  # fails by design: invisible, with `apply`, of type `unspecified`, and
  # without a description or a default. Renamed options keep a description
  # and stay.
  isRemoved =
    o:
    (o.visible or true) == false
    && o ? apply
    && !(o ? description)
    && !(o ? default)
    && o.type.name == "unspecified";

  # Options with removed ones and excluded ones split off. `ex` holds the
  # exclusions relative to the options. An option goes when an exclusion is
  # a prefix of its path, and otherwise keeps the rest of each exclusion its
  # path is a prefix of in `ex`. `removed` holds the paths of removed
  # options and `excluded` the exclusions that took at least one option.
  pruneOptions =
    ex: opts:
    let
      hits = o: filter (e: isPrefix e o.path) ex;
      kept = filter (o: hits o == [ ] && !isRemoved o.option) opts;
    in
    {
      kept = map (
        o:
        o
        // {
          ex = map (lib.drop (builtins.length o.path)) (
            filter (e: builtins.length e > builtins.length o.path && isPrefix o.path e) ex
          );
        }
      ) kept;
      removed = map (o: o.path) (filter (o: hits o == [ ] && isRemoved o.option) opts);
      excluded = filter (e: lib.any (o: isPrefix e o.path) opts) ex;
    };

  subOptionsOf =
    ex: t:
    if hasOptions t then
      pruneOptions ex (collectOptions [ ] (t.getSubOptions [ ]))
    else
      {
        kept = [ ];
        removed = [ ];
        excluded = [ ];
      };

  # The path steps a nested edge adds, as path hints read them: `<name>` or
  # the type's own placeholder below an attrset, `*` below a list, `*` then
  # `<name>` below `attrListOf`, and none through `either`, `coercedTo`,
  # `nullOr`, `unique`, `functionTo` and a freeform type. Any other edge is
  # null, and no exclusion passes it.
  edgeSteps =
    t: edge:
    let
      name = head (lib.splitString " " t.name);
      functor = t.functor.name;
      payload = t.functor.payload or null;
      placeholder = if isAttrs payload then payload.placeholder or null else null;
    in
    if edge == "freeformType" then
      [ ]
    else if lib.elem name [ "attrsOf" "lazyAttrsOf" ] && functor == "attrsWith" then
      [ "<${if placeholder == null then "name" else placeholder}>" ]
    else if functor == "listOf" then
      [ "*" ]
    else if name == "attrListOf" && functor == "attrListOf" then
      [
        "*"
        "<name>"
      ]
    else if
      lib.elem name [
        "either"
        "coercedTo"
        "nullOr"
        "unique"
        "functionTo"
      ]
      && functor == name
    then
      [ ]
    else
      null;

  # The exclusions that continue through a nested edge.
  nestedEx =
    ex: t: edge:
    let
      steps = edgeSteps t edge;
      n = builtins.length steps;
    in
    if ex == [ ] || steps == null then
      [ ]
    else
      map (lib.drop n) (filter (e: builtins.length e > n && lib.take n e == steps) ex);

  # The trail is the option path of a node in placeholder form. Reading a
  # node's metadata can abort, and the trail of the innermost node then
  # shows in the error trace as an `evalanche-path` line, which the driver
  # in `export.py` reports.
  nestedTrail = t: edge: trail: trail ++ (if edgeSteps t edge == null then [ "?" ] else edgeSteps t edge);
  withTrail = trail: builtins.addErrorContext "evalanche-path ${toJSON trail}";

  # The `removed` and `excluded` fields of a node, set only when not empty,
  # so that the ids of other nodes do not change.
  pruneFields =
    sub:
    lib.optionalAttrs (sub.removed != [ ]) { inherit (sub) removed; }
    // lib.optionalAttrs (sub.excluded != [ ]) { inherit (sub) excluded; };

  # A type can contain itself through `nestedTypes` alone. Its `description`
  # then recurses forever unless some node on the cycle sets one, and an
  # infinite recursion cannot be caught. A node that reaches such a cycle
  # gets `description = null` and `reachesTypeCycle = true`. Cycles are found
  # with a key that leaves `description` out and looks `fingerprintDepth`
  # edges deep.
  structuralKey =
    depth: t:
    hashString "sha256" (toJSON {
      inherit (t) name;
      functor = t.functor.name;
      payload = payloadOf t;
      nested = if depth == 0 then { } else mapAttrs (_: structuralKey (depth - 1)) (nestedOf t);
    });

  reachesTypeCycleFrom =
    ancestors: t:
    let
      key = structuralKey fingerprintDepth t;
    in
    lib.elem key ancestors
    || lib.any (reachesTypeCycleFrom (ancestors ++ [ key ])) (attrValues (nestedOf t));

  reachesTypeCycle = reachesTypeCycleFrom [ ];

  shallow =
    t:
    let
      cyclic = reachesTypeCycle t;
    in
    {
      inherit (t) name;
      description = if cyclic then null else t.description;
      reachesTypeCycle = cyclic;
      descriptionClass = t.descriptionClass or null;
      deprecationMessage = t.deprecationMessage or null;
      functor = t.functor.name;
      payload = payloadOf t;
      hasEmptyValue = t.emptyValue ? value;
      probes = probesOf t;
    };

  # Fixed values whose `check` result tells apart types that share their
  # metadata. `shellPackage` is `package` with a stricter `check`, and only
  # the probe separates the two. A throw caught by `tryEval` counts as false.
  # The value carries `name` and `outPath` since a custom package type can
  # read them in `check`, and a missing attribute is an error `tryEval` does
  # not catch.
  probesOf =
    t:
    if t.functor.name == "package" then
      {
        derivationWithoutShellPath =
          let
            r = builtins.tryEval (
              t.check {
                type = "derivation";
                name = "probe";
                outPath = "${builtins.storeDir}/00000000000000000000000000000000-probe";
              }
            );
          in
          r.success && r.value;
      }
    else
      { };

  idPrefix = t: head (lib.splitString " " t.name);

  # A bounded key used to spot a node that repeats one of its ancestors. It
  # covers the node's fields, nested types and sub-options down to
  # `fingerprintDepth` levels.
  repeatKey =
    ex: trail: depth: t:
    let
      sub = subOptionsOf ex t;
    in
    withTrail trail (
      hashString "sha256" (
        toJSON (
          shallow t
          // pruneFields sub
          // {
            nested =
              if depth == 0 then
                { }
              else
                mapAttrs (n: repeatKey (nestedEx ex t n) (nestedTrail t n trail) (depth - 1)) (nestedOf t);
            options = map (
              o:
              if depth == 0 then
                o.path
              else
                optionEntry o (repeatKey o.ex (trail ++ o.path) (depth - 1) o.option.type)
            ) sub.kept;
          }
        )
      )
    );

  # The node unrolled until a repeat key, with each repeat written as the
  # number of levels up to the node it repeats.
  unroll =
    ex: trail: stack: t:
    let
      key = repeatKey ex trail fingerprintDepth t;
      up = lib.lists.findFirstIndex (k: k == key) null (lib.reverseList stack);
      inner = stack ++ [ key ];
      sub = subOptionsOf ex t;
    in
    if up != null then
      { repeats = up + 1; }
    else
      shallow t
      // pruneFields sub
      // {
        nested = mapAttrs (n: unroll (nestedEx ex t n) (nestedTrail t n trail) inner) (nestedOf t);
        options = map (o: optionEntry o (unroll o.ex (trail ++ o.path) inner o.option.type)) sub.kept;
      };

  fingerprint =
    ex: trail: t:
    withTrail trail "${idPrefix t}-${substring 0 12 (hashString "sha256" (toJSON (unroll ex trail [ ] t)))}";

  mergeTables = foldl' (
    acc: t:
    let
      clash = filter (k: acc.${k} != t.${k}) (attrNames (builtins.intersectAttrs acc t));
    in
    if clash != [ ] then
      throw "two different type nodes share the id `${head clash}'. Raise fingerprintDepth. ${toJSON acc.${head clash}} ${toJSON t.${head clash}}"
    else
      acc // t
  ) { };

  optionEntry = o: typeId: {
    inherit (o) path;
    type = typeId;
    hasDefault = o.option ? default;
    readOnly = o.option.readOnly or false;
    internal = o.option.internal or false;
    visible = o.option.visible or true;
  };

  walkOptions =
    ancestors: trail: opts:
    let
      walked = map (o: o // { result = walk ancestors o.ex (trail ++ o.path) o.option.type; }) opts;
    in
    {
      entries = map (o: optionEntry o o.result.id) walked;
      table = mergeTables (map (o: o.result.table) walked);
    };

  walk =
    ancestors: ex: trail: t:
    let
      id = fingerprint ex trail t;
      inner = ancestors ++ [ id ];
      nested = mapAttrs (n: walk inner (nestedEx ex t n) (nestedTrail t n trail)) (nestedOf t);
      sub = subOptionsOf ex t;
      options = walkOptions inner trail sub.kept;
      node =
        shallow t
        // pruneFields sub
        // {
          nested = mapAttrs (_: r: r.id) nested;
        }
        // lib.optionalAttrs (hasOptions t) { options = options.entries; };
    in
    if lib.elem id ancestors then
      {
        inherit id;
        table = { };
      }
    else
      {
        inherit id;
        # The node is forced in the context of its trail, so that an abort
        # in its own metadata names it.
        table = withTrail trail (
          builtins.deepSeq node (
            mergeTables (
              [ { ${id} = node; } ] ++ map (r: r.table) (attrValues nested) ++ [ options.table ]
            )
          )
        );
      };

  # The root option attrset restricted to the selected prefixes. A prefix may
  # stop at an option or at an attrset of options, and it does not cross into
  # a type.
  selectPrefix =
    set: prefix:
    if prefix == [ ] || lib.isOption set then
      set
    else
      let
        n = head prefix;
      in
      if set ? ${n} then { ${n} = selectPrefix set.${n} (lib.tail prefix); } else { };

  selected =
    if select == null then
      ev.options
    else
      lib.foldl' lib.recursiveUpdate { } (map (selectPrefix ev.options) select);

  # Root options in path order, without excluded and removed ones, from the
  # one after `after`, without `skip`.
  pruned = pruneOptions exclude (collectOptions [ ] selected);
  allRoots = pruned.kept;
  resumed =
    if after == null then
      allRoots
    else
      let
        i = lib.lists.findFirstIndex (o: o.path == after) null allRoots;
      in
      if i == null then
        throw "root option `${lib.showOption after}' to resume after is not in the export"
      else
        lib.drop (i + 1) allRoots;
  roots = map (o: o // { result = walk [ ] o.ex o.path o.option.type; }) (
    filter (o: !(lib.elem o.path skip)) resumed
  );

  # Each root option is walked in order between two trace lines. The first
  # names the option before its walk, so after an abort the last one names
  # the option to skip. The second holds its entry and the types new to this
  # pass, so the driver keeps the work done before an abort. A record is
  # one `trace:` line holding `evalanche-schema` and a JSON object.
  record = r: "evalanche-schema ${toJSON r}";
  rootTable = foldl' (
    acc: o:
    builtins.trace
      (record {
        start = o.path;
        hasDefault = o.option ? default;
      })
      (
        let
          table = mergeTables [
            acc
            o.result.table
          ];
          new = removeAttrs o.result.table (attrNames (builtins.intersectAttrs o.result.table acc));
        in
        builtins.seq table (
          builtins.trace (record {
            done = o.path;
            entry = optionEntry o o.result.id;
            types = new;
          }) table
        )
      )
  ) { } roots;

  rootFreeform = ev._module.freeformType or null;
  freeform =
    if rootFreeform == null then
      null
    else
      builtins.trace (record { freeform = true; }) (walk [ ] [ ] [ ] rootFreeform);
in
assert checkTarget;
builtins.seq rootTable {
  schemaVersion = 4;
  # The root options the export skipped. The driver fills it in, since only
  # it sees the abort that made it skip one.
  skipped = [ ];
  # Root options declared by `mkRemovedOptionModule`, and the exclusions
  # that took at least one root option. Type nodes carry the same fields
  # for their own options.
  inherit (pruned) removed excluded;
  inherit fingerprintDepth;
  options = map (o: optionEntry o o.result.id) roots;
  freeformType = if freeform == null then null else freeform.id;
  types = mergeTables [
    rootTable
    (if freeform == null then { } else freeform.table)
  ];
}
