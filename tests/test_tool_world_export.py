"""Offline candidate projection using only the committed fictional run."""

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tool_world_test_support as support
from tool_world import cli, env, export, generate, run_files
from tool_world import vocabulary as cv
from tool_world._contract import load_strict_json
from tool_world_export_support import COMMIT, EPISODES, FIXTURE, requires_pinned_writer, save_run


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
