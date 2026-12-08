"""Replay published benign mappings with their exact sealed policy versions."""

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from pipelines import curate_gate_identity_mapping as mappings
from pipelines import curate_identity as identity
from pipelines import curate_parity as parity
from pipelines import curate_parity_policy as policy
from pipelines import curate_parity_replay as parity_replay

FIXTURES = Path(__file__).parent / "fixtures/parity-history"


def published_cases():
    for commit in ("c39669bc", "3b231f45"):
        yield json.loads((FIXTURES / f"identity-{commit}.json").read_text())


class HistoricalParityPolicyTests(unittest.TestCase):
    def test_malformed_source_keys_cannot_match_retained_records(self):
        for path, line in ((None, 1), ("batch.jsonl", "1"), (["batch.jsonl"], 1)):
            with self.subTest(path=path, line=line):
                result = mappings._identity_mapping_gate(
                    [{"source_path": path, "source_line": line}], {("batch.jsonl", 1): {}}
                )
                self.assertFalse(result["passed"])
                self.assertEqual(result["invalid_mappings"], 2)
                self.assertEqual(result["examples"][0]["error"], "retained identity mapping has no output")

    def test_published_mapping_and_identity_tree_replay_without_rewriting(self):
        for cases in published_cases():
            selected = cases[0]["mapping"]["parity_authority"]["policy_sha256"]
            folder, digest = policy.history_entry(selected)
            registry = identity.load_historical_registry(folder / "FACTORY-REGISTRY.json")
            self.assertEqual(registry.sha256, digest)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                shutil.copyfile(folder / "FACTORY-REGISTRY.json", root / "FACTORY-REGISTRY.json")
                mappings = []
                for case in cases:
                    mapping, record = case["mapping"], case["record"]
                    replay = identity.replay_identity_mapping(mapping, registry)
                    self.assertEqual(replay.mapping, mapping)
                    self.assertEqual(replay.record, record)
                    self.assertEqual(parity_replay.check_detail_replay(mapping, record), mapping)
                    mappings.append(mapping)
                    output = root / mapping["source"]["path"]
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_text(mapping["source"]["original"] + "\n")
                (root / "IDENTITY-MANIFEST.json").write_text(json.dumps(mappings))
                identity.validate_identity_tree(root, expected_registry_digest=digest)
                with self.assertRaisesRegex(identity.IdentityTreeError, "current sealed policy"):
                    identity.validate_identity_tree(root)

    def test_unknown_or_mixed_policy_versions_are_rejected(self):
        for cases in published_cases():
            case = cases[0]
            for digest in ("0" * 64, policy.POLICY_SHA256, [], None):
                mapping = copy.deepcopy(case["mapping"])
                mapping["parity_authority"]["policy_sha256"] = digest
                with self.subTest(digest=digest), self.assertRaises((ValueError, parity_replay.GateError)):
                    parity_replay.check_detail_replay(mapping, case["record"])

    def test_historical_parity_row_is_not_live_registry_authority(self):
        for digest in policy.HISTORY:
            for kind in ("hardware_parity", "nir_equivalence"):
                row = policy.reviewed_row(kind, digest)
                with self.subTest(kind=kind), self.assertRaisesRegex(
                    policy.ParityPolicyError, "current sealed policy"
                ):
                    policy.validate_registry_row(row)

    def test_historical_registry_row_cannot_mix_versions_or_expand_rights(self):
        for digest in policy.HISTORY:
            for kind in ("hardware_parity", "nir_equivalence"):
                original = policy.reviewed_row(kind, digest)
                for key, value in (("generator_version", "sha256:" + "0" * 64),
                                   ("project_training_policy", "allowed"),
                                   ("parity_policy_sha256", policy.POLICY_SHA256)):
                    row = dict(original, **{key: value})
                    with self.subTest(kind=kind, key=key), self.assertRaises(policy.ParityPolicyError):
                        policy.validate_registry_row(row, allow_historical=True)

    def test_default_current_policy_cannot_relabel_historical_producer(self):
        for cases in published_cases():
            for case in cases:
                record = case["record"]
                source = identity.SourceRecord(record, case["mapping"]["source"]["path"], 1)
                result = identity.curate_record(source)
                self.assertEqual(result.action, "exclude")
                self.assertEqual(result.mapping["reason_codes"], ["identity.parity_invalid"])
                self.assertEqual(result.mapping["details"], ["parity producer differs from sealed policy"])

    def test_archived_policy_requires_exact_sealed_bytes(self):
        selected = next(iter(policy.HISTORY))
        folder, _ = policy.history_entry(selected)
        with tempfile.TemporaryDirectory() as tmp:
            changed = Path(tmp) / "policy.json"
            changed.write_bytes((folder / policy.POLICY_PATH.name).read_bytes() + b" ")
            with self.assertRaises(policy.ParityPolicyError):
                policy._load_sealed_policy(changed, selected)

    def test_historical_registry_does_not_authorize_current_oracle_admission(self):
        from pipelines.oracle_grounded import admission, source_policy

        for cases in published_cases():
            registry = parity_replay.replay_registry(cases[0]["mapping"])
            row = registry.by_path_id["oracle-grounded"]
            self.assertNotEqual(row.procedural_policy_sha256, source_policy.POLICY_SHA256)
            self.assertEqual(admission.row_findings(row)[0][0], "ORACLE_ROUTE_UNAUTHORIZED")
        self.assertEqual(admission.row_findings(identity.default_registry().by_path_id["oracle-grounded"]), [])

    def test_historical_oracle_row_cannot_expand_rights(self):
        from pipelines.oracle_grounded import source_policy

        folder, _ = policy.history_entry(next(iter(policy.HISTORY)))
        registry = json.loads((folder / "FACTORY-REGISTRY.json").read_text())
        rows = [row for row in registry["factories"] if row["path_id"] == "oracle-grounded"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        source_policy.validate_registry_row(row)
        row["catalog_sha256"] = source_policy.POLICY["catalog_sha256"]
        with self.assertRaises(source_policy.SourcePolicyError):
            source_policy.validate_registry_row(row)

    def test_historical_replay_still_rejects_bad_provenance_and_measurements(self):
        for cases in published_cases():
            for case in cases:
                record = case["record"]
                registry = parity_replay.replay_registry(case["mapping"])
                row = registry.by_path_id[record["meta"]["factory"]]
                for field in ("generator_version", "catalog_digest"):
                    changed = copy.deepcopy(record)
                    changed["provenance"][field] = "sha256:" + "0" * 64
                    with self.subTest(field=field), self.assertRaises(policy.ParityPolicyError):
                        parity.admit(changed, row)
                changed = copy.deepcopy(record)
                if record["record_kind"] == "hardware_parity":
                    changed["oracle"]["software"]["spikes"][0][0] ^= 1
                else:
                    executed = [r for r in changed["oracle"]["runtimes"] if r["status"] == "executed"]
                    self.assertTrue(executed, "fixture needs an executed runtime")
                    runtime = executed[0]
                    runtime["outputs"]["spike_count"] += 1
                with self.assertRaises(policy.ParityPolicyError):
                    parity.admit(changed, row)
