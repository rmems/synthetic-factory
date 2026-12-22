#!/usr/bin/env python3
"""Sandboxed execution of one program text: the parent side of the harness protocol.

One ``subprocess.run`` call site, a literal argv over ``sys.executable`` and
the sibling ``_harness.py`` (optionally prefixed by :mod:`.sandbox`), a fresh
temporary working directory per phase, a minimal environment
(``PYTHONHASHSEED=0`` for stable set and dict reprs), a wall-clock timeout,
and a strict parse of the child's single JSON report.
Wall time, exit codes and stderr tails go to a volatile execution log the
caller writes beside the run; nothing timing-dependent enters a
:class:`PhaseReport`, so the same program yields the same report bytes.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
# Required only for the fixed no-shell harness subprocess below.
import subprocess  # nosec B404
import sys
import tempfile
import time
import tokenize
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _sandbox as landlock
from . import harness_report as _harness_report
from . import sandbox as sb
from . import vocabulary as cv
from ._contract import bind_import_twin

HARNESS_FILENAME = "_harness.py"
HARNESS_PATH = Path(__file__).with_name(HARNESS_FILENAME)
SANDBOX_FILENAME = "_sandbox.py"
SANDBOX_PATH = Path(__file__).with_name(SANDBOX_FILENAME)
SANDBOX_PATHS_FILENAME = "_sandbox_paths.py"
SANDBOX_PATHS_PATH = Path(__file__).with_name(SANDBOX_PATHS_FILENAME)
INTERPRETER_FLAGS = ("-P", "-s", "-S", "-B", "-X", "utf8")
CHILD_ENV = {"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"}
FLOAT_REL_TOL = 1e-9
FLOAT_ABS_TOL = 1e-12
STDERR_TAIL_CHARS = 400
MAX_OUTPUT_BYTES = 2 * 1024 * 1024  # above the child's file-size limit, so a full read is complete
LIMITS_ATTESTATION_PREFIX = _harness_report.LIMITS_ATTESTATION_PREFIX
LANDLOCK_ATTESTATION_PREFIX = _harness_report.LANDLOCK_ATTESTATION_PREFIX
REPORT_FILENAME = _harness_report.REPORT_FILENAME
REPORT_FD_ENV = _harness_report.REPORT_FD_ENV

__all__ = [
    "CHILD_ENV", "HARNESS_PATH", "INTERPRETER_FLAGS", "SANDBOX_PATH", "SANDBOX_PATHS_PATH",
    "Executor", "Job", "PhaseReport", "executor_for", "harness_sha256", "landlock_applied",
    "rows_of",
]


@dataclass(frozen=True)
class Job:
    """One program text to execute: its target function and the pinned hidden cases."""

    label: str
    module_text: str
    function: str
    cases: tuple[Mapping[str, Any], ...] = ()
    run_public: bool = True
    expected_public: int | None = None


@dataclass(frozen=True)
class PhaseReport:
    """What one execution showed. ``status`` is ``ok``, ``timeout`` or ``harness_error``."""

    status: str
    load_ok: bool
    public: tuple[dict[str, Any], ...]
    hidden: tuple[dict[str, Any], ...]
    environment: dict[str, Any] = field(default_factory=dict)
    detail: str = ""
    module_sha256: str = ""

    @property
    def ok(self) -> bool:
        return self.status == cv.PHASE_OK and self.load_ok


def _execution_bundle_sha256(
    harness_bytes: bytes, sandbox_bytes: bytes, sandbox_paths_bytes: bytes,
) -> str:
    """Unambiguous identity for every child module copied into the workdir."""

    digest = hashlib.sha256()
    for name, payload in (
        (HARNESS_FILENAME, harness_bytes),
        (SANDBOX_FILENAME, sandbox_bytes),
        (SANDBOX_PATHS_FILENAME, sandbox_paths_bytes),
    ):
        encoded_name = name.encode("utf-8")
        digest.update(len(encoded_name).to_bytes(4, "big"))
        digest.update(encoded_name)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def harness_sha256() -> str:
    return _execution_bundle_sha256(
        HARNESS_PATH.read_bytes(), SANDBOX_PATH.read_bytes(), SANDBOX_PATHS_PATH.read_bytes(),
    )


def landlock_applied(token: Any) -> bool:
    return landlock.applied(token)


def rows_of(rows: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    """Stable rows with bounded displayed output and full observation hashes.

    Keeping the bounded text allows consumers to reconstruct exactly the public
    evidence prefix, including when its display budget causes further truncation.
    """

    digestable = []
    for row in rows:
        entry: dict[str, Any] = {"id": row["id"], "status": row["status"]}
        if "got" in row:
            entry["got"] = row["got"]
            entry["truncated"] = bool(row.get("truncated", False))
            entry["got_sha256"] = row.get("got_sha256") or hashlib.sha256(
                str(row["got"]).encode("utf-8", "backslashreplace")
            ).hexdigest()
        digestable.append(entry)
    return sorted(digestable, key=lambda row: row["id"])


def _check_timeout(timeout_s: Any) -> None:
    is_number = isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool)
    cv.refuse_when(
        not is_number or not 0 < timeout_s <= cv.MAX_TIMEOUT_S,
        cv.FINDING_TIMEOUT_OUT_OF_DOMAIN,
        f"timeout_s must lie in (0, {cv.MAX_TIMEOUT_S}], got {cv.shown(timeout_s)}",
    )


def _tail(text: bytes) -> str:
    return text.decode("utf-8", "replace")[-STDERR_TAIL_CHARS:]


def _bounded(path: Path) -> bytes:
    """At most ``MAX_OUTPUT_BYTES`` of a child's stream; one byte more marks it oversized."""

    with path.open("rb") as handle:
        return handle.read(MAX_OUTPUT_BYTES + 1)


