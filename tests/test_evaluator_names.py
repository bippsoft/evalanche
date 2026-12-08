"""Guard against naming evaluators outside `src/evalanche/evaluators.py`
(#101). Code works over the evaluator list, and the references that remain
are recorded in `BASELINE` until #65 removes them.

A reference is one of the names below, taken from `EVALUATORS`.

- **Name**: the evaluator's `name` as an identifier, such as an attribute,
  a variable, a keyword or a parameter, or as a word in a string that is
  not a docstring.
- **Constant**: the module constant in `evaluators.py` that holds it.
- **Environment variable**: its `env_var`, as an identifier or in a string.

The scan covers the Python and Nix files under `src/evalanche` except
`evaluators.py`, which defines the evaluators, and the files in
`TEMPORARY`.

`flake.nix`, `tests/` and `docs/` are not scanned. `flake.nix` pins the
evaluator packages and sets their environment variables, so it is the Nix
side of `evaluators.py`. The tests check the behaviour of the two pinned
evaluators and their fixtures plant faults in one of them. The docs
describe that behaviour in prose."""

import ast
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from evalanche import evaluators
from evalanche.evaluators import EVALUATORS

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src" / "evalanche"
DEFINITION = "evaluators.py"

# Files left out until #65 moves the family tables, or at least their
# family keys, into `evaluators.py` or a data file it owns. They pair the
# sides of the wording table and the divergence list by family (#46), and
# a family is spelled like the evaluator name of its pinned version.
TEMPORARY = {
    "wording.py": "#65, the wording table pairs its sides by family",
    "divergences.nix": "#65, the divergence list pairs its sides by family",
}

# References in each scope, keyed by `path::scope`. The scope is the
# qualified name of the innermost function or class, or `<module>`, and a
# Nix file is one scope. A count may only fall, and the baseline falls
# with it. #65 lowers every count to zero.
BASELINE: dict[str, int] = {
    "src/evalanche/cli.py::<module>": 1,
    "src/evalanche/cli.py::fuzz_in": 4,
    "src/evalanche/cli.py::parser": 2,
    "src/evalanche/cli.py::replay_target": 4,
    "src/evalanche/differential.py::DifferentialFuzzer.failure": 2,
    "src/evalanche/divergences.py::<module>": 1,
    "src/evalanche/divergences.py::load": 1,
    "src/evalanche/fuzz.py::<module>": 2,
    "src/evalanche/fuzz.py::Failure": 2,
    "src/evalanche/fuzz.py::Fuzzer.__init__": 8,
    "src/evalanche/fuzz.py::Fuzzer.body": 1,
    "src/evalanche/fuzz.py::Fuzzer.cross_check": 14,
    "src/evalanche/fuzz.py::Fuzzer.evaluate_batch": 2,
    "src/evalanche/fuzz.py::Fuzzer.failures": 14,
    "src/evalanche/fuzz.py::Fuzzer.provisional": 5,
    "src/evalanche/fuzz.py::Fuzzer.record": 1,
    "src/evalanche/fuzz.py::Fuzzer.replay_case": 1,
    "src/evalanche/merge.py::<module>": 1,
    "src/evalanche/merge.py::MergeFuzzer.detail": 3,
    "src/evalanche/merge.py::MergeFuzzer.evaluate_batch": 2,
    "src/evalanche/merge.py::MergeFuzzer.evaluate_one": 1,
    "src/evalanche/merge.py::MergeFuzzer.failures": 13,
    "src/evalanche/merge.py::MergeFuzzer.gives": 1,
    "src/evalanche/merge.py::MergeFuzzer.provisional": 2,
    "src/evalanche/merge.py::MergeFuzzer.record": 1,
    "src/evalanche/merge.py::MergeFuzzer.violated_derived": 1,
    "src/evalanche/merge.py::Observed": 2,
    "src/evalanche/report.py::<module>": 2,
    "src/evalanche/report.py::accepted": 9,
    "src/evalanche/report.py::block": 3,
    "src/evalanche/report.py::expected": 15,
    "src/evalanche/report.py::human": 2,
    "src/evalanche/report.py::json_evaluators": 4,
    "src/evalanche/report.py::json_observed": 2,
    "src/evalanche/report.py::lix_agrees": 3,
    "src/evalanche/report.py::lix_line": 10,
    "src/evalanche/report.py::merge_block": 1,
    "src/evalanche/report.py::merge_expected": 4,
    "src/evalanche/report.py::merge_lix_line": 5,
    "src/evalanche/report.py::observed_text": 2,
}


@dataclass(frozen=True)
class Reference:
    path: str
    line: int
    scope: str
    text: str

    @property
    def key(self) -> str:
        return f"{self.path}::{self.scope}"

    def __str__(self) -> str:
        return f"{self.path}:{self.line} in {self.scope}: {self.text}"


def constants() -> set[str]:
    """The names in `evaluators.py` bound to an evaluator of `EVALUATORS`."""
    return {
        name
        for name, value in vars(evaluators).items()
        if any(value is e for e in EVALUATORS)
    }


def identifiers() -> set[str]:
    names = {e.name for e in EVALUATORS} | {e.env_var for e in EVALUATORS}
    return names | constants()


def word(name: str) -> re.Pattern:
    """`name` as a word of its own. A dot or a hyphen before it, or a
    hyphen after it, makes it part of a longer name such as a host name or
    `lix-2.96`."""
    return re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w-])")


