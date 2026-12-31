"""Offline checks for the direct Hyperagent metadata contract."""

import hashlib
import io
import json
import os
import re
import runpy
import signal
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from itertools import product
from pathlib import Path
from unittest.mock import patch

from scripts import hyperagent_inputs, hyperagent_metadata

MODEL_LABELS = (
    "DeepSeek V4.1 Flash 1214",
    "DeepSeek V4.1 Flash",
    "DeepSeek V4 Pro",
    "DeepSeek V4 Flash",
    "Kimi K3.1 Pro",
    "Kimi K3",
    "Kimi K2.6",
    "Mistral Large 4",
)


class HyperagentMetadataTests(unittest.TestCase):
    def setUp(self):
        self.metadata = {
            "schema": "hyperagent-artifact-metadata-v1",
            "channel": "hyperagent",
            "model_identity": MODEL_LABELS[0],
            "record_model_identities": [MODEL_LABELS[0]],
            "generated_at": "2026-12-17T12:00:00Z",
            "task_pack_sha256": "1" * 64,
            "artifact_sha256": "2" * 64,
            "manifest_sha256": "3" * 64,
            "project_training_policy": "blocked",
            "export_policy": "blocked",
        }

    def worksheet_receipt(self, label=MODEL_LABELS[0]):
        return self.receipt_fixture(
            label,
            {
                "task.json": b'{"topic":"adding fractions","problem_count":1}',
                "worksheet.txt": b"Add 1/4 and 2/4.\nAnswer: 3/4.\n",
                "manifest.json": b'{"filename":"worksheet.txt","problem_count":1}',
            },
        )

    def receipt_fixture(self, label, inputs, count=1):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        files = []
        for filename, raw in inputs.items():
            path = root / filename
            path.write_bytes(raw)
            files.append(path)
        digests = {
            field: hashlib.sha256(path.read_bytes()).hexdigest()
            for field, path in zip(
                ("task_pack_sha256", "artifact_sha256", "manifest_sha256"), files, strict=True
            )
        }
        metadata = dict(
            self.metadata, **digests, model_identity=label, record_model_identities=[label] * count
        )
        envelope = root / "metadata.json"
        envelope.write_text(json.dumps(metadata), encoding="utf-8")
        command = ["hyperagent_metadata", str(envelope), "--receipt", *map(str, files)]
        return metadata, files, command

    def tile_receipt(self, artifact, *, filename="artifact.json", count=1, overrides=None):
        label = "DeepSeek V4.1 Flash"
        inputs = {
            "task.json": b'{"task":"fictional-tile","model":"DeepSeek V4.1 Flash"}',
            filename: artifact,
            "manifest.json": json.dumps({"count": count, "model": label}).encode(),
        }
        _, _, command = self.receipt_fixture(label, inputs | (overrides or {}), count)
        return command

    def test_receipt_requires_artifact_even_when_metadata_is_valid(self):
        metadata, (_, worksheet, _), command = self.worksheet_receipt()
        worksheet.unlink()
        self.assertEqual(hyperagent_metadata.validate_metadata(metadata), MODEL_LABELS[0])
        self.assert_receipt_error(command, worksheet.name)

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(signal, "setitimer"), "requires POSIX")
    def test_receipt_rejects_fifo_without_waiting_for_a_writer(self):
        _, (_, worksheet, _), command = self.worksheet_receipt()
        worksheet.unlink()
        os.mkfifo(worksheet)

        def deadline(_signum, _frame):
            self.fail("receipt blocked while opening the FIFO")

        previous = signal.signal(signal.SIGALRM, deadline)
        try:
            signal.setitimer(signal.ITIMER_REAL, 5)
            self.assert_receipt_error(command, "special file")
            fifo = worksheet.stat()
            with self.assertRaisesRegex(ValueError, "artifact_sha256 requires a regular file"):
                hyperagent_inputs._check_opened_file(fifo, fifo, "artifact_sha256")
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    def test_receipt_rejects_each_file_digest_mismatch(self):
        for index, field in enumerate(("task_pack_sha256", "artifact_sha256", "manifest_sha256")):
            with self.subTest(field=field):
                _, files, command = self.worksheet_receipt()
                files[index].write_bytes(b"Changed worksheet handoff file.\n")
                self.assert_receipt_error(command, f"{field} does not match")

    def test_receipt_rejects_oversized_file_instead_of_reading_a_prefix(self):
        command = self.tile_receipt(b'{"model":"DeepSeek V4.1 Flash"}' + b" " * 1024)
        with patch.object(hyperagent_inputs, "MAX_RECEIPT_FILE_BYTES", 1024):
            self.assert_receipt_error(command, "artifact_sha256 exceeds the receipt size limit")
            with io.BytesIO(b" " * 2048) as source:
                with self.assertRaisesRegex(ValueError, "receipt size limit"):
                    hyperagent_inputs._read_bounded(source, "artifact_sha256")
                self.assertEqual(source.tell(), 1025)

    @unittest.skipUnless(os.name == "posix", "POSIX requires intermediate directories to exist")
    def test_nonexistent_parent_cannot_be_normalized_away(self):
        _, _, command = self.worksheet_receipt()
        for index in (1, 3, 4, 5):
            with self.subTest(index=index):
                original = Path(command[index])
                changed = command.copy()
                changed[index] = str(original.parent / "missing" / ".." / original.name)
                self.assert_receipt_error(changed, "missing")

    def test_opened_file_must_match_supplied_path(self):
        _, (task, worksheet, _), _ = self.worksheet_receipt()
        before, opened = task.stat(), worksheet.stat()
        with self.assertRaisesRegex(ValueError, "changed while opening"):
            hyperagent_inputs._check_opened_file(before, opened, "task_pack_sha256")

    def test_file_must_still_be_under_an_operator_root_at_open(self):
        _, _, command = self.worksheet_receipt()
        with patch.object(hyperagent_inputs, "operator_roots", return_value=()):
            self.assert_receipt_error(command, "outside the operator roots")

    def assert_receipt_error(self, command, message):
        with (
            patch("sys.argv", command),
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()) as errors,
            self.assertRaises(SystemExit) as result,
        ):
            hyperagent_metadata.main()
        self.assertEqual(result.exception.code, 2)
        self.assertEqual(output.getvalue(), "")
        self.assertIn(message, errors.getvalue())

    def test_matching_receipt_is_review_only(self):
        for label in MODEL_LABELS:
            with self.subTest(label=label):
                metadata, _, command = self.worksheet_receipt(label)
                with patch("sys.argv", command), redirect_stdout(io.StringIO()) as output:
                    hyperagent_metadata.main()
                self.assertEqual(
                    json.loads(output.getvalue()),
                    {
                        "channel": "hyperagent",
                        "model_identity": label,
                        "task_pack_sha256": metadata["task_pack_sha256"],
                        "artifact_sha256": metadata["artifact_sha256"],
                        "manifest_sha256": metadata["manifest_sha256"],
                        "status": "review_only",
                        "rights_status": "unresolved",
                        "eligible": 0,
                        "admitted": 0,
                        "exported": 0,
                    },
                )

    def test_exact_hyperagent_labels(self):
        roster = json.loads(hyperagent_metadata.ROSTER_PATH.read_text(encoding="utf-8"))
        expected = dict.fromkeys(MODEL_LABELS, "unmapped")
        expected["DeepSeek V4.1 Flash"] = "scope_review_required"
        self.assertEqual(roster["models"], expected)
        for label in MODEL_LABELS:
            with self.subTest(label=label):
                metadata = dict(
                    self.metadata, model_identity=label, record_model_identities=[label]
                )
                self.assertEqual(hyperagent_metadata.validate_metadata(metadata), label)

    def test_matching_hashes_cannot_override_a_different_artifact_model(self):
        wrong = b'{"task":"fictional-tile","model":"Kimi K3"}'
        for filename in ("artifact.json", "artifact.jsonl", "worksheet.txt"):
            with self.subTest(filename=filename):
                command = self.tile_receipt(wrong, filename=filename)
                self.assert_receipt_error(command, "model")

    def test_worksheet_headings_cannot_mask_embedded_records(self):
        headings = (
            "[Fractions worksheet]",
            "[Fractions: review]",
            "[true, false, or neither?]",
            "[Révision]",
            "Fractions",
            "[1. Warm-up]",
            "[1] Add 1/4 and 2/4.",
            "{-1, 1/2, 2.5}",
        )
        for heading, newline in product(headings, ("\n", "\r\n", "\r", "\u2028", "\u2029", "\x85")):
            with self.subTest(heading=heading, newline=newline):
                lines = (
                    heading,
                    "[Warm-up]",
                    "[1] Add 1/4 and 2/4.",
                    "{1, 2, 3}",
                    "[Answer key]",
                    "3/4",
                )
                worksheet = newline.join(lines).encode()
                command = self.tile_receipt(worksheet, filename="worksheet.txt")
                with patch("sys.argv", command), redirect_stdout(io.StringIO()) as output:
                    hyperagent_metadata.main()
                receipt = json.loads(output.getvalue())
                self.assertEqual(receipt["artifact_sha256"], hashlib.sha256(worksheet).hexdigest())
                self.assertEqual(receipt["status"], "review_only")
                mixed = newline.join((*lines, '{"model":"Kimi K3"}')).encode()
                command = self.tile_receipt(mixed, filename="worksheet.txt")
                self.assert_receipt_error(command, "mixed worksheet")

    def test_malformed_array_in_text_file_is_rejected(self):
        command = self.tile_receipt(b'[{"model":"Kimi K3"}', filename="worksheet.txt")
        self.assert_receipt_error(command, "Expecting")

    def test_jsonl_is_a_record_format_and_cannot_replace_the_manifest(self):
        _, _, command = self.receipt_fixture(
            "Kimi K3",
            {
                "task.json": b'{"model":"Kimi K3"}',
                "artifact.jsonl": b'{"model":"Kimi K3"}\n',
                "manifest.jsonl": b'{"count":1}\n',
            },
        )
        self.assert_receipt_error(command, "manifest must be a single JSON object")

    def test_all_structured_rows_must_match_the_batch(self):
        first = b'{"model":"DeepSeek V4.1 Flash"}'
        second = b'{"model_identity":"DeepSeek V4.1 Flash"}'
        for filename, raw in (
            ("artifact.json", b"[" + first + b"," + second + b"]"),
            ("worksheet.txt", b"[" + first + b"," + second + b"]"),
            ("artifact.json", b'{"records":[' + first + b"," + second + b"]}"),
            ("artifact.jsonl", first + b"\n" + second + b"\n"),
        ):
            with self.subTest(filename=filename, raw=raw):
                command = self.tile_receipt(raw, filename=filename, count=2)
                with patch("sys.argv", command), redirect_stdout(io.StringIO()) as output:
                    hyperagent_metadata.main()
                self.assertEqual(json.loads(output.getvalue())["status"], "review_only")
                mixed = raw.replace(second, b'{"model_identity":"Kimi K3"}')
                command = self.tile_receipt(mixed, filename=filename, count=2)
                self.assert_receipt_error(command, "model_identity conflicts")

    def test_jsonl_stops_at_first_excess_row(self):
        row = b'{"model":"DeepSeek V4.1 Flash"}\n'
        command = self.tile_receipt(row + row + b"invalid\n", filename="artifact.jsonl")
        self.assert_receipt_error(command, "row count exceeds")

    def test_jsonl_task_pack_checks_nested_model_claims(self):
        _, _, command = self.receipt_fixture(
            "Kimi K3",
            {
                "task.jsonl": b'{"model":"Kimi K3"}\n{"tasks":[{"model":"Kimi K2.6"}]}\n',
                "artifact.json": b'{"model":"Kimi K3"}',
                "manifest.json": b'{"count":1}',
            },
        )
        self.assert_receipt_error(command, "task_pack model conflicts")

    def test_empty_jsonl_task_pack_cannot_receive_a_receipt(self):
        _, _, command = self.receipt_fixture(
            "Kimi K3",
            {"task.jsonl": b"", "worksheet.txt": b"1 + 2", "manifest.json": b'{"count":1}'},
        )
        self.assert_receipt_error(command, "JSONL input must contain at least one object")

    def test_receipt_checks_batch_ids_even_when_metadata_omits_them(self):
        for field in ("thread_id", "run_id"):
            with self.subTest(field=field):
                row = json.dumps({"model": "DeepSeek V4.1 Flash", field: "batch-one"}).encode()
                manifest = json.dumps(
                    {
                        "records_artifact": {
                            "record_count": 1,
                            "sha256": hashlib.sha256(row).hexdigest(),
                        },
                        field: "batch-two",
                    }
                ).encode()
                command = self.tile_receipt(row, overrides={"manifest.json": manifest})
                self.assert_receipt_error(
                    command, f"manifest {field} conflicts with an earlier receipt declaration"
                )

    def test_declared_metadata_ids_bind_the_entire_receipt(self):
        self.metadata.update(thread_id="thread-one", run_id="run-one")
        for field, value in (("thread_id", "thread-two"), ("run_id", "run-two"), ("run_id", "")):
            with self.subTest(field=field, value=value):
                row = json.dumps({"model": "DeepSeek V4.1 Flash", field: value}).encode()
                self.assert_receipt_error(self.tile_receipt(row), field)

    def test_matching_nested_manifest_binding_preserves_review_only_status(self):
        row = b'{"model":"Mistral Large 4"}\n'
        binding = {"record_count": 1, "sha256": hashlib.sha256(row).hexdigest()}
        _, _, command = self.receipt_fixture(
            "Mistral Large 4",
            {
                "task.jsonl": b'{"model":"Mistral Large 4"}\n',
                "artifact.jsonl": row,
                "manifest.json": json.dumps({"records_artifact": binding}).encode(),
            },
        )
        with patch("sys.argv", command), redirect_stdout(io.StringIO()) as output:
            hyperagent_metadata.main()
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["status"], "review_only")
        self.assertEqual(receipt["artifact_sha256"], binding["sha256"])

    def test_receipt_rejects_ambiguous_or_invalid_structured_data(self):
        for raw, reason in (
            (b'{"model":"DeepSeek V4.1 Flash","model_identity":"Kimi K3"}', "model_identity"),
            (b'{"model":"DeepSeek V4.1 Flash","model_label":"Kimi K3"}', "model_label"),
            (b'{"model":"Kimi K3","model":"DeepSeek V4.1 Flash"}', "duplicate"),
            (b'{"model":"DeepSeek V4.1 Flash "}', "model"),
            (b'{"model":"DeepSeek V4.1 Flash","meta":{"model":"Kimi K3"}}', "model"),
            (b'{"model":"DeepSeek V4.1 Flash","channel":"openrouter_api"}', "channel"),
            (b'{"model":"DeepSeek V4.1 Flash","generation_surface":"hyperagent_web"}', "surface"),
            (b'{"model":"DeepSeek V4.1 Flash","serving_provider":"claimed"}', "serving_provider"),
            (b'{"model":"DeepSeek V4.1 Flash","export_policy":"allowed"}', "export_policy"),
            (b'{"model":"DeepSeek V4.1 Flash","rights_status":"approved"}', "rights_status"),
            (b'{"model":"DeepSeek V4.1 Flash","records":{}}', "artifact records"),
            (b'{"task":"fictional-tile"}', "model"),
            (b'{"model":null}', "model"),
            (b'{"model":', "error:"),
            (b"null", "receipt JSON"),
            (b"[null]", "artifact row 1"),
            (b"[]", "count"),
        ):
            with self.subTest(raw=raw):
                self.assert_receipt_error(self.tile_receipt(raw), reason)

    def test_jsonl_rejects_duplicate_keys_on_a_later_line(self):
        raw = (
            b'{"model":"DeepSeek V4.1 Flash"}\n{"model":"Kimi K3","model":"DeepSeek V4.1 Flash"}\n'
        )
        command = self.tile_receipt(raw, filename="artifact.ndjson", count=2)
        self.assert_receipt_error(command, "duplicate")

    def test_receipt_checks_task_and_manifest_claims(self):
        row = b'{"model":"DeepSeek V4.1 Flash"}'
        for filename, raw, reason in (
            ("task.json", b'{"model_identity":"Kimi K3"}', "model_identity"),
            ("manifest.json", b'{"model":"Mistral Large 4"}', "model"),
            ("manifest.json", b"[]", "manifest must be a single JSON object"),
            ("manifest.json", b'{"count":2}', "count"),
            ("manifest.json", b'{"count":true}', "count"),
            ("manifest.json", b'{"count":1,"record_count":2}', "record_count"),
            ("manifest.json", b'{"records_artifact":{"record_count":2}}', "record_count"),
            (
                "manifest.json",
                b'{"records_artifact":{"sha256":"wrong"}}',
                "records_artifact.sha256",
            ),
        ):
            with self.subTest(filename=filename, raw=raw):
                command = self.tile_receipt(row, overrides={filename: raw})
                self.assert_receipt_error(command, reason)

    def test_invalid_metadata(self):
        for overrides in (
            {"channel": "hyperagent_web"},
            {"channel": "openrouter_api"},
            {"model_identity": "DeepSeek V4.1 Flash 1214 "},
            {"model_identity": "deepseek/deepseek-v4.1-flash-1017"},
            {"model_identity": "Kimi K3.1", "record_model_identities": ["Kimi K3.1"]},
            {"record_model_identities": list(MODEL_LABELS[:2])},
            {"record_model_identities": [MODEL_LABELS[0], "Kimi K3", "Mistral Large 4"]},
            {"serving_provider": "unverified-provider"},
            {"rights_status": "approved"},
            {"evidence": {"distillation_rights": "approved"}},
            {
                "evidence": {"distillation_rights": "a" * 64},
                "project_training_policy": "allowed",
            },
            {"record_model_identities": []},
            {"artifact_sha256": "x" * 64},
            {"thread_id": " "},
            {"evidence": {"serving_route": "unbound provider string"}},
            {"evidence": {"model_rights": "a" * 64}},
            {"project_training_policy": "allowed"},
            {"export_policy": "allowed"},
            {"generation_surface": "hyperagent_mcp_thread"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                hyperagent_metadata.validate_metadata(self.metadata | overrides)

    def test_timestamp_format(self):
        for timestamp in (
            "2026-12-17T12:00:00",
            "2026-12-17X12:00:00Z",
            "2026-12-17 12:00:00+00:00",
            "2026-12-17T12:00:00+00:60",
            "2026-02-30T12:00:00Z",
            "2026-12-17T25:00:00Z",
        ):
            with (
                self.subTest(timestamp=timestamp),
                self.assertRaisesRegex(ValueError, "generated_at"),
            ):
                hyperagent_metadata.validate_metadata(self.metadata | {"generated_at": timestamp})
        timestamp = "2026-12-17T12:00:00.123-05:30"
        self.assertEqual(
            hyperagent_metadata.validate_metadata(self.metadata | {"generated_at": timestamp}),
            MODEL_LABELS[0],
        )

    def test_separate_evidence_references_do_not_lift_blocks(self):
        metadata = dict(
            self.metadata,
            evidence={
                "model_revision": "a" * 64,
                "serving_route": "b" * 64,
                "generation_rights": "c" * 64,
                "distillation_rights": "d" * 64,
                "redistribution_rights": "e" * 64,
            },
        )
        self.assertEqual(hyperagent_metadata.validate_metadata(metadata), MODEL_LABELS[0])
        with self.assertRaisesRegex(ValueError, "export_policy must be blocked"):
            hyperagent_metadata.validate_metadata(metadata | {"export_policy": "allowed"})

    def test_invalid_roster(self):
        roster = json.loads(hyperagent_metadata.ROSTER_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            roster_path = Path(directory) / "roster.json"
            with patch.object(hyperagent_metadata, "ROSTER_PATH", roster_path):
                for field in (
                    "schema",
                    "channel",
                    "models",
                    "project_training_policy",
                    "export_policy",
                ):
                    with (
                        self.subTest(missing=field),
                        self.assertRaisesRegex((TypeError, ValueError), "roster"),
                    ):
                        roster_path.write_text(
                            json.dumps({k: v for k, v in roster.items() if k != field})
                        )
                        hyperagent_metadata.validate_metadata(self.metadata)
                for field in ("project_training_policy", "export_policy"):
                    with (
                        self.subTest(allowed=field),
                        self.assertRaisesRegex((TypeError, ValueError), "roster"),
                    ):
                        roster_path.write_text(json.dumps(roster | {field: "allowed"}))
                        hyperagent_metadata.validate_metadata(self.metadata)

                with self.assertRaisesRegex(ValueError, "roster models must be nonempty"):
                    roster_path.write_text(json.dumps(roster | {"models": {}}), encoding="utf-8")
                    hyperagent_metadata.validate_metadata(self.metadata)

    def test_cli_reports_valid_metadata_and_blocked_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            path.write_text(json.dumps(self.metadata), encoding="utf-8")
            with (
                patch("sys.argv", ["hyperagent_metadata", str(path)]),
                redirect_stdout(io.StringIO()) as output,
            ):
                runpy.run_path(hyperagent_metadata.__file__, run_name="__main__")
        self.assertEqual(
            output.getvalue(),
            f"Valid metadata for {MODEL_LABELS[0]}. Training and export blocked.\n",
        )

    def test_cli_reports_invalid_or_missing_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            for contents, message in (
                (None, "metadata.json"),
                ('{"channel":"hyperagent","channel":"hyperagent"}', "duplicate"),
                ("[]", "metadata must be of type dict"),
                (
                    json.dumps(self.metadata | {"export_policy": "allowed"}),
                    "export_policy must be blocked",
                ),
            ):
                with self.subTest(message=message):
                    if contents is not None:
                        path.write_text(contents, encoding="utf-8")
                    with (
                        patch("sys.argv", ["hyperagent_metadata", str(path)]),
                        redirect_stdout(io.StringIO()) as output,
                        redirect_stderr(io.StringIO()) as errors,
                        self.assertRaises(SystemExit) as result,
                    ):
                        runpy.run_path(hyperagent_metadata.__file__, run_name="__main__")
                    self.assertEqual(result.exception.code, 2)
                    self.assertEqual(output.getvalue(), "")
                    self.assertIn(message, errors.getvalue())

    def test_cli_reports_decoder_recursion_as_an_argument_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            path.write_text(json.dumps(self.metadata), encoding="utf-8")
            with (
                patch("sys.argv", ["hyperagent_metadata", str(path)]),
                patch.object(
                    hyperagent_metadata,
                    "load_strict_json",
                    side_effect=RecursionError("decoder limit"),
                ),
                redirect_stderr(io.StringIO()) as errors,
                self.assertRaises(SystemExit) as result,
            ):
                hyperagent_metadata.main()
        self.assertEqual(result.exception.code, 2)
        self.assertIn("error: decoder limit", errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())

    def test_malformed_roster_entries(self):
        roster = json.loads(hyperagent_metadata.ROSTER_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            roster_path = Path(directory) / "roster.json"
            with patch.object(hyperagent_metadata, "ROSTER_PATH", roster_path):
                for label, status in (
                    ("", None),
                    ("  ", "unmapped"),
                    (MODEL_LABELS[0], None),
                    (MODEL_LABELS[0], []),
                    (MODEL_LABELS[0], "approved"),
                ):
                    with (
                        self.subTest(label=label, status=status),
                        self.assertRaisesRegex(ValueError, "roster model"),
                    ):
                        roster_path.write_text(
                            json.dumps(roster | {"models": {label: status}}), encoding="utf-8"
                        )
                        metadata = dict(
                            self.metadata, model_identity=label, record_model_identities=[label]
                        )
                        hyperagent_metadata.validate_metadata(metadata)

    def test_documentation_example(self):
        guide = Path(__file__).resolve().parents[1] / "docs/hyperagent-artifact-metadata.md"
        _, heading, section = guide.read_text(encoding="utf-8").partition("\n## Metadata example\n")
        self.assertTrue(heading, "missing Metadata example section")
        section = section.partition("\n## ")[0]
        blocks = re.findall(r"^```json[ \t]*\n(.*?)^```[ \t]*$", section, re.MULTILINE | re.DOTALL)
        self.assertEqual(len(blocks), 1, "expected one fenced JSON metadata example")
        self.assertIn(hyperagent_metadata.validate_metadata(json.loads(blocks[0])), MODEL_LABELS)
