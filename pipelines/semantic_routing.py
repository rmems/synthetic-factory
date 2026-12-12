#!/usr/bin/env python3
"""Describe payload destinations for #152 without granting training or export rights."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Any

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("semantic_routing")
    from .record_kind import THALAMIC_REQUIRED, classify_kind
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "semantic_routing"
    )
    from record_kind import THALAMIC_REQUIRED, classify_kind


CLASSIFIER_VERSION = "payload-kind-router-v1"
TARGETS = {
    "thalamic_gate_wrap": "rmems/thalamic-relay-trajectories",
    "coding_episode": "rmems/agentic-coding-trajectories",
    "multi_agent_conversation": "rmems/multi-agent-ouroboros-swarm",
}
# A factory is a source coordinate. Only known publication names identify a Hub dataset.
SOURCE_DATASETS = {
    "thalamic-trajectory-factory": TARGETS["thalamic_gate_wrap"],
    "agentic-coding-trajectory-factory": TARGETS["coding_episode"],
    "multi-agent-ouroboros-swarm": TARGETS["multi_agent_conversation"],
}
REASON_UNKNOWN = "routing.unknown_payload_kind"
REASON_AMBIGUOUS = "routing.ambiguous_payload_kind"
REASON_OUT_OF_SCOPE = "routing.kind_out_of_scope"

_WRAP_FIELDS = frozenset((*THALAMIC_REQUIRED, "meta"))
_EPISODE_FIELDS = frozenset({"goal", "steps", "outcome", "reward", "meta"})
_DIALOGUE_KEYS = frozenset({"conversation", "messages", "transcript", "turns"})
_ACTOR_KEYS = ("agent", "agent_id", "author", "from", "role", "sender", "speaker")
_CONTENT_KEYS = ("content", "message", "text", "utterance")


def _actor(turn: Mapping[str, Any]) -> str | None:
    for key in _ACTOR_KEYS:
        value = turn.get(key)
        if isinstance(value, Mapping):
            for field in ("id", "name", "role"):
                label = value.get(field)
                if isinstance(label, str) and label.strip():
                    return label.strip()
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _has_content(turn: Mapping[str, Any]) -> bool:
    for key in _CONTENT_KEYS:
        value = turn.get(key)
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, (Mapping, list)) and value:
            return True
    return False


def _is_exchange(turns: list[Any]) -> bool:
    actors = set()
    for turn in turns:
        if not isinstance(turn, Mapping) or not _has_content(turn):
            continue
        if actor := _actor(turn):
            actors.add(actor)
            if len(actors) >= 2:
                return True
    return False


def _has_conversation(record: Mapping[str, Any]) -> bool:
    """Apply the #75 exchange test independently to each nested dialogue array."""
    pending: list[Any] = [record]
    while pending:
        current = pending.pop()
        if isinstance(current, list):
            pending.extend(current)
        elif isinstance(current, Mapping):
            for key, value in current.items():
                if (
                    isinstance(value, list)
                    and key.casefold() in _DIALOGUE_KEYS
                    and _is_exchange(value)
                ):
                    return True
                if isinstance(value, (Mapping, list)):
                    pending.append(value)
    return False


def _payload_kind(record: Any) -> str:
    if not isinstance(record, Mapping):
        return "unknown"
    family = classify_kind(record)
    if family not in {"thalamic", "episode", "multi_agent", "unknown"}:
        return family
    candidates = []
    if _WRAP_FIELDS <= record.keys():
        candidates.append("thalamic_gate_wrap")
    if _EPISODE_FIELDS <= record.keys():
        candidates.append("coding_episode")
    if _has_conversation(record):
        candidates.append("multi_agent_conversation")
    if len(candidates) > 1:
        return "ambiguous"
    return candidates[0] if candidates else "unknown"


def detect_payload_kind(record: Any) -> str | None:
    """Return a destination-bearing kind only when the payload is unambiguous."""
    kind = _payload_kind(record)
    return kind if kind in TARGETS else None


def _route(kind: str, source_dataset: str | None) -> tuple[str | None, str, str]:
    if kind == "ambiguous":
        return None, "quarantine", REASON_AMBIGUOUS
    if kind == "unknown":
        return None, "quarantine", REASON_UNKNOWN
    target = TARGETS.get(kind)
    if target is None:
        return None, "not_applicable", REASON_OUT_OF_SCOPE
    if target == source_dataset:
        return target, "retain", "payload_kind_match"
    return target, "reroute", "payload_kind_override"


def routing_decision(record: Any, source_dataset: str | None = None) -> tuple[str | None, str, str]:
    return _route(_payload_kind(record), source_dataset)


def make_routing_record(
    *,
    source_dataset: str | None,
    source_factory: str,
    source_file: str,
    source_line: int,
    source_sha256: str,
    record: Any,
) -> dict[str, Any]:
    kind = _payload_kind(record)
    target, action, reason = _route(kind, source_dataset)
    return {
        "source_dataset": source_dataset,
        "source_factory": source_factory,
        "source_file": source_file,
        "source_line": source_line,
        "source_sha256": source_sha256,
        "detected_payload_kind": kind,
        "target_dataset": target,
        "routing_action": action,
        "routing_reason": reason,
        "classifier_version": CLASSIFIER_VERSION,
    }


def count_key(routing: Mapping[str, Any]) -> tuple[str, str, str]:
    action = routing["routing_action"]
    target = routing["target_dataset"] or ("quarantine" if action == "quarantine" else "not_routed")
    return routing["detected_payload_kind"], target, action


def routing_summary(counts: Mapping[tuple[str, str, str], int]) -> dict[str, Any]:
    return {
        "classifier_version": CLASSIFIER_VERSION,
        "counts": [
            {
                "detected_payload_kind": kind,
                "target_dataset": target,
                "routing_action": action,
                "records": count,
            }
            for (kind, target, action), count in sorted(counts.items())
        ],
    }


if __package__:
    _expose_package_sibling(__name__)
