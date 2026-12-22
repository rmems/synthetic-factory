"""Regression probes for host visibility, missing prerequisites and job budgets."""

from __future__ import annotations

import ctypes
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipelines import bind_vset_oracle as binder
from pipelines import vset_oracle_isolated as isolated
from pipelines.code_repair import _sandbox as landlock
from pipelines.code_repair import sandbox
from tests.vset_testutil import ACCEPT, PACK, load_record


def _bind() -> dict:
    record = load_record(ACCEPT / "issue-patch-validated.json")
    actor = {"model": "reviewer", "version": "1", "run_id": "probe"}
    return binder.bind_vset_oracle(record, PACK, oracle_actor=actor)


class ProbeTests(unittest.TestCase):
    def test_missing_prerequisites_are_reported_individually(self) -> None:
        for abi, library, missing in ((2, True, "Landlock ABI >= 3"), (3, False, "libseccomp.so.2")):
            with (
                self.subTest(missing=missing),
                mock.patch.object(landlock, "_landlock_abi", return_value=abi),
                mock.patch.object(ctypes, "CDLL", side_effect=None if library else OSError),
                mock.patch.object(sandbox, "_probe_boundary", return_value=True, create=True),
            ):
                if not library:
                    self.assertTrue(sandbox.os_boundary_available())
                self.assertFalse(isolated.os_boundary_available())
                evidence = _bind()
                self.assertEqual(evidence["status_supported"], "unbound")
                self.assertIn(missing, evidence["reason"])

    def test_failed_scope_probe_refuses_binding_before_pack_execution(self) -> None:
        with (
            mock.patch.object(sandbox, "os_boundary_available", return_value=True),
            mock.patch.object(sandbox, "missing_prerequisites", return_value=()),
            mock.patch.object(isolated, "_probe_error", return_value="no delegated memory.max"),
            mock.patch.object(isolated, "_spawn_confined") as launch,
        ):
            self.assertFalse(isolated.os_boundary_available())
            evidence = _bind()
        launch.assert_not_called()
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertIn("memory.max", evidence["reason"])

    @unittest.skipUnless(sys.platform == "linux", "Linux cgroup v2")
    def test_only_dedicated_unified_scopes_are_accepted(self) -> None:
        with mock.patch.object(Path, "read_text", return_value="0::/user.slice/run-job.scope") as read:
            scope = isolated.limits._current_scope()
            self.assertEqual(scope, Path("/sys/fs/cgroup/user.slice/run-job.scope"))
            for entry in ("1:cpu:/run-job.scope", "0::/../run-a.scope", "0::/user.slice"):
                read.return_value = entry
                with self.subTest(entry=entry), self.assertRaises(RuntimeError):
                    isolated.limits._current_scope()

    def test_invalid_launcher_commands_are_rejected(self) -> None:
        for args in (None, [], [1], ["bwrap"], ["/usr/bin/other"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                isolated.limits._bubblewrap_command(args)

    @unittest.skipUnless(sys.platform == "linux", "Linux resource limits")
    def test_launch_closes_input_before_exec(self) -> None:
        import resource

        events = mock.Mock()
        with (
            mock.patch.object(isolated.limits, "_current_scope", return_value=Path("/scope")),
            mock.patch.object(isolated.limits, "_check_scope") as check,
            mock.patch.object(resource, "setrlimit") as limit,
            mock.patch.object(sys, "stdin", io.StringIO('["/usr/bin/bwrap", "--unshare-all"]')),
            mock.patch.object(isolated.os, "dup2", events.redirect),
            mock.patch.object(isolated.os, "execv", events.execute),
        ):
            isolated.limits._launch()
        check.assert_called_once_with(Path("/scope"))
        limit.assert_has_calls([mock.call(resource.RLIMIT_CPU, (30, 30)), mock.call(resource.RLIMIT_CORE, (0, 0))])
        self.assertEqual(events.mock_calls, [
            mock.call.redirect(mock.ANY, 0),
            mock.call.execute("/usr/bin/bwrap", ["/usr/bin/bwrap", "--unshare-all"]),
        ])

    def test_scope_missing_or_ignoring_a_limit_cannot_exec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp)
            controls = {
                "memory.max": "536870912", "memory.swap.max": "0", "pids.max": "32",
                "memory.oom.group": "1", "cpu.max": "100000 100000",
            }
            for name, value in controls.items():
                (scope / name).write_text(value)
            isolated.limits._check_scope(scope)
            for name, invalid in (
                ("memory.max", "max"), ("memory.swap.max", "1"), ("pids.max", "33"),
                ("memory.oom.group", "0"), ("cpu.max", "200000 100000"),
            ):
                (scope / name).write_text(invalid)
                with self.subTest(name=name), self.assertRaises((ValueError, RuntimeError)):
                    isolated.limits._check_scope(scope)
                (scope / name).write_text(controls[name])
            (scope / "pids.max").unlink()
            with self.assertRaises(OSError):
                isolated.limits._check_scope(scope)


@unittest.skipUnless(isolated.os_boundary_available(), "reviewed OS boundary unavailable")
class LiveControls(unittest.TestCase):
    def test_pack_suite_cannot_read_unlisted_host_files(self) -> None:
        # Neither of these public host files was under the old home/checkout overlays.
        for path in ("/etc/passwd", "/usr/bin/env"):
            with Path(path).open("rb") as host:
                self.assertTrue(host.read(1))
        suite = """
import unittest
from pathlib import Path

class HostView(unittest.TestCase):
    def test_closed(self):
        for path in ("/etc/passwd", "/usr/bin/env"):
            with self.assertRaises(FileNotFoundError):
                Path(path).read_bytes()
        with self.assertRaises(OSError):
            Path("/proc/cmdline").read_bytes()
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "tests/host.py").write_text(suite, encoding="utf-8")
            report = isolated.run_oracle_isolated(root, reference_tests=["tests/host.py"])
        self.assertTrue(report["reference"]["ok"], report["reference"])

    def test_scratch_refuses_overcommit_and_cpu_time_is_hard_limited(self) -> None:
        program = """
import errno, os, resource, tempfile
assert resource.getrlimit(resource.RLIMIT_CPU) == (30, 30)
with tempfile.TemporaryFile(dir='/tmp') as stream:
    try:
        os.posix_fallocate(stream.fileno(), 0, 129 * 1024 * 1024)
    except OSError as exc:
        assert exc.errno == errno.ENOSPC
    else:
        raise AssertionError('scratch exceeded its limit')
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = isolated._run_confined([sys.executable, "-I", "-c", program], Path(tmp), 10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scope_kills_job_that_exceeds_memory_limit(self) -> None:
        # Keep the test small and prove that the limit covers a descendant.
        program = """
import os
print("started", flush=True)
if os.fork() == 0:
    data = bytearray(96 * 1024 * 1024)
    os._exit(0)
os.wait()
print("survived", flush=True)
"""
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(isolated.limits, "MEMORY_BYTES", 64 * 1024 * 1024),
        ):
            result = isolated._run_confined([sys.executable, "-I", "-c", program], Path(tmp), 15)
        self.assertEqual(result.stdout.strip(), "started", result)
        self.assertLess(result.returncode, 0, result)

    def test_scope_refuses_excess_tasks(self) -> None:
        program = """
import os
children = []
reader, writer = os.pipe()
try:
    for _ in range(8):
        try:
            child = os.fork()
        except BlockingIOError:
            break
        if not child:
            os.close(writer)
            os.read(reader, 1)
            os._exit(0)
        children.append(child)
    assert 0 < len(children) < 8
finally:
    os.close(writer)
    for child in children:
        os.waitpid(child, 0)
"""
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(isolated.limits, "MAX_TASKS", 8),
        ):
            result = isolated._run_confined([sys.executable, "-I", "-c", program], Path(tmp), 10)
        self.assertEqual(result.returncode, 0, result.stderr)
