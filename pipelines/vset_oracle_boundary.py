"""Reviewed OS-boundary identity and post-worker stray cleanup."""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_boundary")
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_boundary"
    )


BOUNDARY_IDENTITY = "vset-bwrap-cgroup-v2"


def inside_reviewed_boundary() -> bool:
    """Return whether this job already runs as nobody inside the reviewed boundary."""

    marker = os.environ.get("VSET_ORACLE_OS_BOUNDARY") == BOUNDARY_IDENTITY
    geteuid = getattr(os, "geteuid", None)
    # The reviewed boundary starts the job as nobody(65534). Unlike the marker,
    # suite code cannot manufacture that effective uid after the job starts.
    return marker and geteuid is not None and geteuid() == 65534


def inside_private_pid_namespace() -> bool:
    """Prove the proc view belongs to the boundary's private PID namespace."""

    if os.name == "nt":
        return False
    try:
        own_ns = os.readlink("/proc/self/ns/pid")
        init_ns = os.readlink("/proc/1/ns/pid")
        init_argv0 = Path("/proc/1/cmdline").read_bytes().split(b"\0", 1)[0]
    except OSError:
        return False
    init_name = Path(init_argv0.decode("utf-8", "replace")).name
    return own_ns == init_ns and init_name == "bwrap"


def kill_boundary_strays() -> None:
    """Kill escaped worker descendants only inside a proven private PID namespace."""

    # Inside the reviewed job boundary the grader is the only legitimate survivor.
    # A worker child that escaped its process group therefore has no valid reason
    # to exist after the worker stops; outside that boundary per-worker unshare
    # owns this cleanup instead. The env marker and uid are not enough here:
    # scanning /proc is safe only after proving the bwrap-owned PID namespace.
    if not (inside_reviewed_boundary() and inside_private_pid_namespace()):
        return
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return
    protected = {os.getpid(), 1}
    for entry in entries:
        if not entry.name.isdigit() or int(entry.name) in protected:
            continue
        try:
            os.kill(int(entry.name), signal.SIGKILL)
        except OSError:
            continue


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)
