"""Issue #152 routing decisions and their replay in the existing compose pipeline."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from pipelines import compose_curated as compose
from pipelines import export_hf, export_replay
from pipelines.semantic_routing import (
    CLASSIFIER_VERSION,
    REASON_AMBIGUOUS,
    REASON_UNKNOWN,
    detect_payload_kind,
    make_routing_record,
    routing_decision,
)

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from compose_curated_test_support import episode, read_jsonl, safety_case, thalamic, write_jsonl

CODING = "rmems/agentic-coding-trajectories"
RELAY = "rmems/thalamic-relay-trajectories"
SWARM = "rmems/multi-agent-ouroboros-swarm"
TURNS = [{"role": "a", "content": "proposal"}, {"role": "b", "content": "review"}]


def _wrap():
    record = thalamic("swarm")
    record["meta"]["factory"] = "multi-agent-ouroboros-swarm"
    return record


class PayloadRouting(unittest.TestCase):
    def test_payload_kind_overrides_source_slug(self):
        for source in (SWARM, CODING):
            with self.subTest(source=source):
                self.assertEqual(
                    routing_decision(_wrap(), source),
                    (RELAY, "reroute", "payload_kind_override"),
                )

    def test_coding_episode_stays_in_coding_lane(self):
        self.assertEqual(
            routing_decision(episode(), CODING), (CODING, "retain", "payload_kind_match")
        )

    def test_non_coding_family_keeps_its_own_authority(self):
        # Safety cases also have goal, steps, outcome, reward and meta.
        self.assertIsNone(detect_payload_kind(safety_case()))
        self.assertEqual(routing_decision(safety_case(), CODING)[:2], (None, "not_applicable"))

    def test_one_dialogue_array_must_contain_both_actors(self):
        for record in (
            {"messages": TURNS[:1], "other": {"transcript": TURNS[1:]}},
            {"turns": [TURNS[0], {"speaker": " a ", "text": "reply"}]},
            {"turns": [TURNS[0], {"speaker": "b", "text": " "}]},
        ):
            with self.subTest(record=record):
                self.assertEqual(
                    routing_decision(record, SWARM), (None, "quarantine", REASON_UNKNOWN)
                )

    def test_nested_conversation_matches_the_swarm_audit(self):
        turns = [{"sender": {"id": "p"}, "utterance": "plan"}, {"agent_id": "q", "text": "review"}]
        self.assertEqual(
            routing_decision({"state": [{"Conversation": turns}]}, SWARM),
            (SWARM, "retain", "payload_kind_match"),
        )

    def test_unknown_and_ambiguous_payloads_are_distinct(self):
        self.assertEqual(
            routing_decision({"opaque": True}, CODING), (None, "quarantine", REASON_UNKNOWN)
        )
        for overlap in (_wrap() | {"messages": TURNS}, episode() | _wrap()):
            with self.subTest(keys=list(overlap)):
                self.assertIsNone(detect_payload_kind(overlap))
                self.assertEqual(
                    routing_decision(overlap, SWARM), (None, "quarantine", REASON_AMBIGUOUS)
                )

    def test_manifest_record_is_deterministic(self):
        args = {
            "source_dataset": SWARM,
            "source_factory": "multi-agent-ouroboros-swarm",
            "source_file": "data/raw/a.jsonl",
            "source_line": 1,
            "source_sha256": "a" * 64,
            "record": _wrap(),
        }
        route = make_routing_record(**args)
        self.assertEqual(route, make_routing_record(**args))
        self.assertEqual(route["target_dataset"], RELAY)
        self.assertEqual(route["classifier_version"], CLASSIFIER_VERSION)


class ComposeRouting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source"
        self.swarm = self.source / "multi-agent-ouroboros-swarm/batch-r01.jsonl"

    def compose(self, name="curated"):
        dest = self.root / name
        summary = compose.compose_run(compose.ComposeRunContext(self.source, dest))
        return summary, read_jsonl(dest / summary["manifest"]["path"])

    def test_manifest_routes_and_counts_preserve_the_original_evidence(self):
        write_jsonl(self.swarm, [_wrap()])
        write_jsonl(self.source / "agentic-coding-trajectory-factory/batch-r01.jsonl", [episode()])
        original = self.swarm.read_bytes()
        summary, entries = self.compose()
        rerun, repeated = self.compose("second")
        self.assertEqual(self.swarm.read_bytes(), original)
        self.assertEqual(entries, repeated)
        self.assertEqual(summary["semantic_routing"], rerun["semantic_routing"])
        self.assertEqual(summary["counts"]["retained"], 2)
        self.assertFalse(summary["rights"]["training_exportable"])
        by_source = {entry["semantic_routing"]["source_dataset"]: entry for entry in entries}
        self.assertEqual(by_source[CODING]["semantic_routing"]["routing_action"], "retain")
        entry = by_source[SWARM]
        route = entry["semantic_routing"]
        self.assertEqual(route["source_factory"], self.swarm.parent.name)
        self.assertEqual(route["source_file"], entry["source_path"])
        self.assertEqual(route["source_line"], 1)
        self.assertEqual(route["source_sha256"], hashlib.sha256(original.rstrip(b"\n")).hexdigest())
        self.assertEqual(route["routing_action"], "reroute")
        self.assertEqual(route["target_dataset"], RELAY)
        self.assertEqual(entry["rights"]["project_training_policy"], "blocked")
        self.assertEqual(
            [
                (row["target_dataset"], row["records"])
                for row in summary["semantic_routing"]["counts"]
            ],
            [(CODING, 1), (RELAY, 1)],
        )

    def test_rerouting_does_not_authorize_an_unapproved_source_kind(self):
        factory = "agentic-coding-trajectory-factory"
        record = _wrap()
        record["meta"]["factory"] = factory
        write_jsonl(self.source / factory / "batch-r01.jsonl", [record])
        summary, (entry,) = self.compose()
        self.assertEqual(entry["semantic_routing"]["target_dataset"], RELAY)
        self.assertEqual(entry["semantic_routing"]["routing_action"], "reroute")
        self.assertEqual(entry["reason_codes"], ["identity.factory_not_authorized_for_kind"])
        self.assertEqual(summary["counts"]["retained"], 0)
        self.assertIsNone(entry["output_path"])

    def test_rerouted_wrap_and_relay_copy_share_one_deduplication_index(self):
        write_jsonl(self.swarm, [_wrap()])
        relay = self.source / "thalamic-trajectory-factory/batch-r01.jsonl"
        write_jsonl(relay, [thalamic("swarm")])
        summary, entries = self.compose()
        self.assertEqual(summary["counts"]["retained"], 1)
        self.assertEqual(summary["exclusions"], {compose.REASON_DUPLICATE_CURATED_RECORD: 1})
        self.assertEqual(
            {entry["semantic_routing"]["target_dataset"] for entry in entries}, {RELAY}
        )
        self.assertEqual(
            {entry["semantic_routing"]["source_dataset"] for entry in entries}, {SWARM, RELAY}
        )
        self.assertEqual(
            export_replay._replay_source_lines(self.source, {}).expected_manifest, entries
        )

    def test_quarantine_keeps_existing_rejections_and_does_not_claim_duplicate_keys(self):
        record = _wrap() | {"messages": TURNS}
        write_jsonl(self.swarm, [record, record, {"opaque": True}])
        summary, entries = self.compose()
        self.assertEqual(summary["counts"]["excluded"], 3)
        for entry in entries[:2]:
            self.assertEqual(entry["reason_codes"], [REASON_AMBIGUOUS])
            self.assertEqual(entry["semantic_routing"]["routing_action"], "quarantine")
            self.assertIsNone(entry["output_id"])
            self.assertNotIn("reward_sidecar_id", entry)
        self.assertEqual(entries[2]["reason_codes"], ["identity.unsupported_record_shape"])
        self.assertEqual(entries[2]["semantic_routing"]["routing_reason"], REASON_UNKNOWN)

    def test_duplicate_keys_and_deep_json_stay_per_line_exclusions(self):
        self.swarm.parent.mkdir(parents=True)
        self.swarm.write_bytes(
            b'{"messages": [], "messages": []}\n'
            + b"[" * 5000
            + b"]" * 5000
            + b"\n"
            + json.dumps(_wrap()).encode()
            + b"\n"
        )
        summary, entries = self.compose()
        self.assertEqual(summary["exclusions"], {compose.REASON_INVALID_JSON: 2})
        self.assertEqual(entries[2]["action"], "retained")
        self.assertEqual(entries[2]["semantic_routing"]["source_line"], 3)

    def test_export_replays_destinations_and_summary_from_source(self):
        write_jsonl(self.swarm, [_wrap()])
        summary, entries = self.compose()
        replay = export_replay._replay_source_lines(self.source, {})
        self.assertEqual(replay.expected_manifest, entries)
        export_replay._require_replayed_counts(replay, summary)
        without_routes = {k: v for k, v in summary.items() if k != "semantic_routing"}
        with self.assertRaisesRegex(export_hf.ExportError, "semantic routing counts"):
            export_replay._require_replayed_counts(replay, without_routes)
        entries[0]["semantic_routing"]["target_dataset"] = SWARM
        with self.assertRaisesRegex(export_hf.ExportError, "compose manifest does not reproduce"):
            export_replay._require_replayed_documents(replay, entries, replay.expected_sidecars)
        summary["semantic_routing"]["counts"][0]["records"] += 1
        with self.assertRaisesRegex(export_hf.ExportError, "semantic routing counts"):
            export_replay._require_replayed_counts(replay, summary)


if __name__ == "__main__":
    unittest.main()
