"""Compare recorded argument errors without changing their evidence text."""

from __future__ import annotations

from itertools import groupby
from typing import Any

from ._contract import bind_import_twin, load_strict_json
from .surfaces.base import canonical_text

_REQUIRED = ": missing required property "
_UNEXPECTED = ": unexpected property "
_MARKERS = (_REQUIRED, _UNEXPECTED)


def _quoted_end(message: str, start: int) -> int:
    """Skip a repr string, including escaped quotes and separators."""
    if start >= len(message) or message[start] not in ("'", '"'):
        return start
    index = start + 1
    while index < len(message):
        if message[index] == message[start]:
            return index + 1
        index += 2 if message[index] == "\\" else 1
    return -1


def _marker_at(message: str, index: int) -> str:
    for marker in _MARKERS:
        if message.startswith(marker, index):
            start = index + len(marker)
            if start < len(message) and message[start] in ("'", '"'):
                return marker
    return ""


def _property_path(finding: str) -> str:
    """Only complete unexpected-property findings can be reordered."""
    path = ""
    for index in range(len(finding)):
        marker = _marker_at(finding, index)
        if not marker or marker != _UNEXPECTED:
            continue
        end = _quoted_end(finding, index + len(marker))
        if end == len(finding):
            path = finding[:index]
    return path


def _findings(message: str) -> list[str]:
    """Split findings while preserving quoted required and unexpected names."""
    rows: list[str] = []
    start = index = 0
    while index < len(message):
        marker = _marker_at(message, index)
        if marker:
            end = _quoted_end(message, index + len(marker))
            index = end if end >= 0 else len(message)
        elif message.startswith("; ", index):
            rows.append(message[start:index])
            index += 2
            start = index
        else:
            index += 1
    rows.append(message[start:])
    return rows


def _ordered_findings(message: str) -> list[str]:
    """Ignore only the order of adjacent unexpected keys on the same object."""
    result: list[str] = []
    for path, group in groupby(_findings(message), _property_path):
        rows = list(group)
        if path:
            rows.sort()
        result.extend(rows)
    return result


def call_error_matches(text: str, expected: str) -> bool:
    if text == expected:
        return True
    if not expected.startswith("error: invalid arguments for "):
        return False
    prefix, _, findings = expected.partition(": args")
    return text.startswith(prefix + ": args") and _ordered_findings(
        text[len(prefix) + 2 :]
    ) == _ordered_findings("args" + findings)


def reply_matches(text: str, expected: dict[str, Any]) -> bool:
    if text == canonical_text(expected):
        return True
    message = expected.get("error", {}).get("message", "")
    prefix = "invalid arguments: "
    if not message.startswith(prefix):
        return False
    try:
        actual = load_strict_json(text)["error"]["message"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return False
    if not isinstance(actual, str) or not actual.startswith(prefix):
        return False
    envelope = {**expected, "error": {**expected["error"], "message": actual}}
    return text == canonical_text(envelope) and _ordered_findings(
        actual[len(prefix) :]
    ) == _ordered_findings(message[len(prefix) :])


bind_import_twin(__name__)
