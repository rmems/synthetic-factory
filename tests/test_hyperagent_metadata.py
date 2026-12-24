"""Offline checks for the direct Hyperagent metadata contract."""

import copy
import json
import unittest
from pathlib import Path

from pipelines.hyperagent_metadata import validate_metadata


class HyperagentMetadataTests(unittest.TestCase):
    def setUp(self):
        guide = Path(__file__).resolve().parents[1] / "docs/hyperagent-artifact-metadata.md"
        self.metadata = json.loads(
            guide.read_text(encoding="utf-8").split("```json\n")[1].split("```")[0]
        )

    def test_exact_deepseek_labels(self):
        for label in (
            "DeepSeek V4.1 Flash 1214",
            "DeepSeek V4.1 Flash",
            "DeepSeek V4 Pro",
            "DeepSeek V4 Flash",
        ):
            with self.subTest(label=label):
                self.metadata.update(model_identity=label, record_model_identities=[label])
                self.assertEqual(validate_metadata(self.metadata), label)

    def test_invalid_metadata(self):
        for overrides in (
            {"channel": "hyperagent_web"},
            {"channel": "openrouter_api"},
            {"model_identity": "DeepSeek V4.1 Flash 1214 "},
            {"model_identity": "deepseek/deepseek-v4.1-flash-1017"},
            {"record_model_identities": ["DeepSeek V4.1 Flash 1214", "DeepSeek V4.1 Flash"]},
            {"record_model_identities": []},
            {"artifact_sha256": "x" * 64},
            {"generated_at": "2026-12-17T12:00:00"},
            {"evidence": {"serving_route": "unbound provider string"}},
            {"project_training_policy": "allowed"},
            {"export_policy": "allowed"},
            {"generation_surface": "hyperagent_mcp_thread"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                validate_metadata(self.metadata | overrides)

    def test_separate_evidence_references_do_not_lift_blocks(self):
        metadata = copy.deepcopy(self.metadata)
        metadata["evidence"] = {
            "model_revision": "a" * 64,
            "serving_route": "b" * 64,
            "generation_rights": "c" * 64,
            "distillation_rights": "d" * 64,
            "redistribution_rights": "e" * 64,
        }
        self.assertEqual(validate_metadata(metadata), "DeepSeek V4.1 Flash 1214")
        with self.assertRaises(ValueError):
            validate_metadata(metadata | {"export_policy": "allowed"})
