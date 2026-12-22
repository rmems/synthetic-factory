"""Run one VSET oracle job inside the reviewed bubblewrap OS boundary.

The oracle grader still decides unittest outcomes in its own process while
candidate ``src/`` code answers through the child bridge. The difference from
``vset_oracle_exec.run_oracle`` is where that grader runs: this module copies
the pipeline runtime and pinned pack into a fresh bounded worktree, then starts
the grader under ``vset-bwrap-cgroup-v2``. Pack-supplied tests therefore have no
operator home, network, credentials, or writable host filesystem. Requires
Linux with delegated cgroup v2 memory, CPU and PID controllers, a systemd
user manager, Landlock ABI >= 3, libseccomp.so.2 and nested user namespaces.
"""

from __future__ import annotations

import functools
import itertools
import json
import os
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
    from . import vset_oracle_limits as limits
    from .code_repair import sandbox as os_sandbox
    from .vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        MAX_PACK_BYTES,
        MAX_PACK_ENTRIES,
        VSetValidationError,
    )
    from .vset_oracle_boundary import BOUNDARY_IDENTITY
    from .vset_pack_io import copy_bounded_pack, require_bounded_pack
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_isolated"
    )
    import vset_oracle_limits as limits
    from code_repair import sandbox as os_sandbox
    from vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        MAX_PACK_BYTES,
        MAX_PACK_ENTRIES,
        VSetValidationError,
    )
    from vset_oracle_boundary import BOUNDARY_IDENTITY
    from vset_pack_io import copy_bounded_pack, require_bounded_pack

MAX_STDOUT_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_S = float(limits.MAX_WALL_SECONDS)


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
    require_bounded_pack(pack_dir)


def _copy_pack(pack_dir: Path, destination: Path) -> None:
    try:
        copy_bounded_pack(pack_dir, destination)
    except OSError as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"cannot stage pack for isolated oracle: {exc}"
        ) from exc


def _boundary() -> Any:
    try:
        missing = os_sandbox.missing_prerequisites(oracle=True)
        if missing:
            raise OSError(", ".join(missing))
        return os_sandbox.Isolation.os_boundary()
    except Exception as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"oracle OS boundary is unavailable: {exc}"
        ) from exc


def os_boundary_available() -> bool:
    """Whether the reviewed boundary can start on this machine."""

    return (
        not os_sandbox.missing_prerequisites(oracle=True)
        and os_sandbox.os_boundary_available()
        and _probe_error() is None
    )


@functools.lru_cache(maxsize=1)
def _probe_error() -> str | None:
    """Exercise the real host limits, mount view and nested worker restrictions."""
    try:
        with tempfile.TemporaryDirectory(prefix="vset-probe-") as tmp:
            root = Path(tmp).resolve()
            guard = root / "vset_oracle_worker_guard.py"
            shutil.copyfile(Path(__file__).with_name(guard.name), guard)
            result = _run_confined(
                [sys.executable, "-I", "-S", "-B", str(guard), "--probe"], root, 10,
            )
            if result.returncode:
                return _bounded_error(result.stderr) or f"probe exited {result.returncode}"
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        return _bounded_error(str(exc))
    return None


def boundary_environment() -> dict[str, str]:
    """Return the exact environment passed to the confined oracle job."""

    return dict(_CHILD_ENV)


def _request_limit() -> VSetValidationError:
    return VSetValidationError(ERR_ORACLE_EXECUTION_MISMATCH, "oracle request exceeds intake limit")


def _bounded_tests(tests: Iterable[str]) -> list[str]:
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


def _write_job(root: Path, payload: Mapping[str, Any]) -> None:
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
    try:
        confined = isolation.confine(argv, root, dict(_CHILD_ENV), oracle=True)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"cannot prepare isolated oracle: {exc}"
        ) from exc
    try:
        with tempfile.TemporaryFile() as launch:
            launch.write(json.dumps(confined.argv).encode())
            launch.seek(0)
            # The argv is a fixed interpreter/script list assembled here; no shell is enabled.
            return subprocess.Popen(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
                limits.scope_argv(),
                env={
                    key: os.environ[key]
                    for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
                    if key in os.environ
                },
                stdin=launch,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=confined.pass_fds,
            )
    except (OSError, subprocess.SubprocessError) as exc:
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
        if root.is_relative_to(Path.home().resolve()):
            raise VSetValidationError(
                ERR_ORACLE_EXECUTION_MISMATCH, "oracle staging would expose a hidden host directory"
            )
        staged = root / "pack"
        runtime = root / "pipelines"
        _copy_pack(source, staged)
        _boundary()
        error = _probe_error()
        if error is not None:
            raise VSetValidationError(
                ERR_ORACLE_EXECUTION_MISMATCH, f"oracle OS boundary unavailable: {error}"
            )
        runtime.mkdir()
        _copy_runtime(runtime)
        _copy_factory_data(root)
        payload = {
            "pack": "pack",
            "patch": patch,
            "reference_tests": _bounded_tests(reference_tests),
            "hidden_suite": hidden_suite,
        }
        _write_job(root, payload)
        guard = runtime / "vset_oracle_worker_guard.py"
        argv = [sys.executable, "-I", "-S", "-B", str(guard)]
        completed = _run_confined(argv, root, DEFAULT_TIMEOUT_S)
        return _completed_result(completed)


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)


__all__ = ["BOUNDARY_IDENTITY", "os_boundary_available", "run_oracle_isolated"]
