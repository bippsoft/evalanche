"""Read targets from flakes, target files and module paths."""

import json
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from evalanche import harness, oneshot
from evalanche.evaluators import Evaluator, pinned_lib
from evalanche.outcome import Outcome, classify
from evalanche.stores import PrivateStores

TARGETS_NIX = Path(__file__).resolve().parent / "targets.nix"
ERROR_MARKER = "evalanche target error: "

# Baselines run once per evaluator with a long timeout and no heap cap. The
# fuzzing limits are derived from them.
BASELINE_LIMITS = harness.Limits(timeout=60.0, heap=None)


class TargetError(Exception):
    """A target that cannot be read or that fails its baseline evaluation."""


class UsageError(Exception):
    """A command line that names no valid target."""


def nix_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("${", "\\${")
    return f'"{escaped}"'


def nix_path(path: Path) -> str:
    """An absolute path literal that survives spaces and other characters."""
    return f"(/. + {nix_string(str(path))})"


def loader() -> str:
    return f"(import {nix_path(TARGETS_NIX)} {{ pinnedLib = import {nix_path(pinned_lib())}; }})"


@dataclass(frozen=True)
class Source:
    """Where targets come from, as a Nix expression and a label."""

    label: str
    flakes: bool


@dataclass(frozen=True)
class FlakeSource(Source):
    ref: str

    def flake(self) -> str:
        return f"(builtins.getFlake {nix_string(self.ref)})"


@dataclass(frozen=True)
class FileSource(Source):
    path: Path


Selection = tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class Target:
    """A target before loading. `expression` yields the normalised attrset.

    `select` is the option selection given with `--select`, a tuple of
    option-path prefixes, or None when the flag is not given. `derived`
    holds the attribute paths given with `--derived`, an empty tuple for
    `--no-derived`, or None when neither flag is given. `exclude` holds the
    option paths given with `--exclude`, which may have `<name>` and `*`
    steps, or None when the flag is not given.
    """

    name: str
    expression: str
    flakes: bool
    select: Selection | None = field(default=None, kw_only=True)
    derived: Selection | None = field(default=None, kw_only=True)
    exclude: Selection | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class PathsTarget(Target):
    """Path shorthand. `paths` are the module paths, resolved."""

    paths: tuple[Path, ...]


@dataclass(frozen=True)
class FileTarget(Target):
    """A target in a target file. `path` is the file, resolved."""

    path: Path
    attr: str


@dataclass(frozen=True)
class FlakeTarget(Target):
    """A flake target, which can be read again from another flake ref.

    `attr` is the fragment after `#`. `path` is None for `evalancheTargets`
    and the attribute path of a dotted fragment.
    """

    label: str
    ref: str
    attr: str
    path: tuple[str, ...] | None = field(default=None, kw_only=True)

    def at(self, ref: str) -> "FlakeTarget":
        """The same target read from `ref`."""
        return replace(
            self,
            ref=ref,
            expression=flake_target_expression(
                self.label, ref, self.attr, self.path, self.select, self.derived, self.exclude
            ),
        )


