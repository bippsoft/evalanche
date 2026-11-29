"""The run budget, the memory readers and the default job count.

The memory fixtures are `/proc/meminfo` and `/proc/self/cgroup` captured in
the aarch64-linux build sandbox, which names a cgroup and mounts no cgroup
hierarchy, `vm_stat` output captured on aarch64-darwin, and cgroup v2
directories with `memory.max` and `memory.current` in the kernel's format.
"""

import sys
from pathlib import Path

import pytest

from evalanche import budget
from evalanche.budget import Jobs, RunBudget, choose_jobs, run_budget

MEMORY = Path(__file__).resolve().parent / "fixtures" / "memory"
MEMINFO = MEMORY / "meminfo-aarch64-linux"
# `MemAvailable:    7460124 kB` in the captured file.
MEM_AVAILABLE = 7460124 * 1024
GIB = 2**30


# The run budget.


def test_default_budget():
    assert run_budget(None, None, None) == RunBudget(1000, None, "default")


def test_target_budget_applies_without_a_flag():
    target = {"maxExamples": 300, "timeBudget": 45}
    assert run_budget(None, None, target) == RunBudget(300, 45.0, "target")


def test_target_budget_with_one_key():
    target = {"maxExamples": None, "timeBudget": 2.5}
    assert run_budget(None, None, target) == RunBudget(None, 2.5, "target")


@pytest.mark.parametrize(
    ("max_examples", "time_budget"), [(50, None), (None, 30.0), (50, 30.0)]
)
def test_a_flag_replaces_the_whole_target_budget(max_examples, time_budget):
    target = {"maxExamples": 300, "timeBudget": 45}
    assert run_budget(max_examples, time_budget, target) == RunBudget(
        max_examples, time_budget, "flag"
    )


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (RunBudget(1000, None, "default"), "1000 examples (default)"),
        (RunBudget(1, None, "flag"), "1 example (flag)"),
        (RunBudget(None, 120.0, "flag"), "2m (flag)"),
        (RunBudget(300, 7.5, "target"), "300 examples or 7.5s (target)"),
    ],
)
def test_budget_describe(value, text):
    assert value.describe() == text


@pytest.mark.parametrize(
    ("value", "reason", "text"),
    [
        (RunBudget(1000, None, "default"), "max-examples", "the default of 1000 examples"),
        (RunBudget(50, None, "flag"), "max-examples", "--max-examples 50"),
        (RunBudget(None, 5.0, "flag"), "time-budget", "--time-budget 5s"),
        (RunBudget(300, 60.0, "target"), "max-examples", "budget.maxExamples 300"),
        (RunBudget(300, 60.0, "target"), "time-budget", "budget.timeBudget 1m"),
        (RunBudget(300, None, "target"), "interrupted", "interrupted"),
    ],
)
def test_budget_stopped(value, reason, text):
    assert value.stopped(reason) == text


def test_budget_json():
    assert RunBudget(300, None, "target").to_json() == {
        "maxExamples": 300,
        "timeBudget": None,
        "source": "target",
    }


# Memory readers.


def test_parse_meminfo():
    assert budget.parse_meminfo(MEMINFO.read_text()) == MEM_AVAILABLE


def test_parse_meminfo_without_mem_available():
    text = "\n".join(
        line for line in MEMINFO.read_text().splitlines() if not line.startswith("MemAvailable")
    )
    assert budget.parse_meminfo(text) is None


def test_cgroup_path():
    assert budget.cgroup_path((MEMORY / "cgroup-sandbox").read_text()) == (
        "/system.slice/nix-daemon.service"
    )
    # A cgroup v1 host lists controllers and no `0::` line.
    assert budget.cgroup_path("12:memory:/user.slice\n1:name=systemd:/user.slice\n") is None


def test_cgroup_room():
    assert budget.cgroup_room("2147483648\n", "1610612736\n") == GIB // 2
    assert budget.cgroup_room("max\n", "4294967296\n") is None
    assert budget.cgroup_room("536870912\n", "603979776\n") == 0


def linux(proc_cgroup: str, root: str) -> int | None:
    return budget.linux_available(MEMINFO, MEMORY / proc_cgroup, MEMORY / root)


def test_linux_sandbox_without_cgroup_files_reads_mem_available():
    assert linux("cgroup-sandbox", "absent") == MEM_AVAILABLE


def test_linux_cgroup_room_lowers_mem_available():
    assert linux("cgroup-limited.proc", "cgroup-limited") == GIB // 2


