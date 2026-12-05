"""Native Hyperagent website artifact ingestion.

The website lane is separate from the MCP thread lane. Website artifacts are
research candidates unless independently captured evidence resolves the model
revision and serving provider; unresolved provenance remains training-blocked.
"""
from __future__ import annotations

import argparse
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypeGuard

from . import hyperagent
from ._contract import bind_import_twin, check_episode, load_strict_json
from .candidate import _contains_self_certify, strip_untrainable
from .generate import GenerateError, task_sha256

if __name__.startswith("pipelines."):
    from ..operator_paths import operator_path
    from ..strict_jsonl import strict_lf_jsonl_lines
else:
    from operator_paths import operator_path
    from strict_jsonl import strict_lf_jsonl_lines


class HyperagentWebError(ValueError):
    """A Hyperagent website artifact or its provenance failed closed."""


WEB_ROW_PATH_ID = "hyperagent-web-deepseek-v4.1-flash-factory"
EXPECTED_MODEL_IDENTITY = "DeepSeek V4.1 Flash"
DEEPSEEK_FLASH_1017_REVISION = "08c8657f02291e11b6f6b63e0e16014f8e748518"
WEB_MANIFEST_LABEL = "web manifest"
PROVIDER_EVIDENCE_LABEL = "independent serving-provider evidence"
PROVIDER_CLAIM_KEYS = frozenset({
    "serving_provider",
    "hyperagent_provider_evidence_sha256",
    "hyperagent_provider_evidence_source",
    "hyperagent_provider_evidence_captured_at",
})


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


def artifact_record_count(path: Path) -> int:
    """Count nonblank physical records in a confined JSONL artifact."""
    try:
        raw = _read_confined(path, "--records-jsonl", "Hyperagent web records JSONL")
    except HyperagentWebError:
        return 0
    return sum(1 for line in raw.splitlines() if line.strip())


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


def _validate_row(row: Mapping[str, Any]) -> None:
    _require(
        row.get("path_id") == WEB_ROW_PATH_ID,
        "web ingestion requires the sealed hyperagent_web row",
    )
    _require(
        row.get("generation_surface") == "hyperagent_web",
        "sealed row is not the hyperagent_web surface",
    )
    _require(
        row.get("generation_method") == "hyperagent_web_artifact",
        "sealed row is not web-artifact ingestion",
    )
    _require(
        row.get("project_training_policy") == "blocked",
        "hyperagent_web provenance must remain training-blocked",
    )
    _require(
        row.get("intended_use") == "research_only",
        "hyperagent_web provenance must remain research-only",
    )


def _validate_approval_review(approval: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    evidence = row["source_license_evidence"]
    expected = evidence.get("hyperagent_mcp_approval_sha256")
    actual = approval.get("sha256")
    _require(
        isinstance(expected, str) and actual == expected,
        "Hyperagent web scope review must use the pinned MCP approval artifact",
    )
    transport = approval.get("channel_transport")
    if transport == "hyperagent_web":
        return (
            "approval artifact names hyperagent_web but the sealed row remains "
            "unresolved pending independent review"
        )
    return "pinned Hyperagent approval is bound to hyperagent_mcp_thread, not hyperagent_web"


def _positive_int(value: object) -> TypeGuard[int]:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) and value > 0


def _validate_manifest(manifest: Mapping[str, Any], task_digest: str) -> None:
    _require(
        manifest.get("schema") == "hyperagent-web-manifest-v1",
        "unknown Hyperagent web manifest schema",
    )
    model = _required_text(manifest, "model_identity", WEB_MANIFEST_LABEL)
    _require(model == EXPECTED_MODEL_IDENTITY, "Hyperagent web artifact used a model fallback")
    _required_text(manifest, "thread_id", WEB_MANIFEST_LABEL)
    _timestamp(manifest.get("generated_at"), WEB_MANIFEST_LABEL)
    _require(
        manifest.get("prompt_task_sha256") == task_digest,
        "Hyperagent web manifest task provenance does not match the original task",
    )
    artifact = manifest.get("records_artifact")
    if not isinstance(artifact, Mapping):
        raise HyperagentWebError("web manifest must describe records_artifact")
    _required_text(artifact, "filename", "web manifest records_artifact")
    _digest(artifact.get("sha256"), "web manifest records_artifact")
    count = artifact.get("record_count")
    if not _positive_int(count):
        raise HyperagentWebError(
            "web manifest records_artifact.record_count must be a positive integer"
        )