@dataclass(frozen=True)
class LoadedTarget:
    """A target after loading under the caller configuration.

    `locked` reads a flake target from a locked ref, so an evaluation never
    resolves a ref or reads a registry. Other targets are their own locked
    form. `store` is the effective `store` setting of the caller, or None
    when it is `auto`.

    `flake_ref` is the ref a reproducer reads a flake target from. It is
    the absolute canonical path of a local flake and the locked original
    ref of a remote flake, such as `github:owner/repo/<rev>?narHash=...`.
    It is None for other targets.

    `root` is the canonical directory that report positions are relative
    to. It is the flake directory in the store, the directory of a target
    file, or the common parent of shorthand modules. `lib_root` is the
    canonical `lib` directory of the lib in use, or None when it is not
    known. `lib_root_source` is `detected` when loading read it from the
    position of `lib.modules.evalModules`, `declared` when the target sets
    `libRoot`, and None with no lib root.

    `seed` holds the store paths that `stores.PrivateStores.seed` copies
    into each private store. For a flake target they are the store copy of
    the flake and every locked input that the caller's store holds after
    loading. Other targets have none.

    `budget` is the target budget with the keys `maxExamples` and
    `timeBudget`, either of which may be None, or None when the target
    declares none.

    `select` is the option selection in effect, or None for every option.
    `select_source` is `flag` for `--select`, `field` for the `options`
    attribute of a `configuration` target, and None without a selection.
    `exclude` holds the option paths left out of export, generation and
    forcing, empty for none. `exclude_source` is `flag` for `--exclude`,
    `field` for the `exclude` attribute, and None without either.
    `removed` holds the paths of the options the schema export left out as
    removed by `mkRemovedOptionModule`, which forcing leaves out as well. It
    is empty until the schema is exported.
    `assertions` tells whether the target declares `options.assertions`,
    which every evaluation then checks. It is None for a `modules` target
    without a selection, whose loading does not evaluate the modules, and
    `declares_assertions` reads the schema then.

    `derived` holds the derived paths that every evaluation forces and that
    `merge` and `differential` compare (#63), empty for none.
    `derived_source` is `flag` for `--derived` and `--no-derived`, `field`
    for the `derived` attribute, and `default` otherwise.
    """

    target: Target
    locked: Target
    flake_ref: str | None
    store: str | None
    kind: str
    lib_source: str
    lib_version: str | None
    root: str
    lib_root: str | None
    lib_root_source: str | None
    seed: tuple[str, ...] = ()
    budget: dict | None = None
    select: Selection | None = None
    select_source: str | None = None
    exclude: Selection = ()
    exclude_source: str | None = None
    removed: Selection = ()
    assertions: bool | None = None
    derived: Selection = ()
    derived_source: str = "default"

    def declares_assertions(self, schema: dict) -> bool:
        """Whether every evaluation checks `config.assertions`."""
        if self.assertions is not None:
            return self.assertions
        return any(o["path"] == ["assertions"] for o in schema["options"])

    @property
    def name(self) -> str:
        return self.target.name

    @property
    def source(self) -> str:
        """`path-shorthand`, `target-file` or `flake`."""
        if isinstance(self.target, PathsTarget):
            return "path-shorthand"
        if isinstance(self.target, FileTarget):
            return "target-file"
        return "flake"

    def store_option(self) -> harness.ReadOnlyStore:
        """The caller's store, for `schema`, hint reading and loading."""
        return harness.ReadOnlyStore(self.store)


def resolve_flake_ref(ref: str) -> str:
    """Make a local flake reference absolute, since `getFlake` needs that."""
    if ref == "":
        ref = "."
    if ref.startswith((".", "/", "~")):
        path = Path(ref).expanduser().resolve()
        if not path.is_dir():
            raise TargetError(f"flake `{ref}` is not a directory")
        if not (path / "flake.nix").is_file():
            raise TargetError(f"flake `{ref}` has no `flake.nix`")
        return str(path)
    return ref


def flake_source(ref: str) -> FlakeSource:
    return FlakeSource(label=ref or ".", flakes=True, ref=resolve_flake_ref(ref))


def file_source(file: str) -> FileSource:
    path = Path(file).expanduser().resolve()
    if not path.is_file():
        raise TargetError(f"target file `{file}` does not exist")
    return FileSource(label=file, flakes=False, path=path)


def nix_select(select: Selection | None) -> str:
    """A selection as a Nix list of lists of strings, or `null`."""
    if select is None:
        return "null"
    prefixes = " ".join(
        "[ " + " ".join(nix_string(name) for name in prefix) + " ]" for prefix in select
    )
    return f"[ {prefixes} ]"


def parse_attr_path(text: str, what: str) -> tuple[str, ...]:
    """A dotted attribute path in `lib.showOption` form. A name with a dot
    or a space is written in double quotes, as in `a."b.c"`."""
    names: list[str] = []
    i = 0
    while True:
        if text.startswith('"', i):
            end = i + 1
            name = ""
            while end < len(text) and text[end] != '"':
                if text[end] == "\\" and end + 1 < len(text):
                    end += 1
                name += text[end]
                end += 1
            if end >= len(text):
                raise UsageError(f"{what} `{text}` has an unterminated quote")
            i = end + 1
        else:
            end = text.find(".", i)
            end = len(text) if end < 0 else end
            name = text[i:end]
            if name == "" or '"' in name:
                raise UsageError(f"{what} `{text}` has an empty or malformed name")
            i = end
        names.append(name)
        if i == len(text):
            return tuple(names)
        if text[i] != ".":
            raise UsageError(f"{what} `{text}` has text after a quoted name")
        i += 1


def show_attr_path(path: tuple[str, ...]) -> str:
    """The `lib.showOption` form of an attribute path."""
    return ".".join(
        name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_'-]*", name) else nix_string(name)
        for name in path
    )


