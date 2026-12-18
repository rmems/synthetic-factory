"""Host-only launcher. Verify a dedicated v2 scope before executing bubblewrap."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

MEMORY_BYTES = 512 * 1024 * 1024
MAX_TASKS = 32
CPU_SECONDS = 30
MAX_WALL_SECONDS = 120


def scope_argv(command: Sequence[str]) -> list[str]:
    # Scope mode keeps the supervisor's pipes, PID and seccomp descriptor.
    # One CPU across all descendants, bounded by the scope lifetime, plus
    # a hard CPU time limit inherited by each process.
    return [
        "/usr/bin/systemd-run", "--user", "--quiet", "--scope", "--expand-environment=no",
        f"--property=MemoryMax={MEMORY_BYTES}", "--property=MemorySwapMax=0",
        "--property=OOMPolicy=kill", f"--property=TasksMax={MAX_TASKS}",
        "--property=CPUQuota=100%", f"--property=RuntimeMaxSec={MAX_WALL_SECONDS}s",
        sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), *command,
    ]


def _current_scope() -> Path:
    hierarchy = Path("/proc/self/cgroup").read_text().strip()
    group = Path(hierarchy.removeprefix("0::"))
    if not hierarchy.startswith("0::/") or ".." in group.parts:
        raise RuntimeError("missing unified cgroup hierarchy")
    if not group.match("run-*.scope"):
        raise RuntimeError("missing dedicated oracle cgroup")
    return Path("/sys/fs/cgroup") / group.relative_to("/")


def _check_scope(scope: Path) -> None:
    # A user manager may accept properties without delegated controllers.
    # Read back effective kernel settings. Missing files and 'max' must fail.
    for name, limit in (
        ("memory.max", MEMORY_BYTES), ("memory.swap.max", 0), ("pids.max", MAX_TASKS),
    ):
        if int((scope / name).read_text()) > limit:
            raise RuntimeError(f"oracle cgroup exceeds {name}")
    if int((scope / "memory.oom.group").read_text()) != 1:
        raise RuntimeError("oracle job lacks group OOM handling")
    quota, period = map(int, (scope / "cpu.max").read_text().split())
    if not 0 < quota <= period:
        raise RuntimeError("oracle cgroup exceeds CPU quota")


def _launch(command: list[str]) -> None:
    import resource

    _check_scope(_current_scope())
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.execv(command[0], command)


if __name__ == "__main__":
    try:
        _launch(sys.argv[1:])
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"oracle resource limits unavailable: {error}") from error