def _utf8_compatible_source(text: str) -> None:
    """Refuse a coding cookie that conflicts with the UTF-8 write/import path."""

    try:
        encoding, _lines = tokenize.detect_encoding(io.BytesIO(text.encode("utf-8")).readline)
    except SyntaxError as exc:
        raise cv.RepairRefusal(
            cv.FINDING_PROGRAM_FIELD_INVALID, f"unreadable encoding cookie: {exc}"
        ) from exc
    if encoding.lower() not in {"utf-8", "utf-8-sig"}:
        raise cv.RepairRefusal(
            cv.FINDING_PROGRAM_FIELD_INVALID,
            f"source encoding {encoding!r} conflicts with UTF-8 execution",
        )


def _scrub_detail(detail: str, workdir: Path | None = None) -> str:
    """Drop ephemeral workdir paths from harness/load error prose."""

    scrubbed = detail
    if workdir is not None:
        scrubbed = scrubbed.replace(str(workdir), "").replace(str(workdir.resolve()), "")
    scrubbed = re.sub(r"/\S*code-repair-\S*", "", scrubbed)
    return scrubbed


class Executor:
    """Runs jobs through the harness and keeps the volatile execution log."""

    def __init__(
        self, *, timeout_s: float = cv.DEFAULT_TIMEOUT_S, isolation: sb.Isolation | None = None,
    ) -> None:
        _check_timeout(timeout_s)
        self.timeout_s = float(timeout_s)
        self.isolation = isolation if isolation is not None else sb.Isolation.rlimits_only()
        self._harness_bytes = HARNESS_PATH.read_bytes()
        self._sandbox_bytes = SANDBOX_PATH.read_bytes()
        self._sandbox_paths_bytes = SANDBOX_PATHS_PATH.read_bytes()
        self.harness_sha256 = _execution_bundle_sha256(
            self._harness_bytes, self._sandbox_bytes, self._sandbox_paths_bytes,
        )
        self.log: list[dict[str, Any]] = []

    @property
    def sandbox_identity(self) -> str:
        return self.isolation.identity

    def spec(self, job: Job) -> dict[str, Any]:
        return {
            "protocol": cv.HARNESS_PROTOCOL,
            "function": job.function,
            "run_public": job.run_public,
            "cases": [dict(case) for case in job.cases],
            "float_rel_tol": FLOAT_REL_TOL,
            "float_abs_tol": FLOAT_ABS_TOL,
            "cpu_seconds": int(self.timeout_s) + 2,
            "address_space_bytes": cv.ADDRESS_SPACE_MIB * 1024 * 1024,
            "file_size_bytes": cv.FILE_SIZE_KIB * 1024,
            "require_landlock": self.isolation.is_os_boundary,
        }

    def run(self, job: Job) -> PhaseReport:
        _utf8_compatible_source(job.module_text)
        workdir = Path(tempfile.mkdtemp(prefix="code-repair-")).resolve(strict=True)
        try:
            program = workdir / cv.PROGRAM_FILENAME
            program.write_text(job.module_text, encoding="utf-8", newline="\n")
            (workdir / "spec.json").write_text(_dumps(self.spec(job)), encoding="utf-8")
            _write_child(workdir, HARNESS_FILENAME, self._harness_bytes)
            _write_child(workdir, SANDBOX_FILENAME, self._sandbox_bytes)
            _write_child(workdir, SANDBOX_PATHS_FILENAME, self._sandbox_paths_bytes)
            executed = _copy_report(
                self._execute(job, workdir),
                module_sha256=hashlib.sha256(job.module_text.encode("utf-8")).hexdigest(),
            )
            return self._stamp_identity(executed)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _stamp_identity(self, report: PhaseReport) -> PhaseReport:
        """Parent-owned sandbox identity; the child cannot choose or overwrite it."""

        environment = dict(report.environment)
        environment["sandbox_identity"] = self.isolation.identity
        return _copy_report(report, environment=environment)

    def _execute(self, job: Job, workdir: Path) -> PhaseReport:
        """One child run; attestation and JSON are unlinked tempfiles, not workdir paths.

        The child's file-size limit caps stderr, and the parent reads back at most
        ``MAX_OUTPUT_BYTES`` of each capture, so a child that streams forever cannot
        grow the factory process. Neither capture is a workdir path the candidate can
        reopen; atexit handlers are cleared before the JSON is written. OS isolation
        is selected only through ``isolation.confine``, which also receives the
        report-fd env so a bwrap ``--clearenv`` child still sees it.
        """

        argv = [sys.executable, *INTERPRETER_FLAGS, str(workdir / HARNESS_FILENAME), str(workdir)]
        started = time.monotonic()
        entry: dict[str, Any] = {"label": job.label, "timed_out": False, "returncode": None}
        stderr_path = workdir / "stderr"
        env = dict(CHILD_ENV)
        confined = None
        try:
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as report_file, \
                    stderr_path.open("wb") as err:
                report_fd = report_file.fileno()
                os.set_inheritable(report_fd, True)
                env[REPORT_FD_ENV] = str(report_fd)
                confined = self.isolation.confine(argv, workdir, env)
                # The reviewed argv is a literal list and never enables a shell.
                completed = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit  # nosec B603
                    confined.argv, cwd=workdir, env=env, stdout=out, stderr=err,
                    timeout=self.timeout_s, check=False,
                    pass_fds=(*confined.pass_fds, report_fd),
                )
                out.seek(0)
                stdout = out.read(MAX_OUTPUT_BYTES + 1)
                report_file.seek(0)
                body = report_file.read(MAX_OUTPUT_BYTES + 1)
        except subprocess.TimeoutExpired:
            entry.update(timed_out=True, stderr_tail=_tail(_bounded(stderr_path)))
            report = PhaseReport(cv.PHASE_TIMEOUT, False, (), (), {}, "timed out")
        else:
            entry.update(returncode=completed.returncode, stderr_tail=_tail(_bounded(stderr_path)))
            report = _parse_report(
                job, completed.returncode, (stdout, body),
                require_landlock=self.isolation.is_os_boundary,
            )
        finally:
            if confined is not None:
                confined.close()
        entry.update(duration_s=round(time.monotonic() - started, 6), status=report.status)
        self.log.append(entry)
        return report


