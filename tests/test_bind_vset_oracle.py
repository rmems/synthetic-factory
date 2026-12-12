"""Independent, fail-closed VSET oracle binder coverage."""

from __future__ import annotations

import copy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TESTS = Path(__file__).resolve().parent
_PIPELINES = _TESTS.parent / "pipelines"
for _path in (str(_TESTS), str(_PIPELINES)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import bind_vset_oracle as binder
import verify_execution
import vset_oracle_exec as oracle_exec
import vset_oracle_isolated as isolated
import vset_oracle_remote as remote
from bind_vset_oracle import bind_vset_oracle
from vset_testutil import ACCEPT, PACK, REJECT, load_record

ACTOR = {"model": "vset-binder", "version": "1", "run_id": "binder-test-1"}


class VSetOracleBinderTests(unittest.TestCase):
    def test_rejects_invalid_suite_entries_before_execution(self) -> None:
        for suite in (None, [], [42], ["/abs.py"], ["../other.py"], ["readme.txt"]):
            with self.subTest(suite=suite), self.assertRaisesRegex(binder._Unbound, "explicit"):
                binder._require_declared_suites({"reference_tests": suite, "hidden_tests": ["h.py"]})
        self.assertFalse(binder._snapshot_covered(""))

    def test_unreadable_snapshot_is_distinct_from_missing_pack(self) -> None:
        with self.assertRaisesRegex(binder._Unbound, "missing"):
            binder._require_pack(None, {})
        with (
            mock.patch.object(binder, "pack_snapshot_hash", side_effect=OSError("unreadable")),
            self.assertRaisesRegex(binder._Unbound, "cannot be read"),
        ):
            binder._require_pack(PACK, {})

    def test_invalid_task_preserves_snapshot_evidence(self) -> None:
        record = self.record()
        for candidate, payload, reason in (
            ({}, {}, "task_author"),
            (record, {"outcome": "impossible"}, "impossible"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(binder._Unbound, reason) as caught:
                binder._require_executable_task(candidate, payload, ACTOR, "snapshot")
            self.assertEqual(caught.exception.fields["pack_snapshot_hash"], "snapshot")

    def test_missing_patch_retains_snapshot(self) -> None:
        with (
            mock.patch.object(binder, "record_patch", return_value=None),
            self.assertRaisesRegex(binder._Unbound, "patch is missing") as caught,
        ):
            binder._require_patch({}, PACK, set(), "snapshot")
        self.assertEqual(caught.exception.fields["pack_snapshot_hash"], "snapshot")

    def test_non_object_actor_is_not_echoed(self) -> None:
        result = bind_vset_oracle(self.record(), PACK, oracle_actor=None)
        self.assertEqual(result["status_supported"], "unbound")
        self.assertNotIn("oracle_actor", result)

    @staticmethod
    def record() -> dict:
        return load_record(ACCEPT / "issue-patch-validated.json")

    @staticmethod
    def bind(record: dict, pack=PACK):
        return bind_vset_oracle(record, pack, oracle_actor=ACTOR)

    def assertion_baseline(self):
        # The pristine fixture has no sub method, which raises an execution error.
        # An incorrect implementation instead yields a genuine failed assertion.
        pack = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pack"
        shutil.copytree(PACK, pack)
        with (pack / "src/counter.py").open("a", encoding="utf-8") as source:
            source.write("\n    def sub(self, delta):\n        return self.get()\n")
        record = self.record()
        record["environment"]["repo_snapshot_hash"] = binder.pack_snapshot_hash(pack)
        return record, pack

    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_patch_proves_f2p_and_p2p_pre_and_post(self) -> None:
        record, pack = self.assertion_baseline()
        evidence = self.bind(record, pack)
        self.assertEqual(evidence["schema_version"], "oracle_bind_v1")
        self.assertEqual(evidence["status_supported"], "provisional", evidence)
        self.assertFalse(evidence["fail_to_pass"]["before"]["ok"])
        self.assertGreater(evidence["fail_to_pass"]["before"]["failures"], 0)
        self.assertTrue(evidence["fail_to_pass"]["after"]["ok"])
        self.assertTrue(evidence["pass_to_pass"]["before"]["ok"])
        self.assertTrue(evidence["pass_to_pass"]["after"]["ok"])
        self.assertEqual(evidence["oracle_actor"], ACTOR)
        self.assertNotEqual(evidence["env_digest"], "")
        self.assertNotEqual(evidence["patched_tree_hash"], "")
        for pair_name in ("pass_to_pass", "fail_to_pass"):
            pair = evidence[pair_name]
            self.assertTrue(pair["result_hash"].startswith("sha256:"))
            for side in ("before", "after"):
                self.assertTrue(pair[side]["result_hash"].startswith("sha256:"))
                self.assertTrue(pair[side]["tests"])
        self.assertEqual(record["oracle"]["status"], "validated")

    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_unpatched_pack_does_not_count_as_f2p(self) -> None:
        record, pack = self.assertion_baseline()
        record["payload"]["patch"]["files"]["src/counter.py"] = (
            pack / "src" / "counter.py"
        ).read_text(encoding="utf-8")
        evidence = self.bind(record, pack)
        self.assertEqual(evidence["status_supported"], "failed")
        self.assertFalse(evidence["fail_to_pass"]["before"]["ok"])
        self.assertFalse(evidence["fail_to_pass"]["after"]["ok"])

    def test_malformed_record_fails_closed(self) -> None:
        evidence = bind_vset_oracle(None, PACK, oracle_actor=ACTOR)
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertEqual(evidence["reason"], "record must be an object")

    def test_missing_pack_suites_and_snapshot_fail_closed(self) -> None:
        record = self.record()
        self.assertEqual(self.bind(record, None)["status_supported"], "unbound")
        missing_suite = copy.deepcopy(record)
        missing_suite["oracle"].pop("hidden_tests")
        self.assertEqual(self.bind(missing_suite)["status_supported"], "unbound")
        mismatch = copy.deepcopy(record)
        mismatch["environment"]["repo_snapshot_hash"] = "sha256:" + "0" * 64
        self.assertEqual(self.bind(mismatch)["status_supported"], "unbound")

    def test_schema_invalid_solver_claim_is_not_executed(self) -> None:
        record = load_record(REJECT / "self-certify-solver-pass.json")
        with mock.patch.object(binder, "_execute_binding") as execute:
            evidence = self.bind(record)
        execute.assert_not_called()
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertEqual(evidence["reason"], "schema-invalid records are not executed")
        self.assertEqual(record["oracle"]["status"], "validated")

    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_review_remediation_baseline_uses_initial_patch(self) -> None:
        record = load_record(ACCEPT / "review-remediation-validated.json")
        record["payload"]["initial_patch"] = copy.deepcopy(record["payload"]["revised_patch"])
        evidence = self.bind(record)
        self.assertEqual(evidence["status_supported"], "failed")
        self.assertTrue(evidence["fail_to_pass"]["before"]["ok"])

    def test_invalid_impossible_is_not_executed(self) -> None:
        record = load_record(ACCEPT / "invalid-impossible.json")
        with mock.patch.object(binder, "_execute_binding") as execute:
            evidence = self.bind(record)
        execute.assert_not_called()
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertEqual(record["oracle"]["status"], "invalid")
        self.assertNotIn("fail_to_pass", evidence)

    def test_oracle_actor_must_be_distinct_from_task_author_and_solver(self) -> None:
        record = self.record()
        for role in ("task_author", "solver"):
            actor = {
                key: record[role][key] for key in ("model", "version", "run_id")
            }
            with self.subTest(role=role):
                evidence = bind_vset_oracle(record, PACK, oracle_actor=actor)
                self.assertEqual(evidence["status_supported"], "unbound")
                self.assertIn(f"conflated with {role}", evidence["reason"])
        self.assertEqual(evidence["oracle_actor"], actor)

    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_suite_result_hashes_are_deterministic(self) -> None:
        record = self.record()
        first = self.bind(record)
        second = self.bind(record)
        self.assertEqual(
            first["pass_to_pass"]["before"]["result_hash"],
            second["pass_to_pass"]["before"]["result_hash"],
        )
        self.assertEqual(
            first["fail_to_pass"]["after"]["result_hash"],
            second["fail_to_pass"]["after"]["result_hash"],
        )

    def test_normalized_run_id_conflation_fails_closed(self) -> None:
        record = self.record()
        actor = {
            "model": "independent-oracle",
            "version": "1",
            "run_id": " " + record["solver"]["run_id"] + " ",
        }
        evidence = bind_vset_oracle(record, PACK, oracle_actor=actor)
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertIn("conflated with solver", evidence["reason"])

    def test_missing_task_author_or_solver_identity_fails_closed(self) -> None:
        for role in ("task_author", "solver"):
            record = self.record()
            record.pop(role)
            with self.subTest(role=role):
                evidence = self.bind(record)
                self.assertEqual(evidence["status_supported"], "unbound")
                self.assertIn(f"invalid {role} actor identity", evidence["reason"])

    def test_suite_outside_snapshot_fails_closed(self) -> None:
        record = self.record()
        record["oracle"]["hidden_tests"] = ["__pycache__/test_hidden.py"]
        evidence = self.bind(record)
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertIn("outside the pinned pack snapshot", evidence["reason"])

    def test_vset_record_remains_inconclusive_to_verify_execution(self) -> None:
        status, _reason = verify_execution.verify_record_execution(self.record(), "vset")
        self.assertEqual(status, "inconclusive")

    def test_execution_error_in_any_phase_is_unbound(self) -> None:
        green = {"ok": True, "tests": [{"status": "ok"}], "errors": 0}
        error = {"ok": False, "tests": [{"status": "ERROR"}], "errors": 1}
        for phase in ("pass_to_pass", "fail_to_pass"):
            for side in ("before", "after"):
                reports = {
                    key: {"before": green, "after": green}
                    for key in ("pass_to_pass", "fail_to_pass")
                }
                reports[phase][side] = error
                with self.subTest(phase=phase, side=side), mock.patch.object(
                    binder, "_execute_binding", return_value=reports
                ):
                    self.assertEqual(self.bind(self.record())["status_supported"], "unbound")

    def test_unencodable_task_text_refuses_execution(self) -> None:
        record = self.record()
        record["payload"]["task_specification"] = "\ud800"
        with mock.patch.object(binder, "_execute_binding") as execute:
            evidence = self.bind(record)
        execute.assert_not_called()
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertIn("UTF-8", evidence["reason"])

    def test_colliding_suites_never_start_the_oracle(self) -> None:
        for key in ("reference_tests", "hidden_tests"):
            record = self.record()
            record["oracle"][key] = ["tests/a_b.py", "tests/a/b.py"]
            with self.subTest(key=key), mock.patch.object(binder, "run_oracle_isolated") as run:
                evidence = self.bind(record)
                run.assert_not_called()
                self.assertEqual(evidence["status_supported"], "unbound")
                self.assertIn("colliding suite", evidence["reason"])

    def test_links_are_refused_before_pack_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            for target in (PACK, PACK / "src/counter.py"):
                link = pack / target.name
                link.symlink_to(target, target_is_directory=target.is_dir())
                with (
                    self.subTest(target=target),
                    mock.patch.object(binder, "pack_snapshot_hash") as digest,
                    mock.patch.object(binder, "validate_record") as validate,
                    mock.patch.object(binder, "_copy_pack") as stage,
                ):
                    evidence = self.bind(self.record(), pack)
                    self.assertEqual(evidence["status_supported"], "unbound")
                    self.assertIn("symlink", evidence["reason"])
                    digest.assert_not_called()
                    validate.assert_not_called()
                    stage.assert_not_called()
                link.unlink()

    @unittest.skipUnless(isolated.os_boundary_available(), "bwrap OS boundary unavailable")
    def test_empty_or_skipped_baseline_cannot_count_as_fail_to_pass(self) -> None:
        evidence = self.bind(self.record())
        for rows in ([], [{"id": "test", "status": "SKIP"}]):
            broken = copy.deepcopy(evidence)
            broken["fail_to_pass"]["before"].update(ok=False, errors=0, tests=rows)
            with self.subTest(rows=rows), mock.patch.object(
                binder, "_execute_binding", return_value=broken
            ):
                self.assertEqual(self.bind(self.record())["status_supported"], "unbound")

    def test_digest_tracks_effective_oracle_environment(self) -> None:
        with mock.patch.object(binder, "_child_environment", return_value={"PATH": "/one"}):
            first = binder._oracle_environment_digest()
        with mock.patch.object(binder, "_child_environment", return_value={"PATH": "/two"}):
            second = binder._oracle_environment_digest()
        self.assertNotEqual(first, second)

    def test_suite_capture_retains_only_bounded_tail(self) -> None:
        capture = remote._BoundedCapture()
        self.assertEqual(capture.write("a" * 8000), 8000)
        self.assertEqual(capture.getvalue(), "a" * 4000)
        capture.write("tail")
        self.assertEqual(capture.getvalue(), "a" * 3996 + "tail")

    def test_runner_hashes_the_staged_tree_before_grading(self) -> None:
        observed = []

        def grade(work, _pack, _relatives):
            self.assertFalse((work / "tasks").exists())
            self.assertFalse((work / "PACK.json").exists())
            observed.append(oracle_exec._tree_hash(work))
            return {"ok": True}

        with mock.patch.object(oracle_exec, "_run_modules", side_effect=grade):
            execution = oracle_exec.run_oracle(PACK, patch=self.record()["payload"]["patch"])
        self.assertEqual(execution["patched_tree_hash"], observed[0])

    def test_post_patch_tree_mismatch_fails_closed(self) -> None:
        result = {"patched_tree_hash": "sha256:reference"}
        other = {"patched_tree_hash": "sha256:hidden"}
        with mock.patch.object(binder, "_reference_result", return_value=result), mock.patch.object(
            binder, "_hidden_result", return_value=other
        ):
            evidence = self.bind(self.record())
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertIn("different worktrees", evidence["reason"])

    def test_all_suites_use_a_private_verified_pack_copy(self) -> None:
        record = self.record()
        context = binder._binding_context(record, PACK, ACTOR)

        def execute(snapshot):
            self.assertNotEqual(snapshot.pack, PACK.resolve())
            self.assertEqual(binder.pack_snapshot_hash(snapshot.pack), context.snapshot)
            self.assertTrue(snapshot.pack.is_dir())
            return {"snapshot": str(snapshot.pack)}

        with mock.patch.object(binder, "_execute_snapshot", side_effect=execute):
            result = binder._execute_binding(context)
        self.assertFalse(Path(result["snapshot"]).exists())

    def test_changed_copy_is_rejected_before_execution(self) -> None:
        with mock.patch.object(binder, "pack_snapshot_hash", side_effect=[
            self.record()["environment"]["repo_snapshot_hash"], "sha256:changed"
        ]), mock.patch.object(binder, "_execute_snapshot") as execute:
            evidence = self.bind(self.record())
        execute.assert_not_called()
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertIn("copied pack snapshot mismatch", evidence["reason"])


if __name__ == "__main__":
    unittest.main()
