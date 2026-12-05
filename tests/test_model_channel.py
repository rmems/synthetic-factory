#!/usr/bin/env python3
"""Local vLLM and OpenRouter-distillable model-channel onboarding."""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
PIPELINES = REPO / "pipelines"
sys.path.insert(0, str(PIPELINES))
sys.path.insert(0, str(REPO / "tests"))

identity = importlib.import_module("curate_identity")
rights_classifier = importlib.import_module("rights_classifier")
rights_policy = importlib.import_module("rights_policy")
round_txn = importlib.import_module("round_txn")
generate = importlib.import_module("model_channel.generate")
hyperagent = importlib.import_module("model_channel.hyperagent")
openrouter = importlib.import_module("model_channel.openrouter")
policy = importlib.import_module("model_channel.source_policy")
vllm_mod = importlib.import_module("model_channel.vllm")
write_records = importlib.import_module("round_txn_test_helpers").write_records

SNAPSHOT = REPO / "tests/fixtures/model-channel/openrouter-distillable-snapshot.json"
TASK = {"goal": "repair a deterministic fixture that fails when the lock file exists"}
NANO = "nemotron-nano-4b-vllm-factory"
PHI = "openrouter-phi-4-factory"
FLASH_OPENROUTER = "openrouter-deepseek-v4.1-flash-factory"
FLASH_HYPERAGENT = "hyperagent-deepseek-v4.1-flash-factory"
HYPERAGENT_EVIDENCE = REPO / "config/model-channel/evidence/hyperagent-deepseek-approval.json"


def episode_payload(**overrides):
    record = {
        "id": "mc-r01-1",
        "goal": TASK["goal"],
        "steps": [
            {
                "decision_basis": "Observation: lock file is present in the fixture",
                "tool_call": {"name": "bash", "args": {"command": "rm lock"}},
                "observation": "removed lock",
            }
        ],
        "outcome": "fixed",
        "reward": {"success": True},
    }
    record.update(overrides)
    return record


def hyperagent_output(path: Path, content: str, task=None, **overrides):
    if task is None:
        task = TASK
    payload = {
        "schema": "hyperagent-thread-output-v1",
        "agent_id": "agent-fixture",
        "thread_id": "thread-fixture",
        "run_id": "run-fixture",
        "model_identity": "deepseek/deepseek-v4.1-flash-1017",
        "serving_provider": "DeepSeek",
        "generated_at": "2026-12-05T01:45:00Z",
        "content": content,
        "prompt_task_sha256": generate.task_sha256(task),
        "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33, "cost": 0.00000123},
    }
    payload.update(overrides)
    path.write_text(json.dumps(payload))
    return path


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        """Count fixture-server traffic without writing it to test output."""
        self.suppressed_log_messages = getattr(self, "suppressed_log_messages", 0) + 1

    def do_GET(self):
        if self.path == "/api/tags":
            tags = self.server.ollama_tags
            body = tags.get("body")
            if body is None:
                body = json.dumps({"models": tags.get("models", [])}).encode("utf-8")
            self.send_response(tags.get("status", 200))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.server.requests.append(json.loads(raw.decode("utf-8")))
        payload = {
            "id": "chatcmpl-fixture",
            "model": self.server.response_model,
            "provider": "fixture-upstream",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": self.server.content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 11,
                "completion_tokens": 22,
                "total_tokens": 33,
                "cost": 0.00000123,
            },
        }
        if getattr(self.server, "omit_provider", False):
            payload.pop("provider", None)
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server:
    def __init__(self, content: str, response_model: str, tags=None):
        self.httpd = HTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.requests = []
        self.httpd.content = content
        self.httpd.response_model = response_model
        self.httpd.ollama_tags = tags or {}
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        host, port = self.httpd.server_address
        self.endpoint = f"http://{host}:{port}/v1"
        return self

    def __exit__(self, *_args):
        self.httpd.shutdown()
        self.thread.join(timeout=2)
        self.httpd.server_close()


