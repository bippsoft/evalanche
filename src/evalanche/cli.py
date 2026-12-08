"""Command line entry point.

Exit codes: `0` when no failure was found, `1` when at least one failure
signature was found, `2` for a usage error or a target error, and `3` when
the target loads and `--strict` refuses an entry of the coverage list.

`replay` exits `0` when every entry is `fixed` or `expected`, `1` when any
entry is `failing` or `changed`, and `2` for a usage error or any
`target-error`. It does not use `3`.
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
    corpus,
    coverage,
    differential,
    export,
    fuzz,
    harness,
    hints,
    merge,
    outcome,
    replay,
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
GENERATION_FLAGS = ("--seed", "--max-examples", "--time-budget", "--property")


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

    select_flag = argparse.ArgumentParser(add_help=False)
    select_flag.add_argument(
        "--select",
        action="append",
        default=[],
        metavar="PATH",
        help="fuzz only the options under PATH, such as services.nginx, repeatable, "
        "replaces the `options` of a configuration target",
    )
    select_flag.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATH",
        help="leave the options under PATH out of export, generation and forcing, such as "
        "specialisation.<name>.configuration.services.autorandr, repeatable, "
        "replaces the `exclude` of a configuration target",
    )

    removed_flag = argparse.ArgumentParser(add_help=False)
    removed_flag.add_argument(
        "--show-removed",
        action="store_true",
        help="list every option the export left out as removed by mkRemovedOptionModule",
    )

    derived_flags = argparse.ArgumentParser(add_help=False)
    derived_choice = derived_flags.add_mutually_exclusive_group()
    derived_choice.add_argument(
        "--derived",
        action="append",
        default=[],
        metavar="PATH",
        help="force and compare the attribute PATH of the configuration, such as "
        "system.build.toplevel, repeatable, replaces the `derived` attribute and the default",
    )
    derived_choice.add_argument(
        "--no-derived",
        action="store_true",
        help="force and compare no derived paths",
    )

    corpus_flags = argparse.ArgumentParser(add_help=False)
    corpus_choice = corpus_flags.add_mutually_exclusive_group()
    corpus_choice.add_argument(
        "--corpus",
        metavar="DIR",
        help=f"the corpus directory, `{corpus.DEFAULT_DIR}` in the working directory by default",
    )
    corpus_choice.add_argument(
        "--no-corpus",
        action="store_true",
        help="neither read nor write the corpus in this run",
    )

    limit_flags = argparse.ArgumentParser(add_help=False)
    limit_flags.add_argument(
        "--jobs",
        type=positive_int,
        metavar="N",
        help="evaluations to run at once, by default the CPU count limited by "
        "60 percent of available memory divided by the heap cap",
    )
    limit_flags.add_argument(
        "--eval-timeout",
        type=positive_float,
        metavar="SECONDS",
        help="timeout of one evaluation, derived from the baseline by default",
    )
    limit_flags.add_argument(
        "--heap",
        type=heap_size,
        metavar="SIZE",
        help="heap cap of one evaluation, or `none`, derived from the baseline by default",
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

    export_flags = argparse.ArgumentParser(add_help=False)
    export_flags.add_argument(
        "--export-timeout",
        type=positive_float,
        default=export.DEFAULT_IDLE_TIMEOUT,
        metavar="SECONDS",
        help="seconds the schema export may spend on one root option before it "
        f"skips it, {export.DEFAULT_IDLE_TIMEOUT:g} by default",
    )
    export_flags.add_argument(
        "--export-heap",
        type=heap_size,
        default=export.DEFAULT_HEAP,
        metavar="SIZE",
        help="heap cap of one schema export pass, or `none`, "
        f"{export.DEFAULT_HEAP} by default",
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
            select_flag,
            derived_flags,
            evaluator_flags,
            option_flag,
            run_flags,
            limit_flags,
            hint_flags,
            schema_flags,
            export_flags,
            corpus_flags,
            removed_flag,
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
    replay_parser = commands.add_parser(
        "replay",
        parents=[
            evaluator_flags,
            option_flag,
            select_flag,
            derived_flags,
            limit_flags,
            hint_flags,
            export_flags,
            corpus_flags,
            removed_flag,
            json_flag,
        ],
        help="replay recorded failures",
    )
    replay_parser.add_argument(
        "ids", nargs="*", metavar="ID", help="display id prefixes, every entry by default"
    )
    replay_parser.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="TARGET",
        help="replay only this target, FLAKEREF#name, a target name with -f, "
        "or a module path, repeatable for path shorthand",
    )
    replay_parser.add_argument(
        "-f", "--file", metavar="FILE", help="read the --target name from a target file"
    )
    replay_parser.add_argument(
        "--retire",
        action="store_true",
        help="delete the entries whose result is fixed, expected or changed",
    )
    # Nothing is generated, so these `fuzz` flags are usage errors.
    for flag in GENERATION_FLAGS:
        replay_parser.add_argument(flag, nargs="?", const=True, help=argparse.SUPPRESS)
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
        parents=[
            target_args,
            select_flag,
            evaluator_flags,
            option_flag,
            schema_flags,
            export_flags,
        ],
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
    target = targets.from_arguments(
        args.target,
        args.file,
        targets.parse_select(args.select),
        targets.parse_derived(args.derived, args.no_derived),
        targets.parse_exclude(args.exclude),
    )
    chosen = evaluators(args)
    loaded = targets.load(chosen[0], target)
    print(
        f"target {loaded.name}: kind {loaded.kind}, lib {describe_lib(loaded)}",
        file=sys.stderr,
    )
    if loaded.select is not None:
        print(f"selection: {report.select_line(loaded)}", file=sys.stderr)
    if loaded.exclude:
        print(f"exclude: {report.exclude_line(loaded)}", file=sys.stderr)
    if loaded.derived or loaded.derived_source == "flag":
        print(f"derived: {report.derived_line(loaded)}", file=sys.stderr)
    cppnix = evaluator(args, CPPNIX.name)
    # The schema is exported and the hints are read and checked before the
    # baseline, so a load error exits 2 first, and the baseline leaves out
    # the options the export found removed.
    hint_set = hints.read(cppnix, loaded, args.hints, args.no_hints, options)
    schema = export_schema(chosen, loaded, args.fingerprint_depth, options, export_limits(args))
    removed = coverage.removed_paths(schema)
    loaded = dataclasses.replace(loaded, removed=tuple(removed))
    table = None
    if not hint_set.empty or hint_set.python is not None:
        table = hints.resolve(
            hint_set, schema, cppnix, loaded, options,
            partial_export(chosen, loaded, args.fingerprint_depth, options, export_limits(args)),
        )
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
    # The budget runs from the end of the baseline, so the corpus replay
    # counts against it.
    deadline = (
        None if run_budget.time_budget is None else time.monotonic() + run_budget.time_budget
    )
    all_entries = coverage.build(strategies.Analysis(schema))
    entries, covered = (all_entries, []) if table is None else hints.split_coverage(all_entries, table)
    if merge.PERMUTE in relations:
        entries = entries + merge.order_unknown(strategies.Analysis(schema), table)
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
    versions = {e.name: report.version_number(e.version()) for e in chosen}
    assertions = loaded.declares_assertions(schema)
    store = None if args.no_corpus else corpus.Corpus.at(args.corpus)
    key = corpus.target_key(target)

    def context(run: fuzz.RunResult, signer, code: int, results=None) -> report.Context:
        return report.Context(
            loaded=loaded,
            versions=versions,
            properties=properties,
            options=options,
            limits=limits,
            entries=entries,
            run=run,
            signer=signer,
            budget=run_budget,
            jobs=jobs,
            assertions=assertions,
            exit=code,
            hints=None if table is None else hint_set,
            covered=covered,
            corpus=None if store is None else (results or []),
            corpus_dir=None if store is None else str(store.root),
            replay_seconds=replay_seconds,
            removed=removed,
            show_removed=args.show_removed,
            outside=[] if table is None else table.outside,
        )

    empty = fuzz.RunResult(0, 0.0, "", [], [], run_seed)
    signers: list = []
    recorder = None
    if store is not None:
        recorder = replay.Recorder(
            corpus=store,
            key=key,
            target=corpus.target_json(target),
            options=options,
            hints=replay.hints_record(hint_paths(args.hints), args.no_hints, None if table is None else hint_set),
            command="fuzz",
            seed=run_seed,
            roots=(),
            context=lambda: context(empty, signers[0], EXIT_OK),
            placeholders=None,
            evaluators=chosen,
        )

    # The target's corpus entries replay before exploring.
    results: list[replay.Result] = []
    replay_seconds = 0.0
    known: dict[str, dict[tuple, fuzz.Failure]] = {}
    stored = store.read(key) if store is not None else None
    if stored is not None and stored.entries:
        noun = "entry" if len(stored.entries) == 1 else "entries"
        print(f"corpus: replaying {len(stored.entries)} {noun} of {key}", file=sys.stderr)
        replayer = replay.Replayer(
            loaded,
            schema,
            all_entries,
            chosen,
            fuzz.Settings(
                limits=limits, options=options, jobs=jobs.count, seed=run_seed, deadline=deadline
            ),
            stores=stores,
            workdir=workdir,
            table=table,
            fixture=store.fixture(),
        )
        start = time.monotonic()
        for entry in replay.replay_order(stored.entries):
            if replayer.expired or (deadline is not None and time.monotonic() >= deadline):
                results.append(replay.Result(entry, replay.NOT_REPLAYED))
                continue
            try:
                result = replayer.replay(entry)
            except fuzz.InternalError:
                return internal_error(next(f for f in replayer.fuzzers.values() if f.internal))
            results.append(result)
            kind = entry.found_by or entry.signature.property
            known.setdefault(kind, {}).update(result.known)
            print(f"corpus: {result.result} {entry.digest[:8]}", file=sys.stderr)
            if result.result in (replay.FAILING, replay.CHANGED):
                fuzzer = next(iter(replayer.fuzzers.values()))
                signers.append(fuzzer.signer)
                use_recorder(recorder, fuzzer)
                write(recorder, result.failure, result)
        replayed = sum(r.result != replay.NOT_REPLAYED for r in results)
        replay_seconds = time.monotonic() - start
        print(
            f"corpus: replayed {replayed} of {len(results)} in {replay_seconds:.1f} s",
            file=sys.stderr,
        )
    before = {e.digest for e in stored.entries} if stored is not None else set()
    before |= {
        r.failure.digest for r in results if r.result == replay.CHANGED or r.moved is not None
    }
    # Entries the deadline cut. A signature exploring finds with one of
    # these digests is known and is not shrunk again.
    unreplayed = {r.digest for r in results if r.result == replay.NOT_REPLAYED}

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
        common = dict(
            stores=stores,
            workdir=workdir,
            table=table,
            known=known.get(name),
            unreplayed=unreplayed,
        )
        if name == MERGE:
            fuzzer = merge.MergeFuzzer(
                loaded, schema, all_entries, chosen, settings, relations=relations, **common
            )
        elif name == DIFFERENTIAL:
            fuzzer = differential.DifferentialFuzzer(
                loaded, schema, all_entries, chosen, settings, **common
            )
        else:
            fuzzer = fuzz.Fuzzer(loaded, schema, all_entries, chosen, settings, **common)
        signers.append(fuzzer.signer)
        use_recorder(recorder, fuzzer)
        if recorder is not None:
            fuzzer.save = lambda key, failure, loop=name: keep_current(recorder, loop, key, failure)
        try:
            runs.append(fuzzer.execute())
        except fuzz.InternalError:
            return internal_error(fuzzer)
        if fuzzer.saves:
            noun = "save" if fuzzer.saves == 1 else "saves"
            print(
                f"corpus: {fuzzer.saves} provisional {noun} in {fuzzer.save_seconds:.3f} s",
                file=sys.stderr,
            )
        if recorder is not None and runs[-1].stopped != "interrupted":
            recorder.settle(f.digest for f in runs[-1].failures)
        if runs[-1].stopped == "interrupted":
            break
    run = fuzz.combine(runs)
    unique: dict[str, fuzz.Failure] = {}
    for failure in run.failures:
        unique.setdefault(failure.digest, failure)
    run.failures = list(unique.values())
    if run.failures or any(r.result in (replay.FAILING, replay.CHANGED) for r in results):
        code = EXIT_FAILURES
    elif args.strict and run.high_rejection:
        error("strict", f"{len(run.high_rejection)} high-rejection coverage entries")
        code = EXIT_STRICT
    else:
        code = EXIT_OK
    for failure in run.failures:
        failure.status = "known" if failure.digest in before else "new"
    if store is not None:
        for failure in run.failures:
            write(recorder, failure)
        name_ids(store, key, run.failures, results)
    sys.stdout.write(report.render(context(run, fuzzer.signer, code, results), args.json))
    return code


def hint_paths(files: list[str]) -> list[str]:
    """The canonical paths of `--hints` files, as the corpus records them."""
    return [harness.real_path(Path(f).expanduser().resolve()) for f in files]


def use_recorder(recorder: replay.Recorder | None, fuzzer: fuzz.Fuzzer) -> None:
    """Add a loop's fixture root to the roots that stored definitions
    rewrite, and its placeholders for finding near misses."""
    if recorder is None:
        return
    root = str(fuzzer.fixture.root)
    if root not in recorder.roots:
        recorder.roots = (*recorder.roots, root)
    if recorder.placeholders is None:
        recorder.placeholders = fuzzer.placeholders


def keep_current(recorder: replay.Recorder, loop: str, key: tuple, failure: fuzz.Failure) -> None:
    try:
        recorder.keep_current(loop, key, failure)
    except (corpus.CorpusError, OSError) as exc:
        print(f"evalanche: corpus: {exc}", file=sys.stderr)


def write(
    recorder: replay.Recorder | None, failure: fuzz.Failure, result: replay.Result | None = None
) -> None:
    """Write one failure to the corpus, after moving the entry of a replay
    `result` signed under an older scheme. A refused definition is reported
    and the failure keeps its inline reproducer."""
    if recorder is None:
        return
    try:
        if result is not None:
            recorder.move(result)
        recorder.write(failure)
    except (corpus.CorpusError, OSError) as exc:
        print(f"evalanche: corpus: {exc}", file=sys.stderr)


def name_ids(store: corpus.Corpus, key: str, failures, results) -> None:
    """Set the display ids, computed over the target directory as written."""
    stored = store.read(key)
    ids = stored.ids() if stored is not None else {}
    by_id = {}
    for failure in failures:
        by_id[failure.signature.id] = failure
        failure.display = ids.get(failure.digest)
    for failure in failures:
        if failure.cross is not None and failure.cross in by_id:
            failure.cross = by_id[failure.cross].id
    for result in results:
        result.display = ids.get(result.digest, result.display)
        if result.failure is not None:
            result.new_display = ids.get(result.failure.digest)


def run_replay(args: argparse.Namespace) -> int:
    """`replay` in a run workdir, removed when the command ends."""
    for flag in GENERATION_FLAGS:
        if getattr(args, flag.removeprefix("--").replace("-", "_")) is not None:
            raise targets.UsageError(f"`replay` takes no `{flag}`, since nothing is generated")
    if args.no_corpus:
        raise targets.UsageError("`replay` reads the corpus, so `--no-corpus` leaves nothing to replay")
    if args.file is not None and not args.target:
        raise targets.UsageError("`-f FILE` names the target file of `--target`")
    if args.select and not args.target:
        raise targets.UsageError(
            "`--select` picks the stored selection of `--target`, and each entry keeps its own otherwise"
        )
    if args.exclude and not args.target:
        raise targets.UsageError(
            "`--exclude` picks the stored exclusions of `--target`, and each entry keeps its own otherwise"
        )
    if (args.derived or args.no_derived) and not args.target:
        flag = "--derived" if args.derived else "--no-derived"
        raise targets.UsageError(
            f"`{flag}` picks the stored derived paths of `--target`, and each entry keeps its own otherwise"
        )
    store = corpus.Corpus.at(args.corpus)
    selected = select_entries(store, args)
    workdir = Path(harness.real_path(tempfile.mkdtemp(prefix="evalanche-replay-")))
    try:
        replayed = [
            replay_target(args, store, directory, group, workdir / f"group-{n}")
            for n, (directory, group) in enumerate(selected)
        ]
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    results = [r for target in replayed for r in target["results"]]
    if any(r.result == replay.TARGET_ERROR for r in results):
        code = EXIT_ERROR
    elif any(r.result in (replay.FAILING, replay.CHANGED) for r in results):
        code = EXIT_FAILURES
    else:
        code = EXIT_OK
    sys.stdout.write(replay_report(args, store, replayed, code))
    return code


def select_entries(store: corpus.Corpus, args: argparse.Namespace):
    """The entries to replay, as (target directory, entries) for each run
    configuration: the target, the options and the hint sources."""
    directories = store.all()
    if args.target:
        # The identity, not the key, since the key's slug follows the name
        # as typed.
        wanted = corpus.identity(
            targets.from_arguments(
                args.target,
                args.file,
                targets.parse_select(args.select),
                targets.parse_derived(args.derived, args.no_derived),
                targets.parse_exclude(args.exclude),
            )
        )
        directories = [d for d in directories if d.target.get("identity") == wanted]
    chosen: dict[str, list[corpus.Entry]] = {}
    if args.ids:
        for prefix in args.ids:
            prefix = prefix.lower()
            matches = [(d, e) for d in directories for e in d.entries if e.digest.startswith(prefix)]
            if not matches:
                raise targets.UsageError(f"no corpus entry matches `{prefix}`")
            if len({d.key for d, _ in matches}) > 1:
                listed = ", ".join(f"{d.key}/{d.ids()[e.digest]}" for d, e in matches)
                raise targets.UsageError(f"`{prefix}` matches entries of several targets: {listed}")
            for d, e in matches:
                chosen.setdefault(d.key, [])
                if e not in chosen[d.key]:
                    chosen[d.key].append(e)
    else:
        chosen = {d.key: list(d.entries) for d in directories}
    out = []
    for directory in directories:
        groups: dict[str, list[corpus.Entry]] = {}
        for entry in chosen.get(directory.key, []):
            config = json.dumps(
                [run_options(args, entry), run_hints(args, entry)], sort_keys=True
            )
            groups.setdefault(config, []).append(entry)
        out += [(directory, group) for group in groups.values()]
    return out


def run_options(args: argparse.Namespace, entry: corpus.Entry) -> tuple[tuple[str, str], ...]:
    """`--option` replaces the stored option list."""
    if args.option:
        return user_options(args)
    return tuple((o["name"], o["value"]) for o in entry.data.get("options") or [])


def run_hints(args: argparse.Namespace, entry: corpus.Entry) -> tuple[list[str], bool]:
    """`--hints` replaces the stored hint files, and `--no-hints` drops the
    target's own hints as in `fuzz`."""
    stored = entry.data.get("hints") or {}
    files = list(args.hints) if args.hints else list(stored.get("files") or [])
    no_hints = args.no_hints or (not args.hints and bool(stored.get("noHints")))
    return files, no_hints


