"""Check structured identity claims in the exact bytes of a review-only receipt."""

from __future__ import annotations

import hashlib
import os
import stat
from codecs import BOM_UTF8
from collections.abc import Iterator
from pathlib import Path

from pipelines.tag_jsonutil import canonical_json_equal, load_strict_json

MAX_RECEIPT_FILE_BYTES = 8 * 1024 * 1024
ROW_MODEL_FIELDS = frozenset({"model", "model_identity"})


def _open_nonblocking(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))


def _read_snapshot(path: Path, field: str) -> bytes:
    with open(path, "rb", opener=_open_nonblocking) as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError(f"{field} requires a regular file")
        raw = source.read(MAX_RECEIPT_FILE_BYTES + 1)
    if len(raw) > MAX_RECEIPT_FILE_BYTES:
        raise ValueError(f"{field} exceeds the receipt size limit")
    return raw


def _decode_json(raw: bytes) -> object:
    return load_strict_json(raw.decode("utf-8"))


def _require_object(value: object, name: str) -> dict:
    if isinstance(value, dict):
        return value
    raise TypeError(f"{name} must be an object")


def _document(raw: bytes, path: Path) -> dict | list | None:
    suffix = path.suffix.lower()
    if suffix in {".jsonl", ".ndjson"}:
        lines = raw.removesuffix(b"\n").split(b"\n")
        return [_decode_json(line) for line in lines]
    # A JSON object or array still carries claims when saved as a text file.
    if suffix == ".json" or raw.removeprefix(BOM_UTF8).lstrip().startswith((b"{", b"[")):
        value = _decode_json(raw)
        if isinstance(value, list):
            return value
        return _require_object(value, "receipt JSON")
    return None


def _objects(value: object) -> Iterator[dict]:
    """Visit nested declarations, leaving strings such as worksheet prompts opaque."""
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
        "generation_surface": metadata["channel"],
        "project_training_policy": metadata["project_training_policy"],
        "export_policy": metadata["export_policy"],
        "rights_status": "unresolved",
    }


def _check_object(obj: dict, expected: dict, role: str) -> None:
    for field, value in expected.items():
        if obj.get(field, value) != value:
            raise ValueError(f"{role} {field} conflicts with the receipt metadata")
    if "serving_provider" in obj:
        raise ValueError(f"{role} cannot establish a serving_provider")


def _artifact_rows(document: dict | list) -> list:
    if isinstance(document, list):
        return document
    rows = document.get("records", [document])
    if not isinstance(rows, list):
        raise TypeError("artifact records must be an array")
    return rows


def _check_row_model(row: object, index: int) -> None:
    record = _require_object(row, f"artifact row {index}")
    if ROW_MODEL_FIELDS.isdisjoint(record):
        raise ValueError(f"artifact row {index} requires model or model_identity")


def _check_artifact_rows(document: dict | list, count: int) -> None:
    rows = _artifact_rows(document)
    if len(rows) != count:
        raise ValueError("artifact row count differs from record_model_identities")
    for index, row in enumerate(rows, start=1):
        _check_row_model(row, index)


def _check_manifest_count(document: dict | list, count: int) -> None:
    manifest = _require_object(document, "manifest")
    for field in ("count", "record_count"):
        if not canonical_json_equal(manifest.get(field, count), count):
            raise ValueError(f"manifest {field} differs from record_model_identities")


def _check_record_count(document: dict | list, role: str, count: int) -> None:
    if role == "artifact":
        _check_artifact_rows(document, count)
    elif role == "manifest":
        _check_manifest_count(document, count)


def verify_receipt_file(path: Path, field: str, metadata: dict) -> None:
    """Compare one original file with already validated metadata without granting rights."""
    raw = _read_snapshot(path, field)
    if hashlib.sha256(raw).hexdigest() != metadata[field]:
        raise ValueError(f"{field} does not match the supplied file")
    document = _document(raw, path)
    if document is None:
        return
    role = field.removesuffix("_sha256")
    expected = _expected_claims(metadata)
    for obj in _objects(document):
        _check_object(obj, expected, role)
    _check_record_count(document, role, len(metadata["record_model_identities"]))
