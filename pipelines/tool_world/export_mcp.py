"""Check MCP framing and declaration-derived replies without executing server behaviors."""

from __future__ import annotations

import ast
import copy
import re
from collections.abc import Mapping
from typing import Any

from . import vocabulary as cv
from ._contract import bind_import_twin, load_strict_json
from .export_argument_errors import reply_matches
from .surfaces import mcp
from .surfaces.base import canonical_text
from .surfaces.mcp_servers import (
    Server,
    behave,
    is_rendering_of,
    lookup_result,
    render_value,
)

_PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")


def _tool_result(text: str, request_id: int) -> tuple[str, bool] | None:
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
    return message, is_error


def _tool_error_flag(text: str, request_id: int) -> bool | None:
    """Only the text and error flag of a valid tool behavior depend on server state."""
    parsed = _tool_result(text, request_id)
    return None if parsed is None else parsed[1]


def _literal_text_after(message: str, prefix: str) -> str | None:
    if not message.startswith(prefix):
        return None
    try:
        parsed = ast.literal_eval(message[len(prefix) :])
    except ValueError, SyntaxError, TypeError, MemoryError, RecursionError:
        return None
    return parsed if isinstance(parsed, str) and prefix + repr(parsed) == message else None


def _after_notice(text: str, n: int) -> str:
    notice, _, reply = text.partition("\n")
    cv.refuse_when(
        notice != mcp.TOOLS_CHANGED,
        cv.FINDING_RECORD_MALFORMED,
        f"inconsistent drift observation at step {n}",
    )
    return reply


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


