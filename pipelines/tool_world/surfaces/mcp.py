#!/usr/bin/env python3
"""The MCP surface: simulated JSON-RPC 2.0 servers behind one ``mcp`` tool.

Each server is a pack member that ``mcp_servers`` checks at load, so a
request can never meet a shape the surface cannot serve: a malformed member
refuses the pack, a malformed request earns a coded JSON-RPC error.
Responses are canonical JSON-RPC envelopes. A notification is delivered on
its own line before the first response after it arises, as a transport would
interleave it: the ``notifications/tools/list_changed`` a drift fault raises
precedes that very call's response, and one a server queued between calls
precedes the next call's.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from .. import schema_lite
from .. import vocabulary as cv
from .._contract import bind_import_twin
from .base import Surface, ToolSpec, canonical_text
from .mcp_servers import Server, behave, check_server_spec, render_value

__all__ = [
    "TOOLS_CHANGED",
    "DeclarationReplies",
    "McpSurface",
    "bounded_reply",
    "checked_tool",
    "client_ack",
    "empty_page",
    "tool_result",
    "transport_error",
    "uninitialized_error",
]

FAULT_SCHEMA_DRIFT = "schema_drift"
FAULT_RATE_LIMITED = "rate_limited"
FAULT_SERVER_RESTART = "server_restart"
FAULT_EMPTY_FIRST_PAGE = "empty_first_page"
TOOLS_CHANGED = canonical_text({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
PROTOCOL_VERSION = "2025-06-18"
_METHODS = (
    "initialize",
    "notifications/initialized",
    "tools/list",
    "tools/call",
    "resources/list",
    "resources/read",
    "prompts/list",
    "prompts/get",
)
_ERR_INVALID_REQUEST = -32600
_ERR_METHOD_NOT_FOUND = -32601
_ERR_INVALID_PARAMS = -32602
_ERR_INTERNAL = -32603
_ERR_RATE_LIMITED = -32000
_ERR_RESOURCE_NOT_FOUND = -32002
_CURSOR_PREFIX = "cursor-"


_CURSOR_DIGITS = 9


def _is_ascii_offset(text: str) -> bool:
    """Only plain decimal digits, bounded, so ``int`` can neither reject nor overflow it."""
    return 0 < len(text) <= _CURSOR_DIGITS and all("0" <= char <= "9" for char in text)


def _cursor_start(cursor: Any) -> int | None:
    """The page offset a cursor names, or None when it is not one the server issued."""
    if not isinstance(cursor, str) or not cursor.startswith(_CURSOR_PREFIX):
        return None
    offset = cursor[len(_CURSOR_PREFIX) :]
    return int(offset) if _is_ascii_offset(offset) else None


def _public_resource(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "uri": row["uri"],
        "name": row.get("name", row["uri"]),
        "mimeType": row.get("mimeType", "text/plain"),
    }


def _public_prompt(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": row["name"],
        "description": row.get("description", ""),
        "arguments": row.get("arguments", []),
    }


def _error_body(request_id: int, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def transport_error(request_id: int, kind: str | None) -> dict[str, Any] | None:
    """Fixed fault responses that precede any server method dispatch."""
    if kind == FAULT_RATE_LIMITED:
        return _error_body(
            request_id, _ERR_RATE_LIMITED, "rate limited; retry after 1s", {"retryAfterMs": 1000}
        )
    if kind == FAULT_SERVER_RESTART:
        return _error_body(
            request_id, _ERR_INTERNAL, "server restarted; session lost, initialize again"
        )
    return None


def uninitialized_error(request_id: int) -> dict[str, Any]:
    return _error_body(
        request_id, _ERR_INVALID_REQUEST, "session not initialized: call initialize first"
    )


def empty_page(request_id: int) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {"tools": [], "nextCursor": f"{_CURSOR_PREFIX}0"},
    }


def checked_tool(
    server: Server, params: Mapping[str, Any], request_id: int
) -> tuple[Mapping[str, Any], dict[str, Any] | None]:
    """Resolve and validate the active declaration without running its behavior."""
    name = params.get("name")
    tool = next((row for row in server.tools() if row["name"] == name), None)
    if tool is None:
        return {}, _error_body(request_id, _ERR_INVALID_PARAMS, f"unknown tool: {name}")
    problems = schema_lite.validate_args(
        tool["inputSchema"], params.get("arguments", {}), "arguments"
    )
    if problems:
        return {}, _error_body(
            request_id, _ERR_INVALID_PARAMS, "invalid arguments: " + "; ".join(problems)
        )
    return tool, None


def client_ack(method: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "method": method,
        "delivered": True,
        "note": "notifications carry no response",
    }


def tool_result(request_id: int, text: str, is_error: bool) -> dict[str, Any]:
    content = [{"type": "text", "text": text}]
    return {"jsonrpc": "2.0", "id": request_id, "result": {"content": content, "isError": is_error}}


def _render_prompt(template: str, arguments: Mapping[str, Any]) -> str | None:
    """Substitute original placeholders once, keeping inserted values literal."""
    parts: list[str] = []
    offset = size = 0
    for match in re.finditer(r"\{\{([^{}]+)\}\}", template):
        value = render_value(arguments.get(match[1], match[0]))
        size += match.start() - offset + len(value)
        if size > cv.MAX_OBSERVATION_CHARS:
            return None
        parts.extend((template[offset : match.start()], value))
        offset = match.end()
    if size + len(template) - offset > cv.MAX_OBSERVATION_CHARS:
        return None
    parts.append(template[offset:])
    return "".join(parts)


def bounded_reply(method: str, reply: dict[str, Any], prefix_size: int) -> dict[str, Any]:
    """Include framing, escaping and preceding notifications in the observation budget."""
    if method != "prompts/get" or "result" not in reply:
        return reply
    if len(canonical_text(reply)) + prefix_size > cv.MAX_OBSERVATION_CHARS:
        return _error_body(
            reply["id"], _ERR_INVALID_PARAMS, "rendered prompt exceeds observation limit"
        )
    return reply


class DeclarationReplies:
    """Pure protocol replies shared by the surface and recorded-trace checks."""

    def __init__(self, request_id: int) -> None:
        self.request_id = request_id

    def _error(self, code: int, message: str, data: Any = None) -> dict[str, Any]:
        return _error_body(self.request_id, code, message, data)

    def _result(self, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": self.request_id, "result": result}

    def response(
        self, server: Server, request: Mapping[str, Any], kind: str | None
    ) -> dict[str, Any] | None:
        """Return the declaration-derived reply, or None to validate a tools/call request."""
        method, params = request["method"], dict(request.get("params") or {})
        if method != "initialize" and not server.initialized:
            return uninitialized_error(self.request_id)
        handlers = {
            "initialize": lambda: self._initialize(server),
            "notifications/initialized": lambda: client_ack(method),
            "tools/list": lambda: self._tools_list(server, params, kind),
            "tools/call": lambda: None,
            "resources/list": lambda: self._members(server, "resources", _public_resource),
            "resources/read": lambda: self._resources_read(server, params),
            "prompts/list": lambda: self._members(server, "prompts", _public_prompt),
            "prompts/get": lambda: self._prompts_get(server, params),
        }
        handler = handlers.get(method)
        if handler is None:
            return self._error(_ERR_METHOD_NOT_FOUND, f"method not found: {method}")
        return handler()

    # --- methods -----------------------------------------------------------

    def _initialize(self, server: Server) -> dict[str, Any]:
        return self._result(
            {
                "protocolVersion": server.spec.get("protocol_version", PROTOCOL_VERSION),
                "capabilities": {
                    "tools": {"listChanged": True},
                    "resources": {},
                    "prompts": {},
                },
                "serverInfo": {
                    "name": server.name,
                    "version": server.spec.get("version", "1.0.0"),
                },
            }
        )

    def _tools_list(
        self, server: Server, params: Mapping[str, Any], kind: str | None
    ) -> dict[str, Any]:
        cursor = params.get("cursor")
        start = 0 if cursor is None else _cursor_start(cursor)
        if start is None:
            return self._error(_ERR_INVALID_PARAMS, f"invalid cursor {cursor!r}")
        if kind == FAULT_EMPTY_FIRST_PAGE and cursor is None:
            return empty_page(self.request_id)
        return self._result(self._tools_page(server, start))

    def _tools_page(self, server: Server, start: int) -> dict[str, Any]:
        """One page of the server's current tools; listing bookkeeping belongs to the surface."""
        tools = server.tools()
        size = server.spec.get("page_size") or (len(tools) or 1)
        page = tools[start : start + size]
        result: dict[str, Any] = {"tools": [self._public_tool(tool) for tool in page]}
        if start + size < len(tools):
            result["nextCursor"] = f"{_CURSOR_PREFIX}{start + size}"
        return result

    @staticmethod
    def _public_tool(tool: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "inputSchema": tool["inputSchema"],
        }

    def _members(self, server: Server, key: str, public: Callable[[Any], Any]) -> dict[str, Any]:
        """The server's ``key`` member list, each row in its public shape, as a result."""
        return self._result({key: [public(row) for row in server.spec.get(key, [])]})

    def _resources_read(self, server: Server, params: Mapping[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        row = next((item for item in server.spec.get("resources", []) if item["uri"] == uri), None)
        if row is None:
            return self._error(_ERR_RESOURCE_NOT_FOUND, f"resource not found: {uri}")
        return self._result(
            {
                "contents": [
                    {
                        "uri": row["uri"],
                        "mimeType": row.get("mimeType", "text/plain"),
                        "text": row["text"],
                    }
                ]
            }
        )

    def _prompts_get(self, server: Server, params: Mapping[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        row = next((item for item in server.spec.get("prompts", []) if item["name"] == name), None)
        if row is None:
            return self._error(_ERR_INVALID_PARAMS, f"unknown prompt: {name}")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, Mapping):
            return self._error(_ERR_INVALID_PARAMS, "invalid params: arguments must be an object")
        text = _render_prompt(row["text"], arguments)
        if text is None:
            return self._error(_ERR_INVALID_PARAMS, "rendered prompt exceeds observation limit")
        return self._result(
            {
                "description": row.get("description", ""),
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        )


class McpSurface(Surface):
    NAME = cv.SURFACE_MCP
    FAULT_KINDS = frozenset(
        {FAULT_SCHEMA_DRIFT, FAULT_RATE_LIMITED, FAULT_SERVER_RESTART, FAULT_EMPTY_FIRST_PAGE}
    )

    def __init__(self, pack: Any, task: Any, env: Any) -> None:
        super().__init__(pack, task, env)
        cv.refuse_when(
            not pack.servers,
            cv.FINDING_PACK_FIELD_INVALID,
            f"pack {pack.pack_id} declares no MCP servers",
        )
        for name, spec in pack.servers.items():
            check_server_spec(name, spec)
        self.servers = {name: Server(spec) for name, spec in pack.servers.items()}
        self.request_id = 0
        self.resource_reads: set[tuple[str, str]] = set()
        self.successful_calls: set[tuple[str, str]] = set()

    def tools(self) -> tuple[ToolSpec, ...]:
        return (
            ToolSpec(
                cv.TOOL_MCP,
                self.NAME,
                "Send one JSON-RPC request to a named MCP server and read its response.",
                {
                    "type": "object",
                    "required": ["server", "method"],
                    "properties": {
                        "server": {"type": "string", "enum": sorted(self.servers)},
                        "method": {"type": "string", "enum": list(_METHODS)},
                        "params": {"type": "object"},
                    },
                    "additionalProperties": False,
                },
                actions=_METHODS,
            ),
        )

    # --- transport ---------------------------------------------------------

    def execute(self, name: str, args: Mapping[str, Any], fault: Any) -> str:
        server = self.servers[args["server"]]
        self.request_id += 1
        pending = [
            canonical_text({"jsonrpc": "2.0", "method": note}) for note in server.notifications
        ]
        server.notifications.clear()
        kind = fault.spec.kind if fault is not None else None
        if kind == FAULT_SCHEMA_DRIFT and not server.drifted:
            server.drifted = True
            pending.append(TOOLS_CHANGED)
        if kind == FAULT_SERVER_RESTART:
            server.initialized, server.store = False, {}
        body = transport_error(self.request_id, kind)
        if body is None:
            body = self._dispatch(server, args, kind)
        body = bounded_reply(args["method"], body, sum(len(note) + 1 for note in pending))
        return "\n".join(pending + [canonical_text(body)])

    def _dispatch(
        self, server: Server, request: Mapping[str, Any], kind: str | None
    ) -> dict[str, Any]:
        reply = DeclarationReplies(self.request_id).response(server, request, kind)
        if reply is None:
            return self._tools_call(server, request.get("params", {}))
        if "error" in reply:
            return reply
        method = request["method"]
        if method == "initialize":
            server.initialized = True
        elif method == "notifications/initialized":
            server.client_ready = True
        elif method == "tools/list" and reply["result"]["tools"]:
            server.listed_at.append(len(self.env.events) + 1)
        elif method == "resources/read":
            self.resource_reads.add((server.name, reply["result"]["contents"][0]["uri"]))
        return reply

    def _tools_call(self, server: Server, params: Mapping[str, Any]) -> dict[str, Any]:
        tool, error = checked_tool(server, params, self.request_id)
        if error is not None:
            return error
        arguments = params.get("arguments", {})
        server.calls += 1
        if server.first_call_at is None:
            server.first_call_at = len(self.env.events) + 1
        text, is_error = self._behave(server, tool.get("behavior", {}), arguments)
        if not is_error:
            self.successful_calls.add((server.name, tool["name"]))
        return tool_result(self.request_id, text, is_error)

    # The declared behavior runs through the class seam, so a caller can reach it here.
    _behave = staticmethod(behave)

    # --- predicates --------------------------------------------------------

    def stored_value(self, server_name: str, key: str) -> str | None:
        """The value a ``set`` tool stored under ``key``, or None when nothing is stored there."""
        server = self.servers.get(server_name)
        return None if server is None else server.store.get(key)

    def listed_before_first_call(self, server_name: str) -> bool:
        server = self.servers.get(server_name)
        if server is None or server.first_call_at is None:
            return False
        return any(at < server.first_call_at for at in server.listed_at)

    def state_view(self) -> Any:
        return {name: server.view() for name, server in sorted(self.servers.items())}


bind_import_twin(__name__)
