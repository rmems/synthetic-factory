"""Independently sealed model-channel source authority.

The snapshot loaded at import remains immutable for the process lifetime.
Caller-supplied JSON cannot authorize a new local or OpenRouter identity.
Pins live here rather than as model-specific literals in shared pipelines.
"""
from __future__ import annotations

import functools
import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._contract import bind_import_twin, freeze, load_strict_json

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "schemas/model-channel-source-policy-v1.json"
HISTORY_ROOT = ROOT / "schemas" / "model-channel-history"
# Independent trust anchor: update only with the reviewed catalog change.
POLICY_SHA256 = "9f09786a245a3998345f03c1c8f01d14728a90117ac4fd45b02fbd6b9abe479b"
HISTORICAL_POLICY_SHA256S = frozenset({
    "bc17bbeec8bfe3d26b777fa25b1d6d68bec9e03c68c4104aa816e2464c0fdc55",
})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
MODEL_CHANNEL_FIELDS = frozenset({
    "model_id",
    "model_revision",
    "generation_surface",
    "runtime_tag",
    "model_channel_policy_sha256",
})


class SourcePolicyError(ValueError):
    """A model-channel authority differs from the reviewed source policy."""


def load_policy(path: Path = POLICY_PATH) -> Mapping[str, Any]:
    """Read exact trusted bytes. Alternate paths have no independent authority."""
    return _load_sealed(path, POLICY_SHA256)


def _load_sealed(path: Path, expected_sha256: str) -> Mapping[str, Any]:
    try:
        raw = path.read_bytes()
        value = load_strict_json(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise SourcePolicyError(
            f"model-channel policy unreadable or invalid: {exc}"
        ) from exc
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise SourcePolicyError(
            "model-channel policy differs from independently reviewed bytes"
        )
    return freeze(value)


POLICY = load_policy()


@functools.lru_cache(maxsize=4)
def historical_policy(policy_sha256: str) -> Mapping[str, Any]:
    """Load one explicitly preserved historical policy by its exact digest."""

    if policy_sha256 == POLICY_SHA256:
        return POLICY
    if not _SHA256.fullmatch(policy_sha256):
        raise SourcePolicyError("model-channel policy digest is invalid")
    if policy_sha256 not in HISTORICAL_POLICY_SHA256S:
        raise SourcePolicyError("unreviewed historical model-channel policy")
    path = HISTORY_ROOT / policy_sha256 / POLICY_PATH.name
    return _load_sealed(path, policy_sha256)


def _catalog_rows(policy: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    rows = policy.get("rows")
    if not isinstance(rows, tuple) or not rows:
        raise SourcePolicyError("model-channel policy must declare reviewed rows")
    return rows


def _public_row(row: Mapping[str, Any], policy_sha256: str) -> dict[str, Any]:
    result = dict(row)
    result.update(
        source_type="model_channel", payload_factory=row["path_id"],
        model_channel_policy_sha256=policy_sha256,
        source_license_evidence=dict(row["source_license_evidence"]),
        record_kinds=list(row["record_kinds"]),
        allowed_curation_lanes=list(row["allowed_curation_lanes"]),
        provenance_contract_by_kind=dict(row["provenance_contract_by_kind"]),
    )
    return result


def reviewed_row(path_id: str, policy_sha256: str = POLICY_SHA256) -> dict[str, Any]:
    """Fresh registry representation of one sealed, approved model-channel route."""
    policy = historical_policy(policy_sha256)
    for row in _catalog_rows(policy):
        if row["path_id"] == path_id:
            return _public_row(row, policy_sha256)
    raise SourcePolicyError(f"unknown reviewed model-channel path_id: {path_id}")


def reviewed_rows() -> tuple[dict[str, Any], ...]:
    """Fresh registry representations of every sealed current model-channel route."""
    return tuple(reviewed_row(row["path_id"]) for row in _catalog_rows(POLICY))


def validate_registry_row(raw: Any, *, allow_historical: bool = False) -> None:
    """Only the exact reviewed discriminated row grants model-channel authority."""
    if not isinstance(raw, Mapping):
        raise SourcePolicyError("model-channel registry row must be an object")
    _require_row_shape(raw)
    path_id = _row_path_id(raw)
    _require_current_digest(raw, allow_historical)
    _require_reviewed_row(raw, path_id)


def _require_row_shape(raw: Mapping[str, Any]) -> None:
    if raw.get("identity_authoritative") is not True:
        raise SourcePolicyError("model-channel registry row must be identity-authoritative")


def _require_current_digest(raw: Mapping[str, Any], allow_historical: bool) -> None:
    if raw.get("model_channel_policy_sha256") != POLICY_SHA256 and not allow_historical:
        raise SourcePolicyError("live model-channel registry requires the current sealed policy")


def _row_path_id(raw: Mapping[str, Any]) -> str:
    path_id = raw.get("path_id")
    if not isinstance(path_id, str) or not path_id:
        raise SourcePolicyError("model-channel registry row must name a path_id")
    return path_id


def _require_reviewed_row(raw: Mapping, path_id: str) -> None:
    policy_sha256 = raw.get("model_channel_policy_sha256")
    if not isinstance(policy_sha256, str):
        raise SourcePolicyError("model-channel registry row must name its policy digest")
    if dict(raw) != reviewed_row(path_id, policy_sha256):
        raise SourcePolicyError(
            "model-channel registry row drifts from independently sealed policy"
        )


def claims_model_channel_route(raw: Any) -> bool:
    """Identify fields forbidden on hosted rows, including older registry schemas."""
    if not isinstance(raw, Mapping):
        return False
    if raw.get("source_type") == "model_channel":
        return True
    return bool(MODEL_CHANNEL_FIELDS.intersection(raw))


bind_import_twin(__name__)
