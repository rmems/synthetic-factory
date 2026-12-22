"""Host-boundary coverage for isolated VSET oracle execution."""

from __future__ import annotations

import io
import json
import socketserver
import subprocess  # nosec B404
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pipelines import vset_oracle_isolated as isolated
from pipelines import vset_oracle_job as job
from pipelines.vset_constants import VSetValidationError

_PIPELINES = Path(__file__).resolve().parents[1] / "pipelines"



class _SilentHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        _ = self


def _write_pack(root: Path, test_text: str) -> None:
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "probe.py").write_text(test_text, encoding="utf-8")


class IsolatedOracleBoundaryTests(unittest.TestCase):
    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_pack_tests_cannot_read_operator_home_or_reach_host_network(self) -> None:
        home_dir = self.enterContext(tempfile.TemporaryDirectory(dir=Path.home()))
        canary = Path(home_dir) / "canary"
        server = socketserver.TCPServer(("127.0.0.1", 0), _SilentHandler)
        port = server.server_address[1]
        test_text = f"""
import os
import socket
import unittest

class BoundaryTests(unittest.TestCase):
    def test_operator_host_is_closed(self):
        self.assertFalse(os.path.exists({str(canary)!r}))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", {port}), timeout=0.2)
"""
        try:
            canary.write_text("operator-only", encoding="utf-8")
            with tempfile.TemporaryDirectory() as tmp:
                pack = Path(tmp)
                _write_pack(pack, test_text)
                report = isolated.run_oracle_isolated(pack, reference_tests=["tests/probe.py"])
        finally:
            server.server_close()
        self.assertTrue(report["reference"]["ok"], report["reference"])

    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_collection_diagnostic_cannot_prefix_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            _write_pack(pack, (
                "import os, stat, unittest\nos.write(1, b'diagnostic')\n"
                "assert stat.S_ISCHR(os.fstat(0).st_mode)\n"
                "class T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"
            ))
            result = isolated.run_oracle_isolated(pack, reference_tests=["tests/probe.py"])
        self.assertTrue(result["reference"]["ok"])

    def test_request_limits_apply_before_serialization(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(job, "MAX_PACK_BYTES", 8),
            mock.patch.object(job, "MAX_PACK_ENTRIES", 2),
            mock.patch.object(job.json, "JSONEncoder") as encode,
        ):
            root = Path(tmp)
            for payload in ({"key": "a" * 9}, {"key": [1, 2, 3]}):
                with self.assertRaisesRegex(VSetValidationError, "intake limit"):
                    job.write_job(root, payload)
            encode.assert_not_called()

    def test_generator_and_encoded_size_have_independent_limits(self) -> None:
        with (
            mock.patch.object(job, "MAX_PACK_ENTRIES", 2),
            self.assertRaisesRegex(VSetValidationError, "intake limit"),
        ):
            job.bounded_tests(str(i) for i in range(3))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(job, "MAX_PACK_BYTES", 12):
            with self.assertRaisesRegex(VSetValidationError, "intake limit"):
                job.write_job(Path(tmp), {"k": "ééé"})
            self.assertLessEqual((Path(tmp) / "oracle-job.json").stat().st_size, 12)

    def test_staging_below_home_is_refused_before_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            _write_pack(pack, "import unittest\n")
            with (
                mock.patch.object(tempfile, "tempdir", tmp),
                mock.patch.object(Path, "home", return_value=Path(tmp)),
                mock.patch.object(isolated, "_spawn_confined") as launch,
                self.assertRaisesRegex(VSetValidationError, "hidden host directory"),
            ):
                isolated.run_oracle_isolated(pack, reference_tests=["tests/probe.py"])
            launch.assert_not_called()

    def test_only_root_metadata_is_omitted_from_pack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack, staged = root / "pack", root / "staged"
            _write_pack(pack, "import unittest\n")
            (pack / "PACK.json").write_text("{}")
            (pack / "src/PACK.json").write_text("application data")
            isolated._copy_pack(pack, staged)
            self.assertFalse((staged / "PACK.json").exists())
            self.assertEqual((staged / "src/PACK.json").read_text(), "application data")

    def test_pack_symlinks_are_rejected_before_staging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / "pack"
            _write_pack(pack, "import unittest\n")
            outside = root / "outside.txt"
            outside.write_text("operator-only", encoding="utf-8")
            (pack / "tests" / "linked.py").symlink_to(outside)
            with self.assertRaisesRegex(VSetValidationError, "symlinks"):
                isolated.run_oracle_isolated(pack, reference_tests=["tests/probe.py"])

    def test_output_capture_is_bounded_while_draining(self) -> None:
        result = []
        isolated._drain_stream(
            io.BytesIO(b"x" * (isolated.MAX_STDOUT_BYTES + 2)),
            isolated.MAX_STDOUT_BYTES,
            result,
        )
        self.assertTrue(result[1])
        self.assertLessEqual(len(result[0]), isolated.MAX_STDOUT_BYTES + 1)

    def test_nonzero_error_envelope_preserves_the_exception_message(self) -> None:
        envelope = json.dumps({"ok": False, "error": "TypeError: oracle job must be an object"})
        completed = SimpleNamespace(
            returncode=1, stdout=envelope + "\n", stderr="Traceback frame path only"
        )
        with self.assertRaisesRegex(
            VSetValidationError, "TypeError: oracle job must be an object"
        ) as caught:
            isolated._completed_result(completed)
        self.assertNotIn("Traceback frame", str(caught.exception))

    def test_uncaught_job_exception_emits_final_error_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            job_input = Path(tmp) / "job.json"
            job_input.write_text("{}", encoding="utf-8")
            completed = subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
                [sys.executable, str(_PIPELINES / "vset_oracle_job.py"), str(job_input)],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout.splitlines()[-1])
        self.assertFalse(payload["ok"])
        self.assertIn("KeyError", payload["error"])
        self.assertIn("pack", payload["error"])

    def test_missing_os_boundary_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            isolated.os_sandbox, "os_boundary_available", return_value=False
        ):
            pack = Path(tmp)
            _write_pack(pack, "import unittest\n")
            with self.assertRaises(VSetValidationError) as caught:
                isolated.run_oracle_isolated(pack, reference_tests=["tests/probe.py"])
        self.assertEqual(caught.exception.code, "vset.oracle_execution_mismatch")
        self.assertIn("OS boundary", str(caught.exception))