def _records_artifact(manifest: Mapping[str, Any]) -> Mapping[str, Any]:
    artifact = manifest.get("records_artifact")
    if not isinstance(artifact, Mapping):
        raise HyperagentWebError("web manifest must describe records_artifact")
    return artifact


def _validate_envelope(
    envelope: Any,
    *,
    line: int,
    manifest: Mapping[str, Any],
    task_digest: str,
) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise HyperagentWebError(f"web records line {line} must be a JSON object")
    where = f"web records line {line}"
    _require(envelope.get("schema") == "hyperagent-web-record-v1", f"{where} has an unknown schema")
    _require(
        envelope.get("thread_id") == manifest["thread_id"],
        f"{where} thread identity does not match the manifest",
    )
    model = _required_text(envelope, "model_identity", where)
    _require(
        model == EXPECTED_MODEL_IDENTITY,
        f"{where} is a model fallback or mixed-model trajectory",
    )
    _require(
        envelope.get("prompt_task_sha256") == task_digest,
        f"{where} task provenance does not match the original task",
    )
    _timestamp(envelope.get("generated_at"), where)
    record = envelope.get("record")
    if not isinstance(record, dict):
        raise HyperagentWebError(f"{where} record must be a JSON object")
    return envelope


def _candidate(envelope: Mapping[str, Any], line: int) -> dict[str, Any]:
    record = envelope["record"]
    if _contains_self_certify(record):
        raise GenerateError(f"web records line {line} attempts oracle self-certification")
    candidate = strip_untrainable(dict(record))
    errors = check_episode(
        candidate,
        "candidate episode",
        forbid_hidden_thought=True,
        enforce_terminal_outcome=True,
    )
    if errors:
        raise GenerateError("; ".join(errors))
    return candidate


def _load_provider_evidence(path: Path | None) -> tuple[dict[str, Any], str] | None:
    if path is None:
        return None
    raw = _read_confined(path, "--provider-evidence", PROVIDER_EVIDENCE_LABEL)
    evidence = _json_object(raw, PROVIDER_EVIDENCE_LABEL)
    _require(
        evidence.get("schema") == "hyperagent-web-provider-evidence-v1",
        "unknown independent serving-provider evidence schema",
    )
    _required_text(evidence, "provider", PROVIDER_EVIDENCE_LABEL)
    _required_text(evidence, "source", PROVIDER_EVIDENCE_LABEL)
    _timestamp(evidence.get("captured_at"), PROVIDER_EVIDENCE_LABEL)
    _require(
        evidence.get("model_identity") == EXPECTED_MODEL_IDENTITY,
        "independent serving-provider evidence does not name the website model",
    )
    revision = evidence.get("model_revision")
    if revision is not None:
        _git_revision(revision, "independent serving-provider evidence model_revision")
    return evidence, _sha256_bytes(raw)


def _validate_evidence_binding(
    evidence: Mapping[str, Any],
    loaded: LoadedWebArtifacts,
) -> None:
    artifact_digest = evidence.get("records_artifact_sha256")
    if artifact_digest is not None:
        _digest(artifact_digest, "independent serving-provider evidence records_artifact_sha256")
        _require(
            artifact_digest == loaded.artifact_sha256,
            "independent serving-provider evidence is not bound to the records artifact",
        )
    thread_id = evidence.get("thread_id")
    if thread_id is not None:
        _require(
            thread_id == loaded.manifest["thread_id"],
            "independent serving-provider evidence is not bound to the web thread",
        )
    _require(
        artifact_digest is not None or thread_id is not None,
        "independent serving-provider evidence must bind the exact thread or records artifact",
    )


