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
    def test_required_property_marker_does_not_swallow_other_findings(self):
        from tool_world import schema_lite
        from tool_world.export_argument_errors import call_error_matches

        required = 'note: unexpected property Zebra; "quoted"\\tail'
        schema = {
            "type": "object",
            "properties": {required: {"type": "string"}},
            "required": [required],
            "additionalProperties": False,
        }
        original = {"z; 'quoted'": 1, "a": 2}
        sorted_args = dict(sorted(original.items()))
        old = "; ".join(schema_lite.validate_args(schema, original, "args"))
        expected = "; ".join(schema_lite.validate_args(schema, sorted_args, "args"))
        prefix = "error: invalid arguments for demo: "
        self.assertTrue(call_error_matches(prefix + old, prefix + expected))
        swapped = (
            "args: missing required property 'other'; "
            "args: missing required property 'note: unexpected property Zebra'"
        )
        ordered = (
            "args: missing required property 'note: unexpected property Zebra'; "
            "args: missing required property 'other'"
        )
        self.assertFalse(call_error_matches(prefix + swapped, prefix + ordered))
        mixed = "args: unexpected property 'z'; args: missing required property 'x'; args: unexpected property 'a'"
        moved = "args: unexpected property 'a'; args: missing required property 'x'; args: unexpected property 'z'"
        self.assertFalse(call_error_matches(prefix + mixed, prefix + moved))
        self.assertFalse(
            call_error_matches(prefix + old.replace("Zebra", "Other"), prefix + expected)
        )
        self.assertFalse(
            call_error_matches(prefix + old.replace("z; 'quoted'", "forged"), prefix + expected)
        )

    def test_mcp_required_property_marker_preserves_envelope(self):
        required = "note: unexpected property Zebra"
        schema = {
            "type": "object",
            "properties": {required: {"type": "string"}},
            "required": [required],
            "additionalProperties": False,
        }
        spec = {"name": "demo", "tools": [{"name": "find", "inputSchema": schema}]}
        checker = McpChecks({"demo": spec})
        server = checker.servers["demo"]
        server.initialized = True
        params = {"name": "find", "arguments": {"z": 1, "a": 2}}
        _, error = mcp.checked_tool(server, params, 1)
        request = {"server": "demo", "method": "tools/call", "params": params}
        saved = json.loads(json.dumps(request, sort_keys=True))
        checker.check(saved, None, canonical_text(error), 1)
        error["id"] = 2
        original_message = error["error"]["message"]
        error["error"]["message"] = original_message.replace("Zebra", "Other")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            checker.check(saved, None, canonical_text(error), 2)
        error["error"]["message"] = original_message
        error["id"] = 99
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            checker.check(saved, None, canonical_text(error), 3)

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
        call("get", {"key": "absent"}, "nothing stored under 'absent'", True)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("get", {"key": "absent"}, "unknown", True)
        self.assertFalse(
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
        self.assertEqual(checker.servers["demo"].store, {"a": "v", "other": "{'a': 2, 'z': 1}"})
        self.assertTrue(
            checker.predicate("server_value", {"server": "demo", "key": "a", "value": "v"})
        )
        self.assertFalse(
            checker.predicate("server_value", {"server": "demo", "key": "other", "value": "v"})
        )
        self.assertIsNone(
            checker.predicate(
                "server_value",
                {"server": "demo", "key": "other", "value": "{'a': 2, 'z': 1}"},
            )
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

    def test_write_receipts_retain_unrelated_known_state_and_reject_wrong_replies(self):
        schema = {"type": "object", "properties": {}, "additionalProperties": True}
        tools = [
            {"name": name, "inputSchema": schema, "behavior": {"kind": kind}}
            for name, kind in (("set", "set"), ("get", "get"))
        ]
        checker = McpChecks({"demo": {"name": "demo", "tools": tools}})
        server = checker.servers["demo"]
        server.initialized = True

        def call(tool, arguments, message, failed=False):
            request = {
                "server": "demo",
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
            step = checker.requests + 1
            checker.check(
                request, None, canonical_text(mcp.tool_result(step, message, failed)), step
            )

        call("set", {"key": "known", "value": "v"}, "stored known")
        call("set", {"key": {"z": 1, "a": 2}, "value": "x"}, "stored {'z': 1, 'a': 2}")
        sorted_key, legacy = "{'a': 2, 'z': 1}", "{'z': 1, 'a': 2}"
        call("get", {"key": sorted_key}, f"nothing stored under {sorted_key!r}", True)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("get", {"key": sorted_key}, "x")
        call("set", {"key": sorted_key, "value": "y"}, f"stored {sorted_key}")
        call("get", {"key": legacy}, "x")
        call("get", {"key": sorted_key}, "y")
        call("get", {"key": "known"}, "v")
        self.assertEqual(server.store["known"], "v")
        self.assertTrue(
            checker.predicate("server_value", {"server": "demo", "key": "known", "value": "v"})
        )
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("get", {"key": "known"}, "fabricated")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("set", {"key": 7, "value": "x"}, "stored 7", True)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("set", {"key": 7, "value": "x"}, "stored 8")
        call("set", {"key": 7, "value": "x"}, "stored 7")
        call("get", {"key": 7}, "x")

    def test_compound_value_readback_accepts_compatible_renderings_only(self):
        schema = {"type": "object", "properties": {}, "additionalProperties": True}
        tools = [
            {"name": "set", "inputSchema": schema, "behavior": {"kind": "set"}},
            {"name": "get", "inputSchema": schema, "behavior": {"kind": "get"}},
        ]
        checker = McpChecks({"demo": {"name": "demo", "tools": tools}})
        checker.servers["demo"].initialized = True

        def call(tool, arguments, message, failed=False):
            request = {
                "server": "demo",
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
            step = checker.requests + 1
            checker.check(
                request, None, canonical_text(mcp.tool_result(step, message, failed)), step
            )

        call("set", {"key": "other", "value": {"z": 1, "a": 2}}, "stored other")
        call("get", {"key": "other"}, "{'z': 1, 'a': 2}")
        predicate = {"server": "demo", "key": "other", "value": "{'a': 2, 'z': 1}"}
        self.assertFalse(checker.predicate("server_value", predicate))
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("get", {"key": "other"}, predicate["value"])
        call("set", {"key": "other", "value": {"z": 1, "a": 2}}, "stored other")
        call("get", {"key": "other"}, predicate["value"])
        self.assertTrue(checker.predicate("server_value", predicate))
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("get", {"key": "other"}, "{'a': 2, 'z': 9}")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("get", {"key": "other"}, "v", True)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            call("get", {"key": "absent"}, "invented", True)
        call("get", {"key": "absent"}, "nothing stored under 'absent'", True)

    def test_object_key_lookup_through_saved_key_order(self):
        from tool_world.surfaces.mcp_servers import lookup_result

        schema = {"type": "object", "properties": {}, "additionalProperties": True}
        tools = [
            {
                "name": "lookup",
                "inputSchema": schema,
                "behavior": {
                    "kind": "lookup",
                    "key_arg": "key",
                    "table": {"{'a': 1, 'z': 2}": "hit"},
                },
            },
        ]
        specs = {
            "demo": {
                "name": "demo",
                "tools": tools,
                "prompts": [{"name": "p", "text": "Value: {{value}}"}],
            }
        }
        checker = McpChecks(specs)
        checker.servers["demo"].initialized = True
        arguments = {"key": {"z": 2, "a": 1}}
        message, failed = lookup_result(tools[0]["behavior"], arguments)
        self.assertEqual((message, failed), ("hit", False))
        params = {"name": "lookup", "arguments": arguments}
        request = {"server": "demo", "method": "tools/call", "params": params}
        saved = json.loads(json.dumps(request, sort_keys=True))
        checker.check(saved, None, canonical_text(mcp.tool_result(1, message, failed)), 1)
        miss_message, miss_failed = lookup_result(tools[0]["behavior"], {"key": {"z": 2, "a": 3}})
        self.assertTrue(miss_failed)
        request = {
            "server": "demo",
            "method": "tools/call",
            "params": {"name": "lookup", "arguments": {"key": {"z": 2, "a": 3}}},
        }
        saved = json.loads(json.dumps(request, sort_keys=True))
        checker.check(saved, None, canonical_text(mcp.tool_result(2, miss_message, miss_failed)), 2)
        wrong = {
            "server": "demo",
            "method": "tools/call",
            "params": {"name": "lookup", "arguments": {"key": {"z": 2, "a": 1}}},
        }
        wrong_key = "{'a': 1, 'z': 2}"
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            checker.check(
                json.loads(json.dumps(wrong, sort_keys=True)),
                None,
                canonical_text(mcp.tool_result(3, f"no entry for {wrong_key!r}", True)),
                3,
            )
        alternate = "{'z': 2, 'a': 1}"
        checker.check(
            wrong,
            None,
            canonical_text(mcp.tool_result(4, f"no entry for {alternate!r}", True)),
            4,
        )

    def test_lookup_hit_accepts_values_for_equivalent_table_keys(self):
        schema = {"type": "object", "properties": {}, "additionalProperties": True}
        tool = {
            "name": "lookup",
            "inputSchema": schema,
            "behavior": {
                "kind": "lookup",
                "key_arg": "key",
                "table": {
                    "{'a': 1, 'z': 2}": "sorted",
                    "{'z': 2, 'a': 1}": "legacy",
                },
            },
        }
        checker = McpChecks({"demo": {"name": "demo", "tools": [tool]}})
        checker.servers["demo"].initialized = True
        request = {
            "server": "demo",
            "method": "tools/call",
            "params": {"name": "lookup", "arguments": {"key": {"z": 2, "a": 1}}},
        }
        saved = json.loads(json.dumps(request, sort_keys=True))
        checker.check(saved, None, canonical_text(mcp.tool_result(1, "legacy", False)), 1)
        checker.check(saved, None, canonical_text(mcp.tool_result(2, "sorted", False)), 2)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            checker.check(saved, None, canonical_text(mcp.tool_result(3, "invented", False)), 3)

    def test_saved_prompt_accepts_only_matching_object_content(self):
        spec = {"name": "demo", "prompts": [{"name": "p", "text": "Value: {{value}}"}]}
        checker = McpChecks({"demo": spec})
        live = checker.servers["demo"]
        live.initialized = True
        prompt_args = {"value": {"z": 2, "a": 1}}
        replies = mcp.DeclarationReplies(1)
        prompt_request = {
            "server": "demo",
            "method": "prompts/get",
            "params": {"name": "p", "arguments": prompt_args},
        }
        expected = replies.response(live, prompt_request, None)
        saved_prompt = json.loads(json.dumps(prompt_request, sort_keys=True))
        checker.check(saved_prompt, None, canonical_text(expected), 1)
        legacy = json.loads(json.dumps(expected))
        legacy["id"] = 2
        legacy["result"]["messages"][0]["content"]["text"] = "Value: {'z': 2, 'a': 1}"
        checker.check(saved_prompt, None, canonical_text(legacy), 2)
        legacy["id"] = 3
        legacy["result"]["messages"][0]["content"]["text"] = "Value: {'z': 2, 'a': 9}"
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            checker.check(saved_prompt, None, canonical_text(legacy), 3)

    def test_large_legacy_prompt_requires_one_exact_rendering_per_argument(self):
        spec = {"name": "demo", "prompts": [{"name": "p", "text": "{{v}} + {{v}}!"}]}
        checker = McpChecks({"demo": spec})
        server = checker.servers["demo"]
        server.initialized = True
        value = dict.fromkeys("fedcba", 1)
        request = {
            "server": "demo",
            "method": "prompts/get",
            "params": {"name": "p", "arguments": {"v": value}},
        }

        def check(rendered):
            step = checker.requests + 1
            reply = mcp.DeclarationReplies(step).response(server, request, None)
            reply["result"]["messages"][0]["content"]["text"] = rendered
            checker.check(request, None, canonical_text(reply), step)

        check(f"{value} + {value}!")
        for bad in (str(dict(sorted(value.items()))), str(value).replace("'", '"')):
            with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
                check(f"{value} + {bad}!")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            check(f"{value} - {value}!")


class HistoricalReceipts(unittest.TestCase):
    def setUp(self):
        schema = {"type": "object", "properties": {}, "additionalProperties": True}
        tools = [
            {"name": n, "inputSchema": schema, "behavior": {"kind": n}} for n in ("set", "get")
        ]
        self.checks = McpChecks(
            {
                "demo": {
                    "name": "demo",
                    "tools": tools,
                    "prompts": [{"name": "p", "text": "Value: {{first}}"}],
                }
            }
        )
        self.server = self.checks.servers["demo"]
        self.server.initialized = True
        self.value = {"z": 1, "a": 2}
        self.sorted = "{'a': 2, 'z': 1}"

    def call(self, tool, args, message, failed=False):
        n = self.checks.requests + 1
        request = {
            "server": "demo",
            "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        }
        saved = json.loads(json.dumps(request, sort_keys=True))
        self.checks.check(saved, None, canonical_text(mcp.tool_result(n, message, failed)), n)

    def test_miss_requires_the_exact_absent_spelling(self):
        self.call("set", {"key": self.value, "value": "old"}, f"stored {self.value}")
        request = {"key": self.value}
        miss = f"nothing stored under {self.sorted!r}"
        self.call("get", request, miss, True)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            self.call("get", request, f"nothing stored under {str(self.value)!r}", True)
        self.call("set", {"key": self.sorted, "value": "new"}, f"stored {self.sorted}")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            self.call("get", request, miss, True)
        self.call("get", request, "old")
        self.call("get", request, "new")

    def test_pending_value_constraints_and_readback(self):
        self.call("set", {"key": "flag", "value": self.value}, "stored flag")
        args = {"server": "demo", "key": "flag", "value": self.sorted}
        self.assertIsNone(self.checks.predicate("server_value", args))
        self.assertIsNone(self.checks.predicate("server_value", args, False))
        legacy = dict(args, value=str(self.value))
        self.assertTrue(self.checks.predicate("server_value", legacy, False))
        self.call("get", {"key": "flag"}, str(self.value))
        self.assertFalse(self.checks.predicate("server_value", args))
        self.assertTrue(self.checks.predicate("server_value", legacy))

    def test_unique_and_nested_renderings(self):
        args = {"server": "demo", "key": "flag", "value": "[{'x': 1}]"}
        self.call("set", {"key": "flag", "value": [{"x": 1}]}, "stored flag")
        self.assertTrue(self.checks.predicate("server_value", args, False))
        self.call("set", {"key": "flag", "value": [self.value]}, "stored flag")
        args["value"] = str([self.value])
        self.assertIsNone(self.checks.predicate("server_value", args, True))
        args["value"] = "[" + self.sorted + "]"
        self.assertFalse(self.checks.predicate("server_value", args, True))

    def test_verdict_requires_one_spelling_across_predicate_groups(self):
        from types import SimpleNamespace

        from tool_world import export_evidence, predicates

        self.call("set", {"key": "flag", "value": self.value}, "stored flag")
        first = ("server_value", {"server": "demo", "key": "flag", "value": self.sorted})
        second = ("server_value", dict(first[1], value=str(self.value)))
        task = SimpleNamespace(public_predicates=[first], hidden_predicates=[second])
        observations = SimpleNamespace(world=SimpleNamespace(task=task), mcp=self.checks)
        results = {
            "public": {predicates.predicate_label(*first): False},
            "hidden": {predicates.predicate_label(*second): True},
        }
        trace = (1, None, True, 0)
        export_evidence._check_verdict(results, observations, False, trace)
        results["hidden"][predicates.predicate_label(*second)] = False
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "server_value"):
            export_evidence._check_verdict(results, observations, False, trace)

    def prompt(self, args, value, wrong_id=False):
        n = self.checks.requests + 1
        request = {
            "server": "demo",
            "method": "prompts/get",
            "params": {"name": "p", "arguments": args},
        }
        saved = json.loads(json.dumps(request, sort_keys=True))
        reply = mcp.DeclarationReplies(n).response(self.server, saved, None)
        reply["result"]["messages"][0]["content"]["text"] = "Value: " + value
        if wrong_id:
            reply["id"] = 99
        self.checks.check(saved, None, canonical_text(reply), n)

    def test_successive_substitutions_preserve_the_envelope(self):
        args = {"first": "{{second}}", "second": "ready"}
        self.prompt(args, "ready")
        self.prompt({"first": "{{third}}", "third": "{{second}}", "second": "ready"}, "ready")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            self.prompt(args, "invented")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            self.prompt(args, "ready", wrong_id=True)

    def test_successive_substitutions_preserve_legacy_object_key_order(self):
        args = {"first": "{{second}}", "second": {"z": 2, "a": 1}}
        self.prompt(args, "{'a': 1, 'z': 2}")
        self.prompt(args, "{'z': 2, 'a': 1}")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            self.prompt(args, "{'z': 2, 'a': 9}")
        repeated = {"first": "{{second}}", "second": {"z": 2, "a": 1}}
        self.prompt(repeated, "{'z': 2, 'a': 1}")

    def test_successive_compound_value_beyond_permutation_limit(self):
        args = {"first": "{{second}}", "second": dict.fromkeys("edcba", 1)}
        self.prompt(args, str(dict.fromkeys("edcba", 1)))
        self.prompt(args, str(dict.fromkeys("abcde", 1)))
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            self.prompt(args, str(dict.fromkeys("edcba", 9)))

    def test_canonical_cascade_runs_before_alternate_key_orders(self):
        from tool_world.export_mcp_legacy import _successive

        values = {name: dict.fromkeys("abcd", 1) for name in ("a", "b", "c")}
        args = {"ticket_id": "{{a}} {{b}} {{c}}", **values}
        target = " ".join(str(dict(sorted(value.items()))) for value in values.values())
        self.assertTrue(_successive("{{ticket_id}}", args, target))

    def test_expansion_and_search_limits_fail_closed(self):
        from tool_world.export_mcp_legacy import _successive

        args = {"first": "{{second}}" * 30, "second": "{{end}}" * 40, "end": ""}
        self.assertFalse(_successive("{{first}}", args, ""))
        many = {str(n): "x" for n in range(10)}
        template = "".join("{{" + key + "}}" for key in many)
        self.assertFalse(_successive(template, many, "invented"))


if __name__ == "__main__":
    unittest.main()
