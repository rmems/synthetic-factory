"""Replay published benign mappings with their exact sealed policy versions."""

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipelines import curate_gate_identity_mapping as mappings
from pipelines import curate_identity as identity
from pipelines import curate_parity as parity
from pipelines import curate_parity_policy as policy
from pipelines import curate_parity_replay as parity_replay
from pipelines import rights_policy, rights_record, training_audit_rights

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
            folder, digest = policy.history_entry(selected, cases[0]["mapping"]["registry"]["sha256"])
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
                blockers = training_audit_rights.collect_rights_blockers(root)
                self.assertEqual(blockers, [rights_record.research_only_blocker(len(mappings))])
                with self.assertRaisesRegex(identity.IdentityTreeError, "current sealed policy"):
                    identity.validate_identity_tree(root)

    def test_shared_policy_selects_both_pinned_registries_only(self):
        shared_cases, other_cases = published_cases()
        case = shared_cases[0]
        mapping = case["mapping"]
        selected = mapping["parity_authority"]["policy_sha256"]
        source = identity.hash_verified_manifest_source(mapping["source"], 0)
        pins = policy.HISTORY[selected]
        self.assertEqual(len(pins), 2)
        first, second = pins
        for digest, other in ((first, second), (second, first)):
            folder, _ = policy.history_entry(selected, digest)
            registry = identity.load_historical_registry(folder / "FACTORY-REGISTRY.json")
            self.assertEqual(registry.sha256, digest)
            replay = identity.curate_record(source, registry=registry)
            self.assertEqual(replay.action, "retained")
            self.assertEqual(parity_replay.check_detail_replay(replay.mapping, case["record"]), replay.mapping)
            changed = copy.deepcopy(replay.mapping)
            changed["registry"]["sha256"] = other
            with self.assertRaises(parity_replay.GateError):
                parity_replay.check_detail_replay(changed, case["record"])
        other_policy_pin = other_cases[0]["mapping"]["registry"]["sha256"]
        for invalid in ("0" * 64, None, [], other_policy_pin):
            with self.assertRaises(policy.ParityPolicyError):
                policy.history_entry(selected, invalid)

    def test_altered_history_cannot_be_pinned_by_the_caller(self):
        for cases in published_cases():
            mapping = cases[0]["mapping"]
            folder, _ = policy.history_entry(
                mapping["parity_authority"]["policy_sha256"], mapping["registry"]["sha256"]
            )
            path = folder / "FACTORY-REGISTRY.json"
            with tempfile.TemporaryDirectory() as tmp:
                changed = Path(tmp) / path.name
                changed.write_bytes(path.read_bytes() + b" ")
                with self.assertRaises(identity.IdentityCurationError):
                    identity.load_historical_registry(changed)
                archive = Path(tmp) / "parity-history" / folder.name / rights_policy.MAPPING_PATH.name
                archive.parent.mkdir(parents=True)
                archive.write_bytes((folder / archive.name).read_bytes() + b" ")
                with (
                    mock.patch.object(rights_policy, "MAPPING_PATH", Path(tmp) / archive.name),
                    self.assertRaisesRegex(identity.IdentityCurationError, "archived rights"),
                ):
                    identity.load_historical_registry(path)

    def test_historical_hosted_envelope_uses_verified_mapping(self):
        source = b'{"id":"hosted"}'
        for cases in published_cases():
            registry = parity_replay.replay_registry(cases[0]["mapping"])
            row = registry.by_path_id["agentic-coding-trajectory-factory"]
            bound = rights_record.BoundRights(
                source, registry.raw_bytes, row, rights_policy_sha256=registry.rights_policy_sha256
            )
            envelope = rights_record.hosted_envelope(bound.record_rights())
            self.assertEqual(envelope["rights_policy_sha256"], registry.rights_policy_sha256)
            self.assertNotEqual(envelope["rights_policy_sha256"], rights_policy.RIGHTS_POLICY_SHA256)
            self.assertEqual(rights_record.verify_bound_envelope(envelope, bound), envelope)
            altered = dict(envelope, project_training_policy="allowed")
            with self.assertRaises(rights_record.RightsPolicyError):
                rights_record.verify_bound_envelope(altered, bound)
            with self.assertRaises(rights_record.RightsPolicyError):
                rights_record.verify_bound_envelope(
                    envelope, rights_record.BoundRights(source, registry.raw_bytes, row)
                )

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
        folder, _ = policy.history_entry(selected, next(iter(policy.HISTORY[selected])))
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

        selected = next(iter(policy.HISTORY))
        folder, _ = policy.history_entry(selected, next(iter(policy.HISTORY[selected])))
        registry = json.loads((folder / "FACTORY-REGISTRY.json").read_text())
        rows = [row for row in registry["factories"] if row["path_id"] == "oracle-grounded"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        with self.assertRaises(source_policy.SourcePolicyError):
            source_policy.validate_registry_row(row)
        source_policy.validate_registry_row(row, allow_historical=True)
        live = json.loads(identity.default_registry().raw_bytes)
        live["factories"] = [
            row if item["path_id"] == "oracle-grounded" else item for item in live["factories"]
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "FACTORY-REGISTRY.json"
            path.write_text(json.dumps(live))
            with self.assertRaisesRegex(identity.IdentityCurationError, "oracle registry row"):
                identity.load_registry(path)
        row["catalog_sha256"] = source_policy.POLICY["catalog_sha256"]
        with self.assertRaises(source_policy.SourcePolicyError):
            source_policy.validate_registry_row(row, allow_historical=True)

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