def _revision_status(evidence: Mapping[str, Any] | None) -> tuple[str, str]:
    if evidence is None or evidence.get("model_revision") is None:
        return "unresolved", "unresolved"
    revision = evidence["model_revision"]
    _require(
        revision == DEEPSEEK_FLASH_1017_REVISION,
        "independent model revision evidence does not match the pinned 1017 checkpoint",
    )
    return revision, "independently_verified"


def _provider_status(evidence: Mapping[str, Any] | None) -> tuple[str | None, str]:
    if evidence is None:
        return None, "unresolved"
    return str(evidence["provider"]), "independently_evidenced"


def _provenance_meta(envelope: Mapping[str, Any], provenance: WebProvenance) -> dict[str, Any]:
    row = provenance.row
    manifest = provenance.manifest
    return {
        "factory": row["path_id"],
        "generator": row["generator"],
        "generator_version": row["generator_version"],
        "provider": row["provider"],
        "channel": row["channel"],
        "model_id": row["model_id"],
        "model_revision": provenance.revision,
        "model_revision_status": provenance.revision_status,
        "generation_surface": "hyperagent_web",
        "runtime_tag": row["runtime_tag"],
        "prompt_task_sha256": provenance.task_digest,
        "generated_at": envelope["generated_at"].strip(),
        "candidate_only": True,
        "training_admission": "blocked_unresolved_provenance",
        "hyperagent_thread_id": manifest["thread_id"].strip(),
        "hyperagent_model_identity_reported": envelope["model_identity"].strip(),
        "hyperagent_records_artifact_filename": str(manifest["records_artifact"]["filename"]),
        "hyperagent_records_artifact_sha256": provenance.artifact_sha256,
        "hyperagent_manifest_sha256": provenance.manifest_sha256,
        "hyperagent_serving_provider_status": provenance.provider_status,
        "hyperagent_web_approval_status": "unresolved",
        "hyperagent_web_approval_reason": provenance.approval_reason,
    }


def _evidence_meta(provenance: WebProvenance) -> dict[str, Any]:
    if provenance.provider_evidence_sha256 is None:
        return {}
    return {
        "hyperagent_provider_evidence_sha256": provenance.provider_evidence_sha256,
        "hyperagent_provider_evidence_source": provenance.provider_evidence_source,
        "hyperagent_provider_evidence_captured_at": provenance.provider_evidence_captured_at,
    }


def _attach_meta(
    candidate: dict[str, Any],
    envelope: Mapping[str, Any],
    provenance: WebProvenance,
) -> dict[str, Any]:
    result = dict(candidate)
    meta = result.get("meta")
    if meta is not None and not isinstance(meta, dict):
        raise HyperagentWebError("candidate episode meta must be an object when present")
    merged = {
        key: value
        for key, value in dict(meta or {}).items()
        if key not in PROVIDER_CLAIM_KEYS
    }
    merged.update(_provenance_meta(envelope, provenance))
    if provenance.serving_provider is not None:
        merged["serving_provider"] = provenance.serving_provider
    merged.update(_evidence_meta(provenance))
    result["meta"] = merged
    result["_generation"] = {
        "usage": {},
        "response_model": envelope["model_identity"].strip(),
        "serving_provider": provenance.serving_provider,
    }
    return result


