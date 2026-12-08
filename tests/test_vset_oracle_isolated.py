"""Host-boundary coverage for isolated VSET oracle execution."""

from __future__ import annotations

import socketserver
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TESTS = Path(__file__).resolve().parent
_PIPELINES = _TESTS.parent / "pipelines"
for _path in (str(_TESTS), str(_PIPELINES)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import vset_oracle_isolated as isolated  # noqa: E402
from vset_constants import VSetValidationError  # noqa: E402


class _SilentHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        return


def _write_pack(root: Path, test_text: str) -> None:
    (root / "src").mkdir()
    (root / "tests").mkdir()
    (root / "tests" / "probe.py").write_text(test_text, encoding="utf-8")


class IsolatedOracleBoundaryTests(unittest.TestCase):
    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_pack_tests_cannot_read_operator_home_or_reach_host_network(self) -> None:
        canary = Path.home() / ".vset-oracle-isolation-canary"
        canary.write_text("operator-only", encoding="utf-8")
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
            with tempfile.TemporaryDirectory() as tmp:
                pack = Path(tmp)
                _write_pack(pack, test_text)
                report = isolated.run_oracle_isolated(pack, reference_tests=["tests/probe.py"])
        finally:
            server.server_close()
            canary.unlink(missing_ok=True)
        self.assertTrue(report["reference"]["ok"], report["reference"])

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


if __name__ == "__main__":
    unittest.main()