class ModelChannelPolicyTests(unittest.TestCase):
    def test_sealed_catalog_matches_committed_registry_rows(self):
        registry = identity.load_registry()
        for row in policy.reviewed_rows():
            loaded = registry.by_path_id[row["path_id"]]
            self.assertEqual(loaded.source_type, "model_channel")
            self.assertEqual(loaded.intended_use, "training_candidate")
            self.assertEqual(loaded.project_training_policy, "allowed")
            self.assertEqual(loaded.training_ready_policy, "never")
            self.assertEqual(loaded.model_id, row["model_id"])
            self.assertEqual(loaded.channel, row["channel"])
            self.assertEqual(loaded.provider, row["provider"])
            self.assertEqual(
                loaded.model_channel_policy_sha256, policy.POLICY_SHA256
            )

    def test_deepseek_flash_rows_pin_existing_evidence_bytes(self):
        pairs = (
            ("license_evidence_path", "license_sha256"),
            ("deepseek_terms_path", "deepseek_terms_sha256"),
            ("deepseek_open_platform_terms_path", "deepseek_open_platform_terms_sha256"),
        )
        for path_id in (FLASH_OPENROUTER, FLASH_HYPERAGENT):
            evidence = policy.reviewed_row(path_id)["source_license_evidence"]
            for path_key, hash_key in pairs:
                with self.subTest(path_id=path_id, evidence=path_key):
                    payload = (REPO / evidence[path_key]).read_bytes()
                    self.assertEqual(hashlib.sha256(payload).hexdigest(), evidence[hash_key])
        openrouter_evidence = policy.reviewed_row(FLASH_OPENROUTER)["source_license_evidence"]
        payload = (REPO / openrouter_evidence["openrouter_terms_path"]).read_bytes()
        self.assertEqual(
            hashlib.sha256(payload).hexdigest(), openrouter_evidence["openrouter_terms_sha256"]
        )

    def test_channels_are_not_conflated_across_same_vendor(self):
        registry = identity.load_registry()
        glimmer = registry.by_path_id["muse-glimmer-30b-local-factory"]
        spark = next(
            (row for row in registry.by_path_id.values() if row.generator == "muse-spark-1.2"),
            None,
        )
        self.assertIsNotNone(spark)
        self.assertEqual((glimmer.provider, glimmer.channel), ("meta", "local_vllm"))
        self.assertEqual((spark.provider, spark.channel), ("meta", "api"))
        self.assertNotEqual(glimmer.rights_profile_id, spark.rights_profile_id)

        local_light = registry.by_path_id["nemotron-lightning-30b-vllm-factory"]
        remote_light = registry.by_path_id["openrouter-nemotron-3.5-lightning-factory"]
        self.assertEqual(local_light.channel, "local_vllm")
        self.assertEqual(remote_light.channel, "openrouter_api")
        self.assertNotEqual(local_light.generator, remote_light.generator)

        granite = registry.by_path_id["granite-4.2-30b-local-factory"]
        self.assertEqual((granite.provider, granite.channel), ("ibm", "local_vllm"))
        ibm_hosted = rights_classifier.classify_rights(
            rights_classifier.RightsRoute(
                provider="ibm",
                channel="api",
                rights_profile_id=rights_policy.HOSTED_FRONTIER_PROFILE_ID,
            ),
            source_sha256="sha256:" + "a" * 64,
            factory_registry_sha256="sha256:" + "b" * 64,
        )
        self.assertEqual(ibm_hosted.project_training_policy, "blocked")

    def test_no_minimax_rows_are_admitted(self):
        registry = identity.load_registry()
        self.assertFalse(
            any("minimax" in row.path_id for row in registry.by_path_id.values())
        )
        self.assertNotIn(
            "minimax/minimax-m3",
            {row["model_id"] for row in policy.reviewed_rows()},
        )

    def test_discover_lists_snapshot_members_without_fossilizing_an_allow_list(self):
        from model_channel import cli as model_cli

        stdout = StringIO()
        with mock.patch("sys.stdout", stdout):
            code = model_cli.run(
                ["discover-openrouter", "--snapshot", str(SNAPSHOT), "--json"]
            )
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        by_id = {item["id"]: item for item in payload["models"]}
        self.assertIn("microsoft/phi-4", by_id)
        self.assertIn("meta-llama/llama-3.3-70b-instruct", by_id)
        self.assertTrue(by_id["microsoft/phi-4"]["in_reviewed_pilot"])
        self.assertFalse(by_id["meta-llama/llama-3.3-70b-instruct"]["in_reviewed_pilot"])
        self.assertEqual(
            payload["authority"], "snapshot_membership_not_hardcoded_allow_list"
        )

    def test_openrouter_snapshot_membership_is_the_authority(self):
        snapshot = openrouter.load_snapshot(SNAPSHOT)
        ids = {item["id"] for item in snapshot["data"]}
        self.assertIn("meta-llama/llama-3.3-70b-instruct", ids)
        self.assertNotIn(
            "meta-llama/llama-3.3-70b-instruct",
            {row["model_id"] for row in policy.reviewed_rows()},
        )
        openrouter.catalog_entry(snapshot, "microsoft/phi-4")
        with self.assertRaisesRegex(openrouter.OpenRouterError, "absent"):
            openrouter.catalog_entry(snapshot, "minimax/minimax-m3")
        with self.assertRaisesRegex(openrouter.OpenRouterError, "alias"):
            openrouter.catalog_entry(snapshot, "~deepseek/deepseek-pro-latest")

    def test_historical_snapshot_is_not_rewritten_by_a_later_catalog(self):
        snapshot = openrouter.load_snapshot(SNAPSHOT)
        first = openrouter.evidence(
            model_id="microsoft/phi-4",
            snapshot=snapshot,
            entry=openrouter.catalog_entry(snapshot, "microsoft/phi-4"),
            terms_sha256="f" * 64,
            underlying_license_sha256="e" * 64,
            generated_at="2026-09-15T05:30:00Z",
        )
        later = {
            "retrieved_at": "2026-09-16T00:00:00Z",
            "sha256": "0" * 64,
            "source_url": snapshot["source_url"],
            "data": tuple(
                item for item in snapshot["data"] if item["id"] != "microsoft/phi-4"
            ),
        }
        with self.assertRaisesRegex(openrouter.OpenRouterError, "absent"):
            openrouter.catalog_entry(later, "microsoft/phi-4")
        self.assertEqual(first["catalog_sha256"], snapshot["sha256"])
        self.assertEqual(first["generated_at"], "2026-09-15T05:30:00Z")

    def test_nvidia_local_and_openrouter_rights_stay_distinct(self):
        digest = "sha256:" + "c" * 64
        local = rights_classifier.classify_rights(
            rights_classifier.RightsRoute(
                "nvidia",
                "local_vllm",
                rights_policy.OPEN_WEIGHT_LOCAL_PROFILE_ID,
            ),
            source_sha256=digest,
            factory_registry_sha256=digest,
        )
        remote = rights_classifier.classify_rights(
            rights_classifier.RightsRoute(
                "nvidia",
                "openrouter_api",
                rights_policy.OPENROUTER_DISTILLABLE_PROFILE_ID,
            ),
            source_sha256=digest,
            factory_registry_sha256=digest,
        )
        hosted = rights_classifier.classify_rights(
            rights_classifier.RightsRoute(
                "nvidia",
                "api",
                rights_policy.HOSTED_FRONTIER_PROFILE_ID,
            ),
            source_sha256=digest,
            factory_registry_sha256=digest,
        )
        self.assertEqual(local.project_training_policy, "allowed")
        self.assertEqual(remote.project_training_policy, "allowed")
        self.assertEqual(hosted.project_training_policy, "blocked")
        unknown = rights_classifier.classify_rights(
            rights_classifier.RightsRoute(
                "anthropic",
                "openrouter_api",
                rights_policy.UNKNOWN_PROVENANCE_PROFILE_ID,
            ),
            source_sha256=digest,
            factory_registry_sha256=digest,
        )
        self.assertEqual(unknown.project_training_policy, "blocked")