class SupervisorTests(unittest.TestCase):
    def test_rejects_malformed_or_incomplete_success(self) -> None:
        cases = (
            ("  ", "no result"),
            ("noise", "not JSON"),
            ("[]", "not an object"),
            ('{"ok":true}', "missing execution"),
            ('{"ok":false,"error":"bad suite"}', "bad suite"),
            ("é" * 64, "exceeded"),
        )
        with mock.patch.object(isolated, "MAX_STDOUT_BYTES", 64):
            for stdout, reason in cases:
                with (
                    self.subTest(stdout=stdout),
                    self.assertRaisesRegex(VSetValidationError, reason),
                ):
                    isolated._completed_result(
                        SimpleNamespace(returncode=0, stdout=stdout, stderr="")
                    )

    def test_failed_worker_falls_back_to_stderr_then_status(self) -> None:
        for stderr, reason in (("bad\n  input", "bad input"), ("", "exit status 9")):
            with self.subTest(stderr=stderr), self.assertRaisesRegex(VSetValidationError, reason):
                isolated._completed_result(
                    SimpleNamespace(returncode=9, stdout="noise", stderr=stderr)
                )

    def test_timeout_reaps_worker_and_joins_drains(self) -> None:
        process = mock.Mock()
        process.wait.side_effect = [subprocess.TimeoutExpired("oracle", 1), -9]
        process.poll.return_value = -9
        drains = [mock.Mock(), mock.Mock()]
        with (
            mock.patch.object(isolated, "_spawn_confined", return_value=process),
            mock.patch.object(isolated.threading, "Thread", side_effect=drains),
            self.assertRaisesRegex(VSetValidationError, "timed out"),
        ):
            isolated._run_confined(["oracle"], Path.cwd(), 1)
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_args_list, [mock.call(timeout=1), mock.call()])
        for drain in drains:
            drain.join.assert_called_once_with()

    def test_partial_drain_start_reaps_process_and_closes_both_streams(self) -> None:
        process = mock.Mock()
        process.poll.return_value = None
        first, second = mock.Mock(), mock.Mock()
        second.start.side_effect = RuntimeError("thread unavailable")
        with (
            mock.patch.object(isolated, "_spawn_confined", return_value=process),
            mock.patch.object(isolated.threading, "Thread", side_effect=[first, second]),
            self.assertRaisesRegex(RuntimeError, "thread unavailable"),
        ):
            isolated._run_confined(["oracle"], Path.cwd(), 1)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with()
        process.stdout.close.assert_called_once_with()
        process.stderr.close.assert_called_once_with()
        first.join.assert_called_once_with()
        second.join.assert_not_called()

    def test_start_failure_closes_confinement_resources(self) -> None:
        with (
            mock.patch.object(isolated, "_boundary") as boundary,
            mock.patch.object(subprocess, "Popen", side_effect=OSError("no worker")),
            self.assertRaisesRegex(VSetValidationError, "cannot start"),
        ):
            confined = boundary.return_value.confine.return_value
            confined.argv = ["oracle"]
            isolated._spawn_confined(["oracle"], Path.cwd())
        confined.close.assert_called_once_with()

    def test_rejects_overflow_on_either_pipe_and_unknown_status(self) -> None:
        for stdout, stderr, reason in (
            (b"large", b"", "exceeded"),
            (b"", b"large", "exceeded"),
            (b"", b"", "status is unavailable"),
        ):
            process = mock.Mock(
                stdout=io.BytesIO(stdout), stderr=io.BytesIO(stderr), returncode=None
            )
            process.poll.return_value = None
            with (
                self.subTest(stdout=stdout, stderr=stderr),
                mock.patch.object(isolated, "_spawn_confined", return_value=process),
                mock.patch.object(isolated, "MAX_STDOUT_BYTES", 4),
                self.assertRaisesRegex(VSetValidationError, reason),
            ):
                isolated._run_confined(["oracle"], Path.cwd(), 1)
            process.kill.assert_called_once_with()

    def test_probe_reports_process_and_startup_failures(self) -> None:
        isolated._probe_boundary.cache_clear()
        self.addCleanup(isolated._probe_boundary.cache_clear)
        probe = isolated._probe_error
        with mock.patch.object(isolated, "_run_confined") as run:
            run.return_value = SimpleNamespace(returncode=7, stderr="  no   scope  ")
            self.assertEqual(probe(), "no scope")
            run.return_value.stderr = ""
            self.assertEqual(probe(), "probe exited 7")
            run.side_effect = OSError("cannot launch")
            self.assertEqual(probe(), "cannot launch")
            run.side_effect = None
            run.return_value = SimpleNamespace(returncode=0)
            self.assertIsNone(probe())
            run.reset_mock()
            self.assertIsNone(probe())
            run.assert_not_called()
        with mock.patch.object(isolated, "_boundary") as boundary:
            boundary.return_value.confine.side_effect = OSError("cannot mount")
            with self.assertRaisesRegex(VSetValidationError, "cannot prepare"):
                isolated._spawn_confined([], Path.cwd())

    def test_job_stages_trusted_runtime_and_serializes_the_exact_request(self) -> None:
        def inspect_job(argv, root, timeout):
            self.assertEqual(argv[-1], str(root / "pipelines/vset_oracle_worker_guard.py"))
            self.assertEqual(timeout, isolated.DEFAULT_TIMEOUT_S)
            self.assertTrue((root / "config/FACTORY-REGISTRY.json").is_file())
            self.assertTrue((root / "schemas").is_dir())
            self.assertEqual((root / "pack/tests/probe.py").read_text(), "pass")
            request = json.loads((root / "oracle-job.json").read_text())
            self.assertEqual(request, {
                "pack": "pack", "reference_tests": ["tests/probe.py"],
                "patch": None, "hidden_suite": None,
            })
            return SimpleNamespace(returncode=0, stderr="", stdout='{"ok":true,"execution":{"n":1}}')

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(isolated, "_boundary"),
            mock.patch.object(isolated, "_probe_error", return_value=None),
            mock.patch.object(isolated, "_run_confined", side_effect=inspect_job),
        ):
            _write_pack(Path(tmp), "pass")
            report = isolated.run_oracle_isolated(Path(tmp), reference_tests=iter(["tests/probe.py"]))
        self.assertEqual(report, {"n": 1})

    def test_staging_errors_preserve_cause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(VSetValidationError, "not a pack"):
                isolated.run_oracle_isolated(root / "missing", reference_tests=[])
            with (
                mock.patch.object(isolated, "copy_bounded_pack", side_effect=OSError("disk full")),
                self.assertRaisesRegex(VSetValidationError, "cannot stage") as caught,
            ):
                isolated.run_oracle_isolated(root, reference_tests=[])
            self.assertIsInstance(caught.exception.__cause__, OSError)


if __name__ == "__main__":
    unittest.main()
