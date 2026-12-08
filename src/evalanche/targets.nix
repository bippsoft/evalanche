# Target loading. Every function here returns a normalised target
#
#   { name; kind; lib; libSource; libRoot; libRootSource; hints; budget;
#     select; selectSource; exclude; excludeSource; derived; derivedSource;
#     extend; }
#
# with `modules`, `specialArgs` and `class` on the `modules` kind and
# `configuration` on the `configuration` kind. `extend generated` gives the
# `evalModules` result with the generated modules appended.
#
# or throws a message that starts with `errorMarker`, which the Python side
# reports as a target error.
{ pinnedLib }:
let
  errorMarker = "evalanche target error: ";

  fail = name: message: throw "${errorMarker}target `${name}`: ${message}";

  # Arguments that `lib.evalModules` passes to every module itself.
  moduleSystemArgs = [
    "lib"
    "config"
    "options"
    "specialArgs"
    "_class"
    "_prefix"
  ];

  modulesFields = [
    "kind"
    "modules"
    "lib"
    "libRoot"
    "specialArgs"
    "class"
    "hints"
    "budget"
    "derived"
  ];

  budgetFields = [
    "maxExamples"
    "timeBudget"
  ];

  # The error of a `budget` attribute, or null when it is valid. A key set
  # to null counts as not set.
  budgetError =
    budget:
    let
      unknown = builtins.filter (attr: !builtins.elem attr budgetFields) (builtins.attrNames budget);
      maxExamples = budget.maxExamples or null;
      timeBudget = budget.timeBudget or null;
    in
    if !builtins.isAttrs budget then
      "attribute `budget` must be an attrset, got a ${typeName budget}"
    else if unknown != [ ] then
      "attribute `budget` has the unknown key `${builtins.head unknown}`, expected `maxExamples` or `timeBudget`"
    else if maxExamples == null && timeBudget == null then
      "attribute `budget` sets neither `maxExamples` nor `timeBudget`"
    else if maxExamples != null && !builtins.isInt maxExamples then
      "attribute `budget.maxExamples` must be an integer, got a ${typeName maxExamples}"
    else if maxExamples != null && maxExamples <= 0 then
      "attribute `budget.maxExamples` must be above zero, got ${toString maxExamples}"
    else if timeBudget != null && !(builtins.isInt timeBudget || builtins.isFloat timeBudget) then
      "attribute `budget.timeBudget` must be a number, got a ${typeName timeBudget}"
    else if timeBudget != null && timeBudget <= 0 then
      "attribute `budget.timeBudget` must be above zero, got ${builtins.toJSON timeBudget}"
    else
      null;

  typeName = builtins.typeOf;

  # The directory of the lib in use, read from the position of
  # `lib.modules.evalModules`. It stays in `lib/modules.nix` after
  # `lib.extend` and `lib // { }`, while `lib.evalModules` can point at an
  # overlay. A lib without `lib.modules` gives null.
  detectLibRoot =
    lib:
    let
      position =
        if builtins.isAttrs (lib.modules or null) then
          builtins.unsafeGetAttrPos "evalModules" lib.modules
        else
          null;
    in
    if position == null then null else dirOf position.file;

  # The prefixes of an option selection, as a list of lists of strings, or
  # the error text.
  prefixesError =
    what: prefixes:
    if !builtins.isList prefixes then
      "${what} must be a list of option paths, got a ${typeName prefixes}"
    else if prefixes == [ ] then
      "${what} selects no options"
    else
      let
        bad = builtins.filter (
          prefix: !(builtins.isList prefix) || prefix == [ ] || !(builtins.all builtins.isString prefix)
        ) prefixes;
      in
      if bad != [ ] then
        "${what} must hold option paths written as non-empty lists of strings, such as `[ \"services\" \"nginx\" ]`"
      else
        null;

  # The error of a `derived` attribute or of `--derived` paths, or null.
  # Unlike a selection, the list may be empty, which turns derived paths
  # off.
  derivedError =
    what: paths:
    if !builtins.isList paths then
      "${what} must be a list of attribute paths, got a ${typeName paths}"
    else if
      builtins.any (
        path: !(builtins.isList path) || path == [ ] || !(builtins.all builtins.isString path)
      ) paths
    then
      "${what} must hold attribute paths written as non-empty lists of strings, such as `[ \"system\" \"build\" \"toplevel\" ]`"
    else
      null;

  # The error of an `exclude` attribute or of `--exclude` paths, or null.
  # A path may hold `<name>` and `*` steps, which cross into types.
  excludeError =
    what: paths:
    if !builtins.isList paths then
      "${what} must be a list of option paths, got a ${typeName paths}"
    else if
      builtins.any (
        path: !(builtins.isList path) || path == [ ] || !(builtins.all builtins.isString path)
      ) paths
    then
      "${what} must hold option paths written as non-empty lists of strings, such as `[ \"services\" \"autorandr\" ]`"
    else
      null;

  # The derived paths a configuration gets without the field: the NixOS
  # and nix-darwin system derivation when the configuration has one.
  defaultDerived =
    config:
    if pinnedLib.hasAttrByPath [ "system" "build" "toplevel" ] config then
      [
        [
          "system"
          "build"
          "toplevel"
        ]
      ]
    else
      [ ];

  # The module that `extendModules` adds to a configuration so that its
  # `lib` can be read from `config._module.args`.
  probeModule =
    { lib, ... }:
    {
      _file = "evalanche probe module";
      _module.args.evalancheLib = lib;
    };

  # The fields that every kind shares: hints, budget, libRoot, the
  # selection, the exclusions and the derived paths. `select` is the
  # `--select` override or null, `exclude` the `--exclude` override or null,
  # and `derived` the `--derived` or `--no-derived` override or null.
  # `derivedDefault` is a function, so a field or a flag never evaluates
  # the configuration to find the default.
  common =
    {
      name,
      raw,
      lib,
      libSource,
      select,
      selectField,
      exclude,
      excludeField,
      derived,
      derivedDefault,
    }:
    let
      detected = detectLibRoot lib;
      declared = raw ? libRoot;
      # `toString` keeps a declared path where it is, while string
      # interpolation would copy it to the store outside the target root.
      libRoot = if declared then toString raw.libRoot else detected;
    in
    {
      inherit name lib libSource;
      # The directory the lib in use lives in, when it is known, so that
      # trace frames inside it are not taken for target frames. A declared
      # `libRoot` wins over detection.
      inherit libRoot;
      libRootSource =
        if declared then
          "declared"
        else if detected != null then
          "detected"
        else
          null;
      hints = raw.hints or { };
      # The target budget with both keys, or null without one.
      budget =
        if raw ? budget then
          {
            maxExamples = raw.budget.maxExamples or null;
            timeBudget = raw.budget.timeBudget or null;
          }
        else
          null;
      # The option selection, a list of prefixes, or null for every option.
      # `--select` replaces the field.
      select = if select != null then select else selectField;
      selectSource =
        if select != null then
          "flag"
        else if selectField != null then
          "field"
        else
          null;
      # The option paths left out of export, generation and forcing (#26),
      # a list that may be empty. `--exclude` replaces the field.
      exclude =
        if exclude != null then
          exclude
        else if excludeField != null then
          excludeField
        else
          [ ];
      excludeSource =
        if exclude != null then
          "flag"
        else if excludeField != null then
          "field"
        else
          null;
      # The derived paths, compared by `merge` and `differential` and
      # forced by every property (#63). `--derived` and `--no-derived`
      # replace the field, and the field replaces the default.
      derived =
        if derived != null then
          derived
        else if raw ? derived then
          raw.derived
        else
          derivedDefault null;
      derivedSource =
        if derived != null then
          "flag"
        else if raw ? derived then
          "field"
        else
          "default";
    };

  # The error of the fields every kind shares, or null.
  commonError =
    raw:
    if raw ? libRoot && !builtins.isPath raw.libRoot then
      "attribute `libRoot` must be a path, got a ${typeName raw.libRoot}"
    else if raw ? libRoot && !builtins.pathExists raw.libRoot then
      "attribute `libRoot` names `${toString raw.libRoot}`, which does not exist"
    else if raw ? libRoot && builtins.readFileType raw.libRoot != "directory" then
      "attribute `libRoot` names `${toString raw.libRoot}`, which is not a directory"
    else if !builtins.isAttrs (raw.hints or { }) then
      "attribute `hints` must be an attrset, got a ${typeName raw.hints}"
    else if raw ? budget && budgetError raw.budget != null then
      budgetError raw.budget
    else if raw ? derived && derivedError "attribute `derived`" raw.derived != null then
      derivedError "attribute `derived`" raw.derived
    else
      null;

  # Validate a target attrset and dispatch on its kind. `defaultLib` is used
  # when a `modules` target omits `lib`, and `defaultLibSource` names where
  # it came from. `select` is the `--select` override, and `exclude` the
  # `--exclude` override, or null.
  normalise =
    {
      name,
      raw,
      defaultLib,
      defaultLibSource,
      select ? null,
      exclude ? null,
      derived ? null,
    }:
    let
      kind = raw.kind or "modules";
    in
    if !builtins.isAttrs raw then
      fail name "expected an attrset, got a ${typeName raw}"
    else if !builtins.isString kind then
      fail name "attribute `kind` must be a string, got a ${typeName kind}"
    else if kind == "modules" then
      normaliseModules {
        inherit
          name
          raw
          defaultLib
          defaultLibSource
          select
          exclude
          derived
          ;
      }
    else if kind == "configuration" then
      normaliseConfiguration {
        inherit
          name
          raw
          select
          exclude
          derived
          ;
      }
    else
      fail name "attribute `kind` has the unknown value \"${kind}\", expected \"modules\" or \"configuration\"";

  unknownError =
    fields: raw:
    let
      unknown = builtins.filter (attr: !builtins.elem attr fields) (builtins.attrNames raw);
    in
    if unknown == [ ] then
      null
    else
      "unknown attribute `${builtins.head unknown}`, expected one of ${
        builtins.concatStringsSep ", " (map (attr: "`${attr}`") fields)
      }";

  normaliseModules =
    {
      name,
      raw,
      defaultLib,
      defaultLibSource,
      select,
      exclude,
      derived,
    }:
    let
      lib = raw.lib or defaultLib;
      specialArgs = raw.specialArgs or { };
      class = raw.class or null;
    in
    if unknownError modulesFields raw != null then
      fail name (unknownError modulesFields raw)
    else if !(raw ? modules) then
      fail name "missing attribute `modules`"
    else if !builtins.isList raw.modules then
      fail name "attribute `modules` must be a list, got a ${typeName raw.modules}"
    else if !builtins.isAttrs lib then
      fail name "attribute `lib` must be an attrset, got a ${typeName lib}"
    else if !(lib ? evalModules) then
      fail name "attribute `lib` has no `evalModules`"
    else if raw ? libRoot && !(raw ? lib) then
      fail name "attribute `libRoot` is set without `lib`"
    else if !builtins.isAttrs specialArgs then
      fail name "attribute `specialArgs` must be an attrset, got a ${typeName raw.specialArgs}"
    else if !(builtins.isNull class || builtins.isString class) then
      fail name "attribute `class` must be a string or null, got a ${typeName raw.class}"
    else if commonError raw != null then
      fail name (commonError raw)
    else
      common {
        inherit
          name
          raw
          lib
          select
          exclude
          derived
          ;
        libSource = if raw ? lib then "target" else defaultLibSource;
        selectField = null;
        excludeField = null;
        derivedDefault = _: [ ];
      }
      // {
        kind = "modules";
        inherit (raw) modules;
        inherit specialArgs class;
        # The `evalModules` result with `generated` appended to the modules.
        # `class` is passed only when set, so that a `lib` without the
        # argument still works.
        extend =
          generated:
          lib.evalModules (
            {
              modules = raw.modules ++ generated;
              inherit specialArgs;
            }
            // (if class == null then { } else { inherit class; })
          );
      };

  normaliseConfiguration =
    {
      name,
      raw,
      select,
      exclude,
      derived,
    }:
    let
      configuration = raw.configuration;
      # The configuration with the probe module and `generated` added.
      extend =
        generated:
        configuration.extendModules {
          modules = [ probeModule ] ++ generated;
        };
    in
    if unknownError configurationFields raw != null then
      fail name (
        unknownError configurationFields raw
        + (
          if
            builtins.elem (unknownAttr configurationFields raw) [
              "lib"
              "specialArgs"
              "class"
              "modules"
            ]
          then
            ". A configuration already fixes its `lib`, `specialArgs`, `class` and modules"
          else
            ""
        )
      )
    else if !(raw ? configuration) then
      fail name "missing attribute `configuration`"
    else if !builtins.isAttrs configuration then
      fail name "attribute `configuration` must be an `evalModules` result, got a ${typeName configuration}"
    else if !builtins.isFunction (configuration.extendModules or null) then
      fail name "attribute `configuration` has no `extendModules`, so it is not an `evalModules` result"
    else if select == null && !(raw ? options) then
      fail name "missing attribute `options`, the option paths to fuzz, such as `[ [ \"services\" \"nginx\" ] ]`"
    else if raw ? options && prefixesError "attribute `options`" raw.options != null then
      fail name (prefixesError "attribute `options`" raw.options)
    else if raw ? exclude && excludeError "attribute `exclude`" raw.exclude != null then
      fail name (excludeError "attribute `exclude`" raw.exclude)
    else if commonError raw != null then
      fail name (commonError raw)
    else
      common {
        inherit
          name
          raw
          select
          exclude
          derived
          ;
        lib = (extend [ ])._module.args.evalancheLib;
        libSource = "configuration";
        selectField = raw.options or null;
        excludeField = raw.exclude or null;
        derivedDefault = _: defaultDerived (extend [ ]).config;
      }
      // {
        kind = "configuration";
        inherit configuration extend;
      };

  configurationFields = [
    "kind"
    "configuration"
    "options"
    "exclude"
    "hints"
    "budget"
    "libRoot"
    "derived"
  ];

  unknownAttr =
    fields: raw:
    builtins.head (builtins.filter (attr: !builtins.elem attr fields) (builtins.attrNames raw));

  # The error of a selection that names something the configuration lacks,
  # or null. A prefix may stop at an option or at an attrset of options.
  selectionError =
    target:
    let
      options = (target.extend [ ]).options;
      what = if target.selectSource == "flag" then "`--select`" else "attribute `options`";
      missing =
        set: prefix:
        if prefix == [ ] || (set._type or null) == "option" then
          false
        else if builtins.isAttrs set && set ? ${builtins.head prefix} then
          missing set.${builtins.head prefix} (builtins.tail prefix)
        else
          true;
      bad = builtins.filter (missing options) target.select;
    in
    if target.select == null || bad == [ ] then
      null
    else
      "${what} names `${pinnedLib.showOption (builtins.head bad)}`, which is not an option or a set of options";

  # The error of a derived path that names nothing in the configuration, or
  # null.
  derivedPathError =
    target:
    let
      config = (target.extend [ ]).config;
      what = if target.derivedSource == "flag" then "`--derived`" else "attribute `derived`";
      bad = builtins.filter (path: !pinnedLib.hasAttrByPath path config) target.derived;
    in
    if target.derived == [ ] || bad == [ ] then
      null
    else
      "${what} names `${pinnedLib.showOption (builtins.head bad)}`, which is not an attribute of the configuration";

  flakeDefaults =
    flake:
    if flake.inputs ? nixpkgs then
      {
        defaultLib = flake.inputs.nixpkgs.lib;
        defaultLibSource = "inputs.nixpkgs";
      }
    else
      {
        defaultLib = pinnedLib;
        defaultLibSource = "pinned";
      };

  pinnedDefaults = {
    defaultLib = pinnedLib;
    defaultLibSource = "pinned";
  };

  flakeTargets =
    ref: flake:
    if flake ? evalancheTargets then
      flake.evalancheTargets
    else
      throw "${errorMarker}flake `${ref}` has no output `evalancheTargets`";

  fileTargets =
    file:
    let
      targets = import file;
    in
    if builtins.isAttrs targets then
      targets
    else
      throw "${errorMarker}target file `${toString file}` must hold an attrset of targets, got a ${typeName targets}";

  pick =
    where: targets: name:
    if targets ? ${name} then
      targets.${name}
    else
      throw "${errorMarker}${where} has no target `${name}`. Available: ${
        if targets == { } then "none" else builtins.concatStringsSep ", " (builtins.attrNames targets)
      }";

  # Shorthand modules get a fallback for every required argument they declare
  # that the module system does not supply. The fallback throws only when the
  # argument is used, and any definition of `_module.args` overrides it.
  missingArgModule =
    path:
    let
      module = import path;
      required = builtins.attrNames (
        builtins.removeAttrs (pinnedLib.filterAttrs (_: hasDefault: !hasDefault) (
          builtins.functionArgs module
        )) moduleSystemArgs
      );
    in
    {
      _file = "evalanche path shorthand";
      _module.args = builtins.listToAttrs (
        map (arg: {
          name = arg;
          value = pinnedLib.mkOptionDefault (
            throw "${errorMarker}module `${toString path}` needs the argument `${arg}`, which the path shorthand does not provide. Write a target file that sets `specialArgs.${arg}` and run it with `-f FILE NAME`."
          );
        }) (if builtins.isFunction module then required else [ ])
      );
    };

  describe = target: {
    inherit (target) name kind;
    lib = {
      source = target.libSource;
      version = target.lib.version or null;
    };
  };
  forcing = import ./force.nix;

  # The value at a dotted attribute path of a flake. A configuration is
  # wrapped as a `configuration` target, an attrset with `kind` is read as a
  # target, and anything else is a target error.
  atPath =
    ref: flake: path:
    let
      shown = pinnedLib.showOption path;
      value = pinnedLib.attrByPath path missing flake;
      missing = throw "${errorMarker}flake `${ref}` has no attribute `${shown}`";
    in
    if builtins.isAttrs value && (value._type or null) == "configuration" then
      {
        kind = "configuration";
        configuration = value;
      }
    else if builtins.isAttrs value && value ? kind then
      value
    else if builtins.isAttrs value then
      throw "${errorMarker}`${shown}` of flake `${ref}` is an attrset with neither `_type = \"configuration\"` nor `kind`, so it is neither a configuration nor a target"
    else
      throw "${errorMarker}`${shown}` of flake `${ref}` is a ${typeName value}, not a configuration or a target";
