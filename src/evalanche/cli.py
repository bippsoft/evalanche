"""Command line entry point.

Exit codes: `0` when no failure was found, `1` when at least one failure
signature was found, `2` for a usage error or a target error, and `3` when
the target loads and `--strict` refuses an entry of the coverage list.
"""

import argparse
import dataclasses
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from evalanche import (
    __version__,
    budget,
    coverage,
    differential,
    fuzz,
    harness,
    hints,
    merge,
    outcome,
    report,
    strategies,
    targets,
)
from evalanche.evaluators import CPPNIX, EVALUATORS, Evaluator
from evalanche.signature import DIFFERENTIAL, MERGE, VALID_INPUT
from evalanche.stores import PrivateStores

EXIT_OK = 0
EXIT_FAILURES = 1
EXIT_ERROR = 2
EXIT_STRICT = 3

PROPERTIES = ("valid-input", "merge", "differential")

DEFAULT_FINGERPRINT_DEPTH = 3
SCHEMA_OUTPUT_LIMIT = 2**30


def property_name(value: str) -> str:
    if value in PROPERTIES:
        return value
    if re.fullmatch(r"merge\.[A-Za-z0-9_-]+", value):
        relation = value.split(".", 1)[1]
        if relation in merge.RELATIONS:
            return value
        raise argparse.ArgumentTypeError(
            f"unknown merge relation `{relation}`, expected one of "
            + ", ".join(f"`{name}`" for name in merge.RELATIONS)
        )
    raise argparse.ArgumentTypeError(
        f"unknown property `{value}`, expected one of "
        + ", ".join(f"`{name}`" for name in PROPERTIES)
        + " or `merge.<relation>`"
    )


def nix_bin(value: str) -> tuple[str, Path]:
    name, sep, directory = value.partition("=")
    names = [evaluator.name for evaluator in EVALUATORS]
    if not sep or name not in names or not directory:
        raise argparse.ArgumentTypeError(
            f"expected NAME=DIR with NAME one of {', '.join(names)}, got `{value}`"
        )
    return name, Path(directory).expanduser()


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value}")
    return number


def positive_float(value: str) -> float:
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError(f"expected a positive number, got {value}")
    return number


def heap_size(value: str) -> str:
    if value == "none" or re.fullmatch(r"[1-9][0-9]*[KMGkmg]?", value):
        return value
    raise argparse.ArgumentTypeError(
        f"expected a size such as 512M or `none`, got `{value}`"
    )


def percentage(value: str) -> float:
    number = float(value)
    if not 0 <= number <= 100:
        raise argparse.ArgumentTypeError(f"expected a percentage from 0 to 100, got {value}")
    return number


