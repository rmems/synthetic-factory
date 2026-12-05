"""Candidate-only model output parsing and sanitization."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ._contract import bind_import_twin, check_episode, load_strict_json, normalized_key

THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
FORBIDDEN_KEYS = frozenset({
    "thought",
    "chain_of_thought",
    "scratch",
    "inner_monologue",
    "internal_reasoning",
    "internal_reasoning_verbatim",
    "reasoning",
    "reasoning_content",
    "training_ready",
    "oracle_pass",
    "oracle_verified",
    "execution_verified",
    "training_eligible",
})
FORBIDDEN_PREFIXES = ("internal_reasoning", "oracle_")
SELF_CERTIFY_KEYS = frozenset({
    "training_ready",
    "oracle_pass",
    "oracle_verified",
    "execution_verified",
    "training_eligible",
})


class GenerateError(ValueError):
    """A model-channel generation request or candidate failed closed."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _strip_think(text: str) -> str:
    return THINK_RE.sub("", text).strip()


def _is_forbidden_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    key = normalized_key(key)
    if key in FORBIDDEN_KEYS:
        return True
    return any(key.startswith(prefix) for prefix in FORBIDDEN_PREFIXES)


def strip_untrainable(value: Any) -> Any:
    """Drop reasoning traces and self-certification keys from a candidate."""
    if isinstance(value, dict):
        return {
            key: strip_untrainable(item)
            for key, item in value.items()
            if not _is_forbidden_key(key)
        }
    if isinstance(value, list):
        return [strip_untrainable(item) for item in value]
    if isinstance(value, str):
        return _strip_think(value)
    return value


def _contains_self_certify(value: Any) -> bool:
    if isinstance(value, dict):
        if any(normalized_key(key) in SELF_CERTIFY_KEYS for key in value):
            return True
        return any(_contains_self_certify(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_self_certify(item) for item in value)
    return False


def _unfence(text: str) -> str:
    """Read the first complete fence without regex backtracking on model output."""
    _, opening, tail = text.partition("```")
    body, closing, _ = tail.partition("```")
    if not opening or not closing:
        return text
    if body[:4].lower() == "json":
        body = body[4:]
    return body.strip()


def _extract_json_object(content: str) -> dict[str, Any]:
    text = _unfence(_strip_think(content))
    try:
        payload = load_strict_json(text)
    except ValueError as exc:
        raise GenerateError(f"model output is not strict JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise GenerateError("model output must be a JSON object")
    return payload


def _first_message(response: Mapping[str, Any]) -> dict:
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise GenerateError("completion is missing choices")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise GenerateError("completion is missing message")
    return message


def _assistant_content(response: Mapping[str, Any]) -> str:
    content = _first_message(response).get("content")
    if not isinstance(content, str) or not content.strip():
        raise GenerateError("completion content is empty")
    return content


def _require_episode(record: Mapping[str, Any]) -> None:
    errors = check_episode(
        record, "candidate episode", forbid_hidden_thought=True, enforce_terminal_outcome=True,
    )
    if errors:
        raise GenerateError("; ".join(errors))


bind_import_twin(__name__)
