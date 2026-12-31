"""Offline MCP export state and framing regression checks."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tool_world_test_support as support

# isort: split
from tool_world.export_mcp import McpChecks
from tool_world.surfaces import mcp
from tool_world.surfaces.base import canonical_text

cv = support.cv


class McpStateTests(unittest.TestCase):
    def test_drift_notice_near_prompt_limit_round_trips_through_environment(self):
        from tool_world_mcp_support import TRIAGE, fault_env, mcp_call

        world = fault_env(TRIAGE, "schema_drift", {"method": "prompts/get"})
        server = world.surface("mcp").servers["tickets"]
        server.spec["prompts"] = [{"name": "large", "text": "x" * 1850}]
        checker = McpChecks(world.pack.servers)
        init = {"server": "tickets", "method": "initialize"}
        reply = world.step(mcp_call("tickets", "initialize")).text
        checker.check(init, None, reply, 1)
        request = {"server": "tickets", "method": "prompts/get", "params": {"name": "large"}}
        unprefixed = mcp.DeclarationReplies(2).response(checker.servers["tickets"], request, None)
        self.assertIn("result", mcp.bounded_reply("prompts/get", unprefixed, 0))
        reply = world.step({"name": "mcp", "args": request}).text
        notice, body = reply.split("\n", 1)
        self.assertEqual(notice, mcp.TOOLS_CHANGED)
        self.assertEqual(json.loads(body)["error"]["code"], -32602)
        checker.check(request, mcp.FAULT_SCHEMA_DRIFT, reply, 2)

    def test_scalar_keys_unknown_writes_and_restart(self):
        schema = {"type": "object", "properties": {}, "additionalProperties": True}
        tools = [
            {"name": k, "inputSchema": schema, "behavior": {"kind": k}} for k in ("set", "get")
        ]
        checker = McpChecks({"demo": {"name": "demo", "tools": tools}})
        server = checker.servers["demo"]
        server.initialized = True

        def call(kind, args, message, failed=False):
            request = {
                "server": "demo",
                "method": "tools/call",
                "params": {"name": kind, "arguments": args},
            }
            num = checker.requests + 1
            checker.check(request, None, canonical_text(mcp.tool_result(num, message, failed)), num)

        for key, value in ((5, 7), (True, None), ("x", False)):
            call("set", {"key": key, "value": value}, f"stored {key}")
            call("get", {"key": key}, str(value))
        self.assertFalse(
            checker.predicate("server_value", {"server": "demo", "key": "absent", "value": "v"})
        )
        self.assertTrue(
            checker.predicate("server_value", {"server": "demo", "key": "5", "value": "7"})
        )
        call("get", {"key": "absent"}, "nothing stored under 'absent'", True)
        call("set", {"key": {"z": 1}, "value": "x"}, "stored {'z': 1}")
        call("get", {"key": "absent"}, "unknown", True)
        self.assertIsNone(
            checker.predicate("server_value", {"server": "demo", "key": "absent", "value": "v"})
        )
        call("set", {"key": "known", "value": "v"}, "stored known")
        call("get", {"key": "known"}, "v")
        self.assertEqual(server.store["known"], "v")
        checker._apply_fault(server, mcp.FAULT_SERVER_RESTART, "", checker.requests + 1)
        server.initialized = True
        call("get", {"key": "known"}, "nothing stored under 'known'", True)

    def test_deterministic_tool_replies_and_session_reset(self):
        schema = {"type": "object", "properties": {}, "additionalProperties": True}
        tools = [
            {"name": kind, "inputSchema": schema, "behavior": {"kind": kind}}
            for kind in ("set", "get", "echo", "list_items")
        ]
        checker = McpChecks({"demo": {"name": "demo", "tools": tools}})
        checker.servers["demo"].initialized = True

        def call_tool(kind, args, message, step, failed=False):
            request = {
                "server": "demo",
                "method": "tools/call",
                "params": {"name": kind, "arguments": args},
            }
            reply = canonical_text(mcp.tool_result(step, message, failed))
            checker.check(request, None, reply, step)

        call_tool("set", {"key": "a", "value": "v"}, "stored a", 1)
        call_tool("get", {"key": "a"}, "v", 2)
        call_tool("echo", {"b": 1}, '{"b":1}', 3)
        call_tool("list_items", {}, "", 4)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call_tool("get", {"key": "a"}, "wrong", 5)
        for kind, args in (("echo", {"b": 1}), ("list_items", {})):
            with self.subTest(kind=kind), self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
                call_tool(kind, args, "wrong", checker.requests + 1)
        call_tool("set", {"key": "a", "value": "v"}, "stored a", checker.requests + 1)
        call_tool(
            "set", {"key": "other", "value": {"z": 1, "a": 2}}, "stored other", checker.requests + 1
        )
        self.assertEqual(checker.servers["demo"].store, {"a": "v"})
        self.assertTrue(
            checker.predicate("server_value", {"server": "demo", "key": "a", "value": "v"})
        )
        self.assertIsNone(
            checker.predicate("server_value", {"server": "demo", "key": "other", "value": "v"})
        )
        self.assertFalse(
            checker.predicate("server_value", {"server": "missing", "key": "a", "value": "v"})
        )
        call_tool("get", {"key": "a"}, "v", checker.requests + 1)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call_tool("get", {"key": "missing"}, "fabricated", checker.requests + 1)
        call_tool(
            "get", {"key": "missing"}, "nothing stored under 'missing'", checker.requests + 1, True
        )
        call_tool("set", {"key": "a", "value": "v"}, "stored a", checker.requests + 1)
        checker._apply_fault(
            checker.servers["demo"], mcp.FAULT_SERVER_RESTART, "", checker.requests + 1
        )
        self.assertEqual(checker.servers["demo"].store, {})


if __name__ == "__main__":
    unittest.main()