def test_linux_cgroup_without_a_limit_keeps_mem_available():
    assert linux("cgroup-unlimited.proc", "cgroup-unlimited") == MEM_AVAILABLE


def test_linux_cgroup_over_its_limit_has_no_room():
    assert linux("cgroup-over.proc", "cgroup-over") == 0


def test_linux_without_meminfo_is_unknown(tmp_path):
    missing = tmp_path / "meminfo"
    assert budget.linux_available(missing, MEMORY / "cgroup-sandbox", tmp_path) is None


def test_parse_vm_stat():
    # Free 99471, inactive 678087 and speculative 3707 pages of 16384 bytes.
    text = (MEMORY / "vm_stat-aarch64-darwin").read_text()
    assert budget.parse_vm_stat(text) == (99471 + 678087 + 3707) * 16384


def test_parse_vm_stat_without_a_page_size():
    text = (MEMORY / "vm_stat-aarch64-darwin").read_text().split("\n", 1)[1]
    assert budget.parse_vm_stat(text) is None


def test_darwin_reader_without_vm_stat(tmp_path):
    assert budget.darwin_available(str(tmp_path / "vm_stat")) is None


def test_other_platforms_are_unknown():
    assert budget.available_memory("win32") is None


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="no memory reader")
def test_this_host_reads_its_memory():
    available = budget.available_memory()
    assert available is not None and available > 0


# The job count.


@pytest.mark.parametrize(
    ("heap", "size"), [("512M", 512 * 2**20), ("1G", GIB), ("64k", 64 * 1024), ("4096", 4096)]
)
def test_heap_bytes(heap, size):
    assert budget.heap_bytes(heap) == size


def test_flag_sets_the_count():
    assert choose_jobs(3, "1G", 12, 64 * GIB) == Jobs(3, "flag")


def test_heap_none_uses_the_cpu_count():
    assert choose_jobs(None, None, 12, GIB) == Jobs(12, "heap-none")


def test_unknown_memory_uses_the_cpu_count():
    assert choose_jobs(None, "1G", 12, None) == Jobs(12, "memory-unknown")


def test_cpu_limits_the_count():
    # 0.6 * 64 GiB / 1 GiB is 38 jobs, above 12 CPUs.
    assert choose_jobs(None, "1G", 12, 64 * GIB) == Jobs(12, "cpu", 64 * GIB, GIB)


def test_memory_limits_the_count():
    # 0.6 * 8 GiB / 1 GiB is 4.8, floored to 4.
    assert choose_jobs(None, "1G", 12, 8 * GIB) == Jobs(4, "memory", 8 * GIB, GIB)


def test_memory_count_equal_to_the_cpus_is_cpu():
    # 0.6 * 20 GiB / 1 GiB is 12.
    assert choose_jobs(None, "1G", 12, 20 * GIB).limited_by == "cpu"


def test_memory_count_is_at_least_one():
    assert choose_jobs(None, "1G", 12, GIB) == Jobs(1, "memory", GIB, GIB)


@pytest.mark.parametrize(
    ("jobs", "text"),
    [
        (Jobs(4, "memory", 8 * GIB, GIB), "4 (memory: 8.0 GiB available, heap cap 1 GiB)"),
        (Jobs(2, "memory", 3 * GIB, 640 * 2**20), "2 (memory: 3.0 GiB available, heap cap 640 MiB)"),
        (Jobs(12, "cpu", 64 * GIB, GIB), "12 (cpu)"),
        (Jobs(3, "flag"), "3 (flag)"),
        (Jobs(12, "heap-none"), "12 (heap none)"),
        (Jobs(12, "memory-unknown"), "12 (memory unknown)"),
    ],
)
def test_jobs_describe(jobs, text):
    assert jobs.describe() == text


def test_jobs_json():
    assert Jobs(4, "memory", 8 * GIB, GIB).to_json() == {"count": 4, "limitedBy": "memory"}


def test_default_jobs_skips_memory_with_heap_none(monkeypatch):
    monkeypatch.setattr(budget, "available_memory", lambda: pytest.fail("read memory"))
    monkeypatch.setattr(budget, "cpu_count", lambda: 6)
    assert budget.default_jobs(None, None) == Jobs(6, "heap-none")
    assert budget.default_jobs(2, "1G") == Jobs(2, "flag")


def test_default_jobs_reads_memory(monkeypatch):
    monkeypatch.setattr(budget, "available_memory", lambda: 2 * GIB)
    monkeypatch.setattr(budget, "cpu_count", lambda: 6)
    assert budget.default_jobs(None, "512M") == Jobs(2, "memory", 2 * GIB, GIB // 2)
