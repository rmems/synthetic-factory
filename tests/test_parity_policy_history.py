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
from pipelines import rights_policy, rights_record, training_audit, training_audit_rights
from pipelines.code_repair import source_policy as repair_policy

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
                report = training_audit.audit_run(root)
                self.assertEqual(report["totals"].get("invalid_parity_records", 0), 0)
                self.assertEqual(report["identity"]["unique_top_level_ids"], len(mappings))
                self.assertIn(blockers[0], report["blockers"])
                with self.assertRaisesRegex(identity.IdentityTreeError, "current sealed policy"):
                    identity.validate_identity_tree(root)

    def test_gate_and_composed_proof_use_the_sealed_registry(self):
        from pipelines import compose_curated_rights, curate_gate_rights

        for cases in published_cases():
            detail = cases[0]["mapping"]
            source = detail["source"]
            entry = {
                "action": "retained", "source_path": source["path"], "source_line": source["line"],
                "source_hash": source["sha256"], "output_id": detail["output_id"],
                "identity_detail": detail, "rights": detail["rights"],
            }
            lanes = [{"transform": "curate_identity", "entries": [entry]}]
            report, blockers = curate_gate_rights.evaluate_rights([entry], lanes)
            self.assertEqual(report["research_only"], 1, blockers)
            self.assertEqual(report["invalid"], 0)
            entry["_source_record"] = cases[0]["record"]
            prepared, blockers = curate_gate_rights.evaluate_rights([entry], lanes)
            self.assertEqual(prepared, report, blockers)
            registry = parity_replay.replay_registry(detail)
            proof = compose_curated_rights._replayed_identity_stage(
                identity.hash_verified_manifest_source(dict(source, hash_basis="source-json-line-sha256"), 0), registry
            )
            entry["stages"] = [{"lane": "identity", "detail": proof}]
            selected = training_audit_rights._compose_registry([entry])
            self.assertEqual(selected.sha256, registry.sha256)
            self.assertEqual(training_audit_rights._entry_defect(entry, selected), "research")
            proof["rights"]["source_sha256"] = "0" * 64
            self.assertEqual(training_audit_rights._entry_defect(entry, selected), "invalid")
            self.assertIsNone(training_audit_rights._entry_audit([entry], selected)[1])

    def test_archived_oracle_replays_measurements_but_blocks_training(self):
        from tests.test_oracle_curation_wiring import SOURCE_PATH, _build

        cases, _ = published_cases()
        registry = parity_replay.replay_registry(cases[0]["mapping"])
        record = _build()
        result = identity.curate_record(identity.SourceRecord(record, SOURCE_PATH, 1), registry=registry)
        self.assertEqual(result.action, "retained", result.mapping.get("details"))
        self.assertEqual(result.mapping["rights_lane"], "training")
        self.assertFalse(rights_record.training_export_blockers(result.mapping["rights"])[0])
        self.assertEqual(identity.replay_identity_mapping(result.mapping, registry).mapping, result.mapping)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "FACTORY-REGISTRY.json").write_bytes(registry.raw_bytes)
            (root / "IDENTITY-MANIFEST.json").write_text(json.dumps([result.mapping]))
            output = root / SOURCE_PATH
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(identity.canonical_json(record) + "\n")
            report = training_audit.audit_run(root)
            self.assertEqual(report["totals"]["eligible_records"], 0)
            self.assertEqual(report["oracle"]["evidence_only_records"], 1)
        record["candidate_prediction"] = {"wrong": True}
        changed = identity.curate_record(identity.SourceRecord(record, SOURCE_PATH, 1), registry=registry)
        self.assertEqual(changed.action, "exclude")

    def test_excluded_history_still_blocks_export_with_zero_retained(self):
        for cases in published_cases():
            mapping = cases[0]["mapping"]
            folder, _ = policy.history_entry(
                mapping["parity_authority"]["policy_sha256"], mapping["registry"]["sha256"]
            )
            registry = identity.load_historical_registry(folder / "FACTORY-REGISTRY.json")
            source = identity.SourceRecord({}, mapping["source"]["path"], 1)
            excluded = identity.curate_record(source, registry=registry)
            self.assertEqual(excluded.action, "exclude")
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "FACTORY-REGISTRY.json").write_bytes(registry.raw_bytes)
                (root / "IDENTITY-MANIFEST.json").write_text(json.dumps([excluded.mapping]))
                self.assertEqual(
                    training_audit_rights.collect_rights_blockers(root),
                    [rights_record.research_only_blocker(0)],
                )

    def test_code_repair_reseal_preserves_only_historical_authority(self):
        live = dict(repair_policy.POLICY, policy_id="future-policy")
        with (
            mock.patch.object(repair_policy, "POLICY_SHA256", "a" * 64),
            mock.patch.object(repair_policy, "POLICY", live),
        ):
            for commit in policy.REGISTRY_HISTORY.values():
                path = policy.POLICY_PATH.parent / "parity-history" / commit / "FACTORY-REGISTRY.json"
                registry = identity.load_historical_registry(path)
                row = registry.by_path_id["python-function-repair-factory"]
                self.assertEqual(row.rights_profile_id, "python-repair-reviewed-source-v1")
                self.assertEqual(row.procedural_policy_sha256, repair_policy.HISTORICAL_SHA256)
                raw = {r["path_id"]: r for r in json.loads(path.read_bytes())["factories"]}
                with self.assertRaises(repair_policy.SourcePolicyError):
                    repair_policy.validate_registry_row(raw[row.path_id])

    def test_archived_repair_policy_rejects_changed_bytes_and_rows(self):
        raw = repair_policy.reviewed_row()
        with self.assertRaises(repair_policy.SourcePolicyError):
            repair_policy.registry_policy_id(dict(raw, identity_authoritative=False), allow_historical=True)
        with tempfile.TemporaryDirectory() as tmp:
            altered = Path(tmp) / "policy.json"
            altered.write_bytes(repair_policy.HISTORICAL_PATH.read_bytes() + b" ")
            with mock.patch.object(repair_policy, "HISTORICAL_PATH", altered):
                for cases in published_cases():
                    with self.assertRaisesRegex(identity.IdentityCurationError, "independently reviewed"):
                        parity_replay.replay_registry(cases[0]["mapping"])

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

    def test_all_archived_hosted_routes_ignore_live_policy_changes(self):
        from pipelines import curate_identity_registry_rows as rows

        with (
            mock.patch.object(rows, "RIGHTS_AUTHORIZATIONS", {}),
            mock.patch.object(rows, "_REVIEWED_GENERATOR_RIGHTS", {}),
            mock.patch.object(rights_policy, "RIGHTS_POLICY_SHA256", "sha256:" + "0" * 64),
            mock.patch.object(rights_record, "classify_rights", side_effect=AssertionError("live lookup")),
        ):
            for digest, commit in policy.REGISTRY_HISTORY.items():
                folder = policy.POLICY_PATH.parent / "parity-history" / commit
                registry = identity.load_historical_registry(folder / "FACTORY-REGISTRY.json")
                self.assertEqual(registry.sha256, digest)
                expected = rights_record.bytes_digest((folder / rights_policy.MAPPING_PATH.name).read_bytes())
                self.assertEqual(registry.rights_policy_sha256, expected)
                bound = rights_record.BoundRights(
                    b"{}", registry.raw_bytes, registry.by_path_id["agentic-coding-trajectory-factory"],
                    rights_policy_sha256=expected,
                )
                envelope = rights_record.hosted_envelope(bound.record_rights())
                self.assertEqual(rights_record.verify_bound_envelope(envelope, bound), envelope)
                self.assertFalse(rights_record.training_export_blockers(envelope)[0])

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

    def test_integrated_archive_observes_only_the_authenticated_output(self):
        from pipelines import curate_gate_gates as gates

        for cases in published_cases():
            entries = []
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for case in cases:
                    detail = case["mapping"]
                    output = root / detail["source"]["path"]
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_text(detail["source"]["original"] + "\n")
                    entries.append({"identity_detail": detail, "output_hash": detail["output_sha256"],
                                    "record_kind": detail["record_kind"]})
                inputs = gates.GateInputs([], [], {"identity_mappings": entries})
                log = gates._GateLog({"identity_mappings": {"passed": True},
                                      "output_evidence": {"passed": True}}, [])
                proofs = gates._parity_proofs(inputs, log)
                report = training_audit.audit_run(root, parity_proofs=proofs)
                self.assertEqual(report["totals"]["invalid_parity_records"], 0)
                self.assertEqual(sum(report["totals"]["by_kind"].values()), len(cases))
                self.assertEqual(report["totals"]["eligible_records"], 0)
                self.assertFalse(report["training_ready"])
                log.gates["identity_mappings"]["passed"] = False
                self.assertFalse(gates._parity_proofs(inputs, log))
                forged = copy.deepcopy(proofs)
                for detail in forged.values():
                    detail["rights"] = {}
                invalid = training_audit.audit_run(root, parity_proofs=forged)
                self.assertEqual(invalid["totals"]["invalid_parity_records"], len(cases))

    def test_later_producers_retain_the_original_family_exclusion(self):
        earlier, later = published_cases()
        registry = parity_replay.replay_registry(earlier[0]["mapping"])
        for case in later:
            record = case["record"]
            row = registry.by_path_id[record["meta"]["factory"]]
            family = "hardware" if record["record_kind"] == "hardware_parity" else "NIR"
            with self.assertRaises(policy.ParityPolicyError) as error:
                parity.admit(record, row)
            self.assertEqual(str(error.exception),
                             f"native parity: provenance identity does not match the {family} validator [ENVELOPE_MALFORMED]")

    def test_archived_catalog_survives_live_catalog_replacement(self):
        from pipelines.code_repair import _admission_catalog as catalogs

        sealed = repair_policy.historical_policy()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(repair_policy, "ROOT", Path(tmp)):
            live = Path(tmp) / sealed["catalog_relative_path"]
            live.mkdir(parents=True)
            (live / "programs.jsonl").write_text("{}\n")
            self.assertEqual(catalogs.archived_catalog(sealed).programs_sha256, sealed["programs_sha256"])
            with self.assertRaises(repair_policy.SourcePolicyError):
                catalogs.verify_catalog_bytes()

    def test_archived_policy_accepts_earlier_reviewed_stamps_only_during_replay(self):
        for path in (FIXTURES / "0bbeb5e6").glob("*/batch-r01.jsonl"):
            record = json.loads(path.read_text().splitlines()[0])
            factory = record["meta"]["factory"]
            for cases in published_cases():
                registry = parity_replay.replay_registry(cases[0]["mapping"])
                row = registry.by_path_id[factory]
                self.assertNotEqual(record["provenance"]["generator_version"], row.generator_version)
                self.assertEqual(parity.admit(record, row)["project_training_policy"], "blocked")
                tampered = copy.deepcopy(record)
                tampered["provenance"]["catalog_digest"] = "sha256:" + "0" * 64
                with self.assertRaises(policy.ParityPolicyError):
                    parity.admit(tampered, row)
            with self.assertRaises(policy.ParityPolicyError):
                parity.admit(record, identity.default_registry().by_path_id[factory])

    def test_archive_cannot_authorize_a_new_identity_tree(self):
        cases, _ = published_cases()
        registry = parity_replay.replay_registry(cases[0]["mapping"])
        with tempfile.TemporaryDirectory() as tmp:
            source, dest = Path(tmp) / "source", Path(tmp) / "output"
            source.mkdir()
            with self.assertRaisesRegex(identity.IdentityCurationError, "replay-only"):
                identity.write_run(source, dest, registry=registry)
            self.assertFalse(dest.exists())

    def test_nonparity_replay_keeps_the_sealed_registry(self):
        for cases in published_cases():
            registry = cases[0]["mapping"]["registry"]
            detail = {"registry": registry, "simulator_authority": {"basis": "reviewed_producer_replay"}}
            self.assertEqual(parity_replay.replay_registry(detail).sha256, registry["sha256"])

    def test_archive_exclusions_retain_family_validation_detail(self):
        for cases in published_cases():
            record = copy.deepcopy(cases[0]["record"])
            del record["provenance"]
            registry = parity_replay.replay_registry(cases[0]["mapping"])
            row = registry.by_path_id[record["meta"]["factory"]]
            with self.assertRaises(policy.ParityPolicyError) as expected:
                parity._require_record_validation(record)
            with self.assertRaises(policy.ParityPolicyError) as actual:
                parity.admit(record, row)
            self.assertEqual(str(actual.exception), str(expected.exception))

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
