"""Reproducer files, following #14 as revised by #39.

A reproducer is a standalone Nix file for one signature. Its header names
the target, the lib, the property, the signature, the expected outcome on
each evaluator, the user overrides, the limits of the fuzzing run, the
isolated `run` command and the plain command. The `run` command caps the
heap at the run's size and evaluates in a new private store, as the run
does (#24), and the plain command does neither. The timeout and the
output limit have no portable form on a command line, so the header records
them and the expected outcome names the one that applies. The body binds `target`, then the generated modules, and evaluates
the configuration the way `targets.nix` does, so a reproducer gives the
same message as the fuzzing run. The reproducer of an `invalid-accepted`
verdict forces the configuration with `deepSeq` and then throws the text
that names the accepted near miss, so it exits 1 while the type accepts the
value and shows the rejection once the type refuses it. A `merge`
reproducer (#14, #18) binds each side's modules by its label, evaluates
both with the success walker of `success.nix` inlined, and throws
`<relation>: <option> is <v1> for base and <v2> for <label>` when the two
values differ. A target with derived paths (#63) evaluates to
`{ value; derived; }` as `targets.nix` does, with `value` forced first, and
the header of a derived mismatch gains a `derivation` line with the deepest
differing derivations. With a hint set, the header gains a
`hints` line with the digest and the sources. Definitions stay concrete,
and a hint reference reaches `target.hints` through the `target` binding or
imports the canonical path of its `--hints` file.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from evalanche import harness, success, targets
from evalanche.evaluators import pinned_source
from evalanche.values import INDENT, Attrs, Module, attr_name, module_expression, string

FORCE_NIX = Path(__file__).resolve().parent / "force.nix"
CONFIGURATION = "configuration"
# The probe module of `targets.nix`, which exposes the configuration's `lib`.
PROBE_MODULE = "({ lib, ... }: { _module.args.evalancheLib = lib; })"

ISOLATION = (
    "env -u NIX_CONFIG NIX_CONF_DIR=/nonexistent NIX_USER_CONF_FILES=/nonexistent "
    "XDG_CONFIG_HOME=/nonexistent"
)
PLAIN = "nix-instantiate --eval --strict THIS_FILE (reads the host Nix configuration)"
# The `run` line evaluates in an empty private store, as the fuzzing run
# does. Nix refuses a store root below a symlink, and `mktemp -d` gives one
# under `/var` on macOS.
PRIVATE_STORE = '--read-write-mode --store "local?root=$(realpath "$(mktemp -d)")"'
STORE_NOTE = (
    "the run line opens an empty store, which downloads the pinned lib "
    "and any flake inputs once"
)


def run_line(options: Sequence[tuple[str, str]], heap: str | None = None) -> str:
    """The isolated command in a new private store, with the fixed settings
    and the user overrides. With `heap`, the command caps the Boehm heap at
    the size the run used."""
    words = []
    for name, value in (*harness.FIXED_SETTINGS, *options):
        words += ["--option", name, value]
    cap = f" GC_MAXIMUM_HEAP_SIZE={shlex.quote(heap)}" if heap is not None else ""
    return (
        f"{ISOLATION}{cap} nix-instantiate --eval --strict {PRIVATE_STORE} "
        f"{shlex.join(words)} THIS_FILE"
    )


def mib(size: int) -> str:
    return f"{size // 2**20} MiB" if size % 2**20 == 0 else f"{size} bytes"


def one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def pinned_lib_expression(level: int) -> str:
    source = pinned_source()
    pad = INDENT * level
    inner = INDENT * (level + 1)
    return (
        f"import (\n{inner}builtins.fetchTarball {{\n"
        f"{inner}{INDENT}url = {string(source.url)};\n"
        f"{inner}{INDENT}sha256 = {string(source.nar_hash)};\n"
        f"{inner}}}\n{inner}+ \"/lib\"\n{pad})"
    )


def path_literal(path: str) -> str:
    return f"(/. + {string(path)})"


def target_binding(loaded: targets.LoadedTarget) -> tuple[str, bool]:
    """The `target = ...;` binding, and whether the target may carry
    `specialArgs` and `class`."""
    target = loaded.target
    if isinstance(target, targets.PathsTarget):
        modules = "".join(
            f"{INDENT * 3}{path_literal(harness.real_path(p))}\n" for p in target.paths
        )
        text = (
            f"{INDENT}target = {{\n"
            f"{INDENT * 2}modules = [\n{modules}{INDENT * 2}];\n"
            f"{INDENT * 2}lib = {pinned_lib_expression(2)};\n"
            f"{INDENT}}};\n"
        )
        return text, False
    if isinstance(target, targets.FileTarget):
        raw = f"(import {path_literal(harness.real_path(target.path))}).{attr_name(target.attr)}"
        fallback = pinned_lib_expression(2)
    elif isinstance(target, targets.FlakeTarget):
        flake = f"(builtins.getFlake {string(loaded.flake_ref)})"
        if target.path is None:
            raw = f"{flake}.evalancheTargets.{attr_name(target.attr)}"
        else:
            raw = flake + "".join(f".{attr_name(name)}" for name in target.path)
        if loaded.lib_source == "inputs.nixpkgs":
            fallback = f"{flake}.inputs.nixpkgs.lib"
        else:
            fallback = pinned_lib_expression(2)
    else:
        raise TypeError(target)
    if loaded.kind == CONFIGURATION:
        if isinstance(target, targets.FlakeTarget) and target.path is not None:
            # A dotted fragment may name the configuration itself.
            text = (
                f"{INDENT}raw = {raw};\n"
                f'{INDENT}target = if raw ? kind then raw else {{ configuration = raw; }};\n'
            )
            return text, False
        return f"{INDENT}target = {raw};\n", False
    if loaded.lib_source == "target":
        return f"{INDENT}target = {raw};\n", True
    text = (
        f"{INDENT}raw = {raw};\n"
        f"{INDENT}target = raw // {{\n"
        f"{INDENT * 2}lib = raw.lib or {fallback};\n"
        f"{INDENT}}};\n"
    )
    return text, True


def generated_binding(
    configs: Sequence[Attrs], files: Sequence[int] | None = None, name: str = "generated"
) -> str:
    """The binding of a list of generated modules. `files` holds the
    `_file` index of each module, its position by default."""
    if not configs:
        return f"{INDENT}{attr_name(name)} = [ ];\n"
    items = "".join(
        f"{INDENT * 2}({module_expression(c, i if files is None else files[i], 2)})\n"
        for i, c in enumerate(configs)
    )
    return f"{INDENT}{attr_name(name)} = [\n{items}{INDENT}];\n"


@dataclass(frozen=True)
class Header:
    target: str
    lib: str
    property: str
    signature: str
    expected: str
    options: Sequence[tuple[str, str]]
    hints: str | None = None
    # The limits of the fuzzing run. The `run` line carries the heap cap,
    # and the timeout and the output limit are recorded in the header.
    limits: harness.Limits | None = None
    output_limit: int = harness.DEFAULT_OUTPUT_LIMIT
    # The temporary fixture directory the definitions name, without a
    # corpus, and the note that it is removed.
    fixture: str | None = None
    # The deepest differing derivations of a derived mismatch.
    derivation: str | None = None

    def limits_line(self) -> str | None:
        if self.limits is None:
            return None
        timeout = self.limits.timeout
        parts = [
            f"timeout {timeout:g} s" if timeout is not None else "no timeout",
            f"output limit {mib(self.output_limit)}",
            f"heap {self.limits.heap}" if self.limits.heap is not None else "no heap cap",
        ]
        return ", ".join(parts)


def header_lines(header: Header) -> list[str]:
    options = (
        " ".join(shlex.join(["--option", n, v]) for n, v in header.options)
        if header.options
        else "none"
    )
    lines = [
        "# evalanche reproducer",
        f"# target    {one_line(header.target)}",
        f"# lib       {header.lib}",
        f"# property  {header.property}",
        f"# signature {one_line(header.signature)}",
        f"# expected  {one_line(header.expected)}",
        *([f"# derivation {header.derivation}"] if header.derivation is not None else []),
        f"# options   {options}",
        *([f"# hints     {header.hints}"] if header.hints is not None else []),
        *([f"# limits    {header.limits_line()}"] if header.limits is not None else []),
        *([f"# fixture   {header.fixture}"] if header.fixture is not None else []),
        f"# run       {run_line(header.options, header.limits.heap if header.limits else None)}",
        f"# store     {STORE_NOTE}",
        f"# plain     {PLAIN}",
    ]
    return lines


def _arguments(extra_args: bool, level: int) -> str:
    pad = INDENT * level
    args = f"{pad}modules = target.modules ++ generated;\n"
    if extra_args:
        args += (
            f"{pad}specialArgs = target.specialArgs or {{ }};\n"
            f"{pad}class = target.class or null;\n"
        )
    return args


def _result(loaded: targets.LoadedTarget, extra_args: bool, level: int) -> str:
    """The `result = ...;` binding at `level`. A configuration target is
    extended with the probe module, which `_checked` reads `lib` from."""
    pad = INDENT * level
    if loaded.kind == CONFIGURATION:
        return (
            f"{pad}result = target.configuration.extendModules {{\n"
            f"{pad}{INDENT}modules = [ {PROBE_MODULE} ] ++ generated;\n"
            f"{pad}}};\n"
        )
    return f"{pad}result = target.lib.evalModules {{\n{_arguments(extra_args, level + 1)}{pad}}};\n"


def _checked(loaded: targets.LoadedTarget, assertions: bool) -> str:
    """The checked configuration, cut to the selection, without the
    excluded paths, and forced as
    `force.nix` forces it. With derived paths it is `{ value; derived; }`,
    with `value` forced first, as `targets.nix` evaluates it."""
    lib = "result._module.args.evalancheLib" if loaded.kind == CONFIGURATION else "target.lib"
    checked = "config"
    if assertions:
        checked = (
            f"{lib}.asserts.checkAssertWarn result.config.assertions "
            "(result.config.warnings or [ ]) config"
        )
    if loaded.select is not None:
        checked = f"forcing.select result.options {targets.nix_select(loaded.select)} ({checked})"
    if loaded.exclude or loaded.removed:
        left_out = targets.nix_select((*loaded.exclude, *loaded.removed))
        checked = f"forcing.exclude {left_out} ({checked})"
    value = f"forcing.force ({checked})"
    if not loaded.derived:
        return value
    return (
        f"(let value = {value}; in builtins.deepSeq value {{ inherit value; "
        f"derived = forcing.derive result.config {targets.nix_select(loaded.derived)}; }})"
    )


def forcing_binding(level: int = 1) -> str:
    """`force.nix` inlined as `forcing`."""
    text = force_text().replace("\n", "\n" + INDENT * level)
    return f"{INDENT * level}forcing = {text};\n"


def force_text() -> str:
    """`force.nix` as one Nix expression without its comments."""
    lines = FORCE_NIX.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#")).strip()


def render(
    header: Header,
    loaded: targets.LoadedTarget,
    configs: Sequence[Attrs],
    assertions: bool,
    throw: str | None = None,
    files: Sequence[int] | None = None,
) -> str:
    """The reproducer text. With `assertions` the configuration is checked
    with `checkAssertWarn`, as the fuzzing run does. With `throw` the
    checked configuration is forced and the text is thrown after it.
    `files` holds the `_file` index of each module."""
    lines = header_lines(header)
    binding, extra_args = target_binding(loaded)
    body = (
        "let\n"
        + binding
        + generated_binding(configs, files)
        + forcing_binding()
        + _result(loaded, extra_args, 1)
        + f'{INDENT}config = builtins.removeAttrs result.config [ "_module" ];\n'
        + "in\n"
    )
    checked = _checked(loaded, assertions)
    if throw is None:
        body += checked + "\n"
    else:
        body += f"builtins.deepSeq ({checked}) (throw {string(throw)})\n"
    return "\n".join(lines) + "\n" + body


def select(path: Sequence[str]) -> str:
    """An attribute selection, empty for the whole value."""
    return "".join(f".{attr_name(name)}" for name in path)


def render_merge(
    header: Header,
    loaded: targets.LoadedTarget,
    sides: Sequence[tuple[str, Sequence[Module]]],
    assertions: bool,
    relation: str,
    option: str | None,
    path: Sequence[str],
) -> str:
    """The reproducer of a `property-violated` merge verdict. Each side is
    a label and its modules, base first. The value at `path` is compared,
    or the whole configuration when `path` is empty, and a failing side
    fails the comparison with its own error."""
    lines = header_lines(header)
    binding, extra_args = target_binding(loaded)
    walker = success.walker_text().replace("\n", f"\n{INDENT}")
    body = "let\n" + binding
    for name, modules in sides:
        body += generated_binding([m.config for m in modules], [m.file for m in modules], name)
    pad = INDENT * 3
    body += (
        f"{INDENT}walk = {walker};\n"
        + forcing_binding()
        + f"{INDENT}eval =\n{INDENT * 2}generated:\n{INDENT * 2}let\n"
        + _result(loaded, extra_args, 3)
        + f'{pad}config = builtins.removeAttrs result.config [ "_module" ];\n'
        + f"{INDENT * 2}in\n{INDENT * 2}walk ({_checked(loaded, assertions)});\n"
    )
    names = [name for name, _ in sides]
    fallback = " or null" if path else ""
    for name in names:
        body += f"{INDENT}{attr_name(name + 'Value')} = (eval {attr_name(name)}){select(path)}{fallback};\n"
    first = attr_name(names[0] + "Value")
    rest = [attr_name(n + "Value") for n in names[1:]]
    condition = " && ".join(f"{first} == {r}" for r in rest)
    shown = option or "the configuration"
    parts = " and ".join(
        f"${{builtins.toJSON {attr_name(n + 'Value')}}} for {n}" for n in names
    )
    message = f"{relation}: {shown} is {parts}"
    body += f"in\nif {condition} then\n{INDENT}{first}\nelse\n{INDENT}throw {_template(message)}\n"
    return "\n".join(lines) + "\n" + body


def _template(text: str) -> str:
    """A Nix string that keeps its `${...}` interpolations."""
    out = []
    i = 0
    while i < len(text):
        if text.startswith("${", i):
            end = text.index("}", i)
            out.append(text[i : end + 1])
            i = end + 1
            continue
        c = text[i]
        out.append({"\\": "\\\\", '"': '\\"', "\n": "\\n", "$": "\\$"}.get(c, c))
        i += 1
    return '"' + "".join(out) + '"'
