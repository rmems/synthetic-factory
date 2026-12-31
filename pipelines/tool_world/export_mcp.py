"""Check MCP framing and declaration-derived replies without executing server behaviors."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import groupby
from typing import Any

from . import vocabulary as cv
from ._contract import bind_import_twin, load_strict_json
from .surfaces import mcp
from .surfaces.base import canonical_text
from .surfaces.mcp_servers import Server, behave, lookup_result


def _property_path(finding: str) -> str:
    path, marker, _ = finding.partition(": unexpected property ")
    return path if marker else ""


def _quoted_end(message: str, start: int) -> int:
    """Skip a repr string, including escapes and embedded separators."""
    index = start + 1
    while index < len(message):
        if message[index] == message[start]:
            return index + 1
        index += 2 if message[index] == "\\" else 1
    return len(message)


def _findings(message: str) -> list[str]:
    """Unexpected property names are quoted. Schema paths can contain apostrophes."""
    rows: list[str] = []
    marker = ": unexpected property "
    start = index = 0
    while index < len(message):
        if message.startswith(marker, index):
            index = _quoted_end(message, index + len(marker))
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


def _reply_matches(text: str, expected: dict[str, Any]) -> bool:
    if text == canonical_text(expected):
        return True
    message = expected.get("error", {}).get("message", "")
    prefix = "invalid arguments: "
    if not message.startswith(prefix):
        return False
    try:
        actual = load_strict_json(text)["error"]["message"]
    except ValueError, TypeError, KeyError, RecursionError:
        return False
    if not isinstance(actual, str) or not actual.startswith(prefix):
        return False
    envelope = {**expected, "error": {**expected["error"], "message": actual}}
    return text == canonical_text(envelope) and _ordered_findings(
        actual[len(prefix) :]
    ) == _ordered_findings(message[len(prefix) :])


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
        self.uncertain_keys: dict[str, set[str]] = {name: set() for name in specs}
        self.uncertain_stores: set[str] = set()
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
        expected = mcp.bounded_reply(args["method"], expected, original_size - len(text))
        cv.refuse_when(
            not _reply_matches(text, expected),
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
        name, key = args["server"], args["key"]
        server = self.servers.get(name)
        if server is None:
            return False
        if key in self.uncertain_keys[name]:
            return None
        if key in server.store:
            return server.store[key] == args["value"]
        if name in self.uncertain_stores:
            return None
        return False

    def _apply_fault(self, server: Server, kind: str | None, text: str, n: int) -> str:
        if kind == mcp.FAULT_SCHEMA_DRIFT and not server.drifted:
            server.drifted = True
            text = _after_notice(text, n)
        if kind == mcp.FAULT_SERVER_RESTART:
            server.initialized = False
            server.store.clear()
            self.uncertain_keys[server.name].clear()
            self.uncertain_stores.discard(server.name)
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
                not _reply_matches(text, error),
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
        if kind == "lookup":
            message, failed = lookup_result(behavior, params.get("arguments", {}))
        elif kind == "fail":
            message, failed = behavior.get("message", "tool failed"), True
        elif kind in ("echo", "list_items"):
            message, failed = behave(Server(server.spec), behavior, params.get("arguments", {}))
        elif kind in ("set", "get"):
            return self._stateful_result(server, behavior, params.get("arguments", {}), text)
        else:
            return _tool_error_flag(text, self.requests)
        expected = canonical_text(mcp.tool_result(self.requests, message, failed))
        return failed if text == expected else None

    def _stateful_result(
        self, server: Server, behavior: Mapping[str, Any], arguments: Mapping[str, Any], text: str
    ) -> bool | None:
        kind = behavior["kind"]
        raw_key = arguments.get(behavior.get("key_arg", "key"))
        raw_value = arguments.get(behavior.get("value_arg", "value"))
        if isinstance(raw_key, (dict, list)):
            if kind == "set":
                server.store.clear()
                self.uncertain_stores.add(server.name)
            return _tool_error_flag(text, self.requests)
        key = str(raw_key)
        if kind == "set":
            return self._record_write(server, key, raw_value, text)
        if key in self.uncertain_keys[server.name]:
            return _tool_error_flag(text, self.requests)
        if key in server.store:
            return self._match_tool_result(text, server.store[key], False)
        if server.name in self.uncertain_stores:
            return _tool_error_flag(text, self.requests)
        return self._match_tool_result(text, f"nothing stored under {key!r}", True)

    def _record_write(self, server: Server, key: str, value: Any, text: str) -> bool | None:
        result = self._match_tool_result(text, f"stored {key}", False)
        if result is None:
            return None
        if isinstance(value, (dict, list)):
            server.store.pop(key, None)
            self.uncertain_keys[server.name].add(key)
        else:
            server.store[key] = str(value)
            self.uncertain_keys[server.name].discard(key)
        return result

    def _match_tool_result(self, text: str, message: str, failed: bool) -> bool | None:
        expected = canonical_text(mcp.tool_result(self.requests, message, failed))
        return failed if text == expected else None


bind_import_twin(__name__)
