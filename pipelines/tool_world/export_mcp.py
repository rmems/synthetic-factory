"""Check MCP framing and declaration-derived replies without executing server behaviors."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import vocabulary as cv
from ._contract import bind_import_twin, load_strict_json
from .surfaces import mcp
from .surfaces.base import canonical_text
from .surfaces.mcp_servers import Server


def _response_matches(text: str, request_id: int) -> bool:
    """Only the text and error flag of a valid tool behavior depend on server state."""
    try:
        result = load_strict_json(text)["result"]
        message = result["content"][0]["text"]
        is_error = result["isError"]
    except ValueError, RecursionError, TypeError, KeyError, IndexError:
        return False
    if not isinstance(message, str) or not isinstance(is_error, bool):
        return False
    return text == canonical_text(mcp.tool_result(request_id, message, is_error))


def _after_notice(text: str, n: int) -> str:
    notice, _, reply = text.partition("\n")
    cv.refuse_when(
        notice != mcp.TOOLS_CHANGED,
        cv.FINDING_RECORD_MALFORMED,
        f"inconsistent drift observation at step {n}",
    )
    return reply


class McpChecks:
    """Track only protocol state in private copies of the pinned server declarations."""

    def __init__(self, specs: Mapping[str, Any]) -> None:
        self.servers = {name: Server(spec) for name, spec in specs.items()}
        self.requests = 0

    def check(self, args: Mapping[str, Any], kind: str | None, text: str, n: int) -> None:
        self.requests += 1
        server = self.servers[args["server"]]
        text = self._apply_fault(server, kind, text, n)
        expected = self._expected(server, args, kind)
        self._validate_reply(expected, text, n)
        if expected is None or "result" not in expected:
            return
        if args["method"] == "initialize":
            server.initialized = True

    @staticmethod
    def _apply_fault(server: Server, kind: str | None, text: str, n: int) -> str:
        if kind == mcp.FAULT_SCHEMA_DRIFT and not server.drifted:
            server.drifted = True
            text = _after_notice(text, n)
        if kind == mcp.FAULT_SERVER_RESTART:
            server.initialized = False
        return text

    def _expected(
        self, server: Server, args: Mapping[str, Any], kind: str | None
    ) -> dict[str, Any] | None:
        expected = mcp.transport_error(self.requests, kind)
        if expected is None:
            expected = mcp.DeclarationReplies(self.requests).response(server, args, kind)
        if expected is None:
            _, expected = mcp.checked_tool(server, args.get("params", {}), self.requests)
        return expected

    def _validate_reply(self, expected: dict[str, Any] | None, text: str, n: int) -> None:
        matches = (
            text == canonical_text(expected)
            if expected is not None
            else _response_matches(text, self.requests)
        )
        cv.refuse_when(
            not matches, cv.FINDING_RECORD_MALFORMED, f"inconsistent MCP observation at step {n}"
        )


bind_import_twin(__name__)
