"""The isolated grader must establish a second boundary before candidate imports."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipelines import vset_oracle_isolated as isolated
from pipelines import vset_oracle_remote as remote
from pipelines import vset_oracle_worker_guard as guard

_CANDIDATE = """
import os
from pathlib import Path

def probe(secret):
    blocked = 0
    for operation in (
        lambda: Path(secret).read_bytes(),
        lambda: Path('/proc/self/status').read_bytes(),
        lambda: Path('src/candidate.py').write_text('changed'),
        lambda: Path('src/candidate.py').chmod(0o600),
        lambda: Path('tests/probe.py').write_text('changed'),
        lambda: Path('tests/probe.py').unlink(),
        lambda: os.kill(os.getpid(), 0),
    ):
        try:
            operation()
        except OSError:
            blocked += 1
    return os.getpid(), os.getppid(), os.geteuid(), os.getegid(), blocked
"""

_SUITE = """
import tempfile
import unittest
from pathlib import Path
import candidate

class Probe(unittest.TestCase):
    def test_worker_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / 'grader-only'
            secret.write_text('private')
            self.assertEqual(candidate.probe(str(secret)), (1, 0, 65533, 65533, 7))
"""


class WorkerGuardTests(unittest.TestCase):
    @unittest.skipUnless(isolated.os_boundary_available(), "reviewed OS boundary unavailable")
    def test_candidate_has_private_namespace_and_no_grader_access(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "src/candidate.py").write_text(_CANDIDATE, encoding="utf-8")
            (root / "tests/probe.py").write_text(_SUITE, encoding="utf-8")
            report = isolated.run_oracle_isolated(root, reference_tests=["tests/probe.py"])
        self.assertTrue(report["reference"]["ok"], report["reference"])

    @unittest.skipUnless(os.name == "posix", "requires POSIX descriptors")
    def test_no_ready_signal_refuses_even_a_suite_without_candidate_calls(self) -> None:
        argv = remote._worker_argv(Path.cwd())
        missing = [sys.executable, "-I", "-S", "-c", "pass"]
        with (
            mock.patch.object(remote.boundary, "inside_reviewed_boundary", return_value=True),
            mock.patch.object(remote.boundary, "kill_boundary_strays"),
            mock.patch.object(remote, "_contain", return_value=missing),
            self.assertRaisesRegex(OSError, "candidate isolation unavailable"),
        ):
            remote._start_child(argv)


@unittest.skipUnless(sys.platform == "linux", "Linux worker bootstrap")
class WorkerBootstrapTests(unittest.TestCase):
    def test_worker_requires_private_pid_and_identity(self) -> None:
        with mock.patch.object(os, "getpid", return_value=2), self.assertRaisesRegex(OSError, "namespace"):
            guard.restrict("/work", -1)

    def test_ready_signal_follows_both_filters(self) -> None:
        libc, seccomp = mock.Mock(), mock.Mock()
        libc.syscall.side_effect = [3, 72, 0, 0]
        libc.prctl.return_value = 0
        seccomp.seccomp_init.return_value = 42
        seccomp.seccomp_syscall_resolve_name.return_value = 7
        seccomp.seccomp_rule_add.return_value = 0
        seccomp.seccomp_load.return_value = 0
        with (
            mock.patch.object(os, "getpid", return_value=1),
            mock.patch.object(os, "geteuid", return_value=65533),
            mock.patch.object(os, "getegid", return_value=65533),
            mock.patch.object(guard.ctypes, "CDLL", side_effect=[seccomp, libc]),
            mock.patch.object(guard, "_runtime_dirs", return_value=set()),
            mock.patch.object(os, "open", return_value=71) as opened,
            mock.patch.object(os, "close") as closed,
            mock.patch.object(os, "write") as write,
        ):
            guard.restrict("/work", 73)
        opened.assert_called_once_with("/work", os.O_PATH | os.O_CLOEXEC)
        self.assertEqual(closed.call_args_list, [mock.call(71), mock.call(72), mock.call(73)])
        self.assertEqual(libc.syscall.call_args.args, (446, 72, 0))
        seccomp.seccomp_load.assert_called_once()
        seccomp.seccomp_release.assert_called_once()
        write.assert_called_once_with(73, b"1")

    def test_seccomp_failure_never_signals_ready(self) -> None:
        with (
            mock.patch.object(os, "getpid", return_value=1),
            mock.patch.object(os, "geteuid", return_value=65533),
            mock.patch.object(os, "getegid", return_value=65533),
            mock.patch.object(guard, "_landlock"),
            mock.patch.object(guard.ctypes, "CDLL") as load,
            mock.patch.object(os, "write") as write,
        ):
            lib = load.return_value
            lib.seccomp_init.return_value = None
            with self.assertRaisesRegex(OSError, "context"):
                guard.restrict("/work", 73)
            lib.seccomp_init.return_value = 42
            lib.seccomp_syscall_resolve_name.return_value = -1
            lib.seccomp_load.return_value = -1
            with self.assertRaisesRegex(OSError, "seccomp_load"):
                guard.restrict("/work", 73)
            lib.seccomp_release.assert_called_once()
        write.assert_not_called()

    def test_landlock_checks_abi_and_releases_rules_on_error(self) -> None:
        with mock.patch.object(guard.ctypes, "CDLL") as load, mock.patch.object(os, "close") as close:
            load.return_value.syscall.side_effect = [2, 3, 42, -1]
            with self.assertRaisesRegex(OSError, "ABI"):
                guard._landlock(1, 1, set())
            load.return_value.prctl.return_value = 0
            with self.assertRaisesRegex(OSError, "landlock_restrict_self"):
                guard._landlock(1, 1, set())
        close.assert_called_once_with(42)

    def test_guard_inherits_library_destinations_only(self) -> None:
        mounts = ("--ro-bind", "/host/libffi.so", "/opt/libffi.so.8", "--ro-bind", "/x", "/y")
        command = ["python", "/root/vset_oracle_worker_guard.py", "--probe"]
        with mock.patch.object(isolated.os_sandbox, "runtime_mounts", return_value=mounts):
            self.assertEqual(isolated._guard_command(command), [*command, "/opt/libffi.so.8"])

    def test_grader_selects_fixed_job_or_worker_probe(self) -> None:
        with (
            mock.patch.object(os, "geteuid", return_value=65534) as uid,
            mock.patch.object(os, "getegid", return_value=65534),
            mock.patch.object(guard, "_landlock") as lock,
            mock.patch.object(os, "execv", side_effect=SystemExit) as execute,
            mock.patch.object(sys, "argv", ["guard", "unexpected", "/opt/lib/libpython3.so", "/opt/private/libffi.so.8"]),
        ):
            with self.assertRaises(SystemExit):
                guard._start_grader()
            self.assertIn("/proc/1/cmdline", lock.call_args.args[2])
            self.assertIn("/opt/lib/libpython3.so", lock.call_args.args[2])
            self.assertIn("/opt/private/libffi.so.8", lock.call_args.args[2])
            self.assertNotIn("/opt/lib", lock.call_args.args[2])
            self.assertEqual(execute.call_args.args[1][-1], "oracle-job.json")
            sys.argv[1] = "--probe"
            with self.assertRaises(SystemExit):
                guard._start_grader()
            self.assertEqual(execute.call_args.args[1], guard.worker_command("", os.getcwd(), -1))
            uid.return_value = 0
            with self.assertRaisesRegex(OSError, "namespace"):
                guard._start_grader()
