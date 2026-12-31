"""Check MCP framing and declaration-derived replies without executing server behaviors."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import vocabulary as cv
from ._contract import bind_import_twin, load_strict_json
from .surfaces import mcp
from .surfaces.base import canonical_text
from .surfaces.mcp_servers import Server


def _tool_error_flag(text: str, request_id: int) -> bool | None:
    """Only the text and error flag of a valid tool behavior depend on server state."""
    try:
        result = load_strict_json(text)["result"]
        message = result["content"][0]["text"]
        is_error = result["isError"]
    except ValueError, RecursionError, TypeError, KeyError, IndexError:
        return None
    if not isinstance(message, str) or not isinstance(is_error, bool):
        return None
    if text != canonical_text(mcp.tool_result(request_id, message, is_error)):
        return None
    return is_error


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
        self.resource_reads: set[tuple[str, str]] = set()
        self.successful_calls: set[tuple[str, str]] = set()

    def check(self, args: Mapping[str, Any], kind: str | None, text: str, n: int) -> None:
        self.requests += 1
        server = self.servers[args["server"]]
        text = self._apply_fault(server, kind, text, n)
        expected = self._expected(server, args, kind)
        if expected is None:
            self._check_result(args, text, n)
            return
        cv.refuse_when(
            text != canonical_text(expected),
            cv.FINDING_RECORD_MALFORMED,
            f"inconsistent MCP observation at step {n}",
        )
        if "result" not in expected:
            return
        self._record_reply(server, args["method"], expected["result"])

    def _record_reply(self, server: Server, method: str, result: dict) -> None:
        if method == "initialize":
            server.initialized = True
        elif method == "resources/read":
            self.resource_reads.add((server.name, result["contents"][0]["uri"]))
        elif method == "tools/list" and result["tools"]:
            server.listed_at.append(self.requests)

    def predicate(self, name: str, args: Mapping[str, Any]) -> bool | None:
        if name == "tool_called":
            return (args["server"], args["tool"]) in self.successful_calls
        if name == "resource_read":
            return (args["server"], args["uri"]) in self.resource_reads
        if name == "listed_before_call":
            server = self.servers.get(args["server"])
            if server is None or server.first_call_at is None:
                return False
            return any(step < server.first_call_at for step in server.listed_at)
        return None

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

    def _check_result(self, args: Mapping[str, Any], text: str, n: int) -> None:
        is_error = _tool_error_flag(text, self.requests)
        cv.refuse_when(
            is_error is None,
            cv.FINDING_RECORD_MALFORMED,
            f"inconsistent MCP observation at step {n}",
        )
        server = self.servers[args["server"]]
        if server.first_call_at is None:
            server.first_call_at = self.requests
        if is_error is False:
            self.successful_calls.add((args["server"], args["params"]["name"]))


bind_import_twin(__name__)
