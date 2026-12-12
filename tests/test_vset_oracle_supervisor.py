"""Failure paths at the VSET job and supervisor interfaces."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipelines import vset_oracle_job as job
from pipelines.code_repair import sandbox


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


class RuntimeMountTests(unittest.TestCase):
    def test_shadowed_venv_survives_an_unshadowed_base_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            checkout = base / "project"
            venv = checkout / ".venv"
            (venv / "bin").mkdir(parents=True)
            with (
                mock.patch.object(sys, "prefix", str(venv)),
                mock.patch.object(sys, "base_prefix", str(base)),
                mock.patch.object(sys, "executable", str(venv / "bin/python")),
            ):
                self.assertEqual(sandbox._runtime_rebinds((checkout,)), (venv,))
                self.assertEqual(sandbox._runtime_rebinds((base,)), (base,))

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
