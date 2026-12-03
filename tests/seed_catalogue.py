"""Measure the fixture catalogue rows. This is not part of `nix flake check`.

    nix develop -c python3 tests/seed_catalogue.py [--seeds N] [--no-throughput] [CASE ...]

For each row that finds something, the script runs seeds 1 to N, 20 by
default, with `--max-examples 500`, and reads the example at which the first
signature, the internal error or the first known divergence appeared from
the progress lines on stderr. It prints the worst count over the seeds and
the cap it gives, 4 times the count kept between 50 and 500, beside the
values in the row.

For every row it then prints the examples per second at `--jobs` 1, 2 and 4,
at the row's seed and `--max-examples`. A repeated candidate is served from
the cache and costs no evaluation, so a row whose candidates repeat often
reads faster than its evaluator does.

The script exits 1 when a seed finds nothing within 500 examples, when a
row's worst count is above the first-find limit of 250, or when a row's
stored values differ from the measured ones.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from catalogue import FIRST_FIND_LIMIT, MAX_EXAMPLES, ROWS, Clean, Row, cap  # noqa: E402

FIRST = re.compile(
    r"^fuzz: (?:new signature|internal error|known divergence \S+) at example (\d+)", re.M
)
JOBS = (1, 2, 4)


def first_find(row: Row, seed: int) -> int | None:
    run = row.execute(seed=seed, max_examples=MAX_EXAMPLES)
    found = FIRST.search(run.stderr)
    return int(found.group(1)) if found else None


def throughput(row: Row, jobs: int) -> str:
    run = row.execute(extra=("--jobs", str(jobs)))
    if not run.stdout:
        return "stopped before the report"
    report = json.loads(run.stdout)["run"]
    seconds = report["seconds"]
    if seconds <= 0:
        return "under 0.1 s"
    return f"{report['examples'] / seconds:.0f}/s"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, default=20, help="0 measures throughput only")
    parser.add_argument("--no-throughput", action="store_true")
    parser.add_argument("cases", nargs="*")
    args = parser.parse_args()
    rows = [r for r in ROWS if not args.cases or r.case in args.cases]
    status = 0
    for row in rows:
        if isinstance(row.expect, Clean):
            print(f"{row.case}: clean, {row.max_examples} examples", flush=True)
        elif args.seeds == 0:
            print(f"{row.case}: {row.max_examples} examples", flush=True)
        else:
            counts = [first_find(row, seed) for seed in range(1, args.seeds + 1)]
            shown = " ".join("-" if c is None else str(c) for c in counts)
            if None in counts:
                print(f"{row.case}: not found within {MAX_EXAMPLES} by some seed: {shown}")
                status = 1
                continue
            worst = max(counts)
            stored = (row.first_find, row.max_examples)
            measured = (worst, cap(worst))
            note = "matches the row" if stored == measured else f"row has {stored}"
            print(
                f"{row.case}: first find {shown}, worst {worst}, cap {cap(worst)}, {note}",
                flush=True,
            )
            if stored != measured:
                status = 1
            if worst > FIRST_FIND_LIMIT:
                print(f"  worst {worst} is above the first-find limit of {FIRST_FIND_LIMIT}")
                status = 1
        if not args.no_throughput:
            rates = ", ".join(f"jobs {j} {throughput(row, j)}" for j in JOBS)
            print(f"  examples per second: {rates}", flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