def parse_select(values: list[str] | None) -> Selection | None:
    """The `--select PATH` values as a selection, or None without any. A
    path names a root option or a set of options, so `<name>` and `*`
    steps, which name parts of an option value, are refused."""
    if not values:
        return None
    out = []
    for value in values:
        path = parse_attr_path(value, "`--select`")
        for name in path:
            if name in ("<name>", "*"):
                raise UsageError(
                    f"`--select {value}` takes a path from the option root, without `{name}` steps"
                )
        out.append(path)
    return tuple(dict.fromkeys(out))


def parse_exclude(values: list[str] | None) -> Selection | None:
    """The `--exclude PATH` values as option paths, or None without any. A
    path may cross into a type with `<name>` and `*` steps, as a path hint
    does."""
    if not values:
        return None
    return tuple(dict.fromkeys(parse_attr_path(value, "`--exclude`") for value in values))


def parse_derived(values: list[str] | None, none: bool = False) -> Selection | None:
    """The `--derived PATH` values as derived paths, an empty tuple for
    `--no-derived`, or None without either flag. The two flags together are
    a usage error."""
    if none and values:
        raise UsageError("`--derived` and `--no-derived` exclude each other")
    if none:
        return ()
    if not values:
        return None
    return tuple(dict.fromkeys(parse_attr_path(value, "`--derived`") for value in values))


def from_flake(
    reference: str,
    select: Selection | None = None,
    derived: Selection | None = None,
    exclude: Selection | None = None,
) -> Target:
    """`FLAKEREF#name` reads `evalancheTargets.<name>`. A fragment with a
    dot is an attribute path, whose value is a configuration or a target."""
    ref, _, name = reference.partition("#")
    if name == "":
        raise UsageError(f"`{reference}` names no target after `#`")
    path = parse_attr_path(name, "attribute path") if "." in name or '"' in name else None
    source = flake_source(ref)
    return FlakeTarget(
        name=reference,
        expression=flake_target_expression(
            source.label, source.ref, name, path, select, derived, exclude
        ),
        flakes=True,
        label=source.label,
        ref=source.ref,
        attr=name,
        path=path,
        select=select,
        derived=derived,
        exclude=exclude,
    )


def flake_target_expression(
    label: str,
    ref: str,
    name: str,
    path: tuple[str, ...] | None = None,
    select: Selection | None = None,
    derived: Selection | None = None,
    exclude: Selection | None = None,
) -> str:
    flake = f"(builtins.getFlake {nix_string(ref)})"
    overrides = overrides_expression(select, derived, exclude)
    if path is None:
        return f"({loader()}.fromFlake {nix_string(label)} {flake} {nix_string(name)} {overrides})"
    attr_path = "[ " + " ".join(nix_string(n) for n in path) + " ]"
    return f"({loader()}.fromFlakePath {nix_string(label)} {flake} {attr_path} {overrides})"


def overrides_expression(
    select: Selection | None, derived: Selection | None, exclude: Selection | None
) -> str:
    """The `select`, `derived` and `exclude` arguments of the loaders."""
    return f"{nix_select(select)} {nix_select(derived)} {nix_select(exclude)}"


def from_file(
    file: str,
    name: str,
    select: Selection | None = None,
    derived: Selection | None = None,
    exclude: Selection | None = None,
) -> Target:
    source = file_source(file)
    expression = (
        f"({loader()}.fromFile {nix_path(source.path)} {nix_string(name)} "
        f"{overrides_expression(select, derived, exclude)})"
    )
    return FileTarget(
        name=name,
        expression=expression,
        flakes=False,
        path=source.path,
        attr=name,
        select=select,
        derived=derived,
        exclude=exclude,
    )


def from_paths(
    paths: list[str],
    select: Selection | None = None,
    derived: Selection | None = None,
    exclude: Selection | None = None,
) -> Target:
    resolved = []
    for path in paths:
        absolute = Path(path).expanduser().resolve()
        if not absolute.exists():
            raise TargetError(f"module `{path}` does not exist")
        resolved.append(absolute)
    name = " ".join(paths)
    modules = " ".join(nix_path(path) for path in resolved)
    expression = (
        f"({loader()}.fromPaths {nix_string(name)} [ {modules} ] "
        f"{overrides_expression(select, derived, exclude)})"
    )
    return PathsTarget(
        name=name,
        expression=expression,
        flakes=False,
        paths=tuple(resolved),
        select=select,
        derived=derived,
        exclude=exclude,
    )


