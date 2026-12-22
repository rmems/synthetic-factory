"""Integration and exclusion checks for archived research-only evidence."""

import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pipelines import curate_parity as parity
from pipelines import curate_parity_policy as policy
from pipelines import curate_parity_replay as parity_replay
from pipelines import training_audit
from pipelines.code_repair import source_policy as repair_policy
from tests.test_parity_policy_history import published_cases


class ParityArchiveIntegrationTests(unittest.TestCase):
    def test_output_proof_takes_precedence_over_lane_registry(self):
        earlier, later = list(published_cases())
        lane = parity_replay.replay_registry(earlier[0]["mapping"])
        detail = copy.deepcopy(later[0]["mapping"])
        record = later[0]["record"]
        audit = SimpleNamespace(rights_audit=SimpleNamespace(registry=lane), parity_proofs={})
        self.assertIs(parity._observation_registry(audit, record), lane)
        audit.parity_proofs[detail["output_sha256"]] = detail
        selected = parity._observation_registry(audit, record)
        self.assertNotEqual(selected.sha256, lane.sha256)
        self.assertEqual(selected.sha256, detail["registry"]["sha256"])
        detail["rights"] = {}
        with self.assertRaises(ValueError):
            parity._observation_registry(audit, record)
        detail.clear()
        with self.assertRaisesRegex(ValueError, "complete source mapping"):
            parity._observation_registry(audit, record)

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
        earlier, later = list(published_cases())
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
