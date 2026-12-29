"""Offline checks for worksheet classification and explicit receipt declarations."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock

from scripts import hyperagent_inputs, hyperagent_receipt


class ReceiptClaimTests(unittest.TestCase):
    def test_structured_values_are_not_worksheet_notation(self):
        path = Path("worksheet.txt")
        for line in (
            b"[true]",
            b"[false]",
            b"[null]",
            b"[true, false, null]",
            b"[1]",
            b'[1] {"model":"Kimi K3"}',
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
        labels.__ne__.assert_not_called()

    def test_declared_record_models_must_match(self):
        expected = {"record_model_identities": ["DeepSeek V4.1 Flash"]}
        row = {"record_model_identities": ["Kimi K3"]}
        with self.assertRaisesRegex(ValueError, "record_model_identities conflicts"):
            hyperagent_receipt._check_object(row, expected, "artifact")
