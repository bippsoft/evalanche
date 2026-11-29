"""Reproducer files, following #14 as revised by #39.

A reproducer is a standalone Nix file for one signature. Its header names
the target, the lib, the property, the signature, the expected outcome on
each evaluator, the user overrides, the isolated `run` command and the plain
command. The body binds `target`, then the generated modules, and evaluates
the configuration the way `targets.nix` does, so a reproducer gives the
same message as the fuzzing run. The reproducer of an `invalid-accepted`
verdict forces the configuration with `deepSeq` and then throws the text
that names the accepted near miss, so it exits 1 while the type accepts the
value and shows the rejection once the type refuses it. With a hint set,
the header gains a
`hints` line with the digest and the sources. Definitions stay concrete,
and a hint reference reaches `target.hints` through the `target` binding or
imports the canonical path of its `--hints` file.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from evalanche import harness, targets
from evalanche.evaluators import pinned_source
from evalanche.values import INDENT, Attrs, attr_name, module_expression, string

ISOLATION = (
    "env -u NIX_CONFIG NIX_CONF_DIR=/nonexistent NIX_USER_CONF_FILES=/nonexistent "
    "XDG_CONFIG_HOME=/nonexistent"
)
PLAIN = "nix-instantiate --eval --strict THIS_FILE (reads the host Nix configuration)"


def run_line(options: Sequence[tuple[str, str]]) -> str:
    """The isolated command with the fixed settings and the user overrides."""
    words = ["nix-instantiate", "--eval", "--strict"]
    for name, value in (*harness.FIXED_SETTINGS, *options):
        words += ["--option", name, value]
    return f"{ISOLATION} {shlex.join(words)} THIS_FILE"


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
        raw = f"{flake}.evalancheTargets.{attr_name(target.attr)}"
        if loaded.lib_source == "inputs.nixpkgs":
            fallback = f"{flake}.inputs.nixpkgs.lib"
        else:
            fallback = pinned_lib_expression(2)
    else:
        raise TypeError(target)
    if loaded.lib_source == "target":
        return f"{INDENT}target = {raw};\n", True
    text = (
        f"{INDENT}raw = {raw};\n"
        f"{INDENT}target = raw // {{\n"
        f"{INDENT * 2}lib = raw.lib or {fallback};\n"
        f"{INDENT}}};\n"
    )
    return text, True


def generated_binding(configs: Sequence[Attrs]) -> str:
    if not configs:
        return f"{INDENT}generated = [ ];\n"
    items = "".join(
        f"{INDENT * 2}({module_expression(c, i, 2)})\n" for i, c in enumerate(configs)
    )
    return f"{INDENT}generated = [\n{items}{INDENT}];\n"


@dataclass(frozen=True)
class Header:
    target: str
    lib: str
    property: str
    signature: str
    expected: str
    options: Sequence[tuple[str, str]]
    hints: str | None = None


def render(
    header: Header,
    loaded: targets.LoadedTarget,
    configs: Sequence[Attrs],
    assertions: bool,
    throw: str | None = None,
) -> str:
    """The reproducer text. With `assertions` the configuration is checked
    with `checkAssertWarn`, as the fuzzing run does. With `throw` the
    checked configuration is forced and the text is thrown after it."""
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
        f"# options   {options}",
        *([f"# hints     {header.hints}"] if header.hints is not None else []),
        f"# run       {run_line(header.options)}",
        f"# plain     {PLAIN}",
    ]
    binding, extra_args = target_binding(loaded)
    args = f"{INDENT * 2}modules = target.modules ++ generated;\n"
    if extra_args:
        args += (
            f"{INDENT * 2}specialArgs = target.specialArgs or {{ }};\n"
            f"{INDENT * 2}class = target.class or null;\n"
        )
    body = (
        "let\n"
        + binding
        + generated_binding(configs)
        + f"{INDENT}result = target.lib.evalModules {{\n{args}{INDENT}}};\n"
        + f'{INDENT}config = builtins.removeAttrs result.config [ "_module" ];\n'
        + "in\n"
    )
    if assertions:
        checked = (
            "target.lib.asserts.checkAssertWarn result.config.assertions "
            "(result.config.warnings or [ ]) config"
        )
    else:
        checked = "config"
    if throw is None:
        body += checked + "\n"
    else:
        body += f"builtins.deepSeq ({checked}) (throw {string(throw)})\n"
    return "\n".join(lines) + "\n" + body