def from_arguments(
    positional: list[str],
    file: str | None,
    select: Selection | None = None,
    derived: Selection | None = None,
    exclude: Selection | None = None,
) -> Target:
    """Read the positional target forms of `fuzz` and `schema`, with the
    `--select` selection, the `--derived` paths and the `--exclude`
    paths."""
    if not positional:
        raise UsageError("no target given")
    if file is not None:
        if len(positional) != 1:
            raise UsageError("`-f FILE` takes exactly one target name")
        return from_file(file, positional[0], select, derived, exclude)
    if any("#" in value for value in positional):
        if len(positional) != 1:
            raise UsageError("`FLAKEREF#name` takes no other arguments")
        return from_flake(positional[0], select, derived, exclude)
    return from_paths(positional, select, derived, exclude)


def error_message(stderr: str) -> str:
    """The target error text, or the final error of an evaluator."""
    for line in stderr.splitlines():
        index = line.find(ERROR_MARKER)
        if index >= 0:
            return line[index + len(ERROR_MARKER) :].strip()
    return last_error(stderr)


def last_error(stderr: str) -> str:
    lines = [line for line in stderr.splitlines() if not line.startswith("fetching ")]
    starts = [
        i for i, line in enumerate(lines) if re.match(r"\s*error: \S", line)
    ]
    if not starts:
        return "\n".join(lines).strip()
    return "\n".join(line.strip() for line in lines[starts[-1] :]).strip()


FETCHING_INPUT = re.compile(r"while fetching the input '(.*)'$")


def failure_message(result: harness.RawResult) -> str:
    """The error line of a failed harness result with the position closest to it."""
    if result.timed_out:
        return "timed out"
    if result.output_limited:
        return "output passed the limit"
    error = result.error
    if error is None:
        status = (
            f"killed by signal {result.signal}"
            if result.signal is not None
            else f"exit {result.exit_code}"
        )
        stderr = result.stderr.strip()
        return f"{status}\n{stderr}" if stderr else status
    message = harness.strip_ansi(error.raw_msg or error.msg)
    if message.startswith(ERROR_MARKER):
        message = message[len(ERROR_MARKER) :]
    lines = [message]
    # A flake input that loading did not read is fetched by the evaluation
    # itself, under configuration isolation. Both evaluators name it in a
    # trace frame without a position.
    for frame in error.trace:
        fetched = FETCHING_INPUT.match(harness.strip_ansi(frame.raw_msg))
        if fetched is not None:
            lines.append(f"while fetching the flake input `{fetched.group(1)}`")
            break
    # The trace runs from the innermost frame outwards. CppNix 2.36.0 puts
    # the line and column into `file` as well.
    frame = next((frame for frame in error.trace if frame.file is not None), None)
    if frame is not None:
        position = frame.file
        suffix = f":{frame.line}:{frame.column}"
        if frame.line is not None and not position.endswith(suffix):
            position += suffix
        lines.append(f"at {position}")
    return "\n".join(lines)


def evaluate_json(evaluator: Evaluator, expression: str, flakes: bool):
    result = oneshot.evaluate(evaluator, expression, json=True, flakes=flakes)
    if not result.ok:
        raise TargetError(error_message(result.stderr))
    return json.loads(result.stdout)


def locked_flake_ref(source: dict) -> str:
    """A `path:` ref to the store copy of a flake, pinned by its NAR hash."""
    ref = f"path:{source['root']}?narHash={quote(source['narHash'], safe='')}"
    if source["dir"]:
        ref += f"&dir={quote(source['dir'], safe='/')}"
    return ref


def is_local_flake(target: FlakeTarget) -> bool:
    """A flake given as a path, which `resolve_flake_ref` made absolute."""
    return target.ref.startswith("/")


def flake_command(evaluator: Evaluator, *args: str) -> dict:
    """Run `nix flake ARGS --json` under the caller configuration."""
    result = subprocess.run(
        [str(evaluator.bin_dir() / "nix"), *oneshot.FLAKE_FEATURES, "flake", *args, "--json"],
        capture_output=True,
        text=True,
        env=dict(os.environ, NO_COLOR="1", NIX_PATH=""),
        check=False,
    )
    if result.returncode != 0:
        raise TargetError(error_message(result.stderr))
    return json.loads(result.stdout)