def rate(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    if not 0 <= number <= 1:
        raise argparse.ArgumentTypeError(f"expected a rate from 0 to 1, got `{value}`")
    return number


def seed(value: str) -> int:
    number = int(value)
    if not 0 <= number < 2**64:
        raise argparse.ArgumentTypeError(f"expected an integer from 0 to 2^64 - 1, got {value}")
    return number


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="evalanche",
        description="Differential fuzzer for the CppNix and Lix evaluators.",
    )
    top.add_argument(
        "--version",
        action="store_true",
        help="print the evalanche version and both evaluator versions",
    )

    evaluator_flags = argparse.ArgumentParser(add_help=False)
    evaluator_flags.add_argument(
        "--nix-bin",
        type=nix_bin,
        action="append",
        default=[],
        metavar="NAME=DIR",
        help="use the evaluator in DIR instead of the pinned one, NAME is cppnix or lix",
    )

    json_flag = argparse.ArgumentParser(add_help=False)
    json_flag.add_argument("--json", action="store_true", help="print JSON")

    option_flag = argparse.ArgumentParser(add_help=False)
    option_flag.add_argument(
        "--option",
        nargs=2,
        action="append",
        default=[],
        metavar=("NAME", "VALUE"),
        help="pass a Nix setting to both evaluators after the fixed settings, repeatable",
    )

    run_flags = argparse.ArgumentParser(add_help=False)
    run_flags.add_argument(
        "--time-budget",
        type=positive_float,
        metavar="SECONDS",
        help="wall clock from the end of the baseline to the report, "
        "replaces the target budget",
    )
    run_flags.add_argument(
        "--max-examples",
        type=positive_int,
        metavar="N",
        help="examples to generate, replaces the target budget, "
        f"{budget.DEFAULT_MAX_EXAMPLES} without either flag or a target budget",
    )
    run_flags.add_argument(
        "--jobs",
        type=positive_int,
        metavar="N",
        help="evaluations to run at once, by default the CPU count limited by "
        "60 percent of available memory divided by the heap cap",
    )
    run_flags.add_argument(
        "--eval-timeout",
        type=positive_float,
        metavar="SECONDS",
        help="timeout of one evaluation, derived from the baseline by default",
    )
    run_flags.add_argument(
        "--heap",
        type=heap_size,
        metavar="SIZE",
        help="heap cap of one evaluation, or `none`, derived from the baseline by default",
    )
    run_flags.add_argument(
        "--rejection-threshold",
        type=percentage,
        default=fuzz.DEFAULT_REJECTION_THRESHOLD,
        metavar="PERCENT",
        help="refusal rate above which a path gets a high-rejection coverage entry, "
        f"{fuzz.DEFAULT_REJECTION_THRESHOLD:g} by default",
    )

    run_flags.add_argument(
        "--property",
        type=property_name,
        action="append",
        default=[],
        metavar="NAME",
        help="check only this property, repeatable",
    )

    hint_flags = argparse.ArgumentParser(add_help=False)
    hint_flags.add_argument(
        "--hints",
        action="append",
        default=[],
        metavar="FILE",
        help="add the hints in a Nix file, repeatable, a later file wins per key",
    )
    hint_flags.add_argument(
        "--no-hints",
        action="store_true",
        help="drop the target's own hints, --hints files still apply",
    )

    schema_flags = argparse.ArgumentParser(add_help=False)
    schema_flags.add_argument(
        "--fingerprint-depth",
        type=positive_int,
        default=DEFAULT_FINGERPRINT_DEPTH,
        metavar="N",
        help="levels the schema exporter looks down to find a repeated type, "
        f"{DEFAULT_FINGERPRINT_DEPTH} by default",
    )

    target_args = argparse.ArgumentParser(add_help=False)
    target_args.add_argument(
        "target",
        nargs="+",
        metavar="TARGET",
        help="FLAKEREF#name, a target name with -f, or one or more module paths",
    )
    target_args.add_argument(
        "-f", "--file", metavar="FILE", help="read the target from a target file"
    )

    commands = top.add_subparsers(dest="command", metavar="COMMAND")
    fuzz_parser = commands.add_parser(
        "fuzz",
        parents=[
            target_args,
            evaluator_flags,
            option_flag,
            run_flags,
            hint_flags,
            schema_flags,
            json_flag,
        ],
        help="fuzz one target",
    )
    fuzz_parser.add_argument(
        "--seed",
        type=seed,
        metavar="N",
        help="seed the buffers that examples are drawn from, from os.urandom by default",
    )
    invalid = fuzz_parser.add_mutually_exclusive_group()
    invalid.add_argument(
        "--invalid",
        action="store_const",
        const=fuzz.DEFAULT_INVALID_RATE,
        dest="invalid",
        help="invalid mode, draw a near miss at each value at rate "
        f"{fuzz.DEFAULT_INVALID_RATE:g} and report one the target accepts",
    )
    invalid.add_argument(
        "--invalid-rate",
        type=rate,
        dest="invalid",
        metavar="RATE",
        help="invalid mode at RATE, from 0 to 1",
    )
    fuzz_parser.set_defaults(invalid=0.0)
    fuzz_parser.add_argument(
        "--strict",
        action="store_true",
        help="exit before the first evaluation when the coverage list has an entry",
    )
    commands.add_parser(
        "replay",
        parents=[evaluator_flags, option_flag, run_flags, hint_flags, json_flag],
        help="replay recorded failures",
    )
    list_parser = commands.add_parser(
        "list", parents=[evaluator_flags, json_flag], help="list the targets"
    )
    list_parser.add_argument(
        "flake", nargs="?", metavar="FLAKEREF", help="the flake to read, `.` by default"
    )
    list_parser.add_argument(
        "-f", "--file", metavar="FILE", help="read the targets from a target file"
    )
    commands.add_parser(
        "schema",
        parents=[target_args, evaluator_flags, option_flag, schema_flags],
        help="print the option tree of a target as JSON",
    )
    return top