WORDS = [word(n) for n in sorted(identifiers())]


def in_text(text: str) -> list[str]:
    return [m.group(0) for p in WORDS for m in p.finditer(text)]


def docstrings(tree: ast.Module) -> set[int]:
    """The ids of the docstring nodes of `tree`."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


class Scanner(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.Module):
        self.path = path
        self.names = identifiers()
        self.skip = docstrings(tree)
        self.scopes: list[str] = []
        self.found: list[Reference] = []

    def add(self, node: ast.AST, text: str) -> None:
        scope = ".".join(self.scopes) or "<module>"
        self.found.append(Reference(self.path, node.lineno, scope, text))

    def name(self, node: ast.AST, value: str | None) -> None:
        if value in self.names:
            self.add(node, value)

    def scoped(self, node) -> None:
        self.name(node, node.name)
        self.scopes.append(node.name)
        self.generic_visit(node)
        self.scopes.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = scoped

    def visit_Name(self, node: ast.Name) -> None:
        self.name(node, node.id)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.name(node, node.attr)
        self.generic_visit(node)

    def visit_arg(self, node: ast.arg) -> None:
        self.name(node, node.arg)
        self.generic_visit(node)

    def visit_keyword(self, node: ast.keyword) -> None:
        self.name(node, node.arg)
        self.generic_visit(node)

    def visit_alias(self, node: ast.alias) -> None:
        self.name(node, node.name)
        if node.asname is not None:
            self.name(node, node.asname)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and id(node) not in self.skip:
            for text in in_text(node.value):
                self.add(node, repr(text))


def scan_python(path: Path, name: str) -> list[Reference]:
    tree = ast.parse(path.read_text(), filename=str(path))
    scanner = Scanner(name, tree)
    scanner.visit(tree)
    return scanner.found


def scan_nix(path: Path, name: str) -> list[Reference]:
    """Every word of `path` outside a `#` comment, as one scope."""
    found = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        code = re.sub(r"(^|\s)#.*", "", line)
        found += [Reference(name, number, "<file>", t) for t in in_text(code)]
    return found


def references() -> list[Reference]:
    found = []
    for path in sorted(SOURCE.rglob("*")):
        if path.name == DEFINITION or path.name in TEMPORARY:
            continue
        name = str(path.relative_to(ROOT))
        if path.suffix == ".py":
            found += scan_python(path, name)
        elif path.suffix == ".nix":
            found += scan_nix(path, name)
    return found


def test_the_scan_takes_every_evaluator_from_the_list():
    """Each evaluator gives its name, its constant and its variable, so a
    third evaluator added to `EVALUATORS` is guarded with no change here."""
    names = identifiers()
    for e in EVALUATORS:
        assert e.name in names and e.env_var in names
    assert len(constants()) == len(EVALUATORS)


def test_the_scan_finds_each_kind_of_reference(tmp_path):
    """A planted module names an evaluator in every way the scan counts,
    and in the ways it leaves alone."""
    e = EVALUATORS[0]
    (constant,) = (n for n, v in vars(evaluators).items() if v is e)
    source = (
        f'"""A docstring that names {e.name}."""\n'
        f"from evalanche.evaluators import {constant}\n"
        f"def run(failure, {e.name}):\n"
        f"    # a comment naming {e.name}\n"
        f"    failure.{e.name}\n"
        f"    record({e.name}=1, label='{e.name}-2.96', host='docs.{e.name}.systems')\n"
        f"    return f'{{BLOCK}}{e.name}    done', '{e.env_var}'\n"
    )
    path = tmp_path / "planted.py"
    path.write_text(source)
    found = scan_python(path, "planted.py")
    assert [(r.line, r.scope, r.text) for r in found] == [
        (2, "<module>", constant),
        (3, "run", e.name),
        (5, "run", e.name),
        (6, "run", e.name),
        (7, "run", repr(e.name)),
        (7, "run", repr(e.env_var)),
    ]


def test_evaluators_are_not_named_outside_evaluators_py():
    """No scope gains a reference over `BASELINE`. A failure lists the
    references of each scope that rose, and the new code goes through the
    evaluator list instead (`cli.evaluators(args)` or `EVALUATORS`)."""
    found = references()
    counts = Counter(r.key for r in found)
    over = sorted(k for k, n in counts.items() if n > BASELINE.get(k, 0))
    lines = []
    for key in over:
        lines.append(f"{key}: {counts[key]} references, baseline {BASELINE.get(key, 0)}")
        lines += [f"  {r}" for r in sorted(found, key=lambda r: r.line) if r.key == key]
    assert not over, (
        "Evaluators are named outside src/evalanche/evaluators.py. Work over "
        "the evaluator list instead.\n" + "\n".join(lines)
    )


def test_the_baseline_falls_with_the_count():
    """A scope with fewer references than `BASELINE` fails until the
    baseline records the lower number, so the room left by a removed
    reference cannot be taken by a new one."""
    counts = Counter(r.key for r in references())
    under = sorted(k for k, n in BASELINE.items() if counts[k] < n)
    lines = [
        f"{key}: {counts[key]} references, baseline {BASELINE[key]}, set it to {counts[key]}"
        if counts[key]
        else f"{key}: no references, baseline {BASELINE[key]}, remove the entry"
        for key in under
    ]
    assert not under, "Lower the baseline in tests/test_evaluator_names.py.\n" + "\n".join(lines)
