"""Validate the shape of direct Hyperagent metadata offline."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path

from pipelines.tag_jsonutil import load_strict_json

ROSTER_PATH = (
    Path(__file__).resolve().parents[1] / "config/model-channel/hyperagent-deepseek-roster.json"
)
CHANNEL = "hyperagent"
METADATA_SCHEMA = "hyperagent-artifact-metadata-v1"
BLOCKED_POLICIES = {"project_training_policy": "blocked", "export_policy": "blocked"}
REQUIRED_DIGESTS = ("task_pack_sha256", "artifact_sha256", "manifest_sha256")
OPTIONAL_IDS = frozenset({"thread_id", "run_id"})
ROSTER_STATUSES = ("unmapped", "scope_review_required")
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
        *BLOCKED_POLICIES,
    }
)
TIMESTAMP_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _require_type[T](value: object, expected: type[T], field: str) -> T:
    if not isinstance(value, expected):
        raise TypeError(f"{field} must be of type {expected.__name__}")
    return value


def _require_nonblank(value: object, field: str) -> None:
    if not _require_type(value, str, field).strip():
        raise ValueError(f"{field} must be nonempty")


def _require_fields(document: dict, expected: dict[str, str], name: str) -> None:
    for field, value in expected.items():
        if document.get(field) != value:
            raise ValueError(f"{name} {field} must be {value}")


def _load_model_labels() -> frozenset[str]:
    roster = _require_type(
        load_strict_json(ROSTER_PATH.read_text(encoding="utf-8")), dict, "roster"
    )
    _require_fields(
        roster,
        {"schema": "hyperagent-deepseek-roster-v1", "channel": CHANNEL, **BLOCKED_POLICIES},
        "roster",
    )
    models = _require_type(roster.get("models"), dict, "roster models")
    if not models:
        raise ValueError("roster models must be nonempty")
    for label, status in models.items():
        _require_nonblank(label, "roster model label")
        if status not in ROSTER_STATUSES:
            raise ValueError(f"roster model {label!r} has an invalid status")
    return frozenset(models)


def _validate_models(payload: dict, allowed_labels: frozenset[str]) -> str:
    model = _require_type(payload.get("model_identity"), str, "model_identity")
    if model not in allowed_labels:
        raise ValueError("model_identity must match an exact Hyperagent picker label")
    record_models = _require_type(
        payload.get("record_model_identities"), list, "record_model_identities"
    )
    if set(record_models) != {model}:
        raise ValueError("metadata must report the exact batch model on at least one record")
    return model


def _validate_timestamp(value: object) -> None:
    timestamp = _require_type(value, str, "generated_at")
    if TIMESTAMP_PATTERN.fullmatch(timestamp) is None:
        raise ValueError("generated_at must use YYYY-MM-DDTHH:MM:SS with Z or a UTC offset")
    try:
        datetime.fromisoformat(timestamp)
    except ValueError as exc:
        raise ValueError("generated_at has an invalid calendar date or time") from exc


def _validate_digest(value: object, field: str) -> None:
    digest = _require_type(value, str, field)
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")


def _validate_artifact_metadata(payload: dict) -> None:
    for field in REQUIRED_DIGESTS:
        _validate_digest(payload.get(field), field)
    for field in payload.keys() & OPTIONAL_IDS:
        _require_nonblank(payload[field], field)
    _validate_timestamp(payload.get("generated_at"))


def _validate_evidence(value: object) -> None:
    evidence = _require_type(value, dict, "evidence")
    if evidence.keys() - EVIDENCE_FIELDS:
        raise ValueError("evidence must contain only named model, route, or rights references")
    for field, digest in evidence.items():
        _validate_digest(digest, field)


def validate_metadata(document: object) -> str:
    """Check descriptive metadata and return the exact recorded model label."""
    payload = _require_type(document, dict, "metadata")
    if payload.keys() - METADATA_FIELDS:
        raise ValueError("metadata contains unknown fields")
    _require_fields(
        payload, {"schema": METADATA_SCHEMA, "channel": CHANNEL, **BLOCKED_POLICIES}, "metadata"
    )
    model = _validate_models(payload, _load_model_labels())
    _validate_artifact_metadata(payload)
    _validate_evidence(payload.get("evidence", {}))
    return model


def _open_nonblocking(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))


def _receipt_report(metadata: dict, paths: list[Path]) -> dict:
    """Bind validated metadata to the supplied bytes for review."""
    for field, path in zip(REQUIRED_DIGESTS, paths, strict=True):
        with open(path, "rb", opener=_open_nonblocking) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError(f"{field} requires a regular file")
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        if actual != metadata[field]:
            raise ValueError(f"{field} does not match the supplied file")
    return {
        "channel": CHANNEL,
        "model_identity": metadata["model_identity"],
        "task_pack_sha256": metadata["task_pack_sha256"],
        "artifact_sha256": metadata["artifact_sha256"],
        "manifest_sha256": metadata["manifest_sha256"],
        "status": "review_only",
        "rights_status": "unresolved",
        "eligible": 0,
        "admitted": 0,
        "exported": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path)
    parser.add_argument(
        "--receipt",
        nargs=3,
        type=Path,
        metavar=("TASK_PACK", "ARTIFACT", "MANIFEST"),
        help="verify the three original files against the metadata digests",
    )
    args = parser.parse_args()
    try:
        metadata = load_strict_json(args.metadata.read_text(encoding="utf-8"))
        model = validate_metadata(metadata)
        if args.receipt:
            print(json.dumps(_receipt_report(metadata, args.receipt)))
            return
    except (OSError, RecursionError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Valid metadata for {model}. Training and export blocked.")


if __name__ == "__main__":
    main()
