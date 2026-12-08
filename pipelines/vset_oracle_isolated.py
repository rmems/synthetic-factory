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
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_isolated")
    from .code_repair import sandbox as os_sandbox
    from .vset_constants import ERR_ORACLE_EXECUTION_MISMATCH, VSetValidationError
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_isolated"
    )
    from code_repair import sandbox as os_sandbox
    from vset_constants import ERR_ORACLE_EXECUTION_MISMATCH, VSetValidationError

BOUNDARY_IDENTITY = os_sandbox.IDENTITY_BWRAP
MAX_STDOUT_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_S = 120.0

_CHILD_ENV = {
    "LC_ALL": "C.UTF-8",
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


def _copy_pack(pack_dir: Path, destination: Path) -> None:
    try:
        shutil.copytree(
            pack_dir,
            destination,
            ignore=lambda _directory, names: {
                name for name in names if name == "__pycache__" or name.endswith((".pyc", ".pyo"))
            },
        )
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


def _completed_result(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    if completed.returncode != 0:
        detail = _bounded_error(completed.stderr) or f"exit status {completed.returncode}"
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"isolated oracle worker failed: {detail}"
        )
    result = _parse_stdout(completed.stdout)
    if result.get("ok") is not True or not isinstance(result.get("execution"), dict):
        detail = _bounded_error(str(result.get("error", "missing execution report")))
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"isolated oracle execution failed: {detail}"
        )
    return result["execution"]


def _run_confined(argv: list[str], root: Path, timeout_s: float) -> subprocess.CompletedProcess[str]:
    isolation = _boundary()
    confined = isolation.confine(argv, root, dict(_CHILD_ENV))
    try:
        # The argv is a fixed interpreter/script list assembled here; no shell is enabled.
        return subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
            list(confined.argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout_s,
            check=False,
            pass_fds=confined.pass_fds,
        )
    except subprocess.TimeoutExpired as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, "isolated oracle timed out"
        ) from exc
    except OSError as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"cannot start isolated oracle: {exc}"
        ) from exc
    finally:
        confined.close()


def run_oracle_isolated(
    pack_dir: Path,
    *,
    patch: Mapping[str, Any] | None = None,
    reference_tests: Iterable[str] = ("tests/reference.py",),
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
        root = Path(tmp)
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