def executor_for(
    catalog: Any, *, timeout_s: float, supplied: Executor | None = None,
) -> Executor:
    """The executor this catalog is allowed to run under; foreign sources need bwrap."""

    if supplied is not None:
        sb.refuse_unisolated_execution(supplied, catalog=catalog)
        return supplied
    isolation = (
        sb.Isolation.rlimits_only() if sb.catalog_is_reviewed(catalog) else sb.Isolation.os_boundary()
    )
    return Executor(timeout_s=timeout_s, isolation=isolation)


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, allow_nan=False)


def _harness_error(detail: str) -> PhaseReport:
    return PhaseReport(cv.PHASE_HARNESS_ERROR, False, (), (), {}, detail)


_limits_attested = _harness_report.limits_attested
_landlock_attested = _harness_report.landlock_attested
_parsed_report = _harness_report.parsed_report


def _copy_report(report: PhaseReport, **updates: Any) -> PhaseReport:
    """A PhaseReport with named fields replaced; avoids dataclasses.replace inference."""

    return PhaseReport(
        updates.get("status", report.status),
        updates.get("load_ok", report.load_ok),
        updates.get("public", report.public),
        updates.get("hidden", report.hidden),
        updates.get("environment", report.environment),
        updates.get("detail", report.detail),
        updates.get("module_sha256", report.module_sha256),
    )


