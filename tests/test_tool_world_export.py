"""Offline candidate projection using only the committed fictional run."""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tool_world_test_support as support
from tool_world import cli, env, export, export_evidence, generate, run_files
from tool_world import vocabulary as cv
from tool_world._contract import load_strict_json
from tool_world_pack_support import ADD_SUB, DELETE_LOCK, call, plain_env, spec

FIXTURE = support.REPO / "tests" / "fixtures" / "tool-world-run"
COMMIT = "fdf392206e7425736c80d265504e3ef2c9e4c050"  # #421 fixture snapshot
EPISODES = "4f88c0e492ff7171170a385a37605abb49b43350729a5454c731ca24e1c87967"


requires_pinned_writer = unittest.skipUnless(
    export._DIR_FD_WRITES and export._PROC_FD.is_dir(),
    "successful export requires Linux directory descriptors and /proc/self/fd",
)


def save_run(path, header, records):
    path.mkdir()
    data = b"".join((json.dumps(r) + "\n").encode() for r in records)
    (path / "candidates.jsonl").write_bytes(data)
    header["candidates_sha256"] = hashlib.sha256(data).hexdigest()
    (path / "RUN.json").write_bytes(json.dumps(header).encode())


class CandidateExport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "fresh destination"

    @requires_pinned_writer
    def test_fixture_bytes_and_unchanged_evidence_without_dispatch(self):
        before = (FIXTURE / "candidates.jsonl").read_bytes()
        with (
            mock.patch.object(env.Environment, "step", side_effect=AssertionError),
            mock.patch.object(generate, "generate_record", side_effect=AssertionError),
        ):
            summary = export.export_runs([FIXTURE], self.out, COMMIT)
        data = (self.out / "episodes.jsonl").read_bytes()
        manifest = json.loads((self.out / "EXPORT.json").read_bytes())
        self.assertEqual(summary, manifest)
        self.assertIs(manifest["candidate_only"], True)
        self.assertIs(manifest["admitted"], False)
        self.assertIs(manifest["self_certified_training_ready"], False)
        self.assertEqual(summary["episodes_sha256"], EPISODES)
        self.assertEqual(hashlib.sha256(data).hexdigest(), EPISODES)
        self.assertEqual((FIXTURE / "candidates.jsonl").read_bytes(), before)
        original = {r["id"]: r for r in run_files.load_records(FIXTURE)}
        self.assertEqual(len(data.splitlines()), 42)
        for line in data.splitlines(keepends=True):
            row = json.loads(line)
            self.assertEqual(line, (json.dumps(row, sort_keys=True) + "\n").encode())
            self.assertTrue(row["candidate_only"])
            self.assertFalse(row["admitted"])
            self.assertEqual(row["license"], "Apache-2.0")
            record = original.pop(row["id"])
            self.assertEqual({k: row[k] for k in record["training_view"]}, record["training_view"])
            (source,) = row["provenance"]["sources"]
            self.assertEqual(source["source_commit"], COMMIT)
            self.assertEqual(source["pack_sha256"], record["oracle"]["repo_commit"])
            self.assertEqual(source["decision"], record["curation"]["decision"])
            self.assertEqual(source["candidates_sha256"], hashlib.sha256(before).hexdigest())
            self.assertEqual(len(source["tool_schema_sha256"]), 64)
        self.assertFalse(original)

    def test_exact_decimal_and_escaped_punctuation(self):
        value = load_strict_json(r'{"z":"é,\n:","a":[1.000000000000000001,{},[]]}')
        self.assertEqual(
            export._line(value),
            '{"a": [1.000000000000000001, {}, []], "z": "\\u00e9,\\n:"}\n',
        )

    def test_embedded_line_breaks_are_escaped_only_inside_strings(self):
        value = {"actual": "a,\nb\r\nc", "literal": r"a,\nb\r\nc"}
        self.assertEqual(export._line(value), json.dumps(value, sort_keys=True) + "\n")

    def test_unreadable_input_is_a_coded_refusal_before_output(self):
        with (
            mock.patch.object(run_files, "load_run", side_effect=PermissionError("input")),
            self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_RUN_FILE_INVALID),
        ):
            export.export_runs([FIXTURE], self.out, COMMIT)
        self.assertFalse(self.out.exists())

    @requires_pinned_writer
    def test_repeated_content_across_seed_metadata_retains_both_sources(self):
        # Relabel one existing gold trace with a second draw identity. No actions run.
        header, records = run_files.load_run(FIXTURE)
        header.update(seed=2, count=1, variants="gold", records=1, accepted=1, measured=0)
        header["run_id"] = "twd-run-2-" + header["catalog_sha256"][:12]
        (draw,) = generate.expected_records(support.catalog_mod.load_catalog(), header)
        (index,) = (
            i
            for i, r in enumerate(header["rows"])
            if r["task_id"] == draw.task_id and r["variant"] == draw.variant
        )
        record, row = records[index], header["rows"][index]
        header["rows"] = [row]
        old = record["id"]
        row["id"] = record["id"] = record["training_view"]["id"] = draw.record_id
        record["environment"]["seed"] = record["training_view"]["meta"]["seed"] = draw.seed
        record["solver"]["run_id"] = record["task_author"]["run_id"] = header["run_id"]
        record["oracle"]["command"] = record["oracle"]["command"].replace(old, draw.record_id)
        other, reverse = self.root / "second", self.root / "reverse"
        save_run(other, header, [record])
        summary = export.export_runs([FIXTURE, other], self.out, COMMIT)
        self.assertEqual(summary["duplicates"], 1)
        self.assertEqual(summary["episodes"], 42)
        export.export_runs([other, FIXTURE], reverse, COMMIT)
        for path in self.out.iterdir():
            self.assertEqual(path.read_bytes(), (reverse / path.name).read_bytes())
        self._assert_merged_sources(old, draw.record_id)

    def _assert_merged_sources(self, original_id, alternate_id):
        rows = map(json.loads, (self.out / "episodes.jsonl").read_bytes().splitlines())
        sources = [r["provenance"]["sources"] for r in rows if len(r["provenance"]["sources"]) > 1]
        self.assertEqual(len(sources), 1)
        self.assertEqual({s["record_id"] for s in sources[0]}, {original_id, alternate_id})
        self.assertEqual({s["run_seed"] for s in sources[0]}, {2, 20261009})

    def test_rehashed_tampering_refused_before_output(self):
        for name, change in {
            "observation": lambda r: r["training_view"]["steps"][0].update(observation="changed"),
            "action": lambda r: r["payload"]["actions"][0]["tool_call"].update(args={}),
            "truncation": lambda r: r["payload"]["actions"][0].update(truncated=True),
            "oversized_basis": lambda r: r["training_view"]["steps"][0].update(
                decision_basis="Plan: read the listed results " + "x" * 300
            ),
            "give_up": lambda r: r["payload"]["execution_evidence"].update(gave_up=True),
            "hidden": lambda r: r["training_view"]["steps"][0].update(hidden_thought="private"),
            "pack": lambda r: r["environment"].update(pack_sha256="a" * 64),
            "reward": lambda r: r["training_view"]["reward"].update(success=1),
            "malformed": lambda r: r.update(training_view=None),
            "missing_state_digest": lambda r: r["payload"].pop("final_state_digest"),
            "bad_state_digest": lambda r: r["payload"].update(final_state_digest="0" * 63),
            "oracle": lambda r: r["oracle"].update(result_hash="sha256:" + "a" * 64),
        }.items():
            with self.subTest(name=name):
                header, records = run_files.load_run(FIXTURE)
                change(records[0])
                path = self.root / name
                save_run(path, header, records)
                with self.assertRaises(cv.ToolWorldRefusal):
                    export.export_runs([path], self.out, COMMIT)
                self.assertFalse(self.out.exists())

    def test_recorded_predicates_and_faults_must_agree(self):
        for mutation, finding in (
            ("predicate", "predicate verdict"),
            ("recovery", "recovery count"),
        ):
            with self.subTest(mutation=mutation):
                header, records = run_files.load_run(FIXTURE)
                row = records[0]
                payload = row["payload"]
                if mutation == "predicate":
                    payload["predicate_results"]["hidden"][
                        "url_is:url=https://parts.example/items"
                    ] = False
                else:
                    count = len(payload["execution_evidence"]["faults_fired"]) + 1
                    payload["execution_evidence"]["faults_recovered"] = count
                    row["training_view"]["reward"]["faults_recovered"] = count
                path = self.root / mutation
                save_run(path, header, records)
                with self.assertRaisesRegex(cv.ToolWorldRefusal, finding):
                    export.export_runs([path], self.out, COMMIT)
                self.assertFalse(self.out.exists())

    def test_false_episode_still_checks_trace_derived_predicates(self):
        for group, label, wrong in (
            ("hidden", "max_steps:n=14", False),
            ("public", "value_reported:value=0.45", True),
        ):
            with self.subTest(label=label):
                header, records = run_files.load_run(FIXTURE)
                row = records[1]
                self.assertFalse(row["training_view"]["reward"]["success"])
                results = row["payload"]["predicate_results"]
                self.assertIs(results[group][label], not wrong)
                results[group][label] = wrong
                path = self.root / group
                save_run(path, header, records)
                with self.assertRaisesRegex(
                    cv.ToolWorldRefusal, f"inconsistent {label.split(':')[0]}"
                ):
                    export.export_runs([path], self.out, COMMIT)
                self.assertFalse(self.out.exists())

    def test_manifest_draw_must_match_inventory(self):
        header, records = run_files.load_run(FIXTURE)
        header["count"] -= 1
        path = self.root / "wrong-draw"
        save_run(path, header, records)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_RUN_INVENTORY_MISMATCH):
            export.export_runs([path], self.out, COMMIT)
        self.assertFalse(self.out.exists())

    def test_bad_manifest_or_duplicate_input(self):
        header, records = run_files.load_run(FIXTURE)
        for key, value in (("candidate_only", False), ("catalog_sha256", "x"), ("accepted", 0)):
            path = self.root / key
            save_run(path, {**header, key: value}, records)
            with self.assertRaises(cv.ToolWorldRefusal):
                export.export_runs([path], self.out, COMMIT)
        with self.assertRaises(cv.ToolWorldRefusal):
            export.export_runs([FIXTURE, FIXTURE], self.out, COMMIT)
        self.assertFalse(self.out.exists())

    def test_unsupported_writer_refuses_before_creating_parents(self):
        with (
            mock.patch.object(export, "_DIR_FD_WRITES", False),
            self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNAVAILABLE),
        ):
            export.export_runs([FIXTURE], self.root / "missing" / "candidate", COMMIT)
        self.assertFalse((self.root / "missing").exists())

    def test_dangling_destination_does_not_create_target(self):
        target = self.root / "missing"
        self.out.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_EXISTS):
            export.export_runs([FIXTURE], self.out, COMMIT)
        self.assertFalse(target.exists())

    def _assert_cli(self, out, commit, expected):
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = cli.run(
                ["export", str(FIXTURE), "--out", str(out), "--source-commit", commit, "--json"]
            )
        self.assertEqual(status, expected, stderr.getvalue())
        return stderr.getvalue()

    def test_cli_fresh_only_and_explicit_commit(self):
        self._assert_cli(self.out, "a" * 64, 2)
        self._assert_cli(self.root / "outputs/raw/no", COMMIT, 2)
        self._assert_cli(self.root / "outputs/raw/staging/../../candidate", COMMIT, 2)
        self.assertFalse(any(self.root.iterdir()))
        self.out.mkdir()
        self._assert_cli(self.out, COMMIT, 2)
        self.assertFalse(any(self.out.iterdir()))

    def test_cli_refuses_unsupported_writer_without_output(self):
        with mock.patch.object(export, "_DIR_FD_WRITES", False):
            stderr = self._assert_cli(self.out, COMMIT, 2)
        self.assertIn(cv.FINDING_DESTINATION_UNAVAILABLE, stderr)
        self.assertFalse(self.out.exists())

    @requires_pinned_writer
    def test_cli_exports_fixture(self):
        self._assert_cli(self.out, COMMIT, 0)
        self._assert_cli(self.out, COMMIT, 2)
        self.assertEqual(
            hashlib.sha256((self.out / "episodes.jsonl").read_bytes()).hexdigest(), EPISODES
        )


