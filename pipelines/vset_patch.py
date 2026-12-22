"""Candidate-patch application for the VSET oracle worktree.

Split out of ``vset_oracle.py`` for file health. Patch paths are
untrusted record data: they must stay inside the worktree, must name a
real file, and must never overwrite a declared oracle test module.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_patch")
    from . import vset_constants as _constants
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_patch"
    )
    import vset_constants as _constants

ERR_PAYLOAD_INVALID = _constants.ERR_PAYLOAD_INVALID
VSetValidationError = _constants.VSetValidationError


def illegal_work_relative(relative: Any) -> bool:
    if not isinstance(relative, str) or not relative.strip():
        return True
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        return True
    return not candidate.parts and relative in {".", ""}


def in_candidate_source(relative: str) -> bool:
    """The root src tree belongs exclusively to candidate code."""
    return Path("src") in Path(relative).parents


def _illegal_patch_path(relative: Any) -> bool:
    if illegal_work_relative(relative):
        return True
    # Candidate patches may only rewrite application source. Suite trees,
    # pack metadata, and root-level modules are oracle-owned.
    return not in_candidate_source(relative)


def _patch_path_key(relative: str) -> str:
    return Path(relative).as_posix().lstrip("./")


def escapes_work(work: Path, dest: Path) -> bool:
    root = work.resolve()
    return dest != root and root not in dest.parents


def _resolve_patch_dest(work: Path, relative: str) -> Path:
    dest = (work / relative).resolve()
    if escapes_work(work, dest):
        raise VSetValidationError(
            ERR_PAYLOAD_INVALID, f"patch path escapes the worktree {relative!r}"
        )
    if dest == work.resolve() or dest.is_dir():
        raise VSetValidationError(
            ERR_PAYLOAD_INVALID, f"patch destination is a directory: {relative!r}"
        )
    return dest


def _check_patch_write(relative: Any, contents: Any, protected: frozenset[str]) -> None:
    if _illegal_patch_path(relative):
        raise VSetValidationError(ERR_PAYLOAD_INVALID, f"illegal patch path {relative!r}")
    if _patch_path_key(relative) in protected:
        raise VSetValidationError(
            ERR_PAYLOAD_INVALID,
            f"patch must not overwrite a declared oracle test: {relative!r}",
        )
    if not isinstance(contents, str):
        raise VSetValidationError(ERR_PAYLOAD_INVALID, f"patch file {relative} must be a string")


def _patch_files(patch: Any) -> Mapping[str, str]:
    if not isinstance(patch, Mapping):
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "patch must be an object")
    files = patch.get("files")
    if not isinstance(files, Mapping) or not files:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "patch.files must be a non-empty object")
    return files


def patch_writes(
    work: Path, patch: Any, *, protected: Iterable[str] = ()
) -> dict[Path, str]:
    """Resolve the complete write set before serialization or any file writes."""
    files = _patch_files(patch)
    protected_keys = frozenset(_patch_path_key(item) for item in protected)
    writes: dict[Path, str] = {}
    for relative, contents in files.items():
        _check_patch_write(relative, contents, protected_keys)
        dest = _resolve_patch_dest(work, relative)
        if dest in writes:
            raise VSetValidationError(ERR_PAYLOAD_INVALID, "duplicate patch destination")
        writes[dest] = contents
    return writes


def _write_source(dest: Path, contents: str) -> None:
    missing: list[Path] = []
    for parent in dest.parents:
        if parent.exists():
            break
        missing.append(parent)
    for directory in reversed(missing):
        directory.mkdir()
        directory.chmod(0o755)
    new_file = not dest.exists()
    dest.write_text(contents, encoding="utf-8")
    if new_file:
        dest.chmod(0o644)


def apply_patch(work: Path, patch: Any, *, protected: Iterable[str] = ()) -> None:
    for dest, contents in patch_writes(work, patch, protected=protected).items():
        try:
            _write_source(dest, contents)
        except OSError as exc:
            raise VSetValidationError(
                ERR_PAYLOAD_INVALID, f"cannot write patch file {dest.name!r}: {exc}"
            ) from exc


def _kind_patch(kind: Any, payload: Mapping[str, Any]) -> Any:
    if kind == "review_remediation_v1":
        return payload.get("revised_patch")
    if kind == "failure_recovery_v1":
        action = payload.get("recovery_action")
        return action.get("patch") if isinstance(action, Mapping) else None
    return payload.get("patch")


def record_patch(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    payload = record.get("payload")
    if not isinstance(payload, Mapping):
        return None
    patch = _kind_patch(record.get("record_kind"), payload)
    return patch if isinstance(patch, Mapping) else None


def pre_patches(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Earlier recorded states that must still fail the hidden suite.

    ``review_remediation_v1`` declares the reviewed ``initial_patch``;
    running the hidden suite against it proves the finding was real.
    """

    if record.get("record_kind") != "review_remediation_v1":
        return []
    payload = record.get("payload")
    if not isinstance(payload, Mapping):
        return []
    initial = payload.get("initial_patch")
    return [initial] if isinstance(initial, Mapping) else []


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)