class ModelChannelGenerateTests(unittest.TestCase):
    def test_strips_reasoning_and_refuses_self_certification(self):
        dirty = episode_payload(
            thought="hidden plan",
            training_ready=True,
            goal="visible <think>secret</think> goal",
        )
        stripped = generate.strip_untrainable(dirty)
        self.assertNotIn("thought", stripped)
        self.assertNotIn("training_ready", stripped)
        self.assertEqual(stripped["goal"], "visible  goal")
        self.assertTrue(generate.contains_self_certify(dirty))

        content = json.dumps(episode_payload(training_ready=True))
        with (
            _Server(content, "NVIDIA-Nemotron-3-Nano-4B-BF16") as server,
            self.assertRaisesRegex(generate.GenerateError, "self-certify"),
        ):
            generate.generate_candidate(
                NANO, TASK, endpoint=server.endpoint, generated_at="2026-09-15T05:30:00Z"
            )

    def test_local_vllm_candidate_preserves_runtime_provenance(self):
        content = json.dumps(episode_payload())
        runtime = {
            "runtime_version": "vllm-0.11.0",
            "device": "NVIDIA GeForce RTX 4080 Laptop GPU",
            "max_model_len": 8192,
            "require_tool_parser": False,
            "require_reasoning_parser": False,
        }
        with _Server(content, "NVIDIA-Nemotron-3-Nano-4B-BF16") as server:
            record = generate.generate_candidate(
                NANO,
                TASK,
                endpoint=server.endpoint,
                runtime=runtime,
                generated_at="2026-09-15T05:30:00Z",
            )
        self.assertEqual(record["meta"]["factory"], NANO)
        self.assertEqual(record["meta"]["channel"], "local_vllm")
        self.assertEqual(record["meta"]["runtime_device"], runtime["device"])
        self.assertNotIn("thought", record)
        self.assertNotIn("training_ready", record)
        self.assertTrue(record["meta"]["candidate_only"])
        self.assertEqual(record["_generation"]["usage"]["total_tokens"], 33)

    def test_openrouter_refuses_fallback_and_records_distillable_evidence(self):
        content = json.dumps(episode_payload())
        with (
            _Server(content, "microsoft/phi-4:free") as server,
            self.assertRaisesRegex(openrouter.OpenRouterError, "fallback"),
        ):
            generate.generate_candidate(
                PHI,
                TASK,
                endpoint=server.endpoint,
                openrouter_snapshot=SNAPSHOT,
                generated_at="2026-09-15T05:30:00Z",
            )
        with _Server(content, "microsoft/phi-4") as server:
            record = generate.generate_candidate(
                PHI,
                TASK,
                endpoint=server.endpoint,
                openrouter_snapshot=SNAPSHOT,
                generated_at="2026-09-15T05:30:00Z",
            )
            request = server.httpd.requests[0]
        self.assertEqual(request["provider"], {"allow_fallbacks": False})
        self.assertEqual(record["meta"]["channel"], "openrouter_api")
        self.assertEqual(record["meta"]["openrouter_model_id"], "microsoft/phi-4")
        self.assertEqual(
            record["meta"]["is_trainable_text"], "distillable_catalog_membership"
        )
        self.assertEqual(record["meta"]["serving_provider"], "fixture-upstream")

    def test_deepseek_flash_channels_keep_separate_identities(self):
        content = json.dumps(episode_payload())
        stamp = "2026-12-05T01:45:00Z"
        model = "deepseek/deepseek-v4.1-flash-1017"
        with _Server(content, model) as server:
            openrouter_record = generate.generate_candidate(
                FLASH_OPENROUTER,
                TASK,
                endpoint=server.endpoint,
                openrouter_snapshot=SNAPSHOT,
                generated_at=stamp,
            )
        self.assertEqual(openrouter_record["meta"]["channel"], "openrouter_api")
        self.assertEqual(
            openrouter_record["meta"]["canonical_slug"],
            "deepseek/deepseek-v4.1-flash-20261017",
        )
        self.assertEqual(openrouter_record["meta"]["serving_provider"], "fixture-upstream")
        self.assertIn("underlying_terms_sha256", openrouter_record["meta"])

        with tempfile.TemporaryDirectory() as temp:
            output = hyperagent_output(Path(temp) / "hyperagent.json", content)
            hyperagent_record = generate.generate_candidate(
                FLASH_HYPERAGENT,
                TASK,
                hyperagent_evidence=HYPERAGENT_EVIDENCE,
                hyperagent_output=output,
                generated_at=stamp,
            )
        self.assertEqual(hyperagent_record["meta"]["channel"], "hyperagent")
        self.assertEqual(hyperagent_record["meta"]["provider_route"], "hyperagent")
        self.assertEqual(
            hyperagent_record["meta"]["is_trainable_text"],
            "hyperagent_distillation_approval",
        )
        self.assertEqual(hyperagent_record["meta"]["serving_provider"], "DeepSeek")
        self.assertNotEqual(
            openrouter_record["meta"]["factory"], hyperagent_record["meta"]["factory"]
        )
        self.assertNotEqual(
            policy.reviewed_row(FLASH_OPENROUTER)["rights_profile_id"],
            policy.reviewed_row(FLASH_HYPERAGENT)["rights_profile_id"],
        )

    def test_remote_channels_fail_closed_without_serving_provider(self):
        content = json.dumps(episode_payload())
        with _Server(content, "microsoft/phi-4") as server:
            server.httpd.omit_provider = True
            with self.assertRaisesRegex(generate.GenerateError, "serving provider"):
                generate.generate_candidate(
                    PHI,
                    TASK,
                    endpoint=server.endpoint,
                    openrouter_snapshot=SNAPSHOT,
                    generated_at="2026-09-15T05:30:00Z",
                )

    def test_hyperagent_refuses_missing_or_mismatched_harness_output(self):
        content = json.dumps(episode_payload())
        with self.assertRaisesRegex(generate.GenerateError, "channel approval evidence"):
            generate.generate_candidate(
                FLASH_HYPERAGENT,
                TASK,
                generated_at="2026-12-05T01:45:00Z",
            )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(generate.GenerateError, "harness-captured thread output"):
                generate.generate_candidate(
                    FLASH_HYPERAGENT,
                    TASK,
                    hyperagent_evidence=HYPERAGENT_EVIDENCE,
                    generated_at="2026-12-05T01:45:00Z",
                )
            mismatched = hyperagent_output(
                root / "mismatched.json", content, model_identity="deepseek/other"
            )
            with self.assertRaisesRegex(hyperagent.HyperagentError, "model identity"):
                generate.generate_candidate(
                    FLASH_HYPERAGENT,
                    TASK,
                    hyperagent_evidence=HYPERAGENT_EVIDENCE,
                    hyperagent_output=mismatched,
                    generated_at="2026-12-05T01:45:00Z",
                )
            no_vendor = hyperagent_output(
                root / "no-vendor.json", content, serving_provider=" "
            )
            with self.assertRaisesRegex(hyperagent.HyperagentError, "serving_provider"):
                generate.generate_candidate(
                    FLASH_HYPERAGENT,
                    TASK,
                    hyperagent_evidence=HYPERAGENT_EVIDENCE,
                    hyperagent_output=no_vendor,
                    generated_at="2026-12-05T01:45:00Z",
                )

    def test_hyperagent_refuses_output_captured_for_a_different_task(self):
        content = json.dumps(episode_payload())
        with tempfile.TemporaryDirectory() as temp:
            output = hyperagent_output(
                Path(temp) / "wrong-task.json",
                content,
                prompt_task_sha256="0" * 64,
            )
            with self.assertRaisesRegex(hyperagent.HyperagentError, "prompt task"):
                generate.generate_candidate(
                    FLASH_HYPERAGENT,
                    TASK,
                    hyperagent_evidence=HYPERAGENT_EVIDENCE,
                    hyperagent_output=output,
                    generated_at="2026-12-05T01:45:00Z",
                )

    def test_hyperagent_envelope_validation_fails_closed(self):
        content = json.dumps(episode_payload())
        row = {"model_id": "deepseek/deepseek-v4.1-flash-1017"}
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
            ):
                broken = dict(valid)
                broken[key] = value
                with self.assertRaisesRegex(hyperagent.HyperagentError, pattern):
                    hyperagent.validate_output(broken, row, task_sha256=task_digest)

        approval = dict(hyperagent.load_approval(HYPERAGENT_EVIDENCE))
        approval["sha256"] = "0" * 64
        sealed_row = policy.reviewed_row(FLASH_HYPERAGENT)
        with self.assertRaisesRegex(hyperagent.HyperagentError, "differs from the sealed row"):
            hyperagent.validate_approval(approval, sealed_row)
        with self.assertRaisesRegex(hyperagent.HyperagentError, "refusing channel fallback"):
            hyperagent.refuse_fallback(row["model_id"], "deepseek/other")

    def test_vllm_spec_pins_conservative_context_and_refuses_required_parsers(self):
        spec = vllm_mod.launch_spec(
            NANO,
            runtime_version="0.11.0",
            device="NVIDIA GeForce RTX 4080 Laptop GPU",
        )
        self.assertEqual(spec["base_url"], "http://127.0.0.1:8000/v1")
        self.assertEqual(spec["max_model_len"], 8192)
        self.assertEqual(spec["model_id"], "nvidia/NVIDIA-Nemotron-3-Nano-4B-BF16")
        self.assertFalse(spec["require_tool_parser"])
        with self.assertRaisesRegex(vllm_mod.VLLMSpecError, "container digest"):
            vllm_mod.launch_spec(
                NANO,
                runtime_version="0.11.0",
                device="cpu",
                container_image="vllm/vllm-openai:latest",
            )
        with self.assertRaisesRegex(vllm_mod.VLLMSpecError, "max_model_len"):
            vllm_mod.launch_spec(
                NANO,
                runtime_version="0.11.0",
                device="cpu",
                max_model_len=8193,
            )