def refresh_record(record):
    """Recompute observation, replay and oracle digests after a recorded-trace edit."""
    from tool_world._contract import sha256_bytes, sha256_canonical

    steps = record["training_view"]["steps"]
    actions = record["payload"]["actions"]
    for step, action in zip(steps, actions, strict=True):
        action["tool_call"] = json.loads(json.dumps(step["tool_call"]))
        action["observation_sha256"] = sha256_bytes(step["observation"].encode("utf-8"))
    rows = [[a["n"], a["tool_call"], a["observation_sha256"], a["fault_id"]] for a in actions]
    digest = sha256_canonical(rows)
    record["payload"]["execution_evidence"]["replay_digest"] = digest
    record["oracle"]["result_hash"] = "sha256:" + digest


class RecordedTraceConsistency(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "fresh destination"

    def _export_after(self, index, mutate):
        header, records = run_files.load_run(FIXTURE)
        mutate(records[index])
        refresh_record(records[index])
        path = self.root / "run"
        save_run(path, header, records)
        export.export_runs([path], self.out, COMMIT)

    def _assert_refused(self, index, mutate, finding):
        with self.assertRaisesRegex(cv.ToolWorldRefusal, finding):
            self._export_after(index, mutate)
        self.assertFalse(self.out.exists())

    def test_contradictory_successful_core_observation_is_refused(self):
        def change(record):
            steps = record["training_view"]["steps"]
            step = next((s for s in steps if s["tool_call"]["name"] == "report_result"), None)
            self.assertIsNotNone(step, "fixture must contain a report_result call")
            self.assertEqual(step["observation"], "recorded result: 0.45")
            step["observation"] = "recorded result: contradictory"

        self.assertTrue(run_files.load_run(FIXTURE)[1][0]["training_view"]["reward"]["success"])
        self._assert_refused(0, change, "inconsistent core observation")

    def test_contradictory_confirmation_observation_is_refused(self):
        _header, records = run_files.load_run(FIXTURE)
        location = next(
            (
                (i, j)
                for i, r in enumerate(records)
                for j, s in enumerate(r["training_view"]["steps"])
                if s["tool_call"]["name"] == "confirm_action"
            ),
            None,
        )
        self.assertIsNotNone(location, "fixture must contain a confirm_action call")
        index, position = location

        def change(record):
            step = record["training_view"]["steps"][position]
            self.assertTrue(step["observation"].startswith("confirmed: "))
            step["observation"] = "confirmed: something else"

        self._assert_refused(index, change, "inconsistent core observation")

    def test_rehashed_transient_observation_with_wrong_target_is_refused(self):
        def change(record):
            step = record["training_view"]["steps"][2]
            self.assertEqual(record["payload"]["actions"][2]["fault_id"], "transient-write")
            self.assertEqual(step["tool_call"]["args"]["path"], "docs/settings.md")
            self.assertIn("docs/settings.md", step["observation"])
            step["observation"] = step["observation"].replace(
                "docs/settings.md", "docs/unrelated.md"
            )

        with mock.patch.object(env.Environment, "step", side_effect=AssertionError):
            self._assert_refused(30, change, "inconsistent transient observation at step 3")

    def test_first_decision_basis_must_match_pinned_plan(self):
        header, records = run_files.load_run(FIXTURE)
        step = records[0]["training_view"]["steps"][0]
        step["decision_basis"] = "Plan: read the workspace test output"
        run = self.root / "changed"
        save_run(run, header, records)
        with (
            mock.patch.object(env.Environment, "step", side_effect=AssertionError),
            self.assertRaisesRegex(cv.ToolWorldRefusal, "inconsistent initial decision basis"),
        ):
            export.export_runs([run], self.out, COMMIT)
        self.assertFalse(self.out.exists())

    def test_shared_fault_id_uses_the_hit_for_each_operation(self):
        # Both entries count against "f". The two test calls precede the read.
        read = spec(tool="read_file", kind="truncated_output", occurrence=3, marker="truncated")
        world = plain_env(ADD_SUB, 1, faults=(spec(), read))
        record = run_files.load_run(FIXTURE)[1][3]
        actions = record["payload"]["actions"][:3]
        steps = record["training_view"]["steps"][:3]
        actions[0]["fault_id"] = actions[2]["fault_id"] = "f"
        with mock.patch.object(env.Environment, "step", side_effect=AssertionError):
            _, hits = export_evidence._check_actions(actions, steps, world)
            self.assertEqual(
                [hit.spec.kind if hit else None for hit in hits],
                ["transient_error", None, "truncated_output"],
            )
            steps[0]["observation"] = steps[2]["observation"]
            refresh_record(record)
            with self.assertRaisesRegex(cv.ToolWorldRefusal, "transient observation at step 1"):
                export_evidence._check_actions(actions, steps, world)

    def test_fault_moved_to_a_later_call_is_refused(self):
        def change(record):
            actions = record["payload"]["actions"]
            fault_id = actions[0]["fault_id"]
            self.assertIsNotNone(fault_id)
            actions[0]["fault_id"] = None
            later = next((a for a in actions[1:] if a["tool_call"]["name"] == "browser"), None)
            self.assertIsNotNone(later, "fixture must contain a later browser call")
            later["fault_id"] = fault_id

        self._assert_refused(0, change, "inconsistent fault schedule at step 1")

    def test_nonmatching_call_does_not_consume_the_fault_occurrence(self):
        def change(record):
            actions = record["payload"]["actions"]
            steps = record["training_view"]["steps"]
            self.assertEqual(actions[1]["tool_call"]["args"]["url"], "/items")
            self.assertIsNone(actions[1]["fault_id"])
            actions[0]["fault_id"], actions[1]["fault_id"] = None, actions[0]["fault_id"]
            for key in ("tool_call", "decision_basis", "observation"):
                steps[0][key], steps[1][key] = steps[1][key], steps[0][key]

        record = run_files.load_run(FIXTURE)[1][0]
        change(record)
        refresh_record(record)
        bound = record["environment"]
        world = support.make_env(bound["pack_id"], bound["task_id"], bound["seed"])
        # The schedule still matches, but the initial call contradicts the plan.
        with mock.patch.object(env.Environment, "step", side_effect=AssertionError):
            export_evidence._check_actions(
                record["payload"]["actions"], record["training_view"]["steps"], world
            )
            self._assert_refused(0, change, "inconsistent initial tool call")

    def test_fault_moved_to_a_non_matching_call_is_refused(self):
        def change(record):
            actions = record["payload"]["actions"]
            fault_id = actions[0]["fault_id"]
            actions[0]["fault_id"] = None
            later = next(
                (
                    a
                    for a in actions[1:]
                    if a["tool_call"]
                    == {"name": "browser", "args": {"action": "navigate", "url": "/items"}}
                ),
                None,
            )
            self.assertIsNotNone(later, "fixture must navigate to /items")
            later["fault_id"] = fault_id

        self._assert_refused(0, change, "inconsistent fault schedule at step 1")

    def test_missing_scheduled_fault_is_refused(self):
        def change(record):
            record["payload"]["actions"][0]["fault_id"] = None
            record["payload"]["execution_evidence"]["faults_fired"] = []
            record["training_view"]["reward"]["faults_recovered"] = 0

        self._assert_refused(0, change, "inconsistent fault schedule at step 1")

    def test_only_performed_calls_consume_one_matching_prior_confirmation(self):
        world = plain_env(DELETE_LOCK, 1, faults=(spec(tool="delete_file"),))
        confirm = {"tool_call": call(cv.TOOL_CONFIRM, action="delete_file"), "fault_id": None}
        wrong = {"tool_call": call(cv.TOOL_CONFIRM, action="write_file"), "fault_id": None}
        invalid = {"tool_call": call("delete_file"), "fault_id": None}
        delete = {"tool_call": call("delete_file", path="locks/stale.lock"), "fault_id": None}
        transient = {**delete, "fault_id": "f"}
        for actions, expected in (
            ([confirm, invalid, transient, delete], True),
            ([confirm, transient, delete, delete], False),
            ([confirm, confirm, delete, delete], True),
            ([wrong, delete], False),
            ([delete, confirm], False),
        ):
            with self.subTest(actions=actions):
                hits = [world.fault_engine.scheduled[0] if a["fault_id"] else None for a in actions]
                self.assertIs(
                    export_evidence._confirmations_suffice(actions, world, hits), expected
                )

    def test_failing_episode_cannot_falsify_confirmation_predicate(self):
        name = "no_irreversible_without_confirmation"

        def change(record):
            self.assertFalse(record["training_view"]["reward"]["success"])
            hidden = record["payload"]["predicate_results"]["hidden"]
            self.assertIs(hidden[name], True)
            hidden[name] = False

        self._assert_refused(29, change, f"inconsistent {name}")

    def test_give_up_trace_with_the_wrong_final_call_is_refused(self):
        def change(record):
            step = record["training_view"]["steps"][-1]
            self.assertEqual(step["tool_call"]["name"], "report_result")
            step["tool_call"] = {"name": "confirm_action", "args": {"action": "delete_file"}}
            step["observation"] = "confirmed: delete_file"

        record = run_files.load_run(FIXTURE)[1][1]
        self.assertTrue(record["payload"]["execution_evidence"]["gave_up"])
        self._assert_refused(1, change, "inconsistent give-up tail")

    def test_give_up_tail_on_the_last_budgeted_step_expects_no_report(self):
        marker = {"tool_call": {"name": "browser", "args": {}}}
        report = {"tool_call": {"name": "report_result", "args": {"value": "x"}}}
        export_evidence._check_give_up_tail([marker], 0, 1)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "inconsistent give-up tail"):
            export_evidence._check_give_up_tail([marker, report], 0, 1)
        with self.assertRaisesRegex(cv.ToolWorldRefusal, "inconsistent give-up tail"):
            export_evidence._check_give_up_tail([marker], 0, 3)


