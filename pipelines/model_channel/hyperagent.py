"""Hyperagent channel approval evidence and harness-output admission.

Hyperagent generation is harness-mediated through an MCP thread, not a direct
OpenAI-compatible completion call. The adapter input is a
``hyperagent-thread-output-v1`` JSON object carrying ``agent_id``,
``thread_id``, optional ``run_id``, ``model_identity``, ``serving_provider``,
``generated_at``, canonical ``prompt_task_sha256``, final assistant ``content``,
content-monitor statuses, manual-review status, and optional ``usage``. The
pinned approval artifact is evidence for the Hyperagent channel only. It
never admits the same model over OpenRouter, a direct API, or another gateway.
"""
from __future__ import annotations

import argparse
import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard

from ._contract import bind_import_twin, load_strict_json

if __name__.startswith("pipelines."):
    from ..operator_paths import operator_path
else:
    from operator_paths import operator_path


class HyperagentError(ValueError):
    """Hyperagent approval evidence or served identity failed closed."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _load_json_object(path: Path, *, argument: str, description: str) -> tuple[bytes, dict]:
    try:
        confined = operator_path(path, argument=argument)
    except argparse.ArgumentTypeError as exc:
        raise HyperagentError(str(exc)) from exc
    try:
        raw = confined.read_bytes()
        payload = load_strict_json(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise HyperagentError(f"{description} unreadable or invalid: {exc}") from exc
    if not isinstance(payload, dict):
        raise HyperagentError(f"{description} must be a JSON object")
    return raw, payload


def load_approval(path: Path, *, argument: str = "--hyperagent-evidence") -> Mapping[str, Any]:
    """Load exact bytes of the reviewed Hyperagent approval artifact."""
    raw, payload = _load_json_object(
        path, argument=argument, description="Hyperagent approval evidence",
    )
    payload = dict(payload)
    payload["sha256"] = hashlib.sha256(raw).hexdigest()
    return payload


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise HyperagentError(message)


def validate_approval(approval: Mapping[str, Any], row: Mapping[str, Any]) -> None:
    """Require the approval artifact to match the sealed registry identity."""
    sealed_evidence = row["source_license_evidence"]
    expected_sha = sealed_evidence.get("hyperagent_approval_sha256")
    _require(bool(isinstance(expected_sha, str) and expected_sha), "sealed row lacks Hyperagent approval evidence")
    _require(approval.get("sha256") == expected_sha, "Hyperagent approval evidence differs from the sealed row")
    _require(approval.get("schema") == "hyperagent-channel-approval-v1", "unknown Hyperagent approval schema")
    _require(approval.get("channel") == "hyperagent", "Hyperagent approval must name the hyperagent channel")
    _require(approval.get("model_identity") == row["model_id"], "Hyperagent approval model identity does not match the sealed row")
    _require(approval.get("underlying_provider") == row["provider"], "Hyperagent approval provider does not match the sealed row")
    _require(approval.get("approval_status") == "approved_for_distillation", "Hyperagent approval is not approved_for_distillation")
    scope = approval.get("scope")
    approved = scope.get("approved_models") if isinstance(scope, Mapping) else None
    _require(isinstance(approved, list) and row["model_id"] in approved, "Hyperagent approval scope does not admit the sealed model")
    retrieved = approval.get("retrieved_at")
    _require(isinstance(retrieved, str) and bool(retrieved.strip()), "Hyperagent approval evidence must record retrieved_at")


def load_output(path: Path, *, argument: str = "--hyperagent-output") -> Mapping[str, Any]:
    """Load one harness-captured Hyperagent thread output envelope."""
    _raw, payload = _load_json_object(path, argument=argument, description="Hyperagent thread output")
    return payload


def _nonblank(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def output_text(output: Mapping[str, Any], key: str) -> str:
    """Return a required nonblank string field with its type narrowed."""
    value = output.get(key)
    if not _nonblank(value):
        raise HyperagentError(f"Hyperagent thread output must record nonempty {key}")
    return value


def optional_text(output: Mapping[str, Any], key: str) -> str | None:
    value = output.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise HyperagentError(f"Hyperagent thread output {key} must be nonempty when present")
    return value.strip()


def _validate_output_schema(output: Mapping[str, Any]) -> None:
    if output.get("schema") != "hyperagent-thread-output-v1":
        raise HyperagentError("unknown Hyperagent thread output schema")


def _validate_output_strings(output: Mapping[str, Any]) -> None:
    for key in ("agent_id", "thread_id", "generated_at", "content", "serving_provider"):
        output_text(output, key)
    stamp = output_text(output, "generated_at")
    try:
        parsed = datetime.fromisoformat(stamp)
        if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
            raise ValueError("timestamp must be timezone-aware")
    except ValueError as exc:
        raise HyperagentError(
            "Hyperagent thread output generated_at must be timezone-aware ISO-8601"
        ) from exc


def _validate_output_identity(output: Mapping[str, Any], row: Mapping[str, Any]) -> None:
    if output.get("model_identity") != row["model_id"]:
        raise HyperagentError("Hyperagent thread output model identity does not match the sealed row")
    provider = output_text(output, "serving_provider").strip().casefold()
    if provider != str(row["provider"]).strip().casefold():
        raise HyperagentError("Hyperagent thread output serving provider does not match the sealed row")


def _monitor_status(output: Mapping[str, Any], key: str) -> str:
    value = output_text(output, key).strip()
    if value not in {"passed", "flagged"}:
        raise HyperagentError(
            f"Hyperagent thread output {key} must be passed or flagged"
        )
    return value


def _monitoring_flagged(*statuses: str) -> bool:
    return "flagged" in statuses


def _validate_output_monitoring(output: Mapping[str, Any]) -> None:
    model_status = _monitor_status(output, "model_monitor_status")
    harness_status = _monitor_status(output, "harness_monitor_status")
    review = output_text(output, "manual_review_status").strip()
    if review not in {"not_required", "approved"}:
        raise HyperagentError(
            "Hyperagent thread output manual_review_status must be not_required or approved"
        )
    if not _monitoring_flagged(model_status, harness_status):
        return
    if review == "approved":
        return
    raise HyperagentError("Hyperagent flagged monitor output requires approved manual review")


def _validate_output_usage(output: Mapping[str, Any]) -> None:
    usage = output.get("usage")
    if usage is not None and not isinstance(usage, Mapping):
        raise HyperagentError("Hyperagent thread output usage must be an object when present")


def _validate_output_task(output: Mapping[str, Any], task_sha256: str) -> None:
    recorded = output.get("prompt_task_sha256")
    if not _nonblank(recorded):
        raise HyperagentError("Hyperagent thread output must record nonempty prompt_task_sha256")
    if recorded != task_sha256:
        raise HyperagentError("Hyperagent thread output prompt task does not match the supplied task")


def validate_output(output: Mapping[str, Any], row: Mapping[str, Any], *, task_sha256: str) -> None:
    """Require harness output provenance to match the sealed channel identity and task."""
    _validate_output_schema(output)
    _validate_output_strings(output)
    _validate_output_identity(output, row)
    _validate_output_task(output, task_sha256)
    _validate_output_monitoring(output)
    _validate_output_usage(output)


def output_usage(output: Mapping[str, Any]) -> dict[str, Any]:
    usage = output.get("usage")
    return dict(usage) if isinstance(usage, Mapping) else {}


def refuse_fallback(requested_model: str, response_model: object) -> None:
    """Never accept a different served identity under the Hyperagent request."""
    if response_model != requested_model:
        raise HyperagentError(
            "Hyperagent response model "
            f"{response_model!r} does not match requested {requested_model!r}; "
            "refusing channel fallback"
        )


def evidence(*, approval: Mapping[str, Any], row: Mapping[str, Any], generated_at: str | None = None) -> dict[str, str]:
    """Generation-time Hyperagent rights/provenance evidence for one batch."""
    validate_approval(approval, row)
    license_evidence = row["source_license_evidence"]
    return {
        "hyperagent_model_id": row["model_id"],
        "canonical_slug": row["model_id"],
        "provider_route": "hyperagent",
        "is_trainable_text": "hyperagent_distillation_approval",
        "approval_retrieved_at": str(approval["retrieved_at"]),
        "hyperagent_approval_sha256": str(approval["sha256"]),
        "deepseek_terms_sha256": license_evidence["deepseek_terms_sha256"],
        "underlying_license_sha256": license_evidence["license_sha256"],
        "generated_at": generated_at or _utc_now(),
    }


bind_import_twin(__name__)
