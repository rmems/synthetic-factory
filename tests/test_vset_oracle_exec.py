#!/usr/bin/env python3
"""VSET oracle execution and pack-snapshot tests."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from pipelines import vset_oracle_exec as oracle_exec
from pipelines import vset_oracle_route as route
from tests.vset_testutil import ACCEPT, MANIFEST, PACK, REJECT, vset
from tests.vset_testutil import codes as _codes
from tests.vset_testutil import load_record as _load


class OracleExecutionTests(unittest.TestCase):
    def test_colliding_module_paths_cannot_grade_the_first_suite_twice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            paths = ["tests/a_b.py", "tests/a/b.py"]
            (pack / "tests/a").mkdir(parents=True)
            for relative in paths:
                (pack / relative).write_text(
                    "import unittest\nclass T(unittest.TestCase):\n"
                    f"    def test_value(self): self.assertTrue({relative == paths[0]})\n"
                )
            with self.assertRaisesRegex(vset.VSetValidationError, "colliding suite"):
                vset.run_oracle(pack, reference_tests=paths)

    def test_suite_restoration_cannot_replace_patched_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            shutil.copytree(PACK, pack)
            (pack / "src/reference.py").write_text(
                "import counter, unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_value(self): self.assertEqual(counter.VALUE, 0)\n"
            )
            (pack / "src/counter.py").write_text("VALUE = 0\n")
            with self.assertRaisesRegex(vset.VSetValidationError, "illegal oracle suite path"):
                vset.run_oracle(
                    pack,
                    patch={"files": {"src/counter.py": "VALUE = 1\n"}},
                    reference_tests=["src/reference.py"],
                )

    def test_constructor_error_is_a_validation_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            shutil.copytree(PACK, pack)
            (pack / "tests/reference.py").write_text(
                "import counter, unittest\n"
                "class T(unittest.TestCase):\n"
                "    def __init__(self, method):\n"
                "        super().__init__(method)\n"
                "        self.value = counter.missing_attribute\n"
                "    def test_value(self): pass\n"
            )
            record = _load(ACCEPT / "issue-patch-validated.json")
            record["environment"]["repo_snapshot_hash"] = vset.pack_snapshot_hash(pack)
            errors, _ = vset.validate_record_with_oracle(record, pack)
            self.assertIn("vset.oracle_execution_mismatch", _codes(errors))
            self.assertIn("test execution failed", str(errors))

    def test_patched_tree_hash_includes_bytecode_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
            bytecode = root / "module.pyc"
            bytecode.write_bytes(b"first")
            first = oracle_exec._tree_hash(root)
            bytecode.write_bytes(b"second")
            self.assertNotEqual(oracle_exec._tree_hash(root), first)

    def test_pack_snapshot_matches_accepted_fixtures(self) -> None:
        digest = vset.pack_snapshot_hash(PACK)
        for path in sorted(ACCEPT.glob("*.json")):
            record = _load(path)
            self.assertEqual(record["environment"]["repo_snapshot_hash"], digest, path.name)

    def test_pack_snapshot_ignores_bytecode(self) -> None:
        before = vset.pack_snapshot_hash(PACK)
        cache = PACK / "tests" / "__pycache__"
        cache.mkdir(exist_ok=True)
        junk = cache / "reference.cpython-314.pyc"
        junk.write_bytes(b"not-a-real-pyc")
        try:
            self.assertEqual(vset.pack_snapshot_hash(PACK), before)
        finally:
            junk.unlink(missing_ok=True)

    def test_pack_snapshot_ignores_factory_metadata(self) -> None:
        before = vset.pack_snapshot_hash(PACK)
        pack_meta = PACK / "PACK.json"
        original = pack_meta.read_text()
        try:
            pack_meta.write_text(original.replace("vset-counter-v1", "vset-counter-mutated"))
            self.assertEqual(vset.pack_snapshot_hash(PACK), before)
        finally:
            pack_meta.write_text(original)

    def test_validated_issue_patch_oracle_executes(self) -> None:
        record = _load(ACCEPT / "issue-patch-validated.json")
        errors, execution = vset.validate_record_with_oracle(record, PACK)
        self.assertEqual(_codes(errors), [], [str(error) for error in errors])
        self.assertIsNotNone(execution)
        if execution is None:
            self.fail("expected an oracle execution report")
        self.assertTrue(execution["reference"]["ok"])
        self.assertTrue(execution["hidden"]["ok"])

    def test_validated_review_and_recovery_oracles_execute(self) -> None:
        for name in (
            "review-remediation-validated.json",
            "failure-recovery-validated.json",
        ):
            with self.subTest(name=name):
                errors, execution = vset.validate_record_with_oracle(
                    _load(ACCEPT / name), PACK
                )
                self.assertEqual(_codes(errors), [], [str(error) for error in errors])
                self.assertTrue(execution["reference"]["ok"])
                self.assertTrue(execution["hidden"]["ok"])

    def test_provisional_runs_reference_without_claiming_validated(self) -> None:
        record = _load(ACCEPT / "provisional.json")
        errors, execution = vset.validate_record_with_oracle(record, PACK)
        self.assertEqual(_codes(errors), [], [str(error) for error in errors])
        self.assertTrue(execution["reference"]["ok"])
        self.assertIsNone(execution["hidden"])
        self.assertEqual(record["oracle"]["status"], "provisional")

    def test_invalid_impossible_is_measured_without_self_certifying(self) -> None:
        record = _load(ACCEPT / "invalid-impossible.json")
        errors, execution = vset.validate_record_with_oracle(record, PACK)
        self.assertEqual(_codes(errors), [], [str(error) for error in errors])
        self.assertIsNone(execution)
        self.assertEqual(record["curation"]["reason_codes"], ["vset.impossible_task"])

    def test_unpatched_hidden_tests_fail_and_cannot_validate(self) -> None:
        record = _load(ACCEPT / "issue-patch-validated.json")
        del record["payload"]["patch"]
        errors, execution = vset.validate_record_with_oracle(record, PACK)
        self.assertIn("vset.oracle_execution_mismatch", _codes(errors))
        self.assertIsNotNone(execution, [str(error) for error in errors])
        if execution is None:
            self.fail("expected an oracle execution report")
        self.assertFalse(execution["hidden"]["ok"])

    def test_hidden_pass_is_meaningless_when_oracle_is_self_certified(self) -> None:
        record = _load(REJECT / "self-certify-solver-pass.json")
        errors, execution = vset.validate_record_with_oracle(record, PACK)
        codes = _codes(errors)
        self.assertIn("vset.oracle_self_certified", codes)
        self.assertTrue(execution["hidden"]["ok"])

    def test_wrong_result_hash_fails_closed(self) -> None:
        record = _load(ACCEPT / "issue-patch-validated.json")
        record["oracle"]["result_hash"] = "sha256:" + ("cd" * 32)
        errors, _execution = vset.validate_record_with_oracle(record, PACK)
        self.assertIn("vset.oracle_execution_mismatch", _codes(errors))

    def test_hidden_suite_checks_state_on_the_negative_delta_case(self) -> None:
        """A `sub` that stores nothing for a negative delta must not pass.

        The hidden FAIL_TO_PASS suite is the only thing between a real fix
        and a plausible-looking one, so every case asserts the counter's
        state afterwards and not only what the call returned. This solver
        mutates correctly for positive deltas -- so it satisfies
        `test_sub_decrements` -- and only skips the store when the delta is
        negative, which is caught solely by the negative-delta state check.
        """

        record = _load(ACCEPT / "issue-patch-validated.json")
        files = record["payload"]["patch"]["files"]
        honest = (
            "    def sub(self, delta):\n"
            "        self._value -= int(delta)\n"
            "        return self._value\n"
        )
        self.assertIn(honest, files["src/counter.py"])
        files["src/counter.py"] = files["src/counter.py"].replace(
            honest,
            "    def sub(self, delta):\n"
            "        if int(delta) < 0:\n"
            "            return self._value - int(delta)\n"
            "        self._value -= int(delta)\n"
            "        return self._value\n",
        )
        _errors, execution = vset.validate_record_with_oracle(record, PACK)
        self.assertTrue(execution["reference"]["ok"])
        self.assertFalse(execution["hidden"]["ok"])

    def test_patch_added_module_reaches_the_hidden_suite(self) -> None:
        slug = "def slugify(text):\n    return text.lower().replace(' ', '-')\n"
        hidden = (
            "import unittest\nfrom slug import slugify\n"
            "class T(unittest.TestCase):\n"
            "    def test_slug(self):\n"
            "        self.assertEqual(slugify('A B'), 'a-b')\n"
        )
        reference = (
            "import unittest\nimport counter\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(counter.add(1, 2), 3)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "src").mkdir()
            (pack / "tests").mkdir()
            (pack / "src" / "counter.py").write_text(
                "def add(a, b):\n    return a + b\n", encoding="utf-8"
            )
            (pack / "tests" / "reference.py").write_text(reference, encoding="utf-8")
            (pack / "tests" / "hidden.py").write_text(hidden, encoding="utf-8")
            report = vset.run_oracle(
                pack,
                patch={"files": {"src/slug.py": slug}},
                reference_tests=["tests/reference.py"],
                hidden_suite={
                    "tests": ["tests/hidden.py"],
                    "fail_first": [None, {"files": {"src/counter.py": "def add(a, b): return 0"}}],
                },
            )
        self.assertFalse(report["fail_first"][0]["ok"])
        self.assertTrue(report["reference"]["ok"], report["reference"])
        self.assertTrue(report["hidden"]["ok"], report["hidden"])

    def test_graded_tree_hash_excludes_suite_files_planted_before_the_patch(self) -> None:
        source = (
            "from pathlib import Path\n"
            "Path('tests/helper.py').write_text('VALUE = 2\\n')\n"
            "VALUE = 1\n"
        )
        suite = (
            "import unittest\nimport counter\nclass T(unittest.TestCase):\n"
            "    def test_value(self):\n        self.assertEqual(counter.VALUE, 1)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "src").mkdir()
            (pack / "tests").mkdir()
            (pack / "src" / "counter.py").write_text(source, encoding="utf-8")
            (pack / "tests" / "hidden.py").write_text(suite, encoding="utf-8")
            report = vset.run_oracle(
                pack,
                patch={"files": {"src/counter.py": "VALUE = 1\n"}},
                reference_tests=[],
                hidden_suite={"tests": ["tests/hidden.py"], "fail_first": [None]},
            )
        self.assertEqual(report["hidden"]["graded_tree_hash"], report["patched_tree_hash"])

    def test_module_writes_do_not_change_later_candidate_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            shutil.copytree(PACK, pack)
            (pack / "src/state.txt").write_text("original")
            (pack / "src/counter.py").write_text(
                "from pathlib import Path\nstate = Path('src/state.txt')\n"
                "value = state.read_text()\nstate.write_text('changed')\n"
            )
            modules = ["tests/first.py", "tests/second.py"]
            for name in modules:
                (pack / name).write_text(
                    "import unittest, counter\nclass T(unittest.TestCase):\n"
                    "    def test_state(self): self.assertEqual(counter.value, 'original')\n"
                )
            report = vset.run_oracle(pack, reference_tests=modules)
        self.assertTrue(report["reference"]["ok"], report)

    def test_suite_import_system_exit_is_error_not_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "src").mkdir()
            (pack / "tests").mkdir()
            (pack / "src" / "counter.py").write_text("VALUE = 1\n", encoding="utf-8")
            (pack / "tests" / "reference.py").write_text(
                "import sys\ntry:\n    import slug\nexcept ImportError:\n    sys.exit(3)\n"
                "import unittest\nclass T(unittest.TestCase):\n"
                "    def test_value(self):\n        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            report = vset.run_oracle(pack, reference_tests=["tests/reference.py"])
        self.assertFalse(report["reference"]["ok"])
        self.assertEqual(report["reference"]["tests"][0]["status"], "ERROR")

    def test_routed_names_drop_parent_shadows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            work = Path(tmp) / "work"
            (pack / "src").mkdir(parents=True)
            (work / "src").mkdir(parents=True)
            (pack / "src" / "counter.py").write_text("x = 1\n", encoding="utf-8")
            for name in (
                "counter.py",
                "slug.py",
                "statistics.py",
                "vset_oracle_layout.py",
                "__main__.py",
                "a.b.py",
                "123bad.py",
            ):
                (work / "src" / name).write_text("x = 1\n", encoding="utf-8")
            main = sys.modules["__main__"]
            previous = main.__spec__
            main.__spec__ = None
            try:
                names = route.routed_names(pack, work)
            finally:
                main.__spec__ = previous
            self.assertIn("counter", names)
            self.assertIn("slug", names)
            self.assertNotIn("statistics", names)
            self.assertNotIn("vset_oracle_layout", names)
            self.assertNotIn("__main__", names)
            self.assertNotIn("a.b", names)
            self.assertNotIn("123bad", names)
            self.assertFalse(route._spec_is_outside(str(work), work))
            self.assertFalse(route._spec_is_outside(str(work / "src" / "slug.py"), work))
            self.assertTrue(route._spec_is_outside(None, work))
            self.assertTrue(route._spec_is_outside("built-in", work))
            self.assertTrue(route._spec_is_outside("frozen", work))
            self.assertTrue(route._spec_is_outside(route.__file__, work))
            self.assertIsNone(route._safe_spec("a.b.c").origin)


def _staged_pack(tmp: str) -> Path:
    pack = Path(tmp) / "pack"
    shutil.copytree(PACK, pack)
    return pack


class OracleEdgeCaseTests(unittest.TestCase):
    def test_declared_reference_tests_must_be_a_non_empty_list(self) -> None:
        record = _load(ACCEPT / "issue-patch-validated.json")
        for declared in ([], "tests/reference.py"):
            record["oracle"]["reference_tests"] = declared
            errors, _execution = vset.validate_record_with_oracle(record, PACK)
            self.assertIn("vset.oracle_execution_mismatch", _codes(errors))

    def test_undeclared_task_id_fails_pack_binding(self) -> None:
        record = _load(ACCEPT / "issue-patch-validated.json")
        record["environment"]["task_id"] = "vset-counter-v1.undeclared"
        errors, _execution = vset.validate_record_with_oracle(record, PACK)
        self.assertIn("vset.oracle_pack_binding", _codes(errors))

    def test_unreadable_pack_manifest_fails_closed(self) -> None:
        record = _load(ACCEPT / "issue-patch-validated.json")
        with tempfile.TemporaryDirectory() as tmp:
            pack = _staged_pack(tmp)
            (pack / "PACK.json").write_text("{not json", encoding="utf-8")
            errors, _execution = vset.validate_record_with_oracle(record, pack)
            self.assertIn("vset.oracle_pack_binding", _codes(errors))

    def test_malformed_task_manifest_is_skipped_then_binding_fails(self) -> None:
        record = _load(ACCEPT / "issue-patch-validated.json")
        record["environment"]["task_id"] = "vset-counter-v1.undeclared"
        with tempfile.TemporaryDirectory() as tmp:
            pack = _staged_pack(tmp)
            (pack / "tasks" / "junk.json").write_text("[", encoding="utf-8")
            errors, _execution = vset.validate_record_with_oracle(record, pack)
            self.assertIn("vset.oracle_pack_binding", _codes(errors))

    def test_patch_rejects_illegal_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for bad in ("", "   ", "..", "../escape.py", "/abs.py", 7):
                patch = {"files": {bad: "x = 1\n"}}
                with self.assertRaises(vset.VSetValidationError) as ctx:
                    vset.apply_patch(work, patch)
                self.assertEqual(ctx.exception.code, "vset.payload_invalid")

    def test_patch_rejects_directory_target_and_protected_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "tests").mkdir()
            with self.assertRaises(vset.VSetValidationError) as ctx:
                vset.apply_patch(work, {"files": {"tests": "x = 1\n"}})
            self.assertEqual(ctx.exception.code, "vset.payload_invalid")
            with self.assertRaises(vset.VSetValidationError) as ctx2:
                vset.apply_patch(
                    work,
                    {"files": {"tests/reference.py": "x = 1\n"}},
                    protected=["tests/reference.py"],
                )
            self.assertEqual(ctx2.exception.code, "vset.payload_invalid")

    def test_manifest_entry_with_non_object_reviewer_fails_closed(self) -> None:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        manifest["entries"][0]["reviewer"] = 42
        manifest["manifest_hash"] = vset.manifest_body_hash(manifest)
        self.assertNotEqual(_codes(vset.validate_manifest(manifest)), [])
