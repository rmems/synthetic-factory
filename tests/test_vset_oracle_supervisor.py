"""Failure paths at the VSET job and supervisor interfaces."""

from __future__ import annotations

import io
import json
import subprocess  # nosec B404
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pipelines import vset_oracle_isolated as isolated
from pipelines import vset_oracle_job as job
from pipelines.code_repair import sandbox
from pipelines.vset_constants import VSetValidationError


class JobProtocolTests(unittest.TestCase):
    def test_job_forwards_request_and_writes_one_raw_envelope(self) -> None:
        payload = {
            "pack": "pack",
            "patch": {"files": []},
            "reference_tests": ["tests/check.py"],
            "hidden_suite": {"name": "holdout"},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(job, "run_oracle", return_value={"count": 1}) as run,
            mock.patch.object(job.os, "write") as write,
        ):
            path = Path(tmp) / "job.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(job.main([str(path)]), 0)
        run.assert_called_once_with(
            Path("pack"),
            patch=payload["patch"],
            reference_tests=payload["reference_tests"],
            hidden_suite=payload["hidden_suite"],
        )
        write.assert_called_once()
        fd, data = write.call_args.args
        self.assertEqual(fd, 1)
        self.assertEqual(data.count(b"\n"), 1)
        self.assertEqual(json.loads(data), {"ok": True, "execution": {"count": 1}})

    def test_bad_arguments_do_not_start_grading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(job, "run_oracle") as run:
            self.assertEqual(job.main([]), 2)
            path = Path(tmp) / "job.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(TypeError, "must be an object"):
                job.main([str(path)])
        run.assert_not_called()

    def test_uncaught_error_keeps_traceback_separate(self) -> None:
        error = ValueError("bad suite")
        with (
            mock.patch.object(job.os, "write") as write,
            mock.patch.object(sys, "__excepthook__") as hook,
        ):
            job._report_uncaught(ValueError, error, None)
        hook.assert_called_once_with(ValueError, error, None)
        self.assertEqual(
            json.loads(write.call_args.args[1]), {"ok": False, "error": "ValueError: bad suite"}
        )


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
        drain = mock.Mock()
        with self.assertRaisesRegex(VSetValidationError, "timed out"):
            isolated._finish_oracle(process, 1, [drain])
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_args_list, [mock.call(timeout=1), mock.call()])
        drain.join.assert_called_once_with()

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

    def test_staging_errors_preserve_cause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(VSetValidationError, "not a pack"):
                isolated.run_oracle_isolated(root / "missing", reference_tests=[])
            with (
                mock.patch.object(isolated.shutil, "copytree", side_effect=OSError("disk full")),
                self.assertRaisesRegex(VSetValidationError, "cannot stage") as caught,
            ):
                isolated.run_oracle_isolated(root, reference_tests=[])
            self.assertIsInstance(caught.exception.__cause__, OSError)


class RuntimeMountTests(unittest.TestCase):
    def test_rebinds_only_shadowed_runtime_trees_once(self) -> None:
        home = Path("/home/operator")
        runtime = home / "python"
        roots = (runtime, runtime / "bin", Path("/usr/bin"))
        with mock.patch.object(sandbox, "_python_runtime_roots", return_value=roots):
            self.assertEqual(sandbox._runtime_rebinds((home,)), (runtime,))
            self.assertEqual(sandbox._runtime_rebinds(()), ())

    def test_missing_runtime_paths_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with (
                mock.patch.object(sys, "prefix", str(root)),
                mock.patch.object(sys, "base_prefix", str(root / "absent")),
                mock.patch.object(sys, "executable", str(root / "python")),
            ):
                self.assertEqual(sandbox._python_runtime_roots(), (root,))
                with mock.patch.object(Path, "resolve", side_effect=OSError("unreadable")):
                    self.assertEqual(sandbox._python_runtime_roots(), ())
