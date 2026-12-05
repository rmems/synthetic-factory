#!/usr/bin/env python3
"""Native Hyperagent website artifact ingestion contracts."""

import hashlib
import importlib
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "pipelines"))
sys.path.insert(0, str(REPO / "tests"))

fixtures = importlib.import_module("test_model_channel")
hyperagent_web = importlib.import_module("model_channel.hyperagent_web")
hyperagent_web_types = importlib.import_module("model_channel.hyperagent_web_types")
cli = importlib.import_module("model_channel.cli")

HYPERAGENT_EVIDENCE = fixtures.HYPERAGENT_EVIDENCE
TASK = fixtures.TASK
episode_payload = fixtures.episode_payload
generate = fixtures.generate
policy = fixtures.policy

ROW = policy.reviewed_row(hyperagent_web.WEB_ROW_PATH_ID)


def web_bundle(root: Path, records=None, **manifest_overrides):
    if records is None:
        records = [episode_payload()]
    task_digest = generate.task_sha256(TASK)
    lines = []
    for index, record in enumerate(records, 1):
        lines.append(
            json.dumps(
                {
                    "schema": "hyperagent-web-record-v1",
                    "thread_id": "thread-web-fixture",
                    "generated_at": f"2026-12-05T02:00:0{index}Z",
                    "model_identity": "DeepSeek V4.1 Flash",
                    "prompt_task_sha256": task_digest,
                    "record": record,
                },
                separators=(",", ":"),
            )
        )
    records_path = root / "episodes.jsonl"
    records_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    manifest = {
        "schema": "hyperagent-web-manifest-v1",
        "thread_id": "thread-web-fixture",
        "generated_at": "2026-12-05T02:00:00Z",
        "model_identity": "DeepSeek V4.1 Flash",
        "prompt_task_sha256": task_digest,
        "records_artifact": {
            "filename": "episodes.jsonl",
            "sha256": hashlib.sha256(records_path.read_bytes()).hexdigest(),
            "record_count": len(records),
        },
    }
    manifest.update(manifest_overrides)
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return records_path, manifest_path


def ingest(records_path, manifest_path, provider_evidence=None):
    approval = hyperagent_web.load_approval(HYPERAGENT_EVIDENCE)
    artifacts = hyperagent_web.WebArtifactPaths(
        records_jsonl=records_path,
        manifest=manifest_path,
        provider_evidence=provider_evidence,
    )
    return hyperagent_web.ingest_web_artifacts(
        task=TASK,
        artifacts=artifacts,
        row=ROW,
        approval=approval,
    )


