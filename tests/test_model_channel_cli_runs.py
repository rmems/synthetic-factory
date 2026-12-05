"""CLI generation reports candidate refusals and publishes complete runs."""

import importlib
import json
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest import mock

from pipelines.model_channel import cli, generate, openai_client

_test_model_channel = importlib.import_module("test_model_channel")
FLASH_HYPERAGENT = _test_model_channel.FLASH_HYPERAGENT
HYPERAGENT_EVIDENCE = _test_model_channel.HYPERAGENT_EVIDENCE
NANO = _test_model_channel.NANO
PHI = _test_model_channel.PHI
TASK = _test_model_channel.TASK
episode_payload = _test_model_channel.episode_payload
hyperagent_output = _test_model_channel.hyperagent_output

OUTSIDE_MSG = "outside the working, home and temp trees"

STAMP = "2026-09-18T00:00:00Z"


def completion(content):
    return {"choices": [{"message": {"content": content}}]}


class CandidateRuns(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.task = self.root / "task.json"
        self.task.write_text(json.dumps({**TASK, "schema": {"type": "object"}}))
        self.out = self.root / "out"

    def _run(self, response, *options):
        stdout, stderr = StringIO(), StringIO()
        args = [
            "generate",
            "--path-id",
            NANO,
            "--task",
            str(self.task),
            "--endpoint",
            "http://localhost/v1",
            "--out",
            str(self.out),
            *options,
        ]
        with (
            mock.patch.object(openai_client, "chat_completions", return_value=response) as client,
            mock.patch.object(generate, "utc_now", return_value=STAMP),
            mock.patch("sys.stdout", stdout),
            mock.patch("sys.stderr", stderr),
        ):
            code = cli.run(args)
        return code, stdout.getvalue(), stderr.getvalue(), client

    def test_success_publishes_candidate_and_matching_summary(self):
        runtime = self.root / "runtime.json"
        runtime.write_text(json.dumps({"device": "fixture-device", "require_tool_parser": False}))
        code, stdout, stderr, client = self._run(
            completion(json.dumps(episode_payload())),
            "--runtime-json",
            str(runtime),
            "--json",
        )
        self.assertEqual((code, stderr), (0, ""))
        summary = json.loads(stdout)
        self.assertEqual(summary, json.loads((self.out / "RUN.json").read_text()))
        self.assertEqual(
            (summary["attempted"], summary["accepted"], summary["rejected"]), (1, 1, 0)
        )
        self.assertEqual(summary["produced_at"], STAMP)
        candidate = json.loads((self.out / "candidates.jsonl").read_text())
        self.assertEqual(candidate["meta"]["runtime_device"], "fixture-device")
        self.assertTrue(candidate["meta"]["candidate_only"])
        self.assertNotIn("_generation", candidate)
        self.assertIn('Schema:\n{"type": "object"}', client.call_args.args[2][-1]["content"])

    def test_malformed_completions_publish_refusals_without_candidates(self):
        responses = (
            ({}, "missing choices"),
            ({"choices": []}, "missing choices"),
            ({"choices": [None]}, "missing message"),
            ({"choices": [{"message": None}]}, "missing message"),
            (completion(None), "content is empty"),
            (completion("  "), "content is empty"),
            (completion("[]"), "must be a JSON object"),
            (completion('{"goal":"first","goal":"second"}'), "strict JSON"),
            (completion(json.dumps(episode_payload(steps=[{}]))), "tool_call"),
        )
        for index, (response, reason) in enumerate(responses):
            with self.subTest(reason=reason, response=response):
                out = self.root / f"refused-{index}"
                code, stdout, stderr, _ = self._run(response, "--out", str(out))
                self.assertEqual((code, stderr), (2, ""))
                summary = json.loads(stdout)
                self.assertEqual((summary["accepted"], summary["rejected"]), (0, 1))
                self.assertIn(reason, summary["rejected_reasons"][0])
                self.assertEqual(summary["produced_at"], STAMP)
                self.assertEqual((out / "candidates.jsonl").read_bytes(), b"")
                self.assertEqual(json.loads((out / "RUN.json").read_text()), summary)

    def test_hyperagent_harness_output_publishes_channel_provenance(self):
        output = hyperagent_output(
            self.root / "thread-output.json",
            json.dumps(episode_payload()),
            task=json.loads(self.task.read_text()),
        )
        stdout, stderr = StringIO(), StringIO()
        args = [
            "generate",
            "--path-id", FLASH_HYPERAGENT,
            "--task", str(self.task),
            "--out", str(self.out),
            "--hyperagent-evidence", str(HYPERAGENT_EVIDENCE),
            "--hyperagent-output", str(output),
            "--produced-at", STAMP,
            "--json",
        ]
        with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            code = cli.run(args)
        self.assertEqual((code, stderr.getvalue()), (0, ""))
        summary = json.loads(stdout.getvalue())
        self.assertEqual((summary["accepted"], summary["rejected"]), (1, 0))
        self.assertEqual(summary["generation"]["total_tokens"], 33)
        self.assertEqual(summary["generation"]["serving_providers"], ["DeepSeek"])
        self.assertEqual(summary["generation"]["cost"], 0.00000123)
        candidate = json.loads((self.out / "candidates.jsonl").read_text())
        self.assertEqual(summary["produced_at"], STAMP)
        self.assertEqual(candidate["meta"]["generated_at"], "2026-12-05T01:45:00Z")
        self.assertEqual(candidate["meta"]["channel"], "hyperagent")
        self.assertEqual(candidate["meta"]["hyperagent_thread_id"], "thread-fixture")
        self.assertEqual(candidate["meta"]["serving_provider"], "DeepSeek")
        self.assertEqual(candidate["meta"]["hyperagent_model_monitor_status"], "passed")
        self.assertEqual(candidate["meta"]["hyperagent_harness_monitor_status"], "passed")
        self.assertEqual(candidate["meta"]["hyperagent_manual_review_status"], "not_required")

    def test_missing_openrouter_evidence_refuses_before_network(self):
        code, stdout, stderr, client = self._run({}, "--path-id", PHI)
        self.assertEqual((code, stderr), (2, ""))
        self.assertIn("distillable snapshot", json.loads(stdout)["rejected_reasons"][0])
        client.assert_not_called()

    def test_invalid_task_goal_refuses_before_network(self):
        self.task.write_text('{"goal":null}')
        code, stdout, stderr, client = self._run({})
        self.assertEqual((code, stderr), (2, ""))
        self.assertIn("task.goal", json.loads(stdout)["rejected_reasons"][0])
        client.assert_not_called()

    def test_publication_failure_reports_error_cleans_up_and_allows_retry(self):
        response = completion(json.dumps(episode_payload()))
        with mock.patch.object(generate, "rename_noreplace", side_effect=OSError("rename refused")):
            code, stdout, stderr, _ = self._run(response)
        self.assertEqual((code, stdout), (2, ""))
        self.assertIn("rename refused", stderr)
        self.assertEqual(list(self.root.iterdir()), [self.task])
        self.assertEqual(self._run(response)[0], 0)

    def test_outside_task_is_refused_before_any_sink(self):
        stderr = StringIO()
        with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as raised:
            cli.run(
                [
                    "generate",
                    "--path-id",
                    NANO,
                    "--task",
                    "/etc/passwd",
                    "--endpoint",
                    "http://localhost/v1",
                    "--out",
                    str(self.out),
                ]
            )
        self.assertEqual(raised.exception.code, 2)
        text = stderr.getvalue()
        self.assertIn("error:", text)
        self.assertIn("--task:", text)
        self.assertIn(OUTSIDE_MSG, text)
        self.assertNotIn("passwd", text)
        self.assertFalse(self.out.exists())

    def test_outside_snapshot_is_refused_before_any_sink(self):
        stderr = StringIO()
        with mock.patch("sys.stderr", stderr), self.assertRaises(SystemExit) as raised:
            cli.run(["discover-openrouter", "--snapshot", "/etc/passwd"])
        self.assertEqual(raised.exception.code, 2)
        text = stderr.getvalue()
        self.assertIn("error:", text)
        self.assertIn("--snapshot:", text)
        self.assertIn(OUTSIDE_MSG, text)
        self.assertNotIn("passwd", text)