def _legacy_prompt_matches(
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
    except ValueError, RecursionError, TypeError, KeyError, IndexError:
        return False
    if not isinstance(rendered, str) or not _prompt_matches(
        row["text"], params.get("arguments", {}), rendered
    ):
        return False
    candidate = copy.deepcopy(expected)
    candidate["result"]["messages"][0]["content"]["text"] = rendered
    return reply_matches(text, candidate)


class McpChecks:
    """Track only protocol state in private copies of the pinned server declarations."""

    def __init__(self, specs: Mapping[str, Any]) -> None:
        self.servers = {name: Server(spec) for name, spec in specs.items()}
        self.requests = 0
        self.pending: dict[str, dict[str, Any]] = {name: {} for name in specs}
        self.resource_reads: set[tuple[str, str]] = set()
        self.successful_calls: set[tuple[str, str]] = set()

    def check(self, args: Mapping[str, Any], kind: str | None, text: str, n: int) -> None:
        self.requests += 1
        server = self.servers[args["server"]]
        original_size = len(text)
        text = self._apply_fault(server, kind, text, n)
        expected = self._expected(server, args, kind)
        if expected is None:
            self._check_result(args, text, n)
            return
        prefix_size = original_size - len(text)
        expected = mcp.bounded_reply(args["method"], expected, prefix_size)
        if not reply_matches(text, expected) and not _legacy_prompt_matches(
            server, args, expected, text
        ):
            cv.refuse_when(
                True,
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
        if name == "server_value":
            return self._server_value(args)
        if name == "listed_before_call":
            server = self.servers.get(args["server"])
            if server is None or server.first_call_at is None:
                return False
            return any(step < server.first_call_at for step in server.listed_at)
        return None

    def _server_value(self, args: Mapping[str, Any]) -> bool | None:
        name, key, target = args["server"], args["key"], args["value"]
        server = self.servers.get(name)
        if server is None or not isinstance(key, str):
            return False
        if key in self.pending[name]:
            return is_rendering_of(target, self.pending[name][key])
        return key in server.store and target == server.store[key]

    def _apply_fault(self, server: Server, kind: str | None, text: str, n: int) -> str:
        if kind == mcp.FAULT_SCHEMA_DRIFT and not server.drifted:
            server.drifted = True
            text = _after_notice(text, n)
        if kind == mcp.FAULT_SERVER_RESTART:
            server.initialized = False
            server.store.clear()
            self.pending[server.name].clear()
        return text

    def _expected(
        self, server: Server, args: Mapping[str, Any], kind: str | None
    ) -> dict[str, Any] | None:
        expected = mcp.transport_error(self.requests, kind)
        if expected is None:
            expected = mcp.DeclarationReplies(self.requests).response(server, args, kind)
        return expected

    def _check_result(self, args: Mapping[str, Any], text: str, n: int) -> None:
        server = self.servers[args["server"]]
        params = args.get("params", {})
        tool, error = mcp.checked_tool(server, params, self.requests)
        if error is not None:
            cv.refuse_when(
                not reply_matches(text, error),
                cv.FINDING_RECORD_MALFORMED,
                f"inconsistent MCP observation at step {n}",
            )
            return
        is_error = self._result_flag(server, tool, params, text)
        cv.refuse_when(
            is_error is None,
            cv.FINDING_RECORD_MALFORMED,
            f"inconsistent MCP observation at step {n}",
        )
        if server.first_call_at is None:
            server.first_call_at = self.requests
        if is_error is False:
            self.successful_calls.add((args["server"], args["params"]["name"]))

    def _result_flag(
        self, server: Server, tool: Mapping[str, Any], params: Mapping[str, Any], text: str
    ) -> bool | None:
        behavior = tool.get("behavior", {})
        kind = behavior.get("kind", "echo")
        arguments = params.get("arguments", {})
        if kind == "lookup":
            return self._lookup_flag(behavior, arguments, text)
        if kind == "fail":
            message, failed = behavior.get("message", "tool failed"), True
        elif kind in ("echo", "list_items"):
            message, failed = behave(Server(server.spec), behavior, arguments)
        elif kind in ("set", "get"):
            return self._stateful_result(server, behavior, arguments, text)
        else:
            return _tool_error_flag(text, self.requests)
        expected = canonical_text(mcp.tool_result(self.requests, message, failed))
        return failed if text == expected else None

    def _lookup_flag(
        self, behavior: Mapping[str, Any], arguments: Mapping[str, Any], text: str
    ) -> bool | None:
        parsed = _tool_result(text, self.requests)
        if parsed is None:
            return None
        message, is_error = parsed
        raw_key = arguments.get(behavior.get("key_arg", "key"))
        expected, failed = lookup_result(behavior, arguments)
        if is_error != failed:
            return None
        if message == expected:
            return failed
        if failed:
            candidate = _literal_text_after(message, "no entry for ")
            if candidate is not None and is_rendering_of(candidate, raw_key):
                return True
        return None

    def _stateful_result(
        self, server: Server, behavior: Mapping[str, Any], arguments: Mapping[str, Any], text: str
    ) -> bool | None:
        parsed = _tool_result(text, self.requests)
        if parsed is None:
            return None
        message, is_error = parsed
        raw_key = arguments.get(behavior.get("key_arg", "key"))
        raw_value = arguments.get(behavior.get("value_arg", "value"))
        if behavior["kind"] == "set":
            if is_error or not message.startswith("stored "):
                return None
            reply_key = message[len("stored ") :]
            if not is_rendering_of(reply_key, raw_key):
                return None
            server.store[reply_key] = render_value(raw_value)
            pending = self.pending[server.name]
            pending.pop(reply_key, None)
            if isinstance(raw_value, (Mapping, list)):
                pending[reply_key] = raw_value
            return False
        return self._read_result(server, raw_key, message, is_error)

    def _read_result(
        self, server: Server, raw_key: Any, message: str, is_error: bool
    ) -> bool | None:
        key = render_value(raw_key)
        if key not in server.store and isinstance(raw_key, (Mapping, list)):
            key = next((k for k in server.store if is_rendering_of(k, raw_key)), key)
        if key not in server.store:
            candidate = _literal_text_after(message, "nothing stored under ")
            if is_error and candidate is not None and is_rendering_of(candidate, raw_key):
                return True
            return None
        if is_error:
            return None
        # The write confirms the key only. Its first read fixes the value's spelling.
        pending = self.pending[server.name]
        if key in pending and is_rendering_of(message, pending[key]):
            server.store[key] = message
            del pending[key]
        return False if message == server.store[key] else None


bind_import_twin(__name__)