def evaluators(args: argparse.Namespace) -> tuple[Evaluator, ...]:
    overrides = dict(args.nix_bin)
    return tuple(
        dataclasses.replace(evaluator, override=overrides.get(evaluator.name))
        for evaluator in EVALUATORS
    )


def error(kind: str, message: str) -> int:
    print(f"evalanche: {kind}: {message}", file=sys.stderr)
    return EXIT_ERROR


def not_implemented(what: str) -> int:
    """A command or property that is not built yet, reported as exit 2."""
    return error("not implemented", what)


def print_version() -> int:
    print(f"evalanche {__version__}")
    for evaluator in EVALUATORS:
        try:
            line = evaluator.version()
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            print(f"{evaluator.name}: {exc}", file=sys.stderr)
            return EXIT_ERROR
        print(f"{evaluator.name}: {line}")
    return EXIT_OK


def describe_lib(loaded: targets.LoadedTarget) -> str:
    version = loaded.lib_version or "unknown version"
    return f"{loaded.lib_source} ({version})"


def run_list(args: argparse.Namespace) -> int:
    if args.file is not None and args.flake is not None:
        raise targets.UsageError("give either FLAKEREF or `-f FILE`, not both")
    if args.file is not None:
        source = targets.file_source(args.file)
    else:
        ref = args.flake if args.flake is not None else "."
        if "#" in ref:
            ref, _, rest = ref.partition("#")
            if rest:
                raise targets.UsageError("`list` takes a FLAKEREF without a target name")
        source = targets.flake_source(ref)
    entries = targets.list_targets(evaluators(args)[0], source)
    if args.json:
        print(json.dumps(entries, indent=2))
    else:
        for entry in entries:
            print(entry["name"])
    return EXIT_OK


def user_options(args: argparse.Namespace) -> tuple[tuple[str, str], ...]:
    return tuple((name, value) for name, value in args.option)


