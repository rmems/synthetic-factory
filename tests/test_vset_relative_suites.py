"""Benign sibling imports stay within the already frozen suite folder."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vset_testutil import reference_report, vset

SUITE = """import unittest
from .helper import ANSWER

class RelativeTests(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(ANSWER, 42)
"""


class RelativeSuiteTests(unittest.TestCase):
    def test_relative_sibling_passes_collection_and_grading(self):
        before = set(sys.modules)
        report = reference_report("relative.py", {
            "tests/__init__.py": "",
            "src/vset_oracle_tests_relative__RelativeTests__test_answer__siblings/helper.py": "ANSWER = 0",
            "tests/helper.py": "ANSWER = 42\n",
            "tests/relative.py": SUITE,
        })
        self.assertTrue(report["reference"]["ok"], report)
        self.assertEqual(len(report["reference"]["tests"]), 1)
        self.assertEqual(report["reference"]["tests"][0]["id"],
                         "vset_oracle_tests_relative.RelativeTests.test_answer")
        self.assertFalse([name for name in set(sys.modules) - before if "__siblings" in name])

    def test_already_published_ids_are_unchanged(self):
        stable = "vset_oracle_tests_relative.RelativeTests.test_answer"
        suite = SUITE.replace("    def test_answer", f"    def id(self): return {stable!r}\n    def test_answer")
        report = reference_report("relative.py", {"tests/relative.py": suite, "tests/helper.py": "ANSWER = 42"})
        self.assertTrue(report["reference"]["ok"], report)

    def test_dotted_directory_preserves_published_id(self):
        report = reference_report("v1.0/check.py", {
            "tests/v1.0/helper.py": "ANSWER = 42\n",
            "tests/v1.0/check.py": SUITE.replace("class RelativeTests", "assert ANSWER == 42\nclass RelativeTests"),
        })
        self.assertTrue(report["reference"]["ok"], report)
        self.assertEqual(report["reference"]["tests"][0]["id"],
                         "vset_oracle_tests_v1.0_check.RelativeTests.test_answer")

    def test_relative_import_cannot_reach_pack_parent(self):
        escaping_suite = SUITE.replace("from .helper", "from ..helper")
        files = {"helper.py": "ANSWER = 42\n", "tests/relative.py": escaping_suite}
        with self.assertRaisesRegex(vset.VSetValidationError, "beyond top-level"):
            reference_report("relative.py", files)

    def test_missing_sibling_fails_closed(self):
        with self.assertRaisesRegex(vset.VSetValidationError, "relative"):
            reference_report("relative.py", {"tests/relative.py": SUITE})