def replay_target(args, store: corpus.Corpus, directory: corpus.TargetDir, entries, workdir: Path) -> dict:
    """Replay the entries of one target under one run configuration. A
    target that fails to load or fails its baseline gives every entry the
    result `target-error`."""
    workdir.mkdir(parents=True)
    options = run_options(args, entries[0])
    files, no_hints = run_hints(args, entries[0])
    stored_ref = latest(entries, "ref")
    stored_digest = (entries[0].data.get("hints") or {}).get("digest")
    out = {
        "key": directory.key,
        "name": directory.target.get("name"),
        "options": options,
        "ref": {"stored": stored_ref, "now": None},
        "hints": {"stored": stored_digest, "now": None},
        "error": None,
        "results": [],
    }
    chosen = evaluators(args)
    cppnix = evaluator(args, CPPNIX.name)
    try:
        target = corpus.from_identity(directory.target["identity"])
        loaded = targets.load(chosen[0], target)
        out["ref"]["now"] = replay.locked_ref(loaded)
        hint_set = hints.read(cppnix, loaded, files, no_hints, options)
        schema = export_schema(
            chosen, loaded, DEFAULT_FINGERPRINT_DEPTH, options, export_limits(args)
        )
        out["removed"] = coverage.removed_paths(schema)
        loaded = dataclasses.replace(loaded, removed=tuple(out["removed"]))
        table = None
        if not hint_set.empty or hint_set.python is not None:
            table = hints.resolve(
                hint_set, schema, cppnix, loaded, options,
                partial_export(chosen, loaded, DEFAULT_FINGERPRINT_DEPTH, options, export_limits(args)),
            )
            out["hints"]["now"] = hint_set.digest
        stores = PrivateStores.create(workdir, chosen)
        seed_stores(stores, chosen, loaded)
        baseline = targets.baseline(chosen, loaded, stores, options)
        if not baseline.ok:
            raise targets.TargetError(
                f"baseline evaluation of `{loaded.name}` failed\n{baseline.describe()}"
            )
    except (targets.TargetError, targets.UsageError, corpus.CorpusError) as exc:
        out["error"] = str(exc)
        out["results"] = [replay.Result(e, replay.TARGET_ERROR) for e in entries]
        return out
    all_entries = coverage.build(strategies.Analysis(schema))
    limits = fuzz.derive_limits(baseline, args.eval_timeout, args.heap)
    jobs = budget.default_jobs(args.jobs, limits.heap)
    fixture = store.fixture()
    replayer = replay.Replayer(
        loaded,
        schema,
        all_entries,
        chosen,
        fuzz.Settings(limits=limits, options=options, jobs=jobs.count),
        stores=stores,
        workdir=workdir,
        table=table,
        fixture=fixture,
    )
    versions = {e.name: report.version_number(e.version()) for e in chosen}
    run = fuzz.RunResult(0, 0.0, "", [], [], 0)

    def context() -> report.Context:
        return report.Context(
            loaded=loaded,
            versions=versions,
            properties=[],
            options=options,
            limits=limits,
            entries=all_entries,
            run=run,
            signer=replayer.signer,
            budget=budget.run_budget(None, None, None),
            jobs=jobs,
            assertions=loaded.declares_assertions(schema),
            exit=EXIT_OK,
            hints=None if table is None else hint_set,
            corpus=[],
            corpus_dir=str(store.root),
        )

    recorder = replay.Recorder(
        corpus=store,
        key=directory.key,
        target=directory.target,
        options=options,
        hints=replay.hints_record(hint_paths(files), no_hints, None if table is None else hint_set),
        command="replay",
        seed=None,
        roots=(str(fixture.root),),
        context=context,
        placeholders=None,
        evaluators=chosen,
    )
    for entry in entries:
        try:
            result = replayer.replay(entry)
        except fuzz.InternalError:
            fuzzer = next(f for f in replayer.fuzzers.values() if f.internal)
            candidate, evaluated = fuzzer.internal
            message = report.raw_message(evaluated) or report.status(evaluated)
            raise RuntimeError(
                f"internal error: {evaluated.result.evaluator} blamed the generated module "
                f"replaying {entry.digest[:8]}\n{message}\n\n{candidate.shown}"
            ) from None
        if recorder.placeholders is None:
            recorder.placeholders = replayer.fuzzers[entry.found_by or entry.signature.property].placeholders
        if result.result in (replay.FAILING, replay.CHANGED):
            write(recorder, result.failure, result)
        out["results"].append(result)
    name_ids(store, directory.key, [], out["results"])
    if args.retire:
        retired = [r for r in out["results"] if r.result in replay.RETIRED]
        store.retire(directory.key, directory.target, [r.digest for r in retired])
        for result in retired:
            result.retired = True
    return out


