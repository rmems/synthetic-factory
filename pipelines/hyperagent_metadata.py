"""Validate the shape of direct Hyperagent metadata offline."""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling
    from .tag_jsonutil import load_strict_json

    _assert_direct_sibling("hyperagent_metadata")
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "hyperagent_metadata"
    )
    from tag_jsonutil import load_strict_json

ROSTER_PATH = (
    Path(__file__).resolve().parents[1] / "config/model-channel/hyperagent-deepseek-roster.json"
)
CHANNEL = "hyperagent"
METADATA_SCHEMA = "hyperagent-artifact-metadata-v1"
POLICY_FIELDS = ("project_training_policy", "export_policy")
REQUIRED_DIGESTS = ("task_pack_sha256", "artifact_sha256", "manifest_sha256")
OPTIONAL_IDS = ("thread_id", "run_id")
EVIDENCE_FIELDS = frozenset(
    {
        "model_revision",
        "serving_route",
        "generation_rights",
        "distillation_rights",
        "redistribution_rights",
    }
)
METADATA_FIELDS = frozenset(
    {
        "schema",
        "channel",
        "model_identity",
        "record_model_identities",
        "generated_at",
        "evidence",
        *REQUIRED_DIGESTS,
        *OPTIONAL_IDS,
        *POLICY_FIELDS,
    }
)
TIMESTAMP_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _require_blocked(document: dict, name: str) -> None:
    for field in POLICY_FIELDS:
        if document.get(field) != "blocked":
            raise ValueError(f"{name} {field} must be blocked")


def _load_model_labels() -> frozenset[str]:
    roster = load_strict_json(ROSTER_PATH.read_text(encoding="utf-8"))
    if not isinstance(roster, dict) or roster.get("schema") != "hyperagent-deepseek-roster-v1":
        raise ValueError("roster must use the Hyperagent DeepSeek roster schema")
    if roster.get("channel") != CHANNEL:
        raise ValueError("roster channel must be hyperagent")
    _require_blocked(roster, "roster")
    models = roster.get("models")
    if not isinstance(models, dict) or not models:
        raise ValueError("roster models must be a nonempty object")
    return frozenset(models)


def _validate_models(payload: dict, allowed_labels: frozenset[str]) -> str:
    model = payload.get("model_identity")
    if not isinstance(model, str) or model not in allowed_labels:
        raise ValueError("model_identity must match an exact DeepSeek picker label")
    record_models = payload.get("record_model_identities")
    if not isinstance(record_models, list) or not record_models:
        raise ValueError("metadata must list at least one reported record model")
    if any(record_model != model for record_model in record_models):
        raise ValueError("record models must match the batch model exactly")
    return model


def _validate_timestamp(value: object) -> None:
    if not isinstance(value, str) or TIMESTAMP_PATTERN.fullmatch(value) is None:
        raise ValueError("generated_at must use YYYY-MM-DDTHH:MM:SS with Z or a UTC offset")
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("generated_at has an invalid calendar date or time") from exc


def _validate_digest(value: object, field: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")


def _validate_artifact_metadata(payload: dict) -> None:
    for field in REQUIRED_DIGESTS:
        _validate_digest(payload.get(field), field)
    for field in OPTIONAL_IDS:
        if field not in payload:
            continue
        value = payload[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be nonempty when supplied")
    _validate_timestamp(payload.get("generated_at"))


def _validate_evidence(evidence: object) -> None:
    if not isinstance(evidence, dict) or evidence.keys() - EVIDENCE_FIELDS:
        raise ValueError("evidence must contain only named model, route, or rights references")
    for field, digest in evidence.items():
        _validate_digest(digest, field)


def validate_metadata(payload: object) -> str:
    """Check descriptive metadata and return the exact recorded model label."""
    if not isinstance(payload, dict):
        raise TypeError("metadata must be a JSON object")
    if payload.get("schema") != METADATA_SCHEMA or payload.get("channel") != CHANNEL:
        raise ValueError("metadata must use the direct Hyperagent channel and schema")
    if payload.keys() - METADATA_FIELDS:
        raise ValueError("metadata contains unknown fields")
    _require_blocked(payload, "metadata")
    model = _validate_models(payload, _load_model_labels())
    _validate_artifact_metadata(payload)
    _validate_evidence(payload.get("evidence", {}))
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path)
    args = parser.parse_args()
    try:
        model = validate_metadata(load_strict_json(args.metadata.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Valid metadata for {model}. Training and export blocked.")


if __name__ == "__main__":
    main()
elif __package__:
    _expose_package_sibling(__name__)
