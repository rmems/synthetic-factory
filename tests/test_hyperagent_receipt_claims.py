"""Offline checks for worksheet classification and explicit receipt declarations."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock

from scripts import hyperagent_inputs, hyperagent_receipt


class ReceiptClaimTests(unittest.TestCase):
    def test_numbered_math_expressions_remain_plain_text(self):
        path = Path("worksheet.txt")
        for line in (b"[1] 2 + 2 = ___", b"[1] (2 + 2) * 3 = ___"):
            with self.subTest(line=line):
                self.assertIsNone(
                    hyperagent_inputs.parse_document(b"Arithmetic practice\n" + line, path)
                )

    def test_bracket_led_prose_remains_a_plain_text_worksheet(self):
        path = Path("worksheet.txt")
        for line in (
            "[null hypothesis]",
            "[ ] option",
            "[x] done",
            "[2 points] Add",
            "[worksheet](https://example.invalid/fractions)",
        ):
            with self.subTest(line=line):
                self.assertIsNone(hyperagent_inputs.parse_document(line.encode(), path))
                after_title = f"Fractions practice\n{line}\n".encode()
                self.assertIsNone(hyperagent_inputs.parse_document(after_title, path))

    def test_legacy_web_schemas_require_their_own_task_binding(self):
        expected = {"model_identity": "DeepSeek V4.1 Flash"}
        for role in ("record", "manifest"):
            claim = expected | {
                "schema": f"hyperagent-web-{role}-v1",
                "prompt_task_sha256": "a" * 64,
            }
            with self.subTest(role=role), self.assertRaisesRegex(ValueError, "legacy web schema"):
                hyperagent_receipt._check_claims(claim, expected, role)

    def test_worksheet_requires_utf8_without_nuls(self):
        path = Path("worksheet.txt")
        row = '{"model":"Kimi K3"}'
        for raw in (
            row.encode("utf-16"),
            row.encode("utf-16-be"),
            row.encode("utf-16-le"),
            b"Fractions\nAdd 1/4\x00 and 2/4.",
            b"Fractions\n\xff",
        ):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "UTF-8"):
                hyperagent_inputs.parse_document(raw, path)

    def test_structured_values_are_not_worksheet_notation(self):
        path = Path("worksheet.txt")
        for line in (
            b"[true]",
            b"[false]",
            b"[null]",
            b"[true, false, null]",
            b"[true,]",
            b"[false, null, 2]",
            b"[null, invalid]",
            b"[null false]",
            b"{1, 2,}",
            b"{1,,3}",
            b"{1, 2} trailing",
            b"[1]",
            b'[1] {"model":"Kimi K3"}',
            b"[1] [2, 3]",
            b'[1] 2 + 2 {"model":"Kimi K3"}',
            b'[1] (2 + 2) {"model":"Kimi K3"}',
            b'[x] Done {"model":"Kimi K3"}',
            b'[2 points] Add {"model":"Kimi K3"}',
            b'[worksheet](notes.md) {"model":"Kimi K3"}',
            b'{"model":"Kimi K3"}',
            b'{"model":',
        ):
            raw = b"Fractions practice\n" + line
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, "mixed worksheet"):
                hyperagent_inputs.parse_document(raw, path)

    def test_omitted_claim_skips_comparison(self):
        labels = MagicMock(spec=list)
        expected = {"record_model_identities": labels}
        hyperagent_receipt._check_object({}, expected, "artifact")
        self.assertFalse(labels.__ne__.called)

    def test_declared_record_models_must_match(self):
        expected = {"record_model_identities": ["DeepSeek V4.1 Flash"]}
        row = {"record_model_identities": ["Kimi K3"]}
        with self.assertRaisesRegex(ValueError, "record_model_identities conflicts"):
            hyperagent_receipt._check_object(row, expected, "artifact")