in
rec {
  inherit errorMarker;

  # `select` is the `--select` override in each of these, or null,
  # `derived` the `--derived` or `--no-derived` override, or null, and
  # `exclude` the `--exclude` override, or null.
  fromFlake =
    ref: flake: name: select: derived: exclude:
    normalise (
      {
        inherit
          name
          select
          derived
          exclude
          ;
        raw = pick "flake `${ref}`" (flakeTargets ref flake) name;
      }
      // flakeDefaults flake
    );

  # A dotted fragment, `FLAKEREF#a.b.c`, read as an attribute path.
  fromFlakePath =
    ref: flake: path: select: derived: exclude:
    let
      raw = atPath ref flake path;
      name = pinnedLib.showOption path;
    in
    if raw.kind == "configuration" && !(raw ? options) && select == null then
      fail name "a configuration needs an option selection, given with `--select PATH`, such as `--select services.nginx`"
    else
      normalise (
        {
          inherit
            name
            raw
            select
            derived
            exclude
            ;
        }
        // flakeDefaults flake
      );

  fromFile =
    file: name: select: derived: exclude:
    normalise (
      {
        inherit
          name
          select
          derived
          exclude
          ;
        raw = pick "target file `${toString file}`" (fileTargets file) name;
      }
      // pinnedDefaults
    );

  fromPaths =
    name: paths: select: derived: exclude:
    normalise (
      {
        inherit
          name
          select
          derived
          exclude
          ;
        raw.modules = paths ++ map missingArgModule paths;
      }
      // pinnedDefaults
    );

  listFlake =
    ref: flake:
    map (name: describe (fromFlake ref flake name null null null)) (
      builtins.attrNames (flakeTargets ref flake)
    );

  listFile =
    file: map (name: describe (fromFile file name null null null)) (builtins.attrNames (fileTargets file));

  inherit describe;

  # What loading reads: the description, the root of the lib in use, the
  # target budget, the selection, the derived paths, and whether the target
  # declares `assertions`. A selection or a derived path that names
  # something the target lacks is a target error here.
  loadInfo =
    target:
    let
      error = selectionError target;
      pathError = derivedPathError target;
    in
    if error != null then
      fail target.name error
    else if pathError != null then
      fail target.name pathError
    else
      describe target
      // {
        inherit (target)
          libRoot
          libRootSource
          budget
          select
          selectSource
          exclude
          excludeSource
          derived
          derivedSource
          ;
        # Loading evaluates the modules of a `modules` target only for a
        # selection, since a flake input that loading does not read is
        # fetched by the schema export under configuration isolation. Without a
        # selection the schema tells, and this is null.
        assertions =
          if target.kind == "configuration" || target.select != null then
            (target.extend [ ]).options ? assertions
          else
            null;
      };

  # Where the store copy of a flake lives. `dir` is the flake directory
  # relative to the source root, which is empty unless the ref has `?dir=`.
  flakeSource =
    flake:
    let
      root = toString flake.sourceInfo.outPath;
      path = toString flake.outPath;
    in
    {
      inherit root;
      inherit (flake.sourceInfo) narHash;
      dir = if path == root then "" else pinnedLib.removePrefix "${root}/" path;
    };

  # The evaluation of a target with generated modules appended. Each entry of
  # `generated` is the path of a generated file, which holds a function of
  # the target that returns a module, so that generated text is evaluated
  # where `target` is bound. The result is the configuration without
  # `_module`, cut to the option selection when there is one, without the
  # excluded paths and the removed ones the schema export found, with every
  # derivation replaced by its `outPath` by `force.nix`, and then forced by
  # `--strict`. When the target declares `options.assertions`, the
  # configuration is checked with `lib.asserts.checkAssertWarn` first, so
  # that a failed assertion fails the evaluation. A configuration target
  # reads its `lib` from the probe module of the same evaluation.
  #
  # With derived paths the result is `{ value; derived; }`, where `value`
  # is the forced configuration and `derived` comes from `forcing.derive`.
  # `deepSeq` forces `value` first, so an error in the selection shows
  # before an error in a derived path, although `--json` prints `derived`
  # first. Without derived paths the result is the forced configuration.
  evaluate =
    target: generated:
    let
      result = target.extend (map (file: import file target) generated);
      lib = if target.kind == "configuration" then result._module.args.evalancheLib else target.lib;
      config = builtins.removeAttrs result.config [ "_module" ];
      checked =
        if result.options ? assertions then
          (lib.asserts.checkAssertWarn or pinnedLib.asserts.checkAssertWarn) result.config.assertions
            (result.config.warnings or [ ])
            config
        else
          config;
      selected =
        if target.select == null then checked else forcing.select result.options target.select checked;
      value = forcing.force (forcing.exclude (target.exclude ++ target.removed or [ ]) selected);
    in
    if target.derived == [ ] then
      value
    else
      builtins.deepSeq value {
        inherit value;
        derived = forcing.derive result.config target.derived;
      };

  # The option schema of a target. `args` holds the optional arguments of
  # `schema.nix`, such as `fingerprintDepth`. The selection limits the
  # export to its subtrees.
  schema =
    target: args:
    import ./schema.nix (
      {
        target =
          if target.kind == "configuration" then
            {
              inherit (target) kind configuration lib;
            }
          else
            {
              inherit (target)
                kind
                modules
                lib
                specialArgs
                class
                ;
            };
        inherit (target) select exclude;
      }
      // args
    );
}
