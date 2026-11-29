# Target loading. Every function here returns a normalised target
#
#   { name; kind; modules; lib; libSource; libRoot; libRootSource;
#     specialArgs; class; hints; budget; }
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

  # Validate a target attrset of the `modules` kind. `defaultLib` is used when
  # the target omits `lib`, and `defaultLibSource` names where it came from.
  normalise =
    {
      name,
      raw,
      defaultLib,
      defaultLibSource,
    }:
    let
      kind = raw.kind or "modules";
      unknown = builtins.filter (attr: !builtins.elem attr modulesFields) (builtins.attrNames raw);
      lib = raw.lib or defaultLib;
      detected = detectLibRoot lib;
      declared = raw ? libRoot;
      # `toString` keeps a declared path where it is, while string
      # interpolation would copy it to the store outside the target root.
      libRoot = if declared then toString raw.libRoot else detected;
    in
    if !builtins.isAttrs raw then
      fail name "expected an attrset, got a ${typeName raw}"
    else if !builtins.isString kind then
      fail name "attribute `kind` must be a string, got a ${typeName kind}"
    else if kind != "modules" then
      fail name "attribute `kind` has the unknown value \"${kind}\", expected \"modules\""
    else if unknown != [ ] then
      fail name "unknown attribute `${builtins.head unknown}`, expected one of ${
        builtins.concatStringsSep ", " (map (attr: "`${attr}`") modulesFields)
      }"
    else if !(raw ? modules) then
      fail name "missing attribute `modules`"
    else if !builtins.isList raw.modules then
      fail name "attribute `modules` must be a list, got a ${typeName raw.modules}"
    else if !builtins.isAttrs lib then
      fail name "attribute `lib` must be an attrset, got a ${typeName lib}"
    else if !(lib ? evalModules) then
      fail name "attribute `lib` has no `evalModules`"
    else if declared && !builtins.isPath raw.libRoot then
      fail name "attribute `libRoot` must be a path, got a ${typeName raw.libRoot}"
    else if declared && !(raw ? lib) then
      fail name "attribute `libRoot` is set without `lib`"
    else if declared && !builtins.pathExists raw.libRoot then
      fail name "attribute `libRoot` names `${libRoot}`, which does not exist"
    else if declared && builtins.readFileType raw.libRoot != "directory" then
      fail name "attribute `libRoot` names `${libRoot}`, which is not a directory"
    else if !builtins.isAttrs (raw.specialArgs or { }) then
      fail name "attribute `specialArgs` must be an attrset, got a ${typeName raw.specialArgs}"
    else if !(builtins.isNull (raw.class or null) || builtins.isString raw.class) then
      fail name "attribute `class` must be a string or null, got a ${typeName raw.class}"
    else if !builtins.isAttrs (raw.hints or { }) then
      fail name "attribute `hints` must be an attrset, got a ${typeName raw.hints}"
    else if raw ? budget && budgetError raw.budget != null then
      fail name (budgetError raw.budget)
    else
      {
        inherit name kind lib;
        inherit (raw) modules;
        libSource = if raw ? lib then "target" else defaultLibSource;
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
        specialArgs = raw.specialArgs or { };
        class = raw.class or null;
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
      };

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
in
rec {
  inherit errorMarker;

  fromFlake =
    ref: flake: name:
    normalise (
      {
        inherit name;
        raw = pick "flake `${ref}`" (flakeTargets ref flake) name;
      }
      // flakeDefaults flake
    );

  fromFile =
    file: name:
    normalise (
      {
        inherit name;
        raw = pick "target file `${toString file}`" (fileTargets file) name;
      }
      // pinnedDefaults
    );

  fromPaths =
    name: paths:
    normalise (
      {
        inherit name;
        raw.modules = paths ++ map missingArgModule paths;
      }
      // pinnedDefaults
    );

  listFlake =
    ref: flake:
    map (name: describe (fromFlake ref flake name)) (builtins.attrNames (flakeTargets ref flake));

  listFile = file: map (name: describe (fromFile file name)) (builtins.attrNames (fileTargets file));

  inherit describe;

  # What loading reads: the description, the root of the lib in use and the
  # target budget.
  loadInfo = target: describe target // { inherit (target) libRoot libRootSource budget; };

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
  # `_module`, forced by `--strict`. When the target declares
  # `options.assertions`, the configuration is checked with
  # `lib.asserts.checkAssertWarn` first, so that a failed assertion fails the
  # evaluation.
  evaluate =
    target: generated:
    let
      result = target.lib.evalModules (
        {
          modules = target.modules ++ map (file: import file target) generated;
          inherit (target) specialArgs;
        }
        // (if target.class == null then { } else { inherit (target) class; })
      );
      config = builtins.removeAttrs result.config [ "_module" ];
    in
    if result.options ? assertions then
      (target.lib.asserts.checkAssertWarn or pinnedLib.asserts.checkAssertWarn)
        result.config.assertions
        (result.config.warnings or [ ])
        config
    else
      config;

  # The option schema of a target. `args` holds the optional arguments of
  # `schema.nix`, such as `fingerprintDepth`.
  schema =
    target: args:
    import ./schema.nix (
      {
        target = {
          inherit (target)
            kind
            modules
            lib
            specialArgs
            class
            ;
        };
      }
      // args
    );
}
