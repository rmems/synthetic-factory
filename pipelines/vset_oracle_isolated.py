"""Run one VSET oracle job inside the reviewed bubblewrap OS boundary.

The oracle grader still decides unittest outcomes in its own process while
candidate ``src/`` code answers through the child bridge. The difference from
``vset_oracle_exec.run_oracle`` is where that grader runs: this module copies
the pipeline runtime and pinned pack into a fresh bounded worktree, then starts
the grader under ``bwrap-ro-netns-v1``. Pack-supplied tests therefore have no
operator home, network, credentials, or writable host filesystem even though
they are themselves oracle input rather than trusted code.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_isolated")
    from .code_repair import sandbox as os_sandbox
    from .vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        VSetValidationError,
        ignored_pack_members,
    )
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_isolated"
    )
    from code_repair import sandbox as os_sandbox
    from vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        VSetValidationError,
        ignored_pack_members,
    )

BOUNDARY_IDENTITY = os_sandbox.IDENTITY_BWRAP
MAX_STDOUT_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_S = 120.0


@dataclass(frozen=True)
class _OracleProcessResult:
    returncode: int
    stdout: str
    stderr: str

_CHILD_ENV = {
    "HOME": "/",
    "LC_ALL": "C.UTF-8",
    "PATH": "/usr/bin:/bin",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONHASHSEED": "0",
    "VSET_ORACLE_OS_BOUNDARY": BOUNDARY_IDENTITY,
}


def _copy_runtime(destination: Path) -> None:
    source = Path(__file__).resolve().parent
    for path in sorted(source.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def _copy_factory_data(root: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    config = root / "config"
    config.mkdir()
    shutil.copyfile(repo / "config" / "FACTORY-REGISTRY.json", config / "FACTORY-REGISTRY.json")
    shutil.copytree(repo / "schemas", root / "schemas")


def _reject_pack_symlinks(pack_dir: Path) -> None:
    if pack_dir.is_symlink():
        raise VSetValidationError(ERR_ORACLE_EXECUTION_MISMATCH, "pack root cannot be a symlink")
    symlinks = [path for path in pack_dir.rglob("*") if path.is_symlink()]
    if symlinks:
        names = [path.relative_to(pack_dir).as_posix() for path in symlinks[:5]]
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH,
            f"pack contains symlinks outside the reviewed tree contract: {names}",
        )


def _copy_pack(pack_dir: Path, destination: Path) -> None:
    _reject_pack_symlinks(pack_dir)
    try:
        shutil.copytree(
            pack_dir,
            destination,
            symlinks=True,
            ignore=lambda directory, names: ignored_pack_members(directory, names, pack_dir),
        )
        _reject_pack_symlinks(destination)
    except OSError as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"cannot stage pack for isolated oracle: {exc}"
        ) from exc


def _boundary() -> Any:
    try:
        return os_sandbox.Isolation.os_boundary()
    except Exception as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"oracle OS boundary is unavailable: {exc}"
        ) from exc


def os_boundary_available() -> bool:
    """Whether the reviewed boundary can start on this machine."""

    return os_sandbox.os_boundary_available()


def boundary_environment() -> dict[str, str]:
    """Return the exact environment passed to the confined oracle job."""

    return dict(_CHILD_ENV)


def _write_job(root: Path, payload: Mapping[str, Any]) -> Path:
    job_input = root / "oracle-job.json"
    job_input.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    return job_input


def _bounded_error(text: str, limit: int = 500) -> str:
    return " ".join(text.split())[:limit]


def _stdout_lines(stdout: str) -> list[str]:
    if len(stdout.encode("utf-8", "replace")) > MAX_STDOUT_BYTES:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle output exceeded its bound"
        )
    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle produced no result envelope"
        )
    return lines


def _parse_stdout(stdout: str) -> dict[str, Any]:
    try:
        result = json.loads(_stdout_lines(stdout)[-1])
    except json.JSONDecodeError as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle result envelope is not JSON"
        ) from exc
    if not isinstance(result, dict):
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle result envelope is not an object"
        )
    return result


def _failed_result(
    completed: _OracleProcessResult, result: dict[str, Any] | None
) -> NoReturn:
    envelope_error = result.get("error") if result is not None else None
    detail = (
        _bounded_error(str(envelope_error))
        if envelope_error
        else _bounded_error(completed.stderr) or f"exit status {completed.returncode}"
    )
    raise VSetValidationError(
        ERR_ORACLE_EXECUTION_MISMATCH, f"isolated oracle worker failed: {detail}"
    )



def _execution_payload(result: Mapping[str, Any]) -> dict[str, Any]:
    execution = result.get("execution")
    if result.get("ok") is True and isinstance(execution, dict):
        return execution
    detail = _bounded_error(str(result.get("error", "missing execution report")))
    raise VSetValidationError(
        ERR_ORACLE_EXECUTION_MISMATCH, f"isolated oracle execution failed: {detail}"
    )


def _completed_result(completed: _OracleProcessResult) -> dict[str, Any]:
    result = None
    try:
        result = _parse_stdout(completed.stdout)
    except VSetValidationError:
        if completed.returncode == 0:
            raise
    if completed.returncode != 0:
        _failed_result(completed, result)
    if result is None:
        result = _parse_stdout(completed.stdout)
    return _execution_payload(result)


def _drain_stream(stream: Any, limit: int, result: list[Any]) -> None:
    data = bytearray()
    exceeded = False
    while chunk := stream.read(65536):
        if len(data) <= limit:
            data.extend(chunk)
            if len(data) > limit:
                exceeded = True
                del data[limit + 1 :]
    result.extend((bytes(data), exceeded))


def _terminate(process: subprocess.Popen[bytes]) -> None:
    process.kill()
    process.wait()


def _await_oracle(process: subprocess.Popen[bytes], timeout_s: float) -> None:
    try:
        process.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        _terminate(process)
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle timed out"
        ) from exc


def _spawn_confined(
    argv: list[str], root: Path
) -> subprocess.Popen[bytes]:
    isolation = _boundary()
    confined = isolation.confine(argv, root, dict(_CHILD_ENV))
    try:
        # The argv is a fixed interpreter/script list assembled here; no shell is enabled.
        return subprocess.Popen(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
            list(confined.argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=confined.pass_fds,
        )
    except OSError as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"cannot start isolated oracle: {exc}"
        ) from exc
    finally:
        confined.close()


def _start_drains(
    process: subprocess.Popen[bytes], started: list[threading.Thread]
) -> tuple[list[Any], list[Any]]:
    stdout: list[Any] = []
    stderr: list[Any] = []
    threads = [
        threading.Thread(target=_drain_stream, args=(process.stdout, MAX_STDOUT_BYTES, stdout)),
        threading.Thread(target=_drain_stream, args=(process.stderr, MAX_STDOUT_BYTES, stderr)),
    ]
    for thread in threads:
        thread.start()
        started.append(thread)
    return stdout, stderr


def _finish_oracle(process: subprocess.Popen[bytes], threads: list[threading.Thread]) -> None:
    try:
        if process.poll() is None:
            _terminate(process)
        for thread in threads:
            thread.join()
    finally:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()


def _stream_exceeded(result: list[Any]) -> bool:
    return len(result) > 1 and bool(result[1])


def _stream_text(result: list[Any]) -> str:
    return result[0].decode("utf-8", "replace") if result else ""


def _run_confined(argv: list[str], root: Path, timeout_s: float) -> _OracleProcessResult:
    threads: list[threading.Thread] = []
    process = _spawn_confined(argv, root)
    try:
        stdout, stderr = _start_drains(process, threads)
        _await_oracle(process, timeout_s)
    finally:
        _finish_oracle(process, threads)
    if any(map(_stream_exceeded, (stdout, stderr))):
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle output exceeded its bound"
        )
    if process.returncode is None:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle exit status is unavailable"
        )
    return _OracleProcessResult(
        process.returncode, _stream_text(stdout), _stream_text(stderr)
    )


def run_oracle_isolated(
    pack_dir: Path,
    *,
    patch: Mapping[str, Any] | None = None,
    reference_tests: Iterable[str],
    hidden_suite: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run ``vset_oracle_exec.run_oracle`` under the reviewed OS boundary.

    The input pack is copied into the bounded worktree before execution, so
    candidate code cannot mutate the operator's copy or influence a later
    before/after oracle invocation. The report returns over the grader's final
    stdout envelope rather than a writable file inside the sandbox.
    """

    source = Path(pack_dir)
    if not source.is_dir():
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"not a pack directory: {source}"
        )
    with tempfile.TemporaryDirectory(prefix="vset-os-oracle-") as tmp:
        root = Path(tmp).resolve()
        if any(root.is_relative_to(path) for path in os_sandbox.host_roots()):
            raise VSetValidationError(
                ERR_ORACLE_EXECUTION_MISMATCH, "oracle staging would expose a hidden host directory"
            )
        staged = root / "pack"
        runtime = root / "pipelines"
        _copy_pack(source, staged)
        runtime.mkdir()
        _copy_runtime(runtime)
        _copy_factory_data(root)
        payload = {
            "pack": "pack",
            "patch": patch,
            "reference_tests": list(reference_tests),
            "hidden_suite": hidden_suite,
        }
        job_input = _write_job(root, payload)
        argv = [sys.executable, str(runtime / "vset_oracle_job.py"), str(job_input)]
        completed = _run_confined(argv, root, DEFAULT_TIMEOUT_S)
        return _completed_result(completed)


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)


__all__ = ["BOUNDARY_IDENTITY", "os_boundary_available", "run_oracle_isolated"]
