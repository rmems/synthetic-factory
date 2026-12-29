"""Check structured identity claims in the exact bytes of a review-only receipt."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
from codecs import BOM_UTF8
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import BinaryIO

from pipelines.operator_paths import operator_path
from pipelines.tag_jsonutil import canonical_json_equal, load_strict_json

MAX_RECEIPT_FILE_BYTES = 8 * 1024 * 1024
ROW_MODEL_FIELDS = frozenset({"model", "model_identity"})


def _read_bounded(source: BinaryIO, field: str) -> bytes:
    raw = source.read(MAX_RECEIPT_FILE_BYTES + 1)
    if len(raw) > MAX_RECEIPT_FILE_BYTES:
        raise ValueError(f"{field} exceeds the receipt size limit")
    return raw


def _check_opened_file(before: os.stat_result, opened: os.stat_result, field: str) -> None:
    if not stat.S_ISREG(opened.st_mode):
        raise ValueError(f"{field} requires a regular file")
    if not os.path.samestat(before, opened):
        raise ValueError(f"{field} changed while opening")


def read_snapshot(path: Path, field: str) -> bytes:
    """Bind the original input to the confined file descriptor before reading."""
    confined = operator_path(path, argument=field)
    # Check the supplied path too. Normalization can erase a missing parent before '..'.
    before = path.lstat()
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(confined, flags | getattr(os, "O_BINARY", 0))
    try:
        _check_opened_file(before, os.fstat(descriptor), field)
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            return _read_bounded(source, field)
    finally:
        os.close(descriptor)


def _decode_json(raw: bytes) -> object:
    return load_strict_json(raw.decode("utf-8"))


def _require_object(value: object, name: str) -> dict:
    if isinstance(value, dict):
        return value
    raise TypeError(f"{name} must be an object")


def _json_container(raw: bytes) -> dict | list:
    value = _decode_json(raw)
    if isinstance(value, list):
        return value
    return _require_object(value, "receipt JSON")


def _check_plain_text(text: bytes) -> None:
    if re.search(rb"(?m)^[ \t]*[\[{]", text):
        raise ValueError("mixed worksheet text and structured records")


def _inferred_document(raw: bytes) -> dict | list | None:
    text = raw.removeprefix(BOM_UTF8).lstrip()
    if not text.startswith((b"{", b"[")):
        _check_plain_text(text)
        return None
    try:
        return _json_container(raw)
    except json.JSONDecodeError:
        # A bracketed title on its own line can introduce a plain-text worksheet.
        heading, _, body = text.partition(b"\n")
        if re.fullmatch(r'\[[^\W\d_][^\[\]{}"]*\]', heading.decode("utf-8").rstrip()):
            _check_plain_text(body)
            return None
        raise


def _document(raw: bytes, path: Path) -> dict | list | None:
    if path.suffix.lower() == ".json":
        return _json_container(raw)
    return _inferred_document(raw)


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


def _check_object(obj: dict, expected: dict, role: str) -> None:
    for field, value in expected.items():
        if obj.get(field, value) != value:
            raise ValueError(f"{role} {field} conflicts with the receipt metadata")
    unsupported = obj.keys() & {"serving_provider", "generation_surface"}
    if unsupported:
        raise ValueError(
            f"{role} cannot assert {', '.join(sorted(unsupported))} in a direct receipt"
        )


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
    record = _require_object(row, f"artifact row {index}")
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
    binding = _require_object(document.get("records_artifact", {}), "records_artifact")
    _check_manifest_count(binding, count)
    if binding.get("sha256", metadata["artifact_sha256"]) != metadata["artifact_sha256"]:
        raise ValueError("manifest records_artifact.sha256 differs from artifact_sha256")


def _check_lines(raw: bytes, role: str, expected: dict) -> None:
    if role == "manifest":
        raise ValueError("manifest must be a single JSON object")
    rows = (_decode_json(line) for line in io.BytesIO(raw))
    if role == "artifact":
        _check_artifact_rows(rows, expected)
    else:
        for row in rows:
            _check_claims(row, expected, role)


def verify_receipt_file(path: Path, field: str, metadata: dict) -> None:
    """Compare one original file with already validated metadata without granting rights."""
    raw = read_snapshot(path, field)
    if hashlib.sha256(raw).hexdigest() != metadata[field]:
        raise ValueError(f"{field} does not match the supplied file")
    role = field.removesuffix("_sha256")
    expected = _expected_claims(metadata)
    if path.suffix.lower() in {".jsonl", ".ndjson"}:
        _check_lines(raw, role, expected)
        return
    document = _document(raw, path)
    if role == "artifact" and document is not None:
        _check_artifact_rows(_artifact_rows(document, expected), expected)
        return
    _check_claims(document, expected, role)
    if role == "manifest":
        _check_manifest(document, metadata)
