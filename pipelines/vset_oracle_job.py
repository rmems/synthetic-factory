"""Execute one serialized VSET oracle job inside the OS boundary.

This module is copied into the bounded worktree and invoked as a script. Its
stdout protocol is one final JSON line; suite output is captured by the oracle
grader and never written here.
"""

from __future__ import annotations

import itertools
import json
import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_job")
    from .vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        MAX_PACK_BYTES,
        MAX_PACK_ENTRIES,
        VSetValidationError,
    )
    from .vset_oracle_exec import run_oracle
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_job"
    )
    from vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        MAX_PACK_BYTES,
        MAX_PACK_ENTRIES,
        VSetValidationError,
    )
    from vset_oracle_exec import run_oracle


_RESULT_FD = 1


def _request_limit() -> VSetValidationError:
    return VSetValidationError(ERR_ORACLE_EXECUTION_MISMATCH, "oracle request exceeds intake limit")


def bounded_tests(tests: Iterable[str]) -> list[str]:
    items = list(itertools.islice(tests, MAX_PACK_ENTRIES + 1))
    if len(items) > MAX_PACK_ENTRIES:
        raise _request_limit()
    return items


def _queue_request_items(pending: list[Any], value: dict | list | tuple) -> None:
    if len(value) > MAX_PACK_ENTRIES:
        raise _request_limit()
    pending.extend(value)
    if isinstance(value, dict):
        pending.extend(value.values())


def _check_request(payload: Mapping[str, Any]) -> None:
    """Bound aggregate entries and string sizes before JSON escaping or sorting."""
    pending: list[Any] = [payload]
    remaining = MAX_PACK_BYTES
    entries = MAX_PACK_ENTRIES * 4
    while pending:
        value = pending.pop()
        entries -= 1
        if isinstance(value, str):
            remaining -= len(value)
        elif isinstance(value, (dict, list, tuple)):
            _queue_request_items(pending, value)
        if min(remaining, entries - len(pending)) < 0:
            raise _request_limit()


def write_job(root: Path, payload: Mapping[str, Any]) -> None:
    _check_request(payload)
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True)
    remaining = MAX_PACK_BYTES
    with (root / "oracle-job.json").open("xb") as stream:
        for chunk in encoder.iterencode(payload):
            data = chunk.encode()
            remaining -= len(data)
            if remaining < 0:
                raise _request_limit()
            stream.write(data)


def _emit(payload: dict[str, Any]) -> None:
    # Use the raw stdout object so a suite that rebinds sys.stdout cannot
    # interpose after the grader restores its capture.
    os.write(_RESULT_FD, (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8"))


def execute_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Run the serialized oracle request and return its execution report."""

    execution = run_oracle(
        Path(payload["pack"]),
        patch=payload.get("patch"),
        reference_tests=payload.get("reference_tests") or (),
        hidden_suite=payload.get("hidden_suite"),
    )
    return {"ok": True, "execution": execution}


def _report_uncaught(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
    # The supervisor reads this envelope even when the process exits nonzero.
    # Keep the exception concise there while preserving the traceback on stderr.
    _emit({"ok": False, "error": f"{exc_type.__name__}: {exc}"})
    sys.__excepthook__(exc_type, exc, tb)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        return 2
    payload = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("oracle job must be an object")
    _emit(execute_job(payload))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through the sandbox boundary
    # Reserve the result pipe before collection can write diagnostics to fd 1.
    _RESULT_FD = os.dup(1)
    os.dup2(2, 1)
    sys.excepthook = _report_uncaught
    os._exit(main())


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)
