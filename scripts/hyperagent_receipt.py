"""Check structured identity claims in the exact bytes of a review-only receipt."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from pathlib import Path

from pipelines.tag_jsonutil import canonical_json_equal
from scripts.hyperagent_inputs import json_lines, parse_document, read_snapshot, require_object

LINE_FORMATS = frozenset({".jsonl", ".ndjson"})
ROW_MODEL_FIELDS = frozenset({"model", "model_identity"})


def _objects(value: object) -> Iterator[dict]:
    """Visit nested declarations, leaving strings such as worksheet prompts opaque."""
    children: Iterable[object]
    if isinstance(value, dict):
        yield value
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return
    for child in children:
        yield from _objects(child)


def _expected_claims(metadata: dict) -> dict:
    model = metadata["model_identity"]
    return {
        "model": model,
        "model_identity": model,
        "model_label": model,
        "model_id": model,
        "response_model": model,
        "record_model_identities": metadata["record_model_identities"],
        "channel": metadata["channel"],
        "project_training_policy": metadata["project_training_policy"],
        "export_policy": metadata["export_policy"],
        "rights_status": "unresolved",
    }


def _bind_batch_ids(obj: dict, expected: dict) -> None:
    """When metadata omits an ID, the first declaration binds it for this receipt."""
    for name in obj.keys() & {"thread_id", "run_id"}:
        value = obj[name]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be nonempty")
        expected.setdefault(name, value)


def _check_direct_format(obj: dict, role: str) -> None:
    # The legacy importer binds prompt_task_sha256 to a canonical task.
    if obj.get("schema") in ("hyperagent-web-record-v1", "hyperagent-web-manifest-v1"):
        raise ValueError(f"{role} uses a legacy web schema that requires web ingestion")
    unsupported = obj.keys() & {"serving_provider", "generation_surface"}
    if unsupported:
        raise ValueError(
            f"{role} cannot assert {', '.join(sorted(unsupported))} in a direct receipt"
        )


def _check_object(obj: dict, expected: dict, role: str) -> None:
    _check_direct_format(obj, role)
    _bind_batch_ids(obj, expected)
    for field in sorted(obj.keys() & expected.keys()):
        if obj[field] != expected[field]:
            source = (
                "an earlier receipt declaration"
                if field in {"thread_id", "run_id"}
                else "the receipt metadata"
            )
            raise ValueError(f"{role} {field} conflicts with {source}")


def _check_claims(document: object, expected: dict, role: str) -> None:
    for obj in _objects(document):
        _check_object(obj, expected, role)


def _artifact_rows(document: dict | list, expected: dict) -> list:
    if isinstance(document, list):
        return document
    if "records" not in document:
        return [document]
    envelope = {key: value for key, value in document.items() if key != "records"}
    _check_claims(envelope, expected, "artifact")
    rows = document["records"]
    if not isinstance(rows, list):
        raise TypeError("artifact records must be an array")
    return rows


def _check_row_model(row: object, index: int) -> None:
    record = require_object(row, f"artifact row {index}")
    if ROW_MODEL_FIELDS.isdisjoint(record):
        raise ValueError(f"artifact row {index} requires model or model_identity")


def _check_artifact_rows(rows: Iterable[object], expected: dict) -> None:
    count = len(expected["record_model_identities"])
    seen = 0
    for index, row in enumerate(rows, start=1):
        if index > count:
            raise ValueError("artifact row count exceeds record_model_identities")
        _check_row_model(row, index)
        _check_claims(row, expected, f"artifact row {index}")
        seen = index
    if seen != count:
        raise ValueError("artifact row count differs from record_model_identities")


def _check_manifest_count(manifest: dict, count: int) -> None:
    for field in ("count", "record_count"):
        if not canonical_json_equal(manifest.get(field, count), count):
            raise ValueError(f"manifest {field} differs from record_model_identities")


def _check_manifest(document: object, metadata: dict) -> None:
    if not isinstance(document, dict):
        raise TypeError("manifest must be a single JSON object")
    count = len(metadata["record_model_identities"])
    _check_manifest_count(document, count)
    binding = require_object(document.get("records_artifact", {}), "records_artifact")
    _check_manifest_count(binding, count)
    if binding.get("sha256", metadata["artifact_sha256"]) != metadata["artifact_sha256"]:
        raise ValueError("manifest records_artifact.sha256 differs from artifact_sha256")


def _verified_bytes(path: Path, field: str, metadata: dict) -> bytes:
    raw = read_snapshot(path, field)
    if hashlib.sha256(raw).hexdigest() != metadata[field]:
        raise ValueError(f"{field} does not match the supplied file")
    return raw


def _check_task_pack(path: Path, raw: bytes, expected: dict) -> None:
    if path.suffix.lower() in LINE_FORMATS:
        for row in json_lines(raw):
            _check_claims(require_object(row, "task row"), expected, "task_pack")
        return
    _check_claims(parse_document(raw, path), expected, "task_pack")


def _check_artifact(path: Path, raw: bytes, expected: dict) -> None:
    if path.suffix.lower() in LINE_FORMATS:
        _check_artifact_rows(json_lines(raw), expected)
        return
    document = parse_document(raw, path)
    if document is not None:
        _check_artifact_rows(_artifact_rows(document, expected), expected)


def verify_receipt_files(paths: list[Path], metadata: dict) -> None:
    """Compare claims across one handoff using only this receipt's batch identities."""
    task, artifact, manifest = paths
    expected = _expected_claims(metadata)
    _bind_batch_ids(metadata, expected)
    _check_task_pack(task, _verified_bytes(task, "task_pack_sha256", metadata), expected)
    _check_artifact(artifact, _verified_bytes(artifact, "artifact_sha256", metadata), expected)
    raw = _verified_bytes(manifest, "manifest_sha256", metadata)
    if manifest.suffix.lower() in LINE_FORMATS:
        raise ValueError("manifest must be a single JSON object")
    document = parse_document(raw, manifest)
    _check_claims(document, expected, "manifest")
    _check_manifest(document, metadata)
