"""Independent serving-provider evidence validation for Hyperagent web artifacts."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._contract import bind_import_twin
from .hyperagent_web_types import (
    DEEPSEEK_FLASH_1017_REVISION,
    EXPECTED_MODEL_IDENTITY,
    PROVIDER_EVIDENCE_LABEL,
    LoadedWebArtifacts,
    _digest,
    _git_revision,
    _json_object,
    _read_confined,
    _require,
    _required_text,
    _sha256_bytes,
    _timestamp,
)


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


bind_import_twin(__name__)
