"""Shared types and strict validation primitives for Hyperagent web ingestion."""

from __future__ import annotations

import argparse
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypeGuard

from ._contract import bind_import_twin, load_strict_json

if __name__.startswith("pipelines."):
    from ..operator_paths import operator_path
else:
    from operator_paths import operator_path

WEB_ROW_PATH_ID = "hyperagent-web-deepseek-v4.1-flash-factory"
EXPECTED_MODEL_IDENTITY = "DeepSeek V4.1 Flash"
DEEPSEEK_FLASH_1017_REVISION = "08c8657f02291e11b6f6b63e0e16014f8e748518"
WEB_MANIFEST_LABEL = "web manifest"
PROVIDER_EVIDENCE_LABEL = "independent serving-provider evidence"
PROVIDER_CLAIM_KEYS = frozenset(
    {
        "serving_provider",
        "hyperagent_provider_evidence_sha256",
        "hyperagent_provider_evidence_source",
        "hyperagent_provider_evidence_captured_at",
    }
)


class HyperagentWebError(ValueError):
    """A Hyperagent website artifact or its provenance failed closed."""


@dataclass(frozen=True)
class WebArtifactPaths:
    """Downloaded website artifact locations used for one ingestion."""

    records_jsonl: Path
    manifest: Path
    provider_evidence: Path | None = None


@dataclass(frozen=True)
class LoadedWebArtifacts:
    """Validated artifact bytes and their parsed strict JSONL lines."""

    manifest: Mapping[str, Any]
    lines: list[str]
    paths: WebArtifactPaths
    artifact_sha256: str
    manifest_sha256: str


@dataclass(frozen=True)
class WebProvenance:
    """Validated batch provenance shared by every web-ingested record."""

    row: Mapping[str, Any]
    manifest: Mapping[str, Any]
    task_digest: str
    artifact_sha256: str
    manifest_sha256: str
    revision: str
    revision_status: str
    serving_provider: str | None
    provider_status: str
    provider_evidence_sha256: str | None
    provider_evidence_source: str | None
    provider_evidence_captured_at: str | None
    approval_reason: str


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise HyperagentWebError(message)


def _nonblank(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def _required_text(payload: Mapping[str, Any], key: str, where: str) -> str:
    value = payload.get(key)
    if not _nonblank(value):
        raise HyperagentWebError(f"{where} must record nonempty {key}")
    return value.strip()


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_confined(path: Path, argument: str, description: str) -> bytes:
    try:
        confined = operator_path(path, argument=argument)
    except argparse.ArgumentTypeError as exc:
        raise HyperagentWebError(str(exc)) from exc
    try:
        return confined.read_bytes()
    except OSError as exc:
        raise HyperagentWebError(f"{description} unreadable: {exc}") from exc


def _json_object(raw: bytes, description: str) -> dict[str, Any]:
    try:
        payload = load_strict_json(raw.decode("utf-8"))
    except ValueError as exc:
        raise HyperagentWebError(f"{description} invalid: {exc}") from exc
    if not isinstance(payload, dict):
        raise HyperagentWebError(f"{description} must be a JSON object")
    return payload


def _timestamp(value: object, where: str) -> str:
    if not _nonblank(value):
        raise HyperagentWebError(f"{where} must record a generation timestamp")
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
            raise ValueError("timestamp must be timezone-aware")
    except ValueError as exc:
        raise HyperagentWebError(f"{where} generation timestamp is not ISO-8601") from exc
    return text


def _lower_hex(value: object, length: int) -> TypeGuard[str]:
    if not isinstance(value, str):
        return False
    if len(value) != length:
        return False
    return all(char in "0123456789abcdef" for char in value)


def _digest(value: object, where: str) -> str:
    if not _lower_hex(value, 64):
        raise HyperagentWebError(f"{where} must record a lowercase SHA-256 digest")
    return value


def _git_revision(value: object, where: str) -> str:
    if not _lower_hex(value, 40):
        raise HyperagentWebError(f"{where} must record a lowercase git revision")
    return value


def _positive_int(value: object) -> TypeGuard[int]:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) and value > 0


bind_import_twin(__name__)
