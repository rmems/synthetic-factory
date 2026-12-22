"""Restrict the grader's file view, then isolate the candidate before import.

The grader's outer seccomp filter forbids mounts, so leave its procfs alone.
Landlock denies the worker reads there and grants no filesystem writes. The
syscall allowlist also excludes metadata changes, process control and IPC.
This file is copied from the factory, never from the candidate pack.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import struct
import sys
from pathlib import Path

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_worker_guard")
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_worker_guard"
    )

_UNSHARE = "/usr/bin/unshare"
_WORKER_ID = 65533
_LANDLOCK_ABI3 = (1 << 15) - 1  # All file access rights through TRUNCATE.
_READ_FILE = 1 << 2
_READ_ONLY = _READ_FILE | (1 << 3)  # READ_FILE | READ_DIR
_PR_SET_NO_NEW_PRIVS = 38
_SCMP_ACT_ALLOW = 0x7FFF0000
_SCMP_ACT_DENY = 0x00050000 | errno.EPERM
_SYSCALLS = b"""
    read pread64 write writev close lseek openat fstat newfstatat statx getdents64
    getcwd chdir getrandom getpid getppid gettid getuid geteuid getgid getegid
    mmap munmap mprotect mremap brk madvise futex clock_gettime clock_nanosleep
    rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack exit exit_group
""".split()


def worker_command(source: str, work: str, ready_fd: int) -> list[str]:
    """Run only trusted bootstrap code until both irreversible filters are active."""
    bootstrap = (
        "import runpy, sys\n"
        "runpy.run_path(sys.argv.pop(1))['restrict'](sys.argv[1], int(sys.argv.pop()))\n"
    )
    return [
        _UNSHARE,
        f"--map-user={_WORKER_ID}",
        f"--map-group={_WORKER_ID}",
        "--pid",
        "--fork",
        "--kill-child",
        sys.executable,
        "-I",
        "-S",
        "-B",
        "-X",
        "utf8",
        "-c",
        bootstrap + source,
        str(Path(__file__).resolve()),
        work,
        str(ready_fd),
    ]


def _checked(result: int, operation: str) -> int:
    if result < 0:
        raise OSError(f"candidate boundary failed: {operation}")
    return result


def _allow_read(libc: ctypes.CDLL, rules: int, path: str, rights: int) -> None:
    fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    try:
        rule = struct.pack("=Qi", rights, fd)
        _checked(libc.syscall(445, rules, 1, rule, 0), "landlock_add_rule")
    finally:
        os.close(fd)


def _runtime_dirs() -> set[str]:
    # -I -S makes sys.path interpreter-only. All these paths are in the
    # allowlisted namespace, which contains no general-purpose host mounts.
    roots = {*sys.path, "/lib", "/lib64", "/usr/lib", "/usr/lib64"}
    return {p for p in roots if os.path.isdir(p) and os.path.realpath(p) != os.sep}


def _landlock(handled: int, read: int, paths: set[str]) -> None:
    # The outer boundary supports x86_64 and aarch64, both numbered 444..446.
    libc = ctypes.CDLL(None)
    libc.syscall.restype = ctypes.c_long
    if libc.syscall(444, None, 0, 1) < 3:
        raise OSError("oracle requires Landlock ABI >= 3")
    attr = struct.pack("=Q", handled)
    rules = _checked(libc.syscall(444, attr, len(attr), 0), "landlock_create_ruleset")
    try:
        for path in paths:
            _allow_read(libc, rules, path, read)
        _checked(libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "no_new_privs")
        _checked(libc.syscall(446, rules, 0), "landlock_restrict_self")
    finally:
        os.close(rules)


def _filter(lib: ctypes.CDLL) -> None:
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(_SCMP_ACT_DENY))
    if not ctx:
        raise OSError("candidate seccomp context is unavailable")
    try:
        for name in _SYSCALLS:
            number = lib.seccomp_syscall_resolve_name(name)
            if number >= 0:
                _checked(lib.seccomp_rule_add(ctx, _SCMP_ACT_ALLOW, number, 0), "seccomp_rule_add")
        _checked(lib.seccomp_load(ctx), "seccomp_load")
    finally:
        lib.seccomp_release(ctx)


def restrict(work: str, ready_fd: int) -> None:
    if (os.getpid(), os.geteuid(), os.getegid()) != (1, _WORKER_ID, _WORKER_ID):
        raise OSError("candidate namespace was not established")
    lib = ctypes.CDLL("libseccomp.so.2")
    _landlock(_LANDLOCK_ABI3, _READ_ONLY, _runtime_dirs() | {work})
    _filter(lib)
    if ready_fd >= 0:
        os.write(ready_fd, b"1")
        os.close(ready_fd)


def _start_grader() -> None:
    # Even a private procfs exposes host kernel files. Only PID 1's command
    # line is read to prove namespace ownership during stray cleanup.
    if (os.geteuid(), os.getegid()) != (65534, 65534):
        raise OSError("oracle namespace was not established")
    allowed = {os.getcwd(), os.path.join(os.sep, "tmp"), "/dev", sys.executable, _UNSHARE, "/proc/1/cmdline"}
    # The trusted interpreter may load libpython from a private installation.
    # Grant only the mounted library file, never its containing directory.
    for path in ctypes.util.dllist():
        if os.path.isabs(path) and os.path.basename(path).startswith("libpython"):
            allowed.add(path)
    _landlock(_READ_FILE, _READ_FILE, _runtime_dirs() | allowed)
    # Both exec paths use fixed programs and arguments built by the grader.
    if sys.argv[1:] == ["--probe"]:
        os.execv(_UNSHARE, worker_command("", os.getcwd(), -1))  # nosec B606
    job = Path(__file__).with_name("vset_oracle_job.py")
    grader = [sys.executable, "-S", "-B", str(job), "oracle-job.json"]
    os.execv(sys.executable, grader)  # nosec B606  # nosemgrep: python.lang.security.audit.dangerous-os-exec-audit.dangerous-os-exec-audit, python_exec_rule-start-process-with-no-shell


if __package__:
    _expose_package_sibling(__name__)


if __name__ == "__main__":
    _start_grader()
