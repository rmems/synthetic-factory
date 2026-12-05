#!/usr/bin/env python3
"""Focused Hyperagent harness-envelope validation contracts."""

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_model_channel import (
    FLASH_HYPERAGENT,
    HYPERAGENT_EVIDENCE,
    TASK,
    episode_payload,
    generate,
    hyperagent,
    hyperagent_output,
    policy,
)


class HyperagentValidationTests(unittest.TestCase):
    def test_hyperagent_envelope_validation_fails_closed(self):
        content = json.dumps(episode_payload())
        row = {
            "model_id": "deepseek/deepseek-v4.1-flash-1017",
            "provider": "deepseek",
        }
        task_digest = generate.task_sha256(TASK)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            invalid = root / "invalid.json"
            invalid.write_text("{")
            with self.assertRaisesRegex(hyperagent.HyperagentError, "unreadable or invalid"):
                hyperagent.load_output(invalid)
            non_object = root / "non-object.json"
            non_object.write_text("[]")
            with self.assertRaisesRegex(hyperagent.HyperagentError, "JSON object"):
                hyperagent.load_output(non_object)

            valid = hyperagent.load_output(hyperagent_output(root / "valid.json", content))
            hyperagent.validate_output(valid, row, task_sha256=task_digest)
            for key, value, pattern in (
                ("schema", "other", "unknown Hyperagent thread output schema"),
                ("usage", [], "usage must be an object"),
                ("prompt_task_sha256", " ", "nonempty prompt_task_sha256"),
                ("generated_at", "not-a-time", "timezone-aware ISO-8601"),
                ("serving_provider", "OpenAI", "serving provider does not match"),
                ("model_monitor_status", "not_run", "model_monitor_status must be passed or flagged"),
                ("harness_monitor_status", "not_run", "harness_monitor_status must be passed or flagged"),
                ("manual_review_status", "pending", "manual_review_status must be not_required or approved"),
            ):
                broken = dict(valid)
                broken[key] = value
                with self.assertRaisesRegex(hyperagent.HyperagentError, pattern):
                    hyperagent.validate_output(broken, row, task_sha256=task_digest)

            flagged = dict(valid)
            flagged["model_monitor_status"] = "flagged"
            with self.assertRaisesRegex(hyperagent.HyperagentError, "requires approved manual review"):
                hyperagent.validate_output(flagged, row, task_sha256=task_digest)
            flagged["manual_review_status"] = "approved"
            hyperagent.validate_output(flagged, row, task_sha256=task_digest)

        approval = dict(hyperagent.load_approval(HYPERAGENT_EVIDENCE))
        approval["sha256"] = "0" * 64
        sealed_row = policy.reviewed_row(FLASH_HYPERAGENT)
        with self.assertRaisesRegex(hyperagent.HyperagentError, "differs from the sealed row"):
            hyperagent.validate_approval(approval, sealed_row)
        with self.assertRaisesRegex(hyperagent.HyperagentError, "refusing channel fallback"):
            hyperagent.refuse_fallback(row["model_id"], "deepseek/other")