def seed_paths(evaluator: Evaluator, ref: str) -> tuple[str, ...]:
    """The store paths of the flake at the locked `ref` and of its inputs
    that the caller's store holds.

    `nix flake archive --dry-run` names the store path of every input in
    the lock without fetching it. An input that loading did not read is
    left out, so the evaluation fetches it under configuration isolation
    as before. A relative `path:` input of an unlocked flake has no path
    of its own and lies inside the flake source.
    """
    archive = flake_command(evaluator, "archive", "--dry-run", "--no-write-lock-file", ref)
    paths: list[str] = []
    pending = [archive]
    while pending:
        node = pending.pop()
        if node.get("path"):
            paths.append(node["path"])
        pending += reversed(list((node.get("inputs") or {}).values()))
    paths = list(dict.fromkeys(paths))
    result = subprocess.run(
        [str(evaluator.bin_dir() / "nix-store"), "--check-validity", "--print-invalid", *paths],
        capture_output=True,
        text=True,
        env=dict(os.environ, NO_COLOR="1"),
        check=False,
    )
    if result.returncode != 0:
        raise TargetError(f"cannot check the flake inputs\n{result.stderr.strip()}")
    invalid = set(result.stdout.split())
    return tuple(path for path in paths if path not in invalid)


def lock_remote_flake(evaluator: Evaluator, ref: str) -> str:
    """Lock a remote flake ref and copy its source into the store.

    The locked ref comes from the lock data of `nix flake metadata`. Its
    `url` carries the rev, but CppNix 2.36.0 leaves `narHash` out of it for
    `git` inputs and Lix 2.95.4 for `github` inputs, so the NAR hash from
    `locked` is added when it is missing.

    CppNix 2.36.0 gives a flake that it has not fetched before a store path
    without writing it to the store, and the `path:` ref that evaluations
    use would not resolve. `nix flake prefetch` writes it.
    """
    metadata = flake_command(evaluator, "metadata", ref)
    url = metadata["url"]
    query = urlsplit(url).query
    if "narHash" not in parse_qs(query):
        nar_hash = quote(metadata["locked"]["narHash"], safe="")
        url += f"{'&' if query else '?'}narHash={nar_hash}"
    flake_command(evaluator, "prefetch", url)
    return url


