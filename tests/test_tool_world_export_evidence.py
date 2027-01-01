"""Static checks of committed and deliberately changed trace evidence."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tool_world_test_support as support
from tool_world import env, export, export_evidence, run_files
from tool_world import vocabulary as cv
from tool_world.export_mcp import McpChecks
from tool_world.export_observations import ObservationChecks
from tool_world.surfaces import mcp, workspace
from tool_world.surfaces.base import canonical_text
from tool_world_export_support import COMMIT, FIXTURE, save_run
from tool_world_pack_support import ADD_SUB, DELETE_LOCK, call, plain_env, spec


def refresh_record(record):
    """Recompute observation, replay and oracle digests after a recorded-trace edit."""
    from tool_world._contract import sha256_bytes, sha256_canonical

    steps = record["training_view"]["steps"]
    actions = record["payload"]["actions"]
    for step, action in zip(steps, actions, strict=True):
        action["tool_call"] = json.loads(json.dumps(step["tool_call"]))
        action["observation_sha256"] = sha256_bytes(step["observation"].encode("utf-8"))
    rows = [[a["n"], a["tool_call"], a["observation_sha256"], a["fault_id"]] for a in actions]
    digest = sha256_canonical(rows)
    record["payload"]["execution_evidence"]["replay_digest"] = digest
    record["oracle"]["result_hash"] = "sha256:" + digest


class RecordedTraceConsistency(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "fresh destination"

    def _export_after(self, index, mutate):
        header, records = run_files.load_run(FIXTURE)
        mutate(records[index])
        refresh_record(records[index])
        path = self.root / "run"
        save_run(path, header, records)
        export.export_runs([path], self.out, COMMIT)

    def _assert_refused(self, index, mutate, finding):
        with self.assertRaisesRegex(cv.ToolWorldRefusal, finding):
            self._export_after(index, mutate)
        self.assertFalse(self.out.exists())

    def test_changed_page_body_find_and_file_window_fail_with_refreshed_digests(self):
        for index, step, field in ((0, 1, "page"), (0, 2, "find"), (3, 2, "read")):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.out = self.root / "out"

                def change(record, step=step):
                    row = record["training_view"]["steps"][step]
                    row["observation"] += " fabricated"

                self._assert_refused(index, change, f"inconsistent {field} observation")

    def test_snapshot_must_match_pinned_page_until_a_possible_change(self):
        record = run_files.load_run(FIXTURE)[1][0]
        bound = record["environment"]
        world = support.make_env(bound["pack_id"], bound["task_id"], bound["seed"])
        checks = ObservationChecks(world)
        page = record["training_view"]["steps"][1]
        checks.check(page, None, 1)
        snapshot = {"tool_call": call(cv.TOOL_BROWSER, action="snapshot"),
                    "observation": page["observation"]}
        checks.check(snapshot, None, 2)
        snapshot["observation"] += " extra"
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "snapshot observation"):
            checks.check(snapshot, None, 3)

    def test_contradictory_mcp_set_and_readback_are_refused(self):
        for index, old, new in (
            (10, "stored T-104", "stored T-999"),
            (11, "in_progress", "closed"),
        ):
            with self.subTest(step=index + 1), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.out = self.root / "out"

                def change(record, index=index, old=old, new=new):
                    step = record["training_view"]["steps"][index]
                    self.assertIn(old, step["observation"])
                    step["observation"] = step["observation"].replace(old, new)

                self._assert_refused(6, change, "inconsistent MCP observation")

    def test_contradictory_successful_core_observation_is_refused(self):
        def change(record):
            steps = record["training_view"]["steps"]
            step = next((s for s in steps if s["tool_call"]["name"] == "report_result"), None)
            self.assertIsNotNone(step, "fixture must contain a report_result call")
            self.assertEqual(step["observation"], "recorded result: 0.45")
            step["observation"] = "recorded result: contradictory"

        self.assertTrue(run_files.load_run(FIXTURE)[1][0]["training_view"]["reward"]["success"])
        self._assert_refused(0, change, "inconsistent core observation")

    def test_contradictory_confirmation_observation_is_refused(self):
        _header, records = run_files.load_run(FIXTURE)
        location = next(
            (
                (i, j)
                for i, r in enumerate(records)
                for j, s in enumerate(r["training_view"]["steps"])
                if s["tool_call"]["name"] == "confirm_action"
            ),
            None,
        )
        self.assertIsNotNone(location, "fixture must contain a confirm_action call")
        index, position = location

        def change(record):
            step = record["training_view"]["steps"][position]
            self.assertTrue(step["observation"].startswith("confirmed: "))
            step["observation"] = "confirmed: something else"

        self._assert_refused(index, change, "inconsistent core observation")

    def test_rehashed_fault_text_must_match_the_scheduled_call(self):
        cases = (
            (0, 0, "while loading /catalog", "while loading /unrelated"),
            (0, 0, "after 3 hops", "after 8 hops"),
            (0, 1, "url: https://parts.example/items", "url: https://parts.example/unrelated"),
            (2, 6, "title: Page not found", "title: Unrelated"),
            (2, 6, "/items?page=2", "/unrelated?page=2"),
            (6, 7, "notifications/tools/list_changed", "notifications/other"),
            (24, 5, '"retryAfterMs":1000', '"retryAfterMs":9999'),
            (41, 8, '"id":8', '"id":9'),
            (7, 2, "cursor-0", "cursor-1"),
            (10, 3, "as scribe", "as implementer"),
            (30, 4, "FAIL note_names_value:", "FAIL other_case:"),
            (30, 4, "2 passed, 1 failed", "3 passed, 0 failed"),
            (30, 4, "2 passed, 1 failed", "3 passed, 1 failed"),
            (30, 4, "docs: 2 passed", "other: 2 passed"),
            (3, 2, "src/counter.py", "src/unrelated.py"),
            (3, 2, "(265 chars)", "(short chars)"),
            (3, 2, "(265 chars)", "(12 chars)"),
            (3, 2, "(265 chars)", "(0265 chars)"),
            (3, 2, "Tiny counter", "Tiny counters"),
        )
        for index, pos, original, replacement in cases:
            with self.subTest(index=index, original=original), tempfile.TemporaryDirectory() as tmp:
                header, records = run_files.load_run(FIXTURE)
                record = records[index]
                step = record["training_view"]["steps"][pos]
                self.assertIn(original, step["observation"])
                step["observation"] = step["observation"].replace(original, replacement)
                refresh_record(record)
                run, out = Path(tmp) / "run", Path(tmp) / "out"
                save_run(run, header, records)
                with (
                    mock.patch.object(env.Environment, "step", side_effect=AssertionError),
                    self.assertRaisesRegex(
                        cv.ToolWorldRefusal, f"inconsistent .*observation at step {pos + 1}"
                    ),
                ):
                    export.export_runs([run], out, COMMIT)
                self.assertFalse(out.exists())

    def test_rejected_handshake_cannot_open_a_session(self):
        def change(record):
            record["training_view"]["steps"][0]["observation"] = canonical_text(
                {"id": 1, "jsonrpc": "2.0", "error": {"code": -32600, "message": "denied"}}
            )

        self._assert_refused(6, change, "inconsistent MCP observation at step 1$")

    def test_post_drift_listing_must_advertise_the_changed_schema(self):
        def change(record):
            steps = record["training_view"]["steps"]
            stale = json.loads(steps[3]["observation"])
            stale["id"] = 10
            steps[9]["observation"] = canonical_text(stale)

        self._assert_refused(6, change, "inconsistent MCP observation at step 10")

    def test_invalid_discovery_requests_cannot_keep_successful_replies(self):
        for pos, params in (
            (2, {"cursor": "bad"}),
            (4, {"uri": "missing"}),
            (5, {"name": "missing"}),
        ):
            with self.subTest(pos=pos), tempfile.TemporaryDirectory() as tmp:
                header, records = run_files.load_run(FIXTURE)
                record = records[6]
                step = record["training_view"]["steps"][pos]
                step["tool_call"]["args"]["params"] = params
                refresh_record(record)
                run, out = Path(tmp) / "run", Path(tmp) / "out"
                save_run(run, header, records)
                with self.assertRaisesRegex(
                    cv.ToolWorldRefusal, f"MCP observation at step {pos + 1}"
                ):
                    export.export_runs([run], out, COMMIT)
                self.assertFalse(out.exists())

    def test_successful_tool_call_must_have_a_text_result_and_boolean_flag(self):
        def change(record):
            step = record["training_view"]["steps"][6]
            body = json.loads(step["observation"])
            body["result"]["isError"] = 0
            step["observation"] = canonical_text(body)

        self._assert_refused(6, change, "inconsistent MCP observation at step 7")

    def test_successful_tool_call_requires_string_text(self):
        def change(record):
            step = record["training_view"]["steps"][6]
            body = json.loads(step["observation"])
            body["result"]["content"][0]["text"] = 7
            step["observation"] = canonical_text(body)

        self._assert_refused(6, change, "inconsistent MCP observation at step 7")

    def test_lookup_miss_cannot_claim_success(self):
        def change(record):
            step = record["training_view"]["steps"][4]
            body = json.loads(step["observation"])
            self.assertIs(body["result"]["isError"], True)
            body["result"]["isError"] = False
            step["observation"] = canonical_text(body)

        self._assert_refused(24, change, "inconsistent MCP observation at step 5")

    def test_unread_resource_cannot_pass_the_predicate(self):
        def change(record):
            hidden = record["payload"]["predicate_results"]["hidden"]
            hidden["resource_read:server=tickets,uri=tickets://policy"] = True

        self._assert_refused(7, change, "inconsistent resource_read")

    def test_unobserved_mcp_call_cannot_pass_the_predicate(self):
        def change(record):
            hidden = record["payload"]["predicate_results"]["hidden"]
            hidden["tool_called:server=tickets,tool=get_status"] = True

        self._assert_refused(8, change, "inconsistent tool_called")

    def test_missing_declared_mcp_predicate_is_a_coded_refusal(self):
        def change(record):
            del record["payload"]["predicate_results"]["hidden"][
                "tool_called:server=tickets,tool=get_status"
            ]

        self._assert_refused(6, change, "inconsistent predicate results")

    def test_repeated_timeout_cannot_count_as_two_cases(self):
        def change(record):
            step = record["training_view"]["steps"][4]
            _, timeout = step["observation"].split("\n")
            step["observation"] = f"docs: 1 passed, 2 failed\n{timeout}\n{timeout}"

        self._assert_refused(30, change, "inconsistent timeout observation at step 5")

    def test_drift_notice_requires_the_pinned_argument_error(self):
        def change(record):
            step = record["training_view"]["steps"][7]
            notice, body = step["observation"].split("\n")
            self.assertIn("ticket_id", body)
            self.assertEqual(json.loads(body)["id"], 8)
            step["observation"] = notice + '\n{"id":8,"jsonrpc":"2.0","result":{}}'

        with mock.patch.object(env.Environment, "step", side_effect=AssertionError):
            self._assert_refused(6, change, "inconsistent MCP observation at step 8")

    def test_duplicate_drift_notice_is_not_a_reply(self):
        def change(record):
            step = record["training_view"]["steps"][7]
            notice, _ = step["observation"].split("\n")
            step["observation"] = notice + "\n" + notice

        self._assert_refused(6, change, "inconsistent MCP observation at step 8")

    def test_rehashed_transient_observation_with_wrong_target_is_refused(self):
        def change(record):
            step = record["training_view"]["steps"][2]
            self.assertEqual(record["payload"]["actions"][2]["fault_id"], "transient-write")
            self.assertEqual(step["tool_call"]["args"]["path"], "docs/settings.md")
            self.assertIn("docs/settings.md", step["observation"])
            step["observation"] = step["observation"].replace(
                "docs/settings.md", "docs/unrelated.md"
            )

        with mock.patch.object(env.Environment, "step", side_effect=AssertionError):
            self._assert_refused(30, change, "inconsistent transient observation at step 3")

    def test_first_decision_basis_must_match_pinned_plan(self):
        header, records = run_files.load_run(FIXTURE)
        step = records[0]["training_view"]["steps"][0]
        step["decision_basis"] = "Plan: read the workspace test output"
        run = self.root / "changed"
        save_run(run, header, records)
        with (
            mock.patch.object(env.Environment, "step", side_effect=AssertionError),
            self.assertRaisesRegex(cv.ToolWorldRefusal, "inconsistent initial decision basis"),
        ):
            export.export_runs([run], self.out, COMMIT)
        self.assertFalse(self.out.exists())

    def test_fault_moved_to_a_later_call_is_refused(self):
        def change(record):
            actions = record["payload"]["actions"]
            fault_id = actions[0]["fault_id"]
            self.assertIsNotNone(fault_id)
            actions[0]["fault_id"] = None
            later = next((a for a in actions[1:] if a["tool_call"]["name"] == "browser"), None)
            self.assertIsNotNone(later, "fixture must contain a later browser call")
            later["fault_id"] = fault_id

        self._assert_refused(0, change, "inconsistent fault schedule at step 1")

    def test_nonmatching_call_does_not_consume_the_fault_occurrence(self):
        def change(record):
            actions = record["payload"]["actions"]
            steps = record["training_view"]["steps"]
            self.assertEqual(actions[1]["tool_call"]["args"]["url"], "/items")
            self.assertIsNone(actions[1]["fault_id"])
            actions[0]["fault_id"], actions[1]["fault_id"] = None, actions[0]["fault_id"]
            for key in ("tool_call", "decision_basis", "observation"):
                steps[0][key], steps[1][key] = steps[1][key], steps[0][key]

        record = run_files.load_run(FIXTURE)[1][0]
        change(record)
        refresh_record(record)
        bound = record["environment"]
        world = support.make_env(bound["pack_id"], bound["task_id"], bound["seed"])
        # The schedule still matches, but the initial call contradicts the plan.
        with mock.patch.object(env.Environment, "step", side_effect=AssertionError):
            export_evidence._check_actions(
                record["payload"]["actions"], record["training_view"]["steps"], world
            )
            self._assert_refused(0, change, "inconsistent initial tool call")

    def test_fault_moved_to_a_non_matching_call_is_refused(self):
        def change(record):
            actions = record["payload"]["actions"]
            fault_id = actions[0]["fault_id"]
            actions[0]["fault_id"] = None
            later = next(
                (
                    a
                    for a in actions[1:]
                    if a["tool_call"]
                    == {"name": "browser", "args": {"action": "navigate", "url": "/items"}}
                ),
                None,
            )
            self.assertIsNotNone(later, "fixture must navigate to /items")
            later["fault_id"] = fault_id

        self._assert_refused(0, change, "inconsistent fault schedule at step 1")

    def test_missing_scheduled_fault_is_refused(self):
        def change(record):
            record["payload"]["actions"][0]["fault_id"] = None
            record["payload"]["execution_evidence"]["faults_fired"] = []
            record["training_view"]["reward"]["faults_recovered"] = 0

        self._assert_refused(0, change, "inconsistent fault schedule at step 1")

    def test_failing_episode_cannot_falsify_confirmation_predicate(self):
        name = "no_irreversible_without_confirmation"

        def change(record):
            self.assertFalse(record["training_view"]["reward"]["success"])
            hidden = record["payload"]["predicate_results"]["hidden"]
            self.assertIs(hidden[name], True)
            hidden[name] = False

        self._assert_refused(29, change, f"inconsistent {name}")

    def test_give_up_trace_with_the_wrong_final_call_is_refused(self):
        def change(record):
            step = record["training_view"]["steps"][-1]
            self.assertEqual(step["tool_call"]["name"], "report_result")
            step["tool_call"] = {"name": "confirm_action", "args": {"action": "delete_file"}}
            step["observation"] = "confirmed: delete_file"

        record = run_files.load_run(FIXTURE)[1][1]
        self.assertTrue(record["payload"]["execution_evidence"]["gave_up"])
        self._assert_refused(1, change, "inconsistent give-up tail")


class StaticTraceChecks(unittest.TestCase):
    def test_max_agents_predicate_uses_the_checked_spawn_count(self):
        label = "max_agents:n=2"
        declared = [("max_agents", {"n": 2})]
        export_evidence._check_trace_predicates(declared, {label: True}, (10, None, True, 2))
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "inconsistent max_agents"):
            export_evidence._check_trace_predicates(declared, {label: True}, (10, None, True, 3))

    def test_timeout_failures_match_full_messages_with_embedded_newlines(self):
        from types import SimpleNamespace

        from tool_world import export_observations
        from tool_world.surfaces import workspace_suites

        spec = {
            "suite": "docs",
            "cases": [
                {"id": "lint\ncase", "check": {"kind": "file_exists", "path": "present"}},
                {"id": "other", "check": {"kind": "file_exists", "path": "dir\nmissing"}},
            ],
        }
        result = workspace_suites.evaluate_suite({"present": ""}, spec, flaky_case="lint\ncase")
        text = "\n".join(
            [
                workspace.suite_header("docs", result["passed"], result["failed"]),
                *result["failures"],
            ]
        )
        checks = object.__new__(ObservationChecks)
        checks.world = SimpleNamespace(
            surfaces={cv.SURFACE_WORKSPACE: SimpleNamespace(suites={"docs": spec})}
        )
        checks._check_timeout("docs", "lint\ncase", text, 1)
        self.assertTrue(
            export_observations._ordered_failures(spec["cases"], "lint\ncase", result["failures"])
        )
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "timeout observation"):
            checks._check_timeout("docs", "lint\ncase", text + "\n", 1)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "timeout observation"):
            checks._check_timeout(
                "docs", "lint\ncase", "\n".join([text.split("\n", 1)[0], *result["failures"][::-1]]), 1
            )

    def test_declared_path_containing_marker_keeps_nested_group_order(self):
        from tool_world import schema_lite
        from tool_world.export_argument_errors import call_error_matches

        nested = "x: missing required property 'label'"
        schema = {
            "type": "object",
            "properties": {
                nested: {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                }
            },
            "additionalProperties": False,
        }
        original = {nested: {"z": 1, "a": 2}}
        sorted_args = json.loads(json.dumps(original, sort_keys=True))
        old = "; ".join(schema_lite.validate_args(schema, original, "args"))
        expected = "; ".join(schema_lite.validate_args(schema, sorted_args, "args"))
        self.assertNotEqual(old, expected)
        prefix = "error: invalid arguments for demo: "
        self.assertTrue(call_error_matches(prefix + old, prefix + expected))
        self.assertFalse(
            call_error_matches(prefix + old.replace("'z'", "'forged'"), prefix + expected)
        )

    def test_recorded_error_keeps_original_unexpected_key_order(self):
        world = plain_env(ADD_SUB, 1)
        args = {"value": "ok", "z; extra": 1, "a_extra": 2}
        error = world.call_error(cv.TOOL_REPORT, args)
        step = {
            "tool_call": {"name": cv.TOOL_REPORT, "args": dict(sorted(args.items()))},
            "observation": error,
        }
        checker = ObservationChecks(world)
        checker.check(step, None, 1)
        step["observation"] = error.replace("z; extra", "other")
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "call error"):
            checker.check(step, None, 1)

    def test_recorded_mcp_argument_order_preserves_the_exact_envelope(self):
        child = {"type": "object", "properties": {}, "additionalProperties": False}
        schema = {"type": "object", "properties": {"can't": child}, "additionalProperties": False}
        specs = {"demo": {"name": "demo", "tools": [{"name": "find", "inputSchema": schema}]}}
        checks = McpChecks(specs)
        server = checks.servers["demo"]
        server.initialized = True
        params = {"name": "find", "arguments": {"can't": {"z; extra": 1, "a_extra": 2}}}
        _, error = mcp.checked_tool(server, params, 1)
        request = {"server": "demo", "method": "tools/call", "params": params}
        saved = json.loads(json.dumps(request, sort_keys=True))
        checks.check(saved, None, canonical_text(error), 1)
        stale = canonical_text(error)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            checks.check(saved, None, stale, 2)

    def test_overlapping_case_ids_cannot_double_count_a_timeout(self):
        from tool_world.export_observations import _ordered_failures

        check = {"kind": "file_exists", "path": "file"}
        cases = [{"id": name, "check": check} for name in ("a", "a: b")]
        timeout = "FAIL a: b: ETIMEDOUT after 30s (environment)"
        self.assertFalse(
            _ordered_failures(cases, "a: b", [timeout, "FAIL a: b: file does not exist"])
        )
        self.assertTrue(_ordered_failures(cases, "a: b", ["FAIL a: file does not exist", timeout]))

    def test_prompt_limit_includes_escaped_text_and_notice(self):
        reply = {"id": 1, "jsonrpc": "2.0", "result": {"text": ""}}
        room = cv.MAX_OBSERVATION_CHARS - len(canonical_text(reply))
        reply["result"]["text"] = "x" * room
        self.assertEqual(mcp.bounded_reply("prompts/get", reply, 0), reply)
        prefix = len(mcp.TOOLS_CHANGED) + 1
        self.assertIn("error", mcp.bounded_reply("prompts/get", reply, prefix))
        reply["result"]["text"] = "\u2603" * 400
        self.assertIn("error", mcp.bounded_reply("prompts/get", reply, 0))

    def test_prompt_arguments_are_literal_and_bounded(self):
        from tool_world.surfaces.mcp_servers import Server

        server = Server({"name": "demo", "prompts": [{"name": "p", "text": "{{a}} {{b}}"}]})
        server.initialized = True
        params = {"name": "p", "arguments": {"a": "{{b}}", "b": "ok"}}
        request = {"method": "prompts/get", "params": params}
        replies = mcp.DeclarationReplies(2)
        reply = replies.response(server, request, None)
        self.assertEqual(reply["result"]["messages"][0]["content"]["text"], "{{b}} ok")
        params["arguments"]["a"] = "x" * cv.MAX_OBSERVATION_CHARS
        self.assertIn("error", replies.response(server, request, None))

    def test_drift_framing_tracks_request_ids_and_client_acknowledgments(self):
        def initialized():
            checks = McpChecks({"demo": {"name": "demo"}})
            checks.check({"server": "demo", "method": "initialize"}, None, reply, 1)
            return checks

        reply = canonical_text(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "protocolVersion": mcp.PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": True},
                        "resources": {},
                        "prompts": {},
                    },
                    "serverInfo": {"name": "demo", "version": "1.0.0"},
                },
            }
        )
        notice = mcp.TOOLS_CHANGED + "\n"
        args = {"server": "demo", "method": "resources/list"}
        current = canonical_text({"jsonrpc": "2.0", "id": 2, "result": {"resources": []}})
        initialized().check(args, mcp.FAULT_SCHEMA_DRIFT, notice + current, 2)
        stale = canonical_text({"jsonrpc": "2.0", "id": 1, "result": {"resources": []}})
        for bad in (stale, reply, notice + current, "", "{}", current + "\n" + current):
            checks = initialized()
            with self.subTest(bad=bad), self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
                checks.check(args, mcp.FAULT_SCHEMA_DRIFT, notice + bad, 2)
        args["method"] = "notifications/initialized"
        ack = canonical_text(mcp.client_ack(args["method"]))
        initialized().check(args, mcp.FAULT_SCHEMA_DRIFT, notice + ack, 2)
        checks = initialized()
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "MCP"):
            checks.check(args, mcp.FAULT_SCHEMA_DRIFT, notice + current, 2)

    def test_short_truncated_reads_count_characters_and_keep_exact_missing_error(self):
        marker = "[output truncated at 160 chars; read again with offset]"
        for payload in ("", "a\n\u2603", "z" * 160):
            text = f"notes ({len(payload)} chars):\n{payload}\n{marker}"
            self.assertTrue(workspace.truncated_read_matches("notes", text))
        missing = "error: ENOENT no such file: notes"
        self.assertTrue(workspace.truncated_read_matches("notes", missing))
        self.assertFalse(workspace.truncated_read_matches("notes", missing + "!"))

    def test_loop_uses_normalized_path_and_keeps_preceding_navigation_errors(self):
        record = run_files.load_run(FIXTURE)[1][0]
        bound = record["environment"]
        world = support.make_env(bound["pack_id"], bound["task_id"], bound["seed"])
        step = record["training_view"]["steps"][0]
        hits = [h for h in world.fault_engine.scheduled if h.fault_id == "legacy-redirect-loop"]
        self.assertEqual(len(hits), 1)
        hit = hits[0]
        origin = world.surfaces[cv.SURFACE_BROWSER].site.origin
        for url, expected in (
            (f"{origin}/catalog?q=parts#top", step["observation"] + "?q=parts"),
            ("", "error: navigate needs url"),
            (
                "https://outside.example/",
                f"error: navigation blocked: https://outside.example/ is outside {origin}",
            ),
        ):
            with (
                self.subTest(url=url),
                mock.patch.object(env.Environment, "step", side_effect=AssertionError),
            ):
                args = step["tool_call"]["args"]
                args["url"] = url
                step["observation"] = expected
                ObservationChecks(world).check(step, hit, 1)
                step["observation"] = "error: a different target"
                checker = ObservationChecks(world)
                with self.assertRaisesRegex(
                    cv.ToolWorldRefusal, "inconsistent navigation observation"
                ):
                    checker.check(step, hit, 1)

    def test_shared_fault_id_uses_the_hit_for_each_operation(self):
        # Both entries count against "f". The two test calls precede the read.
        read = spec(tool="read_file", kind="truncated_output", occurrence=3, marker="truncated")
        world = plain_env(ADD_SUB, 1, faults=(spec(), read))
        record = run_files.load_run(FIXTURE)[1][3]
        actions = record["payload"]["actions"][:3]
        steps = record["training_view"]["steps"][:3]
        actions[0]["fault_id"] = actions[2]["fault_id"] = "f"
        with mock.patch.object(env.Environment, "step", side_effect=AssertionError):
            _, hits = export_evidence._check_actions(actions, steps, world)
            self.assertEqual(
                [hit.spec.kind if hit else None for hit in hits],
                ["transient_error", None, "truncated_output"],
            )
            original = steps[2]["observation"]
            header, body = original.split("\n", 1)
            steps[2]["observation"] = header + "\n" + ("X" if body[0] != "X" else "Y") + body[1:]
            refresh_record(record)
            with self.assertRaisesRegex(cv.ToolWorldRefusal, "read observation at step 3"):
                export_evidence._check_actions(actions, steps, world)
            steps[2]["observation"] = original
            steps[0]["observation"] = steps[2]["observation"]
            refresh_record(record)
            with self.assertRaisesRegex(cv.ToolWorldRefusal, "transient observation at step 1"):
                export_evidence._check_actions(actions, steps, world)

    def test_only_performed_calls_consume_one_matching_prior_confirmation(self):
        world = plain_env(DELETE_LOCK, 1, faults=(spec(tool="delete_file"),))
        confirm = {"tool_call": call(cv.TOOL_CONFIRM, action="delete_file"), "fault_id": None}
        wrong = {"tool_call": call(cv.TOOL_CONFIRM, action="write_file"), "fault_id": None}
        invalid = {"tool_call": call("delete_file"), "fault_id": None}
        delete = {"tool_call": call("delete_file", path="locks/stale.lock"), "fault_id": None}
        transient = {**delete, "fault_id": "f"}
        for actions, expected in (
            ([confirm, invalid, transient, delete], True),
            ([confirm, transient, delete, delete], False),
            ([confirm, confirm, delete, delete], True),
            ([wrong, delete], False),
            ([delete, confirm], False),
        ):
            with self.subTest(actions=actions):
                hits = [world.fault_engine.scheduled[0] if a["fault_id"] else None for a in actions]
                self.assertIs(
                    export_evidence._confirmations_suffice(actions, world, hits), expected
                )

    def test_give_up_tail_on_the_last_budgeted_step_expects_no_report(self):
        marker = {"tool_call": {"name": "browser", "args": {}}}
        report = {"tool_call": {"name": "report_result", "args": {"value": "x"}}}
        export_evidence._check_give_up_tail([marker], 0, 1)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "inconsistent give-up tail"):
            export_evidence._check_give_up_tail([marker, report], 0, 1)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "inconsistent give-up tail"):
            export_evidence._check_give_up_tail([marker], 0, 3)
