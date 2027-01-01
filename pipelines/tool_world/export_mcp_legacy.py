"""Bounded checks for MCP receipts whose original argument order was lost."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from itertools import permutations, product
from typing import Any

from . import vocabulary as cv
from ._contract import bind_import_twin, load_strict_json
from .export_argument_errors import reply_matches
from .surfaces.mcp_servers import Server, is_rendering_of, render_value

_PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")
_MAX_TRANSITIONS = 1024


def _orders(value: Any, limit: int) -> int:
    """Count distinct nested key orders only up to the number needed for a verdict."""
    if not isinstance(value, (Mapping, list)):
        return 1
    count = 1
    items = value.values() if isinstance(value, Mapping) else value
    for index, item in enumerate(items, 1):
        if isinstance(value, Mapping):
            count *= index
        count *= _orders(item, limit)
        if count >= limit:
            return limit
    return count


class PendingValue:
    """All recorded predicates about one unread write must admit one common spelling."""

    def __init__(self, value: Any) -> None:
        self.value = value
        self.excluded: set[str] = set()
        self.required: str | None = None

    def compare(self, target: str, recorded: bool | None = None) -> bool | None:
        if self.required is not None:
            return target == self.required
        if target in self.excluded or not is_rendering_of(target, self.value):
            return False
        if _orders(self.value, len(self.excluded) + 2) == len(self.excluded) + 1:
            return True
        if recorded is True:
            self.required = target
        elif recorded is False:
            self.excluded.add(target)
        # A compatible claim constrains other claims but is not independent proof.
        return None


def _replace(text: str, token: str, value: str) -> str | None:
    if token not in text:
        return None
    size = len(text) + text.count(token) * (len(value) - len(token))
    if size > cv.MAX_OBSERVATION_CHARS:
        return None
    return text.replace(token, value)


def _repr_renderings(value: Any, limit: int) -> set[str]:
    if isinstance(value, Mapping):
        rows: set[str] = set()
        for order in permutations(sorted(value)):
            choices = [_repr_renderings(value[key], limit) for key in order]
            for items in product(*choices):
                pairs = [f"{key!r}: {item}" for key, item in zip(order, items, strict=True)]
                rows.add("{" + ", ".join(pairs) + "}")
                if len(rows) > limit:
                    return {render_value(value)}
        return rows
    if isinstance(value, list):
        rows = set()
        choices = [_repr_renderings(item, limit) for item in value]
        for items in product(*choices):
            rows.add("[" + ", ".join(items) + "]")
            if len(rows) > limit:
                return {render_value(value)}
        return rows
    return {repr(value)}


def _value_renderings(value: Any, limit: int = 64) -> tuple[str, ...]:
    if isinstance(value, (Mapping, list)):
        return tuple(sorted(_repr_renderings(value, limit)))
    return (str(value),)


def _successive(template: str, arguments: Mapping[str, Any], target: str) -> bool:
    """Find a witness for the historical sequence of whole-string replacements.

    Keys absent initially can be applied first as no-ops if left unused.
    Never expand an over-budget intermediate or accept an incomplete search.
    """
    tokens = {"{{" + key + "}}": _value_renderings(value) for key, value in arguments.items()}
    required = {token for token in tokens if token in template}
    stack: list[tuple[str, frozenset[str], dict[str, str]]] = [
        (template, frozenset(tokens), {})
    ]
    budget = _MAX_TRANSITIONS
    while stack:
        text, remaining, chosen = stack.pop()
        if text == target and not any(t in text for t in required & remaining):
            return True
        for token in sorted(remaining, reverse=True):
            options = (chosen[token],) if token in chosen else tokens[token]
            for rendered in options:
                budget -= 1
                if budget < 0:
                    return False
                updated = _replace(text, token, rendered)
                if updated is not None:
                    next_chosen = chosen if token in chosen else {**chosen, token: rendered}
                    stack.append((updated, remaining - {token}, next_chosen))
    return False


def _matches(template: str, arguments: Mapping[str, Any], text: str) -> bool:
    return _prompt_matches(template, arguments, text) or _successive(template, arguments, text)


def _prompt_matches(template: str, arguments: Mapping[str, Any], text: str) -> bool:
    # Reordering keys changes no lengths. Check only the spelling in the receipt.
    seen: dict[str, str] = {}
    offset = position = 0
    for match in _PLACEHOLDER.finditer(template):
        literal = template[offset : match.start()]
        if not text.startswith(literal, position):
            return False
        position += len(literal)
        name = match[1]
        value = arguments.get(name, match[0])
        end = position + len(render_value(value))
        observed = text[position:end]
        if seen.setdefault(name, observed) != observed or not is_rendering_of(observed, value):
            return False
        position, offset = end, match.end()
    return text[position:] == template[offset:]


def legacy_prompt_matches(
    server: Server, args: Mapping[str, Any], expected: dict[str, Any], text: str
) -> bool:
    if args["method"] != "prompts/get" or "result" not in expected:
        return False
    params = args.get("params", {})
    name = params.get("name")
    row = next((item for item in server.spec.get("prompts", []) if item["name"] == name), None)
    if row is None:
        return False
    try:
        rendered = load_strict_json(text)["result"]["messages"][0]["content"]["text"]
    except (ValueError, RecursionError, TypeError, KeyError, IndexError):
        return False
    if not isinstance(rendered, str) or not _matches(
        row["text"], params.get("arguments", {}), rendered
    ):
        return False
    candidate = copy.deepcopy(expected)
    candidate["result"]["messages"][0]["content"]["text"] = rendered
    return reply_matches(text, candidate)


bind_import_twin(__name__)
