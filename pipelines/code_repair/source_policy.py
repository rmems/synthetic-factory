"""Independently sealed procedural source authority; no hosted policy vocabulary.

Catalog rebuilds update the reviewed JSON pins and POLICY_SHA256 below in the
same review. Caller-supplied JSON cannot authorize a new source or generator.
The snapshot loaded at import remains immutable for the process lifetime.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ._contract import bind_import_twin, load_strict_json

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "schemas/procedural-source-policy-v1.json"
# Replay of pinned parity registries must survive a future live policy rotation.
HISTORICAL_SHA256 = "c517874c7fe74bbaaefd13f938be162fac328c9704e378a937f1c080eb8b6cd4"
HISTORICAL_PATH = ROOT / "schemas/parity-history/code-repair" / f"{HISTORICAL_SHA256}.json"
# Independent trust anchor: update only with the reviewed catalog/policy change.
POLICY_SHA256 = "c517874c7fe74bbaaefd13f938be162fac328c9704e378a937f1c080eb8b6cd4"
PROCEDURAL_FIELDS = frozenset({
    "source_type", "generator_ownership", "generation_method", "source_license_evidence",
    "procedural_policy_sha256", "catalog_id", "catalog_sha256", "programs_sha256",
})
# Must match catalog_build.SELECTOR_VERSION: the reviewed pin's selector, not a new one.
REVIEWED_SELECTOR = "selector-v1"


class SourcePolicyError(ValueError):
    """A procedural authority differs from the reviewed source policy."""


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


# Shared JSON authority freezing; retain the original private entry point.
freeze_json = _freeze


def load_policy(path: Path = POLICY_PATH) -> Mapping[str, Any]:
    """Read exact trusted bytes; alternate paths have no independent authority."""
    return _load_sealed(path, POLICY_SHA256)


def _load_sealed(path: Path, digest: str) -> Mapping[str, Any]:
    try:
        raw = path.read_bytes()
        value = load_strict_json(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise SourcePolicyError(f"procedural policy unreadable or invalid: {exc}") from exc
    if hashlib.sha256(raw).hexdigest() != digest:
        raise SourcePolicyError("procedural policy differs from independently reviewed bytes")
    return _freeze(value)


POLICY = load_policy()


def reviewed_row() -> dict[str, Any]:
    """Fresh registry representation of the sealed, single approved route."""
    return _policy_row(POLICY, POLICY_SHA256)


def _policy_row(policy: Mapping[str, Any], digest: str) -> dict[str, Any]:
    result = {key: policy[key] for key in (
        "path_id", "generator", "generator_version", "generator_ownership", "generation_method",
        "catalog_id", "catalog_sha256", "programs_sha256", "intended_use",
        "project_training_policy", "publication_target",
    )}
    result.update(
        source_type="procedural", payload_factory=policy["path_id"],
        source_license_evidence=dict(policy["source_license_evidence"]),
        procedural_policy_sha256=digest, record_kinds=["code_repair"],
        identity_authoritative=True, training_ready_policy="fresh_code_repair_gate",
        allowed_curation_lanes=["curate_identity"],
        provenance_contract_by_kind={"code_repair": "preserve_oracle_envelope"},
    )
    return result


def historical_policy() -> Mapping[str, Any]:
    return _load_sealed(HISTORICAL_PATH, HISTORICAL_SHA256)


def historical_row(policy: Mapping[str, Any]) -> dict[str, Any]:
    return _policy_row(policy, HISTORICAL_SHA256)


def registry_policy_id(raw: Mapping[str, Any], *, allow_historical: bool = False) -> str:
    """Use the archived authority only for a registry already verified by digest."""
    if not allow_historical:
        validate_registry_row(raw)
        return POLICY["policy_id"]
    policy = historical_policy()
    expected = historical_row(policy)
    if raw.get("identity_authoritative") is not True or dict(raw) != expected:
        raise SourcePolicyError("code-repair row differs from archived policy")
    return policy["policy_id"]


def validate_registry_row(raw: Any) -> None:
    """Only the exact reviewed discriminated row grants procedural authority."""
    if not isinstance(raw, Mapping):
        raise SourcePolicyError("procedural registry row must be an object")
    if raw.get("identity_authoritative") is not True:
        raise SourcePolicyError("procedural registry row must be identity-authoritative")
    if dict(raw) != reviewed_row():
        raise SourcePolicyError("procedural registry row drifts from independently sealed policy")


def claims_procedural_route(raw: Any) -> bool:
    """Identify fields forbidden on hosted rows, including older registry schemas."""
    if not isinstance(raw, Mapping):
        return False
    if raw.get("source_type") == "model_channel":
        return False
    if (PROCEDURAL_FIELDS - {"source_type"}).intersection(raw):
        return True
    kinds = raw.get("record_kinds")
    return isinstance(kinds, list) and "code_repair" in kinds


bind_import_twin(__name__)