def run_fuzz(args: argparse.Namespace) -> int:
    """`fuzz` in a run workdir that holds the private stores and every
    loop's candidates, removed when the command ends."""
    workdir = Path(harness.real_path(tempfile.mkdtemp(prefix="evalanche-run-")))
    try:
        return fuzz_in(args, workdir)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def fuzz_in(args: argparse.Namespace, workdir: Path) -> int:
    properties = list(dict.fromkeys(args.property)) or [VALID_INPUT]
    # One loop per property in `--property` order. Every `merge` value
    # joins one loop over the relations they select.
    loops = list(dict.fromkeys(name.split(".", 1)[0] for name in properties))
    relations = merge.relations(properties)
    options = user_options(args)
    target = targets.from_arguments(args.target, args.file)
    chosen = evaluators(args)
    loaded = targets.load(chosen[0], target)
    print(
        f"target {loaded.name}: kind {loaded.kind}, lib {describe_lib(loaded)}",
        file=sys.stderr,
    )
    cppnix = evaluator(args, CPPNIX.name)
    # Hints are read and checked before the baseline, so a load error
    # exits 2 first. The checks need the schema, which is otherwise
    # exported after the baseline.
    hint_set = hints.read(cppnix, loaded, args.hints, args.no_hints, options)
    schema = table = None
    if not hint_set.empty or hint_set.python is not None:
        schema = json.loads(export_schema(cppnix, loaded, args.fingerprint_depth, options))
        table = hints.resolve(hint_set, schema, cppnix, loaded, options)
        print(
            f"hints: {len(hint_set.entries())} in effect from "
            f"{', '.join(hint_set.source_labels())}, digest {hint_set.digest[:12]}",
            file=sys.stderr,
        )
    stores = PrivateStores.create(workdir, chosen)
    seed_stores(stores, chosen, loaded)
    baseline = targets.baseline(chosen, loaded, stores, options)
    if not baseline.ok:
        raise targets.TargetError(
            f"baseline evaluation of `{loaded.name}` failed\n{baseline.describe()}"
        )
    print(f"baseline evaluation passed\n{baseline.describe()}", file=sys.stderr)
    run_budget = budget.run_budget(args.max_examples, args.time_budget, loaded.budget)
    deadline = (
        None if run_budget.time_budget is None else time.monotonic() + run_budget.time_budget
    )
    if schema is None:
        schema = json.loads(export_schema(cppnix, loaded, args.fingerprint_depth, options))
    all_entries = coverage.build(strategies.Analysis(schema))
    entries, covered = (all_entries, []) if table is None else hints.split_coverage(all_entries, table)
    noun = "option" if len(entries) == 1 else "options"
    print(f"coverage, {len(entries)} {noun} without full strategy", file=sys.stderr)
    for entry in entries:
        print(f"  {entry.line()}", file=sys.stderr)
    for item in covered:
        print(f"  covered by hint: {item.line()}", file=sys.stderr)
    blocking = coverage.blocking(entries)
    if args.strict and blocking:
        error("strict", f"{len(blocking)} coverage entries, stopping before the first evaluation")
        return EXIT_STRICT

    limits = fuzz.derive_limits(baseline, args.eval_timeout, args.heap)
    print(
        f"limits: timeout {limits.timeout:g} s, heap {limits.heap or 'no cap'}",
        file=sys.stderr,
    )
    jobs = budget.default_jobs(args.jobs, limits.heap)
    print(f"budget: {run_budget.describe()}", file=sys.stderr)
    print(f"jobs: {jobs.describe()}", file=sys.stderr)
    run_seed = args.seed if args.seed is not None else fuzz.new_seed()
    runs = []
    fuzzer = None
    for number, name in enumerate(loops):
        # The budget left is shared evenly by the loops still to run.
        share = None
        if deadline is not None:
            share = time.monotonic() + (deadline - time.monotonic()) / (len(loops) - number)
        settings = fuzz.Settings(
            limits=limits,
            options=options,
            jobs=jobs.count,
            max_examples=run_budget.max_examples,
            deadline=share,
            rejection_threshold=args.rejection_threshold,
            seed=run_seed,
            invalid=fuzz.invalid_rate(name, args.invalid),
        )
        if name == MERGE:
            fuzzer = merge.MergeFuzzer(
                loaded,
                schema,
                all_entries,
                chosen,
                settings,
                stores=stores,
                workdir=workdir,
                table=table,
                relations=relations,
            )
        elif name == DIFFERENTIAL:
            fuzzer = differential.DifferentialFuzzer(
                loaded, schema, all_entries, chosen, settings, stores=stores, workdir=workdir, table=table
            )
        else:
            fuzzer = fuzz.Fuzzer(
                loaded, schema, all_entries, chosen, settings, stores=stores, workdir=workdir, table=table
            )
        try:
            runs.append(fuzzer.execute())
        except fuzz.InternalError:
            return internal_error(fuzzer)
        if runs[-1].stopped == "interrupted":
            break
    run = fuzz.combine(runs)
    if run.failures:
        code = EXIT_FAILURES
    elif args.strict and run.high_rejection:
        error("strict", f"{len(run.high_rejection)} high-rejection coverage entries")
        code = EXIT_STRICT
    else:
        code = EXIT_OK
    context = report.Context(
        loaded=loaded,
        versions={e.name: report.version_number(e.version()) for e in chosen},
        properties=properties,
        options=options,
        limits=limits,
        entries=entries,
        run=run,
        signer=fuzzer.signer,
        budget=run_budget,
        jobs=jobs,
        assertions=fuzzer.assertions,
        exit=code,
        hints=None if table is None else hint_set,
        covered=covered,
    )
    sys.stdout.write(report.render(context, args.json))
    return code