def _write_child(workdir: Path, name: str, payload: bytes) -> None:
    """Write a sibling file that cannot escape the per-job workdir."""

    root = workdir.resolve()
    dest = (root / name).resolve()
    if dest.parent != root or dest.name != name:
        raise RuntimeError("child file escaped the workdir")
    dest.write_bytes(payload)


def _parse_report(
    job: Job, returncode: int, streams: tuple[bytes, bytes], *,
    require_landlock: bool = False,
) -> PhaseReport:
    """The child's report, or a harness error when it is not the protocol's complete object.

    Every row the job asked for must be present and well formed: a truncated
    or malformed suite is a harness error, never a suite with no failures.
    ``streams`` is ``(stdout, body)``: immutable startup attestations, then the
    JSON file.
    """

    stdout, body = streams
    limits = _limits_attested(stdout)
    limits_unattested = limits is False
    if require_landlock and limits is not True:
        limits_unattested = True
    if limits_unattested:
        return PhaseReport(
            cv.PHASE_HARNESS_ERROR, False, (), (), {"limits_applied": False},
            f"{cv.FINDING_SANDBOX_UNAVAILABLE}: resource limits not attested")
    attested_environment: dict[str, Any] = {"limits_applied": True} if limits is True else {}
    if require_landlock:
        token = _landlock_attested(stdout)
        if not landlock_applied(token):
            return PhaseReport(
                cv.PHASE_HARNESS_ERROR, False, (), (),
                {**attested_environment, "landlock": ""},
                f"{cv.FINDING_SANDBOX_UNAVAILABLE}: landlock not attested",
            )
        attested_environment["landlock"] = token
    parsed = _parsed_report(returncode, stdout, body)
    if isinstance(parsed, str):
        return PhaseReport(
            cv.PHASE_HARNESS_ERROR, False, (), (), attested_environment, parsed,
        )
    parsed.pop("_limits_attested", None)
    return _reported_phase(job, parsed, attested_environment)


def _reported_phase(
    job: Job, parsed: dict[str, Any], attested_environment: dict[str, Any],
) -> PhaseReport:
    """Interpret complete report rows after both required startup proofs are verified."""

    if "limits_applied" not in _object(parsed, "environment"):
        reason = _object(parsed, "load").get("error") or "the child reported no environment"
        return PhaseReport(
            cv.PHASE_HARNESS_ERROR, False, (), (), attested_environment,
            _scrub_detail(str(reason)),
        )
    environment = {**_object(parsed, "environment"), **attested_environment}
    load = _object(parsed, "load")
    if load.get("status") != "ok":
        detail = _scrub_detail(str(load.get("error") or "load failed"))
        return PhaseReport(cv.PHASE_OK, False, (), (), environment, detail)
    public = _rows("public", parsed.get("public"), job.expected_public if job.run_public else 0)
    hidden = _rows("hidden", parsed.get("hidden"), len(job.cases))
    if public is None or hidden is None:
        return PhaseReport(
            cv.PHASE_HARNESS_ERROR, False, (), (), attested_environment,
            "report rows are missing or malformed",
        )
    return PhaseReport(cv.PHASE_OK, True, public, hidden, environment)


def _object(parsed: dict[str, Any], key: str) -> dict[str, Any]:
    """A report section that must be an object; anything else reads as empty."""

    value = parsed.get(key)
    return value if isinstance(value, dict) else {}


def _well_formed(row: Any, expected_id: str) -> bool:
    return (
        isinstance(row, dict) and row.get("id") == expected_id
        and isinstance(row.get("status"), str) and isinstance(row.get("got", ""), str)
    )


def _row_list(value: Any) -> list[Any] | None:
    """The suite as a list: absent means empty, anything but a list is malformed."""

    if value is None:
        return []
    return list(value) if isinstance(value, list) else None


def _rows(prefix: str, value: Any, expected: int | None) -> tuple[dict[str, Any], ...] | None:
    """Rows ``prefix:0..expected-1`` in order, or None when the suite is malformed."""

    rows = _row_list(value)
    if rows is None:
        return None
    if expected is not None and len(rows) != expected:
        return None
    expected_ids = [f"{prefix}:{index}" for index in range(len(rows))]
    if not all(_well_formed(row, row_id) for row, row_id in zip(rows, expected_ids)):
        return None
    return tuple(rows)


bind_import_twin(__name__)