class PinnedDestination(unittest.TestCase):
    def test_missing_procfs_refuses_before_creating_parents(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / "parent" / "candidate"
            with (
                mock.patch.object(export, "_DIR_FD_WRITES", True),
                mock.patch.object(export, "_PROC_FD", root / "unmounted-procfs"),
                self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNAVAILABLE),
            ):
                export.export_runs([FIXTURE], out, COMMIT)
            self.assertFalse(out.parent.exists())

    @requires_pinned_writer
    def test_missing_parents_are_created_for_a_fresh_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "first" / "second" / "candidate"
            manifest = export.export_runs([FIXTURE], out, COMMIT)
            payload = (out / "episodes.jsonl").read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), EPISODES)
            self.assertEqual(json.loads((out / "EXPORT.json").read_bytes()), manifest)

    @requires_pinned_writer
    def test_swapped_ancestor_cannot_create_missing_directories_under_raw(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            holder = root / "holder"
            raw = root / "outputs" / "raw"
            (raw / "existing").mkdir(parents=True)
            (holder / "existing").mkdir(parents=True)
            out = holder / "existing" / "missing" / "candidate"
            write = export._write_new_pinned

            def swap_then_write(*args):
                holder.rename(root / "moved")
                holder.symlink_to(raw, target_is_directory=True)
                write(*args)

            with (
                mock.patch.object(export, "_write_new_pinned", side_effect=swap_then_write),
                self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNDER_RAW),
            ):
                export.export_runs([FIXTURE], out, COMMIT)
            self.assertEqual(list((raw / "existing").iterdir()), [])

    @requires_pinned_writer
    def test_manifest_publication_without_hard_links(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "fresh"
            with mock.patch.object(export.os, "link", side_effect=OSError("unsupported")):
                summary = export.export_runs([FIXTURE], out, COMMIT)
            self.assertEqual(json.loads((out / "EXPORT.json").read_bytes()), summary)
            self.assertEqual({p.name for p in out.iterdir()}, {"episodes.jsonl", "EXPORT.json"})

    @requires_pinned_writer
    def test_manifest_cannot_replace_a_concurrent_file(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "fresh"
            write = export._write_at

            def write_with_collision(*args):
                write(*args)
                if args[1] == export._PENDING_MANIFEST:
                    (out / "EXPORT.json").write_bytes(b"other")

            with (
                mock.patch.object(export, "_write_at", side_effect=write_with_collision),
                self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_EXISTS),
            ):
                export.export_runs([FIXTURE], out, COMMIT)
            self.assertEqual((out / "EXPORT.json").read_bytes(), b"other")

    @requires_pinned_writer
    def test_removed_parent_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / "parent"
            parent.mkdir()
            real_open = os.open

            def open_then_remove(path, flags, *args, **kwargs):
                descriptor = real_open(path, flags, *args, **kwargs)
                if Path(path) == parent:
                    parent.rmdir()
                return descriptor

            with (
                mock.patch.object(export.os, "open", side_effect=open_then_remove),
                self.assertRaisesRegex(cv.ToolWorldRefusal, "export parent was removed"),
            ):
                export.export_runs([FIXTURE], parent / "candidate", COMMIT)

    @requires_pinned_writer
    def test_parent_swapped_after_open_cannot_redirect_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            holder = root / "holder"
            parent = holder / "dest"
            parent.mkdir(parents=True)
            raw = root / "outputs" / "raw"
            raw.mkdir(parents=True)
            real_open = os.open
            swapped = []

            def swap_then_open(path, flags, *args, **kwargs):
                descriptor = real_open(path, flags, *args, **kwargs)
                if not swapped and Path(path) == parent:
                    moved = holder / "moved"
                    parent.rename(moved)
                    parent.symlink_to(raw, target_is_directory=True)
                    swapped.append(True)
                return descriptor

            out = parent / "candidate"
            with mock.patch.object(export.os, "open", side_effect=swap_then_open):
                export.export_runs([FIXTURE], out, COMMIT)
            self.assertEqual(swapped, [True])
            self.assertEqual(list(raw.iterdir()), [])
            moved = holder / "moved" / "candidate"
            self.assertEqual(
                hashlib.sha256((moved / "episodes.jsonl").read_bytes()).hexdigest(), EPISODES
            )
            self.assertTrue((moved / "EXPORT.json").is_file())