def latest(entries: list[corpus.Entry], name: str):
    """A field of the newest `last` record among `entries`."""
    records = sorted((e.data.get("last") or {} for e in entries), key=lambda r: r.get("time") or "")
    return records[-1].get(name) if records else None


def replay_report(args, store: corpus.Corpus, replayed: list[dict], code: int) -> str:
    results = [r for target in replayed for r in target["results"]]
    if args.json:
        data = {
            "format": report.FORMAT,
            "evalanche": __version__,
            "command": "replay",
            "corpus": str(store.root),
            "targets": [
                {
                    "key": t["key"],
                    "name": t["name"],
                    "options": [{"name": n, "value": v} for n, v in t["options"]],
                    "ref": t["ref"],
                    "hints": t["hints"],
                    "error": t["error"],
                    "removed": [list(p) for p in t.get("removed") or ()],
                    "entries": [r.to_json() for r in t["results"]],
                }
                for t in replayed
            ],
            "exit": code,
        }
        return json.dumps(data, indent=2) + "\n"
    lines = [f"evalanche {__version__} replay", "", f"corpus      {store.root}", ""]
    for target in replayed:
        lines.append(f"target {target['name']} ({target['key']})")
        ref = target["ref"]
        if ref["stored"] is not None or ref["now"] is not None:
            lines.append(f"  ref       stored {ref['stored'] or 'none'}")
            lines.append(f"            now    {ref['now'] or 'none'}")
        digests = target["hints"]
        if target["error"] is None and digests["stored"] != digests["now"]:
            lines.append(
                f"  hints     digest changed from {short(digests['stored'])} to {short(digests['now'])}"
            )
        if target["error"] is not None:
            lines += [f"  target error: {line}" for line in target["error"].splitlines()[:1]]
            lines += [f"    {line}" for line in target["error"].splitlines()[1:]]
        removed = target.get("removed") or []
        if removed:
            lines.append(f"  removed   {report.removed_line(removed)}")
            if args.show_removed:
                lines += [f"  {line}" for line in report.removed_lines(removed)]
        for result in target["results"]:
            lines += [f"  {line}" for line in report.result_lines(result)]
        lines.append("")
    counts = {name: sum(r.result == name for r in results) for name in replay.RESULTS}
    noun = "entry" if len(results) == 1 else "entries"
    shown = ", ".join(f"{n} {name}" for name, n in counts.items() if n)
    lines.append(f"{len(results)} {noun}" + (f": {shown}" if shown else ""))
    retired = [r for r in results if r.retired]
    if retired:
        lines.append("retired " + ", ".join(r.display or r.digest[:8] for r in retired))
    lines.append(f"exit {code}")
    return "\n".join(lines) + "\n"