def _load_validated_web_artifacts(
    artifacts: WebArtifactPaths,
    task_digest: str,
) -> LoadedWebArtifacts:
    manifest_raw = _read_confined(artifacts.manifest, "--manifest", "Hyperagent web manifest")
    records_raw = _read_confined(
        artifacts.records_jsonl,
        "--records-jsonl",
        "Hyperagent web records JSONL",
    )
    artifact_sha256 = _sha256_bytes(records_raw)
    manifest = _json_object(manifest_raw, "Hyperagent web manifest")
    _validate_manifest(manifest, task_digest)
    artifact = _records_artifact(manifest)
    _require(
        artifact["sha256"] == artifact_sha256,
        "Hyperagent web records artifact SHA-256 does not match the manifest",
    )
    try:
        lines = strict_lf_jsonl_lines(records_raw, "Hyperagent web records")
    except ValueError as exc:
        raise HyperagentWebError(str(exc)) from exc
    _require(
        len(lines) == artifact["record_count"],
        "Hyperagent web records count does not match the manifest",
    )
    return LoadedWebArtifacts(
        manifest=manifest,
        lines=lines,
        paths=artifacts,
        artifact_sha256=artifact_sha256,
        manifest_sha256=_sha256_bytes(manifest_raw),
    )


def _web_provenance(
    loaded: LoadedWebArtifacts,
    row: Mapping[str, Any],
    approval: Mapping[str, Any],
    task_digest: str,
) -> WebProvenance:
    loaded_evidence = _load_provider_evidence(loaded.paths.provider_evidence)
    provider_evidence = loaded_evidence[0] if loaded_evidence is not None else None
    if provider_evidence is not None:
        _validate_evidence_binding(provider_evidence, loaded)
    evidence_sha256 = loaded_evidence[1] if loaded_evidence is not None else None
    revision, revision_status = _revision_status(provider_evidence)
    serving_provider, provider_status = _provider_status(provider_evidence)
    return WebProvenance(
        row=row,
        manifest=loaded.manifest,
        task_digest=task_digest,
        artifact_sha256=loaded.artifact_sha256,
        manifest_sha256=loaded.manifest_sha256,
        revision=revision,
        revision_status=revision_status,
        serving_provider=serving_provider,
        provider_status=provider_status,
        provider_evidence_sha256=evidence_sha256,
        provider_evidence_source=(
            str(provider_evidence["source"]) if provider_evidence is not None else None
        ),
        provider_evidence_captured_at=(
            str(provider_evidence["captured_at"]) if provider_evidence is not None else None
        ),
        approval_reason=_validate_approval_review(approval, row),
    )


def _ingest_records(
    loaded: LoadedWebArtifacts,
    provenance: WebProvenance,
) -> list[dict[str, Any]]:
    records = []
    seen_ids = set()
    for line, text in enumerate(loaded.lines, 1):
        try:
            payload = load_strict_json(text)
        except ValueError as exc:
            raise HyperagentWebError(f"web records line {line} invalid JSON: {exc}") from exc
        envelope = _validate_envelope(
            payload,
            line=line,
            manifest=loaded.manifest,
            task_digest=provenance.task_digest,
        )
        candidate = _candidate(envelope, line)
        record_id = candidate.get("id")
        if record_id in seen_ids:
            raise HyperagentWebError(f"web records line {line} duplicates episode id {record_id!r}")
        seen_ids.add(record_id)
        records.append(_attach_meta(candidate, envelope, provenance))
    return records


def ingest_web_artifacts(
    *,
    task: Mapping[str, Any],
    artifacts: WebArtifactPaths,
    row: Mapping[str, Any],
    approval: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Validate and attach provenance to one native Hyperagent web artifact pair."""
    _validate_row(row)
    task_digest = task_sha256(task)
    loaded = _load_validated_web_artifacts(artifacts, task_digest)
    provenance = _web_provenance(loaded, row, approval, task_digest)
    return _ingest_records(loaded, provenance)


def load_approval(path: Path) -> Mapping[str, Any]:
    """Load the pinned written approval artifact for web-scope review."""
    return hyperagent.load_approval(path)


bind_import_twin(__name__)
