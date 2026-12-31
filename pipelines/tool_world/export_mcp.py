"""Check MCP framing and declaration-derived replies without executing server behaviors."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import vocabulary as cv
from ._contract import bind_import_twin, load_strict_json
from .surfaces import mcp
from .surfaces.base import canonical_text
from .surfaces.mcp_servers import Server


def _valid_error(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and cv.is_genuine_int(value.get("code"))
        and isinstance(value.get("message"), str)
    )


def _response_payload(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, dict):
        return None
    if isinstance(body.get("result"), dict):
        return {"result": body["result"]}
    if _valid_error(body.get("error")):
        return {"error": body["error"]}
    return None


def _response_matches(text: str, request_id: int) -> bool:
    """Require one canonical JSON-RPC reply, even when its contents depend on state."""
    try:
        payload = _response_payload(load_strict_json(text))
        if payload is None:
            return False
        return text == canonical_text({"jsonrpc": "2.0", "id": request_id, **payload})
    except ValueError, RecursionError:
        return False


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
        if kind == mcp.FAULT_SCHEMA_DRIFT and not server.drifted:
            server.drifted = True
            text = _after_notice(text, n)
        expected = self._fixed_response(server, args, kind)
        matches = (
            text == canonical_text(expected)
            if expected is not None
            else _response_matches(text, self.requests)
        )
        cv.refuse_when(
            not matches, cv.FINDING_RECORD_MALFORMED, f"inconsistent MCP observation at step {n}"
        )

    def _fixed_response(
        self, server: Server, args: Mapping[str, Any], kind: str | None
    ) -> dict[str, Any] | None:
        if kind == mcp.FAULT_SERVER_RESTART:
            server.initialized = False
        error = mcp.transport_error(self.requests, kind)
        if error is not None:
            return error
        if args["method"] == "initialize":
            server.initialized = True
            return None
        if not server.initialized:
            return mcp.uninitialized_error(self.requests)
        return self._method_response(server, args, kind)

    def _method_response(
        self, server: Server, args: Mapping[str, Any], kind: str | None
    ) -> dict[str, Any] | None:
        method, params = args["method"], args.get("params", {})
        if method == "notifications/initialized":
            return mcp.client_ack(method)
        if method == "tools/call":
            _, error = mcp.checked_tool(server, params, self.requests)
            return error
        if (
            method == "tools/list"
            and kind == mcp.FAULT_EMPTY_FIRST_PAGE
            and params.get("cursor") is None
        ):
            return mcp.empty_page(self.requests)
        return None


bind_import_twin(__name__)