class ModelChannelRoundTxnTests(unittest.TestCase):
    def _publish(self, slug: str, record: dict) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            factory = Path(tmp) / "outputs" / "raw" / "2099-01-01" / slug
            factory.mkdir(parents=True)
            self.assertNotIn(slug, round_txn.FACTORY_QUOTAS)
            self.assertNotIn(slug, round_txn.AGENTIC_FACTORY_KINDS)
            reservation = round_txn.reserve(factory, 1, 1)
            stage = Path(reservation["staging_dir"])
            write_records(stage / reservation["batch_file"], [record])
            (stage / reservation["notes_file"]).write_text(
                "# Model-channel critique\n\nBounded fixture candidate.\n"
            )
            return round_txn.publish(factory, 1, reservation["token"])

    def test_bounded_local_and_remote_batches_publish(self):
        local = episode_payload(id="nano-r01-1")
        local["meta"] = {"factory": NANO, "round": 1}
        remote = episode_payload(id="phi-r01-1")
        remote["meta"] = {"factory": PHI, "round": 1}
        hyperagent_remote = episode_payload(id="flash-ha-r01-1")
        hyperagent_remote["meta"] = {"factory": FLASH_HYPERAGENT, "round": 1}
        local_manifest = self._publish(NANO, local)
        remote_manifest = self._publish(PHI, remote)
        hyperagent_manifest = self._publish(FLASH_HYPERAGENT, hyperagent_remote)
        self.assertEqual(local_manifest["records"], 1)
        self.assertEqual(remote_manifest["records"], 1)
        self.assertEqual(hyperagent_manifest["records"], 1)



if __name__ == "__main__":
    unittest.main()
