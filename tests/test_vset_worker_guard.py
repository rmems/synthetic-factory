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
        missing = [sys.executable, "-I", "-S", "-c", "pass"]
        with (
            mock.patch.object(remote.boundary, "inside_reviewed_boundary", return_value=True),
            mock.patch.object(remote.boundary, "kill_boundary_strays"),
            mock.patch.object(remote, "_contain", return_value=missing),
            self.assertRaisesRegex(OSError, "candidate isolation unavailable"),
        ):
            proc = remote._start_child(remote._worker_argv(Path.cwd()))
            remote._stop(proc)
