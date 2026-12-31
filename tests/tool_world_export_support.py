"""Shared committed run and mutation helpers for candidate export tests."""

import hashlib
import json
import os
import tempfile
import unittest
from functools import wraps
from pathlib import Path

import tool_world_test_support as support
from tool_world import export
from tool_world._contract import ATOMIC_RENAME_UNSUPPORTED

FIXTURE = support.REPO / "tests" / "fixtures" / "tool-world-run"
COMMIT = "fdf392206e7425736c80d265504e3ef2c9e4c050"  # #421 fixture snapshot
EPISODES = "4f88c0e492ff7171170a385a37605abb49b43350729a5454c731ca24e1c87967"


requires_pinned_writer = unittest.skipUnless(
    export._DIR_FD_WRITES and export._PROC_FD.is_dir(),
    "successful export requires Linux directory descriptors and /proc/self/fd",
)


def check_temp_publication():
    """Check real no-replace support on the filesystem used by TemporaryDirectory."""
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "source").touch()
        directory = os.open(temp, os.O_RDONLY | os.O_DIRECTORY)
        try:
            export.rename_noreplace(directory, "source", "target")
        except OSError as exc:
            if exc.errno not in ATOMIC_RENAME_UNSUPPORTED:
                raise
            raise unittest.SkipTest(f"temporary filesystem lacks no-replace rename: {exc}") from exc
        finally:
            os.close(directory)


def requires_publication(test):
    @requires_pinned_writer
    @wraps(test)
    def checked(self):
        check_temp_publication()
        return test(self)

    return checked


def save_run(path, header, records):
    path.mkdir()
    data = b"".join((json.dumps(r) + "\n").encode() for r in records)
    (path / "candidates.jsonl").write_bytes(data)
    header["candidates_sha256"] = hashlib.sha256(data).hexdigest()
    (path / "RUN.json").write_bytes(json.dumps(header).encode())
