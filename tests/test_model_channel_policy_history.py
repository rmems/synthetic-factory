"""Historical model-channel policy authority coverage."""

from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "pipelines"))

policy = importlib.import_module("model_channel.source_policy")

NANO = "nemotron-nano-4b-vllm-factory"


class ModelChannelPolicyHistoryTests(unittest.TestCase):
    def test_historical_policy_requires_the_reviewed_allowlist(self):
        digest = next(iter(policy.HISTORICAL_POLICY_SHA256S))
        self.assertEqual(policy.historical_policy(digest)["rows"][0]["path_id"], NANO)
        for bad in ("0" * 64, "not-a-digest"):
            with self.subTest(bad=bad), self.assertRaises(policy.SourcePolicyError):
                policy.historical_policy(bad)

    def test_historical_model_channel_row_is_not_live_registry_authority(self):
        digest = next(iter(policy.HISTORICAL_POLICY_SHA256S))
        row = policy.reviewed_row(NANO, digest)
        with self.assertRaisesRegex(policy.SourcePolicyError, "current sealed policy"):
            policy.validate_registry_row(row)
        policy.validate_registry_row(row, allow_historical=True)


if __name__ == "__main__":
    unittest.main()
