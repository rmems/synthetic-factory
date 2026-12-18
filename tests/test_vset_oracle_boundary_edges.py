"""Focused coverage for reviewed oracle OS-boundary process cleanup."""

from __future__ import annotations

import os
import signal
import types
import unittest
import unittest.mock
from pathlib import Path

from pipelines import vset_oracle_boundary as boundary


class OracleBoundaryEdgeTests(unittest.TestCase):
    def test_private_pid_namespace_requires_matching_bwrap_init(self) -> None:
        def prove(namespaces: dict[str, str], init_bytes: bytes) -> bool:
            def readlink(path: str) -> str:
                return namespaces[path]

            def read_bytes(path: Path) -> bytes:
                if str(path) == "/proc/1/cmdline":
                    return init_bytes
                raise AssertionError(f"unexpected path read: {path}")

            with (
                unittest.mock.patch.object(os, "readlink", side_effect=readlink),
                unittest.mock.patch.object(
                    Path, "read_bytes", autospec=True, side_effect=read_bytes
                ),
            ):
                return boundary.inside_private_pid_namespace()

        matching = {
            "/proc/self/ns/pid": "pid:[4026532839]",
            "/proc/1/ns/pid": "pid:[4026532839]",
        }
        mismatched = dict(matching, **{"/proc/1/ns/pid": "pid:[4026532000]"})
        self.assertTrue(prove(matching, b"bwrap\0"))
        self.assertFalse(prove(mismatched, b"bwrap\0"))
        self.assertFalse(prove(matching, b"python\0"))
        with unittest.mock.patch.object(os, "readlink", side_effect=OSError("missing proc")):
            self.assertFalse(boundary.inside_private_pid_namespace())

    def test_stray_scan_requires_a_proven_private_pid_namespace(self) -> None:
        with (
            unittest.mock.patch.object(boundary, "inside_reviewed_boundary", return_value=True),
            unittest.mock.patch.object(
                boundary, "inside_private_pid_namespace", return_value=False
            ),
            unittest.mock.patch("os.kill") as kill,
        ):
            boundary.kill_boundary_strays()
        self.assertFalse(kill.called)

    def test_unreadable_proc_skips_cleanup(self) -> None:
        with (
            unittest.mock.patch.object(boundary, "inside_reviewed_boundary", return_value=True),
            unittest.mock.patch.object(boundary, "inside_private_pid_namespace", return_value=True),
            unittest.mock.patch.object(Path, "iterdir", side_effect=PermissionError),
            unittest.mock.patch("os.kill") as kill,
        ):
            boundary.kill_boundary_strays()
        self.assertFalse(kill.called)

    def test_disappearing_process_does_not_stop_cleanup(self) -> None:
        entries = [Path("901"), Path("902")]
        with (
            unittest.mock.patch.object(boundary, "inside_reviewed_boundary", return_value=True),
            unittest.mock.patch.object(boundary, "inside_private_pid_namespace", return_value=True),
            unittest.mock.patch.object(Path, "iterdir", return_value=iter(entries)),
            unittest.mock.patch.object(os, "getpid", return_value=900),
            unittest.mock.patch("os.kill", side_effect=[ProcessLookupError, None]) as kill,
        ):
            boundary.kill_boundary_strays()
        self.assertEqual(
            kill.call_args_list,
            [unittest.mock.call(pid, signal.SIGKILL) for pid in (901, 902)],
        )

    def test_stray_scan_kills_only_unprotected_numeric_pids(self) -> None:
        entries = [
            types.SimpleNamespace(name="123"),
            types.SimpleNamespace(name=str(os.getpid())),
            types.SimpleNamespace(name="1"),
            types.SimpleNamespace(name="not-a-pid"),
        ]
        original_iterdir = Path.iterdir

        def iterdir(path: Path):
            if str(path) == "/proc":
                return iter(entries)
            return original_iterdir(path)

        with (
            unittest.mock.patch.object(boundary, "inside_reviewed_boundary", return_value=True),
            unittest.mock.patch.object(
                boundary, "inside_private_pid_namespace", return_value=True
            ),
            unittest.mock.patch.object(Path, "iterdir", autospec=True, side_effect=iterdir),
            unittest.mock.patch("os.kill") as kill,
        ):
            boundary.kill_boundary_strays()
        self.assertEqual(kill.call_args_list, [unittest.mock.call(123, signal.SIGKILL)])


if __name__ == "__main__":
    unittest.main()