class HyperagentWebIngestionTests(unittest.TestCase):
    def test_web_artifact_ingestion_preserves_unresolved_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            records_path, manifest_path = web_bundle(Path(temp))
            records = ingest(records_path, manifest_path)
        self.assertEqual(len(records), 1)
        meta = records[0]["meta"]
        self.assertEqual(meta["generation_surface"], "hyperagent_web")
        self.assertNotEqual(meta["generation_surface"], "hyperagent_mcp_thread")
        self.assertEqual(meta["generator"], "hyperagent-web-deepseek-v4.1-flash")
        self.assertNotEqual(meta["generator"], "hyperagent-deepseek-v4.1-flash")
        self.assertEqual(
            policy.reviewed_row(fixtures.FLASH_HYPERAGENT)["generation_surface"],
            "hyperagent_mcp_thread",
        )
        self.assertEqual(meta["hyperagent_thread_id"], "thread-web-fixture")
        self.assertEqual(meta["generated_at"], "2026-12-05T02:00:01Z")
        self.assertEqual(meta["hyperagent_model_identity_reported"], "DeepSeek V4.1 Flash")
        self.assertEqual(meta["model_revision"], "unresolved")
        self.assertEqual(meta["model_revision_status"], "unresolved")
        self.assertEqual(meta["training_admission"], "blocked_unresolved_provenance")
        self.assertEqual(meta["hyperagent_web_approval_status"], "unresolved")
        self.assertEqual(len(meta["hyperagent_records_artifact_sha256"]), 64)
        self.assertEqual(len(meta["hyperagent_manifest_sha256"]), 64)
        self.assertNotIn("serving_provider", meta)
        self.assertEqual(records[0]["_generation"]["usage"], {})
        evidence = ROW["source_license_evidence"]
        payload = (REPO / evidence["hyperagent_web_scope_review_path"]).read_bytes()
        self.assertEqual(
            hashlib.sha256(payload).hexdigest(),
            evidence["hyperagent_web_scope_review_sha256"],
        )

    def test_untrusted_provider_claims_in_generated_meta_do_not_survive(self):
        record = episode_payload(
            meta={
                "serving_provider": "DeepSeek",
                "hyperagent_provider_evidence_sha256": "0" * 64,
                "hyperagent_provider_evidence_source": "model invented evidence",
                "hyperagent_provider_evidence_captured_at": "2026-12-05T02:05:00Z",
            }
        )
        with tempfile.TemporaryDirectory() as temp:
            records_path, manifest_path = web_bundle(Path(temp), [record])
            records = ingest(records_path, manifest_path)
        meta = records[0]["meta"]
        for key in hyperagent_web.PROVIDER_CLAIM_KEYS:
            self.assertNotIn(key, meta)
        self.assertEqual(meta["hyperagent_serving_provider_status"], "unresolved")

    def test_duplicate_episode_ids_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            records_path, manifest_path = web_bundle(
                Path(temp), [episode_payload(), episode_payload()]
            )
            with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "duplicates episode id"):
                ingest(records_path, manifest_path)

    def test_failed_multi_record_web_ingest_reconciles_rejected_count(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records_path, manifest_path = web_bundle(root, [episode_payload(), episode_payload()])
            wrong_task = dict(TASK)
            wrong_task["goal"] = "different task"
            task_path = root / "wrong-task.json"
            task_path.write_text(json.dumps(wrong_task), encoding="utf-8")
            stdout, stderr = sys.modules["io"].StringIO(), sys.modules["io"].StringIO()
            argv = [
                "ingest-hyperagent-web",
                "--task",
                str(task_path),
                "--records-jsonl",
                str(records_path),
                "--manifest",
                str(manifest_path),
                "--hyperagent-evidence",
                str(HYPERAGENT_EVIDENCE),
                "--out",
                str(root / "out"),
                "--json",
            ]
            with (
                unittest.mock.patch("sys.stdout", stdout),
                unittest.mock.patch("sys.stderr", stderr),
            ):
                code = cli.run(argv)
            self.assertEqual(code, 2)
            summary = json.loads(stdout.getvalue())
            self.assertEqual(
                (summary["attempted"], summary["accepted"], summary["rejected"]),
                (2, 0, 2),
            )

    def test_independent_provider_evidence_verifies_revision_without_inventing_usage(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records_path, manifest_path = web_bundle(root)
            evidence = root / "provider-evidence.json"
            evidence.write_text(
                json.dumps(
                    {
                        "schema": "hyperagent-web-provider-evidence-v1",
                        "provider": "DeepSeek",
                        "model_identity": "DeepSeek V4.1 Flash",
                        "model_revision": hyperagent_web_types.DEEPSEEK_FLASH_1017_REVISION,
                        "records_artifact_sha256": hashlib.sha256(
                            records_path.read_bytes(),
                        ).hexdigest(),
                        "captured_at": "2026-12-05T02:05:00Z",
                        "source": "https://provider.example/model-response",
                    }
                )
            )
            records = ingest(records_path, manifest_path, evidence)
            evidence_sha = hashlib.sha256(evidence.read_bytes()).hexdigest()
        meta = records[0]["meta"]
        self.assertEqual(meta["model_revision"], hyperagent_web_types.DEEPSEEK_FLASH_1017_REVISION)
        self.assertEqual(meta["model_revision_status"], "independently_verified")
        self.assertEqual(meta["serving_provider"], "DeepSeek")
        self.assertEqual(
            meta["hyperagent_provider_evidence_sha256"],
            evidence_sha,
        )
        self.assertEqual(
            meta["hyperagent_provider_evidence_source"],
            "https://provider.example/model-response",
        )
        self.assertEqual(meta["hyperagent_provider_evidence_captured_at"], "2026-12-05T02:05:00Z")
        self.assertEqual(records[0]["_generation"]["usage"], {})

    def test_unbound_provider_evidence_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records_path, manifest_path = web_bundle(root)
            evidence = root / "provider-evidence.json"
            evidence.write_text(
                json.dumps(
                    {
                        "schema": "hyperagent-web-provider-evidence-v1",
                        "provider": "DeepSeek",
                        "model_identity": "DeepSeek V4.1 Flash",
                        "records_artifact_sha256": "0" * 64,
                        "captured_at": "2026-12-05T02:05:00Z",
                        "source": "https://provider.example/model-response",
                    }
                )
            )
            with self.assertRaisesRegex(
                hyperagent_web.HyperagentWebError,
                "not bound to the records artifact",
            ):
                ingest(records_path, manifest_path, evidence)

    def test_task_provenance_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            records_path, manifest_path = web_bundle(
                Path(temp),
                prompt_task_sha256="0" * 64,
            )
            with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "task provenance"):
                ingest(records_path, manifest_path)

    def test_model_fallback_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            records_path, manifest_path = web_bundle(
                Path(temp),
                model_identity="DeepSeek V4.1 Flash (automatic fallback)",
            )
            with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "model fallback"):
                ingest(records_path, manifest_path)

    def test_tampered_records_artifact_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            records_path, manifest_path = web_bundle(Path(temp))
            records_path.write_bytes(records_path.read_bytes() + b" ")
            with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "SHA-256"):
                ingest(records_path, manifest_path)

    def test_mixed_model_trajectory_fails_closed(self):
        first = episode_payload(id="mc-r01-1")
        second = episode_payload(id="mc-r01-2")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records_path, manifest_path = web_bundle(root, [first, second])
            lines = records_path.read_text().splitlines()
            mixed = json.loads(lines[1])
            mixed["model_identity"] = "OpenAI GPT-5.6"
            lines[1] = json.dumps(mixed, separators=(",", ":"))
            records_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            manifest = json.loads(manifest_path.read_text())
            artifact_sha = hashlib.sha256(records_path.read_bytes()).hexdigest()
            manifest["records_artifact"]["sha256"] = artifact_sha
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "mixed-model"):
                ingest(records_path, manifest_path)

    def test_web_validation_primitives_fail_closed(self):
        types = hyperagent_web_types
        with self.assertRaisesRegex(types.HyperagentWebError, "nonempty field"):
            types._required_text({}, "field", "fixture")
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing.json"
            with self.assertRaisesRegex(types.HyperagentWebError, "unreadable"):
                types._read_confined(missing, "--fixture", "fixture artifact")
        outside = Path("/definitely-outside-the-operator-root.json")
        with self.assertRaisesRegex(types.HyperagentWebError, "fixture"):
            types._read_confined(outside, "--fixture", "fixture artifact")
        with self.assertRaisesRegex(types.HyperagentWebError, "invalid"):
            types._json_object(b"{", "fixture artifact")
        with self.assertRaisesRegex(types.HyperagentWebError, "JSON object"):
            types._json_object(b"[]", "fixture artifact")
        with self.assertRaisesRegex(types.HyperagentWebError, "generation timestamp"):
            types._timestamp("", "fixture artifact")
        with self.assertRaisesRegex(types.HyperagentWebError, "ISO-8601"):
            types._timestamp("2026-12-05T02:00:00", "fixture artifact")
        self.assertFalse(types._lower_hex(None, 64))
        self.assertFalse(types._lower_hex("abc", 64))
        with self.assertRaisesRegex(types.HyperagentWebError, "SHA-256"):
            types._digest("ABC", "fixture artifact")
        with self.assertRaisesRegex(types.HyperagentWebError, "git revision"):
            types._git_revision("ABC", "fixture artifact")
        self.assertFalse(types._positive_int(True))

    def test_web_batch_shape_edges_fail_closed(self):
        self.assertEqual(
            hyperagent_web.artifact_record_count(Path("/missing-web-records.jsonl")),
            0,
        )
        approval = dict(hyperagent_web.load_approval(HYPERAGENT_EVIDENCE))
        approval["channel_transport"] = "hyperagent_web"
        self.assertIn(
            "hyperagent_web",
            hyperagent_web._validate_approval_review(approval, ROW),
        )
        task_digest = generate.task_sha256(TASK)
        manifest = {
            "schema": "hyperagent-web-manifest-v1",
            "thread_id": "thread-web-fixture",
            "generated_at": "2026-12-05T02:00:00Z",
            "model_identity": "DeepSeek V4.1 Flash",
            "prompt_task_sha256": task_digest,
        }
        with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "records_artifact"):
            hyperagent_web._validate_manifest(manifest, task_digest)
        with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "JSON object"):
            hyperagent_web._validate_envelope(
                [],
                line=1,
                manifest={"thread_id": "thread-web-fixture"},
                task_digest=task_digest,
            )
        envelope = {
            "schema": "hyperagent-web-record-v1",
            "thread_id": "thread-web-fixture",
            "model_identity": "DeepSeek V4.1 Flash",
            "prompt_task_sha256": task_digest,
            "generated_at": "2026-12-05T02:00:00Z",
            "record": [],
        }
        with self.assertRaisesRegex(hyperagent_web.HyperagentWebError, "record must be a JSON object"):
            hyperagent_web._validate_envelope(
                envelope,
                line=1,
                manifest={"thread_id": "thread-web-fixture"},
                task_digest=task_digest,
            )

    def test_cli_imports_valid_web_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records_path, manifest_path = web_bundle(root)
            task = root / "task.json"
            task.write_text(json.dumps(TASK))
            out = root / "run"
            status = cli.run(
                [
                    "ingest-hyperagent-web",
                    "--task",
                    str(task),
                    "--records-jsonl",
                    str(records_path),
                    "--manifest",
                    str(manifest_path),
                    "--hyperagent-evidence",
                    str(HYPERAGENT_EVIDENCE),
                    "--out",
                    str(out),
                    "--json",
                ]
            )
            self.assertEqual(status, 0)
            summary = json.loads((out / "RUN.json").read_text())
            candidate = json.loads((out / "candidates.jsonl").read_text().splitlines()[0])
        self.assertEqual(summary["path_id"], hyperagent_web.WEB_ROW_PATH_ID)
        self.assertEqual(summary["accepted"], 1)
        self.assertEqual(candidate["meta"]["generation_surface"], "hyperagent_web")
        self.assertNotIn("_generation", candidate)


if __name__ == "__main__":
    unittest.main()