def effective_store(evaluator: Evaluator) -> str | None:
    """The `store` setting of the caller configuration, or None for `auto`."""
    result = subprocess.run(
        [
            str(evaluator.bin_dir() / "nix"),
            "--extra-experimental-features",
            "nix-command",
            "config",
            "show",
            "store",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise TargetError(f"cannot read the `store` setting\n{result.stderr.strip()}")
    store = result.stdout.strip()
    return None if store in ("", "auto") else portable_store_url(store)


def portable_store_url(url: str) -> str:
    """`url` in a form that both evaluators open.

    CppNix 2.36.0 prints `local?root=X` back as `local://?root=X` and a
    bare path as `local:///path`, and Lix 2.95.4 opens neither.
    """
    if not url.startswith("local://"):
        return url
    rest = url.removeprefix("local://")
    return rest if rest.startswith("/") else f"local{rest}"


def load(evaluator: Evaluator, target: Target) -> LoadedTarget:
    """Validate a target, read its kind and `lib`, and lock it.

    Loading runs under the caller configuration, since it may fetch and
    needs settings such as `access-tokens`. Every later evaluation runs
    isolated in the harness and gets the locked target and the store.
    """
    original = target
    expression = f"{loader()}.loadInfo {target.expression}"
    flake_ref = None
    if isinstance(target, FlakeTarget):
        # A remote flake is read from its locked ref, so that the store copy
        # and the ref a reproducer prints come from one fetch.
        if is_local_flake(target):
            flake_ref = target.ref
        else:
            flake_ref = lock_remote_flake(evaluator, target.ref)
            target = target.at(flake_ref)
            expression = f"{loader()}.loadInfo {target.expression}"
        expression = (
            f"{{ info = {expression}; source = {loader()}.flakeSource "
            f"(builtins.getFlake {nix_string(target.ref)}); }}"
        )
        loaded = evaluate_json(evaluator, expression, target.flakes)
        info = loaded["info"]
        source = loaded["source"]
        locked: Target = target.at(locked_flake_ref(source))
        root = os.path.join(source["root"], source["dir"]) if source["dir"] else source["root"]
        seed = seed_paths(evaluator, locked.ref)
    else:
        info = evaluate_json(evaluator, expression, target.flakes)
        locked = target
        root = target_root(target)
        seed = ()
    lib_root = info["libRoot"]
    return LoadedTarget(
        target=original,
        locked=locked,
        flake_ref=flake_ref,
        store=effective_store(evaluator),
        kind=info["kind"],
        lib_source=info["lib"]["source"],
        lib_version=info["lib"]["version"],
        root=harness.real_path(root),
        lib_root=None if lib_root is None else harness.real_path(lib_root),
        lib_root_source=info["libRootSource"],
        seed=seed,
        budget=info["budget"],
        select=None if info["select"] is None else tuple(tuple(p) for p in info["select"]),
        select_source=info["selectSource"],
        exclude=tuple(tuple(p) for p in info["exclude"]),
        exclude_source=info["excludeSource"],
        assertions=info["assertions"],
        derived=tuple(tuple(p) for p in info["derived"]),
        derived_source=info["derivedSource"],
    )


def target_root(target: Target) -> str:
    """The root of a target file or of path shorthand."""
    if isinstance(target, FileTarget):
        return str(Path(harness.real_path(target.path)).parent)
    if isinstance(target, PathsTarget):
        parents = [
            harness.real_path(p if p.is_dir() else p.parent) for p in target.paths
        ]
        return os.path.commonpath(parents)
    raise TypeError(target)


def list_targets(evaluator: Evaluator, source: Source) -> list[dict]:
    if isinstance(source, FlakeSource):
        expression = (
            f"{loader()}.listFlake {nix_string(source.label)} {source.flake()}"
        )
    elif isinstance(source, FileSource):
        expression = f"{loader()}.listFile {nix_path(source.path)}"
    else:
        raise TypeError(source)
    return evaluate_json(evaluator, expression, source.flakes)


def evaluation_expression(
    target: Target, generated: tuple[str, ...] = (), removed: Selection = ()
) -> str:
    """The configuration of `target` with the generated files in `generated`
    added. Each file holds a function of the target that returns a module.
    Forcing leaves out the paths in `removed`, as it leaves out exclusions."""
    files = " ".join(nix_path(Path(path)) for path in generated)
    expression = target.expression
    if removed:
        expression = f"({expression} // {{ removed = {nix_select(removed)}; }})"
    return f"{loader()}.evaluate {expression} [ {files} ]"


def nix_option_path(path: Iterable[str]) -> str:
    """An option path as a Nix list of strings."""
    return "[ " + " ".join(nix_string(name) for name in path) + " ]"


def schema_expression(
    target: Target,
    fingerprint_depth: int,
    after: tuple[str, ...] | None = None,
    select: Selection | None = None,
) -> str:
    """The option schema of `target`, exported by `schema.nix`. With
    `after` the export resumes after that root option. `select` replaces
    the target's selection."""
    resume = "" if after is None else f" after = {nix_option_path(after)};"
    chosen = "" if select is None else f" select = {nix_select(select)};"
    return (
        f"{loader()}.schema {target.expression} "
        f"{{ fingerprintDepth = {fingerprint_depth};{resume}{chosen} }}"
    )


@dataclass(frozen=True)
class BaselineResult:
    result: harness.RawResult
    outcome: Outcome


@dataclass(frozen=True)
class Baseline:
    results: tuple[BaselineResult, ...]

    @property
    def ok(self) -> bool:
        return all(entry.outcome is Outcome.SUCCESS for entry in self.results)

    def describe(self) -> str:
        lines = []
        for entry in self.results:
            result = entry.result
            if entry.outcome is Outcome.SUCCESS:
                lines.append(f"{result.evaluator}: evaluated in {result.elapsed:.2f} s")
                continue
            lines.append(f"{result.evaluator}: {entry.outcome}")
            lines += [f"  {line}" for line in failure_message(result).splitlines()]
        return "\n".join(lines)


def baseline(
    evaluators: tuple[Evaluator, ...],
    loaded: LoadedTarget,
    stores: PrivateStores,
    options: tuple[tuple[str, str], ...] = (),
) -> Baseline:
    """Evaluate `loaded` with no generated definitions under each evaluator,
    each in its own private store.

    Any class other than `success` is a target error, which includes a
    failed assertion when the target declares `options.assertions`.
    """
    expression = harness.Expression(evaluation_expression(loaded.locked, (), loaded.removed))
    entries = []
    for evaluator in evaluators:
        result = harness.evaluate(
            harness.Evaluation(
                evaluator,
                expression,
                limits=BASELINE_LIMITS,
                store=stores.store(evaluator),
                options=options,
            )
        )
        entries.append(BaselineResult(result, classify(result)))
    return Baseline(tuple(entries))
