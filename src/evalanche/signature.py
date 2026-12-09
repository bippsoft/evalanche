"""Failure signatures, following #14 and #16.

A signature is the property, the outcome class and further components
that depend on the class.

- **Classes with a message**: the normalised CppNix message, the option
  named by the innermost `while evaluating the option` frame, and the
  innermost target frame as `file:line` relative to the target root.
- **Classes without a message**: `timeout`, `out-of-memory`, `output-limit`,
  `crash`, and `stack-overflow` without an error line. They sign as the
  class and the sorted declared option paths that the shrunk example
  defines, with `<name>` and `*` placeholders.
- **Differential**: a `differential` signature (#21, #46) has the grouping
  of the evaluators, the class of each group, and the components of one
  evaluator chosen by four rules, which `evalanche.comparison` applies. The
  cross-check builds the same signature.
- **Merge relations**: a `property-violated` verdict of `merge` (#18) signs
  with the relation name and one option path in placeholder form, the
  deepest declared option that holds the first differing value path, or
  the option frame of the failing side.
- **Derived paths**: when the configuration values agree and a derived
  path differs (#63), a `differential` or `property-violated` signature
  has `derived`, the first differing derived path, in place of `option`.
  When both sides hold a `drvPath` there it has `derivation` as well, the
  names of the deepest differing derivations one per line. Neither
  component appears on any other shape, so no earlier digest changes.
- **Invalid mode**: a candidate holding a near miss that evaluates without
  error is the property verdict `invalid-accepted` (#16). It signs with the
  message `invalid value accepted`, the near miss's option path in
  placeholder form and its type, as #17 decided. A candidate with several
  near misses signs with the first in path order.

The digest is sha256 over the scheme version and the components, each
written `name=value` and joined by NUL bytes, and the id is its first 8 hex
digits. The corpus (#20) names entries by the full digest and shows the
shortest prefix of 8 or more digits that is unique within a target.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass

from evalanche import coverage
from evalanche.harness import Frame, RawResult, strip_ansi
from evalanche.outcome import Outcome, error_text
from evalanche.constraints import Constraint, NonEmptyList
from evalanche.strategies import HINTED, Analysis, Option
from evalanche.values import BARE_NAME, KEYWORDS, Attrs, List, NearMiss, Value

SCHEME = 4
# Hex digits of a signature id, and the shortest display id.
ID_LENGTH = 8

VALID_INPUT = "valid-input"
MERGE = "merge"
DIFFERENTIAL = "differential"
PROPERTY_VIOLATED = "property-violated"
INVALID_ACCEPTED = "invalid-accepted"
INVALID_MESSAGE = "invalid value accepted"
# A list element in a module-system location, as `listOf` names it.
LIST_ENTRY = re.compile(r"\[definition \d+-entry \d+\]")

OPTION_FRAME = re.compile(r"while evaluating the option `(.*)':?$", re.S)
# Code spans such as a type in `...' stay as they are.
CODE_SPAN = re.compile(r"`[^`']*'")
# A segment of an option path as `showOption` prints it: a bare name, a
# quoted name, a placeholder, or `*`.
_SEGMENT = r'[A-Za-z_][A-Za-z0-9_\'-]*|"(?:[^"\\\n]|\\.)*"|<[^<>`\n]*>|\*'
# A code span that holds an option path. A quoted segment may hold `'`, so
# this goes before `CODE_SPAN`.
OPTION_SPAN = re.compile(rf"`(?:{_SEGMENT})(?:\.(?:{_SEGMENT}))*'")
QUOTED_SEGMENT = re.compile(r'"(?:[^"\\\n]|\\.)*"')
SPAN = re.compile(f"{OPTION_SPAN.pattern}|{CODE_SPAN.pattern}")
BUILTIN = re.compile(r"'builtins\.[A-Za-z0-9_']+'")
QUOTED = re.compile(r"'[^'\n]*'|\"(?:[^\"\\\n]|\\.)*\"")
FLOAT = re.compile(r"(?<![\w.<])-?\d+\.\d+(?:[eE][+-]?\d+)?(?![\w.>])")
INT = re.compile(r"(?<![\w.<])-?\d+(?![\w.>])")
SHOW_SEGMENT = re.compile(r'"((?:[^"\\]|\\.)*)"|([^.]+)')
# A path to a store entry in any store directory: a directory path, then a
# name of 32 nix-base32 digits and `-`, then the rest of the path.
STORE_PATH = re.compile(
    r"(?<![\w.<>-])(?:/[^\s/'\"`]+)+/[0-9abcdfghijklmnpqrsvwxyz]{32}-[^\s'\"`]*"
)


def has_message(outcome: Outcome, result: RawResult) -> bool:
    """Whether `result` signs with its message. A stack overflow without
    an error line, the aarch64 SIGSEGV, signs like a crash."""
    if outcome is Outcome.STACK_OVERFLOW:
        return result.error is not None
    return outcome.has_message


def normalise(text: str, fixture_root: str | None, target_root: str | None = None) -> str:
    """The message with ANSI codes removed and literals replaced.

    The fixture directory becomes `<fixture>`, the target root `<root>`,
    store paths `<store-path>`, quoted tokens `<name>`, and numbers
    `<float>` and `<int>`. A quoted builtin name such as `'builtins.head'`
    names code, not data, and stays. Code spans stay as well, except that a
    quoted segment of an option path in one becomes `<name>`, or `*` for a
    list element, so a generated attribute name gives one text (#97). The
    target root appears where lib
    lists a definition from a target file, and replacing it keeps the
    signature the same wherever the target is checked out. It goes before
    store paths, so a target inside a store reads `<root>/...` too (#58).
    A store path is any path to an entry named by a store hash, whatever
    the store directory of the run, so the signature does not depend on it.
    """
    text = strip_ansi(text).strip()
    if fixture_root:
        text = text.replace(fixture_root, "<fixture>")
    if target_root and target_root != "/":
        text = re.sub(re.escape(target_root.rstrip("/")) + r"(?=[/'`\s]|$)", "<root>", text)
    text = STORE_PATH.sub("<store-path>", text)

    def outside_code(pattern: re.Pattern, replacement, value: str) -> str:
        parts = []
        last = 0
        for span in SPAN.finditer(value):
            parts.append(pattern.sub(replacement, value[last : span.start()]))
            parts.append(_span(span.group(0)))
            last = span.end()
        parts.append(pattern.sub(replacement, value[last:]))
        return "".join(parts)

    def quoted(match: re.Match) -> str:
        return match.group(0) if BUILTIN.fullmatch(match.group(0)) else "<name>"

    text = outside_code(QUOTED, quoted, text)
    text = outside_code(FLOAT, "<float>", text)
    return outside_code(INT, "<int>", text)


def _span(span: str) -> str:
    """A code span with the quoted segments of an option path folded."""
    if OPTION_SPAN.fullmatch(span):
        return QUOTED_SEGMENT.sub(_quoted_segment, span)
    return span


def _quoted_segment(match: re.Match) -> str:
    """The placeholder for a quoted segment of an option path."""
    name = re.sub(r"\\(.)", r"\1", match.group(0)[1:-1])
    return "*" if LIST_ENTRY.fullmatch(name) else "<name>"


def fold(segment: str) -> str:
    """A concrete key of an option path in placeholder form when
    `showOption` quotes it: `*` for a list element, else `<name>` (#97).
    A key that `showOption` prints bare stays."""
    if segment == "*" or re.fullmatch(r"<[^>]*>", segment):
        return segment
    if BARE_NAME.fullmatch(segment) and segment not in KEYWORDS:
        return segment
    return "*" if LIST_ENTRY.fullmatch(segment) else "<name>"


def frame_file(frame: Frame) -> str | None:
    """The file of a frame without the `:LINE:COLUMN` CppNix appends."""
    if frame.file is None:
        return None
    suffix = f":{frame.line}:{frame.column}"
    return frame.file.removesuffix(suffix)


@dataclass(frozen=True)
class Position:
    """A trace position relative to the target root."""

    file: str
    line: int | None
    column: int | None

    def short(self) -> str:
        return f"{self.file}:{self.line}" if self.line is not None else self.file

    def long(self) -> str:
        if self.column is None:
            return self.short()
        return f"{self.short()}:{self.column}"

    def to_json(self) -> dict:
        return {"file": self.file, "line": self.line, "column": self.column}


@dataclass(frozen=True)
class Roots:
    """The target root and the lib root, both canonical."""

    target: str
    lib: str | None

    def relative(self, frame: Frame) -> Position | None:
        """The frame's position when it is a target frame."""
        file = frame_file(frame)
        if file is None or not file.startswith("/"):
            return None
        relative = _target_file(self.target, self.lib, file)
        if relative is None:
            return None
        return Position(relative, frame.line, frame.column)

    def target_frames(self, result: RawResult) -> list[tuple[Position, str]]:
        """Each target frame with its message, innermost first."""
        out = []
        for frame in result.trace:
            position = self.relative(frame)
            if position is not None:
                out.append((position, strip_ansi(frame.raw_msg).strip()))
        return out


@functools.lru_cache(maxsize=4096)
def _target_file(target: str, lib: str | None, file: str) -> str | None:
    """`file` relative to the target root, or None outside it or under the
    lib. A stack overflow trace repeats a few files over thousands of
    frames, so the canonical path is computed once per file."""
    file = os.path.realpath(file)
    if not _under(file, target):
        return None
    if lib is not None and _under(file, lib):
        return None
    return os.path.relpath(file, target)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def option_frame(result: RawResult) -> str | None:
    """The option named by the innermost `while evaluating the option` frame."""
    for frame in result.trace:
        match = OPTION_FRAME.search(strip_ansi(frame.raw_msg).strip())
        if match is not None:
            return match.group(1)
    return None


def parse_option(text: str) -> tuple[str, ...]:
    """The segments of an option path in `showOption` form."""
    out = []
    pos = 0
    while pos < len(text):
        match = SHOW_SEGMENT.match(text, pos)
        if match is None:
            break
        if match.group(1) is not None:
            out.append(re.sub(r"\\(.)", r"\1", match.group(1)))
        else:
            out.append(match.group(2))
        pos = match.end()
        if pos < len(text) and text[pos] == ".":
            pos += 1
    return tuple(out)


class Placeholders:
    """Turns concrete option paths into the placeholder form of the
    coverage list, using the schema."""

    def __init__(self, analysis: Analysis):
        self.analysis = analysis
        # The type node of each declared path that `defined` has seen.
        self.types: dict[str, str] = {}

    def option(self, text: str | None) -> str | None:
        """An option path from a message in placeholder form. A key that the
        schema walk leaves concrete, outside every declared option or below
        a type without options, becomes `<name>` or `*` when `showOption`
        quotes it, as in a message (#97). Declared option names stay."""
        if text is None:
            return None
        return coverage.show_path(self.path(parse_option(text)))

    def path(self, segments: tuple[str, ...]) -> tuple[str, ...]:
        return self._options(self.analysis.options, self.analysis.freeform, segments)

    def _options(
        self, options: Iterable[Option], freeform: str | None, segments: tuple[str, ...]
    ) -> tuple[str, ...]:
        if not segments:
            return ()
        for o in sorted(options, key=lambda o: -len(o.path)):
            if segments[: len(o.path)] == o.path:
                rest = segments[len(o.path) :]
                return (*o.path, *self._type(o.type, rest))
        if freeform is not None:
            return self._type(freeform, segments)
        return tuple(fold(s) for s in segments)

    def _type(self, type_id: str, segments: tuple[str, ...]) -> tuple[str, ...]:
        if not segments:
            return ()
        analysis = self.analysis
        kind = analysis.kinds[type_id]
        nested = analysis.node(type_id).get("nested") or {}
        match kind:
            case "attrsOf" | "lazyAttrsOf":
                payload = analysis.node(type_id).get("payload") or {}
                name = payload.get("placeholder") or "name"
                return (f"<{name}>", *self._type(nested["elemType"], segments[1:]))
            case "listOf":
                return ("*", *self._type(nested["elemType"], segments[1:]))
            case "submodule":
                return self._options(
                    analysis.sub_options(type_id), nested.get("freeformType"), segments
                )
            case "nullOr" | "unique" | "functionTo":
                return self._type(nested["elemType"], segments)
            case "either" | "coercedTo":
                for child in nested.values():
                    if analysis.kinds[child] in ("submodule", "attrsOf", "lazyAttrsOf", "listOf"):
                        return self._type(child, segments)
        return tuple(fold(s) for s in segments)

    def declared(self, path: tuple[str | int, ...]) -> tuple[str | None, tuple[str, ...]]:
        """The deepest declared option holding the value path `path`, in
        placeholder form, and the concrete attribute path down to it.

        An `attrsOf` key counts as an option level, as `<name>` does in
        lib. A list element counts only through a submodule option below
        it, and the concrete path stops at the list, since a reproducer
        compares the list whole. The option is None outside every
        declared option."""
        walk = _Declared(self.analysis)
        walk.options(self.analysis.options, self.analysis.freeform, tuple(path), (), ())
        if walk.shown is None:
            return None, ()
        return coverage.show_path(walk.shown), walk.concrete

    def defined(self, config: Attrs) -> list[str]:
        """The sorted declared option paths that `config` defines, with
        placeholders for attrset keys and list elements."""
        out: dict[tuple[str, ...], str] = {}
        self._collect(self.analysis.options, config, (), out)
        shown = {coverage.show_path(p): t for p, t in out.items()}
        self.types.update(shown)
        return sorted(shown)

    def marks(self, config: Attrs) -> tuple[Mark, ...]:
        """The near misses in `config`, in placeholder path order."""
        walk = _MarkWalk(self.analysis)
        walk.options(self.analysis.options, self.analysis.freeform, config, (), ())
        return tuple(sorted(walk.out, key=lambda m: (m.segments, m.concrete)))

    def type_node(self, path: str) -> dict:
        """The type node of a path that `defined` returned."""
        type_id = self.types.get(path)
        return {} if type_id is None else self.analysis.node(type_id)

    def _collect(self, options, value: Value, prefix: tuple[str, ...], out: dict) -> None:
        for o in options:
            node: Value | None = value
            for name in o.path:
                node = node.get(name) if isinstance(node, Attrs) else None
            if node is None:
                continue
            path = (*prefix, *o.path)
            out[path] = o.type
            self._inside(o.type, node, path, out)

    def _inside(self, type_id: str, value: Value, path: tuple[str, ...], out: dict) -> None:
        analysis = self.analysis
        kind = analysis.kinds[type_id]
        nested = analysis.node(type_id).get("nested") or {}
        match kind, value:
            case "submodule", Attrs():
                payload = analysis.node(type_id).get("payload") or {}
                if payload.get("shorthandOnlyDefinesConfig") is False:
                    value = value.get("config") or Attrs()
                self._collect(analysis.sub_options(type_id), value, path, out)
            case ("attrsOf" | "lazyAttrsOf"), Attrs(items):
                payload = analysis.node(type_id).get("payload") or {}
                name = f"<{payload.get('placeholder') or 'name'}>"
                for _, item in items:
                    self._inside(nested["elemType"], item, (*path, name), out)
            case "listOf", List(items):
                for item in items:
                    self._inside(nested["elemType"], item, (*path, "*"), out)
            case ("nullOr" | "unique"), _:
                self._inside(nested["elemType"], value, path, out)


class _Declared:
    """Walks a value path down the schema for `Placeholders.declared`."""

    def __init__(self, analysis: Analysis):
        self.analysis = analysis
        self.shown: tuple[str, ...] | None = None
        self.concrete: tuple[str, ...] = ()
        self.listed = False

    def boundary(self, shown: tuple[str, ...], concrete: tuple[str, ...]) -> None:
        self.shown = shown
        if not self.listed:
            self.concrete = concrete

    def options(self, options, freeform, rest, shown, concrete) -> None:
        names = tuple(rest[: next((i for i, s in enumerate(rest) if isinstance(s, int)), len(rest))])
        for o in sorted(options, key=lambda o: -len(o.path)):
            if names[: len(o.path)] == o.path:
                here = (*shown, *o.path)
                self.boundary(here, (*concrete, *o.path))
                self.type(o.type, rest[len(o.path) :], here, (*concrete, *o.path))
                return
        if freeform is not None and names:
            self.type(freeform, rest, shown, concrete)

    def type(self, type_id: str, rest, shown, concrete) -> None:
        if not rest:
            return
        analysis = self.analysis
        kind = analysis.kinds[type_id]
        if kind == HINTED:
            kind = analysis.base_kinds[type_id]
        nested = analysis.node(type_id).get("nested") or {}
        match kind:
            case "attrsOf" | "lazyAttrsOf" if isinstance(rest[0], str):
                payload = analysis.node(type_id).get("payload") or {}
                here = (*shown, f"<{payload.get('placeholder') or 'name'}>")
                self.boundary(here, (*concrete, rest[0]))
                self.type(nested["elemType"], rest[1:], here, (*concrete, rest[0]))
            case "listOf" if isinstance(rest[0], int):
                self.listed = True
                self.type(nested["elemType"], rest[1:], (*shown, "*"), concrete)
            case "submodule":
                payload = analysis.node(type_id).get("payload") or {}
                if payload.get("shorthandOnlyDefinesConfig") is False:
                    return
                self.options(
                    analysis.sub_options(type_id), nested.get("freeformType"), rest, shown, concrete
                )
            case "nullOr" | "unique":
                self.type(nested["elemType"], rest, shown, concrete)
            case "either" | "coercedTo":
                for child in nested.values():
                    if analysis.kinds[child] in ("submodule", "attrsOf", "lazyAttrsOf", "listOf"):
                        self.type(child, rest, shown, concrete)
                        return


@dataclass(frozen=True)
class Mark:
    """A near miss in a generated config. `segments` is its option path in
    placeholder form, `concrete` the path with the drawn keys and `*` for
    list elements, and `type_id` the node whose type refuses `value`."""

    segments: tuple[str, ...]
    concrete: tuple[str, ...]
    type_id: str
    value: Value

    @property
    def path(self) -> str:
        return coverage.show_path(self.segments)

    def names(self, option: tuple[str, ...]) -> bool:
        """Whether a rejection of the placeholder path `option` names this
        position. Both paths are cut at the first list element, since a
        `listOf` location names the definition and not the index, and one
        must lead to the other."""
        a, b = _to_list(self.segments), _to_list(option)
        return a[: len(b)] == b or b[: len(a)] == a


def _to_list(segments: tuple[str, ...]) -> tuple[str, ...]:
    for i, name in enumerate(segments):
        if name == "*" or LIST_ENTRY.fullmatch(name):
            return segments[:i]
    return segments


class _MarkWalk:
    """Finds the near misses of a config with the schema, the way the
    module system reaches each value."""

    def __init__(self, analysis: Analysis):
        self.analysis = analysis
        self.out: list[Mark] = []

    def options(self, options, freeform, value, shown, concrete) -> None:
        if not isinstance(value, Attrs):
            return
        declared = set()
        for o in options:
            declared.add(o.path[0])
            node: Value | None = value
            for name in o.path:
                node = node.get(name) if isinstance(node, Attrs) else None
            if node is not None:
                self.value(o.type, node, (*shown, *o.path), (*concrete, *o.path))
        if freeform is None or self.kind(freeform) not in ("attrsOf", "lazyAttrsOf"):
            return
        element = self.analysis.nested(freeform, "elemType")
        name = self.placeholder(freeform)
        for key, item in value.items:
            if key not in declared and key != "_module":
                self.value(element, item, (*shown, name), (*concrete, key))

    def kind(self, type_id: str):
        kind = self.analysis.kinds[type_id]
        return self.analysis.base_kinds[type_id] if kind == HINTED else kind

    def placeholder(self, type_id: str) -> str:
        payload = self.analysis.node(type_id).get("payload") or {}
        return f"<{payload.get('placeholder') or 'name'}>"

    def value(self, type_id: str, value: Value, shown: tuple, concrete: tuple) -> None:
        if isinstance(value, NearMiss):
            self.out.append(Mark(shown, concrete, value.type_id, value.value))
            return
        analysis = self.analysis
        kind = self.kind(type_id)
        nested = analysis.node(type_id).get("nested") or {}
        if isinstance(kind, Constraint) and isinstance(kind.strategy, NonEmptyList):
            nested = {"elemType": kind.strategy.element}
            kind = "listOf"
        match kind, value:
            case "submodule", Attrs():
                payload = analysis.node(type_id).get("payload") or {}
                if payload.get("shorthandOnlyDefinesConfig") is False:
                    value = value.get("config") or Attrs()
                self.options(
                    analysis.sub_options(type_id),
                    nested.get("freeformType"),
                    value,
                    shown,
                    concrete,
                )
            case ("attrsOf" | "lazyAttrsOf"), Attrs(items):
                name = self.placeholder(type_id)
                for key, item in items:
                    self.value(nested["elemType"], item, (*shown, name), (*concrete, key))
            case "listOf", List(items):
                for item in items:
                    self.value(nested["elemType"], item, (*shown, "*"), (*concrete, "*"))
            case "attrTag", Attrs(items) if len(items) == 1:
                ((tag, item),) = items
                for o in analysis.sub_options(type_id):
                    if o.path == (tag,):
                        self.value(o.type, item, (*shown, tag), (*concrete, tag))
            case ("nullOr" | "unique"), _:
                self.value(nested["elemType"], value, shown, concrete)


@dataclass(frozen=True)
class Signature:
    """The named components of one failure signature."""

    property: str
    outcome: str
    message: str | None = None
    option: str | None = None
    position: str | None = None
    paths: tuple[str, ...] | None = None
    # The evaluator groups of a `differential` signature, as
    # `cppnix, lix-2.96 | lix-2.95`. `outcome` then holds the class of
    # each group in the same order, as `eval-error | success`.
    grouping: str | None = None
    # The refusing type of an `invalid-accepted` verdict.
    type: str | None = None
    # The merge relation of a `property-violated` verdict.
    relation: str | None = None
    # The first differing derived path of a derived mismatch (#63), and the
    # names of the deepest differing derivations below it, or None.
    derived: str | None = None
    derivation: tuple[str, ...] | None = None

    def _option_or_derived(self) -> list[tuple[str, str]]:
        """`option`, or `derived` and `derivation` for a derived mismatch."""
        if self.derived is None:
            return [("option", self.option or "")]
        out = [("derived", self.derived)]
        if self.derivation is not None:
            out.append(("derivation", "\n".join(self.derivation)))
        return out

    def components(self) -> list[tuple[str, str]]:
        out = [("property", self.property)]
        if self.relation is not None:
            out.append(("relation", self.relation))
        out.append(("outcome", self.outcome))
        if self.grouping is not None:
            out.append(("grouping", self.grouping))
            if self.paths is not None:
                out.append(("paths", "\n".join(self.paths)))
            elif self.message is None:
                # Both sides succeed with unequal values (rule 1).
                out += self._option_or_derived()
            else:
                out += [
                    ("message", self.message),
                    ("option", self.option or ""),
                    ("position", self.position or "<none>"),
                ]
            return out
        if self.relation is not None:
            out += self._option_or_derived()
        elif self.type is not None:
            out += [
                ("message", self.message or ""),
                ("option", self.option or ""),
                ("type", self.type),
            ]
        elif self.paths is not None:
            out.append(("paths", "\n".join(self.paths)))
        else:
            out += [
                ("message", self.message or ""),
                ("option", self.option or ""),
                ("position", self.position or "<none>"),
            ]
        return out

    @property
    def digest(self) -> str:
        """The full sha256 that names a corpus entry (#20)."""
        parts = [str(SCHEME)] + [f"{name}={value}" for name, value in self.components()]
        return hashlib.sha256("\0".join(parts).encode()).hexdigest()

    @property
    def id(self) -> str:
        return self.digest[:ID_LENGTH]

    def stored(self) -> dict:
        """Every field, as a corpus entry stores the components. `derived`
        and `derivation` are left out when unset, so an entry stored before
        #63 compares equal to its new signature on a scheme migration."""
        out = {
            "property": self.property,
            "relation": self.relation,
            "outcome": self.outcome,
            "grouping": self.grouping,
            "message": self.message,
            "option": self.option,
            "position": self.position,
            "paths": None if self.paths is None else list(self.paths),
            "type": self.type,
        }
        if self.derived is not None:
            out["derived"] = self.derived
            out["derivation"] = None if self.derivation is None else list(self.derivation)
        return out

    @classmethod
    def from_stored(cls, data: dict) -> Signature:
        paths = data.get("paths")
        derivation = data.get("derivation")
        return cls(
            property=data["property"],
            outcome=data["outcome"],
            message=data.get("message"),
            option=data.get("option"),
            position=data.get("position"),
            paths=None if paths is None else tuple(paths),
            grouping=data.get("grouping"),
            type=data.get("type"),
            relation=data.get("relation"),
            derived=data.get("derived"),
            derivation=None if derivation is None else tuple(derivation),
        )

    def to_json(self) -> dict:
        return {
            "message": self.message,
            "option": self.option,
            "position": self.position if self.paths is None else None,
            "paths": None if self.paths is None else list(self.paths),
            "type": self.type,
            "grouping": self.grouping,
            "derived": self.derived,
            "derivation": None if self.derivation is None else list(self.derivation),
        }


@dataclass(frozen=True)
class Signer:
    """Builds signatures for one run."""

    roots: Roots
    placeholders: Placeholders
    fixture_root: str | None

    def message(self, result: RawResult) -> str | None:
        text = error_text(result)
        if text is None:
            return None
        return normalise(text, self.fixture_root, self.roots.target)

    def position(self, result: RawResult) -> Position | None:
        frames = self.roots.target_frames(result)
        return frames[0][0] if frames else None

    def shrink_key(self, outcome: Outcome, result: RawResult) -> tuple:
        """What shrinking matches on. Classes without a message match on
        the class alone, and the paths come from the shrunk example."""
        if not has_message(outcome, result):
            return (VALID_INPUT, str(outcome))
        return (VALID_INPUT, str(outcome), *self._message_parts(result))

    def _message_parts(self, result: RawResult) -> tuple[str | None, str | None, str | None]:
        position = self.position(result)
        return (
            self.message(result),
            self.placeholders.option(option_frame(result)),
            position.short() if position else None,
        )

    def sign(self, outcome: Outcome, result: RawResult, config: Attrs) -> Signature:
        if not has_message(outcome, result):
            return Signature(
                VALID_INPUT, str(outcome), paths=tuple(self.placeholders.defined(config))
            )
        return Signature(VALID_INPUT, str(outcome), *self._message_parts(result))

    def type_text(self, mark: Mark) -> str:
        """The type of a near miss as the report names it, its
        `description`, or its `name` when the description is null."""
        # A stored near miss can name a type the target no longer has.
        nodes = self.placeholders.analysis.types
        node = nodes[mark.type_id] if mark.type_id in nodes else {}
        return node.get("description") or node.get("name") or mark.type_id

    def invalid_key(self, mark: Mark) -> tuple:
        return (VALID_INPUT, INVALID_ACCEPTED, mark.path, self.type_text(mark))

    def invalid_accepted(self, mark: Mark) -> Signature:
        return Signature(
            VALID_INPUT,
            INVALID_ACCEPTED,
            message=INVALID_MESSAGE,
            option=mark.path,
            type=self.type_text(mark),
        )

    def under(self, signature: Signature, prop: str) -> Signature:
        """`signature` filed under the property `prop`."""
        return dataclasses.replace(signature, property=prop)

    def violated(
        self,
        relation: str,
        option: str | None,
        derived: str | None = None,
        derivation: tuple[str, ...] | None = None,
    ) -> Signature:
        """The `property-violated` verdict of a merge relation, at an
        option or at a derived path."""
        return Signature(
            MERGE,
            PROPERTY_VIOLATED,
            option=option,
            relation=relation,
            derived=derived,
            derivation=derivation,
        )

    def frame_option(self, result: RawResult) -> str | None:
        """The option of the innermost option frame, in placeholder form."""
        return self.placeholders.option(option_frame(result))
