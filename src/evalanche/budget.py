"""The run budget and the default job count, following #30.

A run budget is a maximum example count, a time budget or both. Either
budget flag replaces the whole target budget, the target budget applies
without a flag, and without either a run stops after 1000 examples. With
both limits set, the run stops at whichever it reaches first.

Without `--jobs`, the job count is the CPU count limited by 60 percent of
the available memory divided by the heap cap, and at least 1. It is
computed after the baseline, once the heap cap is derived. With
`--heap none`, or when available memory cannot be read, it is the CPU
count.

Available memory on Linux is `MemAvailable` from `/proc/meminfo`, lowered
to `memory.max` minus `memory.current` of the process's own cgroup v2 when
that is smaller. On darwin it is the free, inactive and speculative pages
from `vm_stat` times the page size.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_EXAMPLES = 1000
MEMORY_SHARE = 0.6

FLAG = "flag"
TARGET = "target"
DEFAULT = "default"

# The `limitedBy` values of the job count.
CPU = "cpu"
MEMORY = "memory"
HEAP_NONE = "heap-none"
MEMORY_UNKNOWN = "memory-unknown"

PROC_MEMINFO = Path("/proc/meminfo")
PROC_CGROUP = Path("/proc/self/cgroup")
CGROUP_ROOT = Path("/sys/fs/cgroup")
VM_STAT = "/usr/bin/vm_stat"

SIZE_UNITS = {"": 1, "k": 2**10, "m": 2**20, "g": 2**30}


def seconds_text(seconds: float) -> str:
    """`2m` for 120 seconds and `7.5s` for 7.5."""
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{seconds:g}s"


@dataclass(frozen=True)
class RunBudget:
    """The limits that stop generation and where they came from."""

    max_examples: int | None
    time_budget: float | None
    source: str

    def describe(self) -> str:
        parts = []
        if self.max_examples is not None:
            noun = "example" if self.max_examples == 1 else "examples"
            parts.append(f"{self.max_examples} {noun}")
        if self.time_budget is not None:
            parts.append(seconds_text(self.time_budget))
        return f"{' or '.join(parts)} ({self.source})"

    def stopped(self, reason: str) -> str:
        """The limit named by a `stopped` value of `max-examples` or
        `time-budget`, written as the flag, the target key or the default."""
        if reason == "max-examples":
            value = str(self.max_examples)
            name = {FLAG: "--max-examples", TARGET: "budget.maxExamples"}.get(self.source)
        elif reason == "time-budget":
            value = seconds_text(self.time_budget or 0)
            name = {FLAG: "--time-budget", TARGET: "budget.timeBudget"}.get(self.source)
        else:
            return reason
        if name is None:
            return f"the default of {value} examples"
        return f"{name} {value}"

    def to_json(self) -> dict:
        return {
            "maxExamples": self.max_examples,
            "timeBudget": self.time_budget,
            "source": self.source,
        }


def run_budget(
    max_examples: int | None,
    time_budget: float | None,
    target: dict | None,
) -> RunBudget:
    """The budget in effect. `target` is the target budget as loading read
    it, with the keys `maxExamples` and `timeBudget`, or None."""
    if max_examples is not None or time_budget is not None:
        return RunBudget(max_examples, time_budget, FLAG)
    if target is not None:
        limit = target.get("timeBudget")
        return RunBudget(
            target.get("maxExamples"), None if limit is None else float(limit), TARGET
        )
    return RunBudget(DEFAULT_MAX_EXAMPLES, None, DEFAULT)


# Available memory.


def parse_meminfo(text: str) -> int | None:
    """`MemAvailable` from `/proc/meminfo` in bytes."""
    found = re.search(r"^MemAvailable:\s+(\d+) kB$", text, re.M)
    return None if found is None else int(found.group(1)) * 1024


def cgroup_path(text: str) -> str | None:
    """The cgroup v2 path from `/proc/self/cgroup`, the `0::` line."""
    for line in text.splitlines():
        if line.startswith("0::"):
            return line[3:]
    return None


def cgroup_room(memory_max: str, memory_current: str) -> int | None:
    """`memory.max` minus `memory.current`, or None when there is no
    limit. Room below zero counts as zero."""
    limit = memory_max.strip()
    if limit == "max":
        return None
    return max(0, int(limit) - int(memory_current.strip()))


def linux_available(
    proc_meminfo: Path = PROC_MEMINFO,
    proc_cgroup: Path = PROC_CGROUP,
    cgroup_root: Path = CGROUP_ROOT,
) -> int | None:
    try:
        available = parse_meminfo(proc_meminfo.read_text())
    except OSError:
        return None
    if available is None:
        return None
    try:
        path = cgroup_path(proc_cgroup.read_text())
        if path is None:
            return available
        directory = cgroup_root / path.lstrip("/")
        room = cgroup_room(
            (directory / "memory.max").read_text(),
            (directory / "memory.current").read_text(),
        )
    except (OSError, ValueError):
        # No cgroup v2 hierarchy, or the build sandbox, which names a
        # cgroup and mounts none.
        return available
    return available if room is None else min(available, room)


def parse_vm_stat(text: str) -> int | None:
    """Free, inactive and speculative pages from `vm_stat` in bytes."""
    page = re.search(r"\(page size of (\d+) bytes\)", text)
    if page is None:
        return None
    total = 0
    for name in ("free", "inactive", "speculative"):
        found = re.search(rf"^Pages {name}:\s+(\d+)\.$", text, re.M)
        if found is None:
            return None
        total += int(found.group(1))
    return total * int(page.group(1))


def darwin_available(vm_stat: str = VM_STAT) -> int | None:
    try:
        result = subprocess.run(
            [vm_stat], capture_output=True, text=True, check=False, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return parse_vm_stat(result.stdout)


def available_memory(platform: str = sys.platform) -> int | None:
    """Available memory in bytes, or None when it cannot be read."""
    if platform.startswith("linux"):
        return linux_available()
    if platform == "darwin":
        return darwin_available()
    return None


# The job count.


def heap_bytes(heap: str) -> int:
    """The bytes of a heap cap such as `512M`, in the units that
    `GC_MAXIMUM_HEAP_SIZE` reads."""
    found = re.fullmatch(r"([0-9]+)([KMGkmg]?)", heap)
    if found is None:
        raise ValueError(f"not a heap size: `{heap}`")
    return int(found.group(1)) * SIZE_UNITS[found.group(2).lower()]


def size_text(size: int) -> str:
    """`1 GiB` for a whole number of GiB, `640 MiB` for a whole number of
    MiB, and bytes otherwise."""
    for unit, name in ((2**30, "GiB"), (2**20, "MiB")):
        if size >= unit and size % unit == 0:
            return f"{size // unit} {name}"
    return f"{size} bytes"


@dataclass(frozen=True)
class Jobs:
    """The job count and its reason. `available` and `heap` are in bytes
    and are set when memory took part in the choice."""

    count: int
    limited_by: str
    available: int | None = None
    heap: int | None = None

    def describe(self) -> str:
        if self.limited_by == MEMORY:
            gib = (self.available or 0) / 2**30
            reason = f"memory: {gib:.1f} GiB available, heap cap {size_text(self.heap or 0)}"
        else:
            reason = self.limited_by.replace("-", " ")
        return f"{self.count} ({reason})"

    def to_json(self) -> dict:
        return {"count": self.count, "limitedBy": self.limited_by}


def cpu_count() -> int:
    count = getattr(os, "process_cpu_count", os.cpu_count)()
    return max(1, count or 1)


def choose_jobs(
    flag: int | None,
    heap: str | None,
    cpus: int,
    available: int | None,
) -> Jobs:
    """The job count for `--jobs` given as `flag`, the heap cap, the CPU
    count and the available memory in bytes."""
    if flag is not None:
        return Jobs(flag, FLAG)
    if heap is None:
        return Jobs(cpus, HEAP_NONE)
    if available is None:
        return Jobs(cpus, MEMORY_UNKNOWN)
    cap = heap_bytes(heap)
    fits = math.floor(MEMORY_SHARE * available / cap)
    if fits < cpus:
        return Jobs(max(1, fits), MEMORY, available, cap)
    return Jobs(cpus, CPU, available, cap)


def default_jobs(flag: int | None, heap: str | None) -> Jobs:
    """The job count of a run on this host."""
    if flag is not None or heap is None:
        return choose_jobs(flag, heap, cpu_count(), None)
    return choose_jobs(flag, heap, cpu_count(), available_memory())
