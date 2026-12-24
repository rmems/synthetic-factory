"""Validate the shape of direct Hyperagent metadata offline."""

from __future__ import annotations

import argparse
import re
from datetime import datetime
from pathlib import Path

from .tag_jsonutil import load_strict_json

ROSTER_PATH = (
    Path(__file__).resolve().parents[1] / "config/model-channel/hyperagent-deepseek-roster.json"
)
REQUIRED_DIGESTS = ("task_pack_sha256", "artifact_sha256", "manifest_sha256")
OPTIONAL_EVIDENCE = (
    "model_revision",
    "serving_route",
    "generation_rights",
    "distillation_rights",
    "redistribution_rights",
)


def _digest(value: object, field: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")


def validate_metadata(payload: object) -> str:
    """Check descriptive metadata and return the exact recorded model label."""
    roster = load_strict_json(ROSTER_PATH.read_text(encoding="utf-8"))
    channel = roster["channel"]
    if not isinstance(payload, dict):
        raise TypeError("metadata must be a JSON object")
    model = payload.get("model_identity")
    if (
        payload.get("schema") != "hyperagent-artifact-metadata-v1"
        or payload.get("channel") != channel
    ):
        raise ValueError("metadata must use the direct Hyperagent channel and schema")
    if not isinstance(model, str) or model not in roster["models"]:
        raise ValueError("model_identity must match an exact DeepSeek picker label")

    record_models = payload.get("record_model_identities")
    if not isinstance(record_models, list) or not record_models:
        raise ValueError("metadata must list at least one reported record model")
    if any(record_model != model for record_model in record_models):
        raise ValueError("record models must match the batch model exactly")

    for field in REQUIRED_DIGESTS:
        _digest(payload.get(field), field)
    generated_at = payload.get("generated_at")
    if (
        not isinstance(generated_at, str)
        or datetime.fromisoformat(generated_at).utcoffset() is None
    ):
        raise ValueError("generated_at must be an ISO 8601 timestamp with a UTC offset")
    for field in ("thread_id", "run_id"):
        value = payload.get(field)
        if field in payload and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{field} must be nonempty when supplied")

    evidence = payload.get("evidence", {})
    if not isinstance(evidence, dict) or evidence.keys() - set(OPTIONAL_EVIDENCE):
        raise ValueError("evidence must contain only named model, route, or rights references")
    for field, digest in evidence.items():
        _digest(digest, field)
    if (
        payload.get("project_training_policy") != roster["project_training_policy"]
        or payload.get("export_policy") != roster["export_policy"]
    ):
        raise ValueError("training and export must both be blocked")
    allowed_fields = {
        "schema",
        "channel",
        "model_identity",
        "record_model_identities",
        "generated_at",
        "thread_id",
        "run_id",
        "evidence",
        "project_training_policy",
        "export_policy",
        *REQUIRED_DIGESTS,
    }
    if payload.keys() - allowed_fields:
        raise ValueError("metadata contains unknown fields")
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