def short(digest: str | None) -> str:
    return "none" if digest is None else digest[:12]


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
    """Export the option tree of a target under every evaluator and print
    the reference evaluator's schema."""
    target = targets.from_arguments(
        args.target,
        args.file,
        targets.parse_select(args.select),
        exclude=targets.parse_exclude(args.exclude),
    )
    chosen = evaluators(args)
    loaded = targets.load(chosen[0], target)
    result = export.export(
        chosen, loaded, args.fingerprint_depth, user_options(args), export_limits(args)
    )
    for item in result.schema["skipped"]:
        print(f"skipped {coverage.skipped_entry(item).line()}", file=sys.stderr)
    sys.stdout.write(result.text())
    return EXIT_OK


def partial_export(
    chosen: tuple[Evaluator, ...],
    loaded: targets.LoadedTarget,
    depth: int,
    options: tuple[tuple[str, str], ...],
    limits: export.Limits,
):
    """The schema of the root options a selection names, exported under
    every evaluator in `chosen`, for path hints outside the selection."""

    def run(select: targets.Selection) -> dict:
        return export.export(chosen, loaded, depth, options, limits, select=select).schema

    return run


def export_limits(args: argparse.Namespace) -> export.Limits:
    heap = args.export_heap
    return export.Limits(idle=args.export_timeout, heap=None if heap == "none" else heap)


def export_schema(
    chosen: tuple[Evaluator, ...],
    loaded: targets.LoadedTarget,
    depth: int,
    options: tuple[tuple[str, str], ...] = (),
    limits: export.Limits = export.Limits(),
) -> dict:
    """The schema of a loaded target, exported under every evaluator in
    `chosen`. It is the first evaluator's schema, pruned to the root options
    any of them skipped."""
    return export.export(chosen, loaded, depth, options, limits).schema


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
        if args.command == "replay":
            return run_replay(args)
        return not_implemented(f"`{args.command}`")
    except targets.UsageError as exc:
        return error("usage error", str(exc))
    except targets.TargetError as exc:
        return error("target error", str(exc))
    except (RuntimeError, OSError) as exc:
        return error("error", str(exc))