def seed_stores(stores: PrivateStores, chosen: tuple[Evaluator, ...], loaded: targets.LoadedTarget) -> None:
    """Copy the paths loading resolved into every private store."""
    if not loaded.seed:
        return
    noun = "path" if len(loaded.seed) == 1 else "paths"
    print(f"store seed: {len(loaded.seed)} {noun}", file=sys.stderr)
    stores.seed(chosen, loaded.seed)
    times = ", ".join(f"{name} {seconds:.1f} s" for name, seconds in stores.seconds.items())
    print(f"store seed: copied in {times}", file=sys.stderr)


def internal_error(fuzzer: fuzz.Fuzzer) -> int:
    """Report the `internal-error` result and stop with exit 2. A cause in
    the target is named, and any other cause blames the generated module."""
    candidate, evaluated = fuzzer.internal
    result = evaluated.result
    cause = outcome.internal_cause(result, outcome.error_text(result), candidate.sources)
    if cause is outcome.InternalCause.LINE_LIMIT:
        limit = harness.DEFAULT_LINE_LIMIT // 2**20
        return error(
            "internal error",
            f"{result.evaluator} printed a stderr line over the {limit} MiB line limit, "
            "which the target writes with `builtins.trace` or a warning\n\n"
            f"{candidate.shown}",
        )
    message = report.raw_message(evaluated) or report.status(evaluated)
    return error(
        "internal error",
        f"{result.evaluator} blamed the generated module\n{message}\n\n{candidate.shown}",
    )


def evaluator(args: argparse.Namespace, name: str) -> Evaluator:
    return next(e for e in evaluators(args) if e.name == name)


def run_schema(args: argparse.Namespace) -> int:
    """Export the option tree of a target under CppNix and print it."""
    target = targets.from_arguments(args.target, args.file)
    cppnix = evaluator(args, CPPNIX.name)
    loaded = targets.load(cppnix, target)
    sys.stdout.write(export_schema(cppnix, loaded, args.fingerprint_depth, user_options(args)))
    return EXIT_OK


def export_schema(
    cppnix: Evaluator,
    loaded: targets.LoadedTarget,
    depth: int,
    options: tuple[tuple[str, str], ...] = (),
) -> str:
    """The schema JSON of a loaded target, exported under CppNix."""
    target = loaded.target
    # A large target takes minutes and hundreds of megabytes to export, so
    # the export runs without a timeout or a heap cap.
    result = harness.evaluate(
        harness.Evaluation(
            cppnix,
            harness.Expression(
                targets.schema_expression(loaded.locked, depth)
            ),
            limits=harness.Limits(timeout=None, heap=None),
            store=loaded.store_option(),
            options=options,
            json=True,
            output_limit=SCHEMA_OUTPUT_LIMIT,
        )
    )
    if result.output_limited:
        raise RuntimeError(
            f"the schema of `{target.name}` is larger than {SCHEMA_OUTPUT_LIMIT} bytes"
        )
    if result.exit_code != 0:
        raise targets.TargetError(
            f"schema export of `{target.name}` failed\n{export_error(result)}"
        )
    return result.stdout


def export_error(result: harness.RawResult) -> str:
    """The error of a failed export with the position closest to it."""
    message = targets.failure_message(result).replace("\nat ", "\n  at ")
    return f"{result.evaluator}: {message}"


def main(argv: list[str] | None = None) -> int:
    top = parser()
    args = top.parse_args(argv)
    if args.version:
        return print_version()
    if args.command is None:
        top.print_usage(sys.stderr)
        return error("usage error", "no command given")
    try:
        if args.command == "list":
            return run_list(args)
        if args.command == "fuzz":
            return run_fuzz(args)
        if args.command == "schema":
            return run_schema(args)
        return not_implemented(f"`{args.command}`")
    except targets.UsageError as exc:
        return error("usage error", str(exc))
    except targets.TargetError as exc:
        return error("target error", str(exc))
    except (RuntimeError, OSError) as exc:
        return error("error", str(exc))
