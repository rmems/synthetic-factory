"""Failure paths at the VSET job and supervisor interfaces."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipelines import vset_oracle_bridge as bridge
from pipelines import vset_oracle_job as job
from pipelines import vset_oracle_values as values
from pipelines.code_repair import runtime_mounts, sandbox


class JobProtocolTests(unittest.TestCase):
    def test_job_forwards_request_and_writes_one_raw_envelope(self) -> None:
        payload = {
            "pack": "pack",
            "patch": {"files": []},
            "reference_tests": ["tests/check.py"],
            "hidden_suite": {"name": "holdout"},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(job, "run_oracle", return_value={"count": 1}) as run,
            mock.patch.object(job.os, "write") as write,
        ):
            path = Path(tmp) / "job.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(job.main([str(path)]), 0)
        run.assert_called_once_with(
            Path("pack"),
            patch=payload["patch"],
            reference_tests=payload["reference_tests"],
            hidden_suite=payload["hidden_suite"],
        )
        write.assert_called_once()
        fd, data = write.call_args.args
        self.assertEqual(fd, 1)
        self.assertEqual(data.count(b"\n"), 1)
        self.assertEqual(json.loads(data), {"ok": True, "execution": {"count": 1}})

    def test_bad_arguments_do_not_start_grading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(job, "run_oracle") as run:
            self.assertEqual(job.main([]), 2)
            path = Path(tmp) / "job.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(TypeError, "must be an object"):
                job.main([str(path)])
        run.assert_not_called()

    def test_uncaught_error_keeps_traceback_separate(self) -> None:
        error = ValueError("bad suite")
        with (
            mock.patch.object(job.os, "write") as write,
            mock.patch.object(sys, "__excepthook__") as hook,
        ):
            job._report_uncaught(ValueError, error, None)
        hook.assert_called_once_with(ValueError, error, None)
        self.assertEqual(
            json.loads(write.call_args.args[1]), {"ok": False, "error": "ValueError: bad suite"}
        )


class WorkerProtocolTests(unittest.TestCase):
    @staticmethod
    def _run(suite: str, candidate: str = "") -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "src").mkdir()
            (pack / "tests").mkdir()
            (pack / "src/m.py").write_text(candidate)
            (pack / "tests/use.py").write_text(suite)
            return job.run_oracle(pack, reference_tests=["tests/use.py"])

    def _grade(self, source: str, assertion: str) -> dict:
        suite = (
            "import unittest, m\nclass T(unittest.TestCase):\n"
            "    def test_call(self):\n        " + assertion.replace("\n", "\n        ") + "\n"
        )
        return self._run(suite, source)

    def test_malformed_diagnostics_are_protocol_failures(self) -> None:
        log = {"kind": "log", "level": 10, "name": "test", "msg": "hello"}
        for message in ({"kind": "stdout"}, {**log, "name": []}, {**log, "level": "invalid"},
                        {**log, "msg": None}, {**log, "level": True}):
            with self.subTest(message=message), self.assertRaises(values.BadWorkerReply):
                bridge._relay(message)

    def test_overlapping_module_names_collect_their_own_tests_with_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "src").mkdir()
            (pack / "tests").mkdir()
            (pack / "tests/expected.txt").write_text("pinned")
            (pack / "tests/helper.py").write_text(
                "from pathlib import Path\n"
                "expected = Path(__file__).with_name('expected.txt').read_text()\n"
            )
            files = ["tests/test_math.py", "tests/test_math.extra.py"]
            for name in files:
                (pack / name).write_text(
                    "import unittest\nfrom pathlib import Path\nfrom .helper import expected\n"
                    "data = Path(__file__).with_name('expected.txt').read_text()\n"
                    "class T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(data, 'pinned')\n"
                    "        self.assertEqual(expected, 'pinned')\n"
                )
            result = job.run_oracle(pack, reference_tests=files)["reference"]
            self.assertTrue(result["ok"], result)
            self.assertEqual(len(result["tests"]), 2)

    def test_invalid_callback_payload_is_not_an_application_exception(self) -> None:
        message = {"cb": values.remember_callback(len), "op": "call", "args": [], "kwargs": {}}
        for defect in ({"args": [{}]}, {"kwargs": []}, {"args": None}, {"cb": None}, {"cb": -1}):
            with self.subTest(defect=defect), self.assertRaises(values.BadWorkerReply):
                bridge._answer(None, {**message, **defect})
        self.assertEqual(bridge._answer(None, message)["type"], "TypeError")
        message["cb"] = values.remember_callback(object())
        self.assertEqual(bridge._answer(None, message)["type"], "TypeError")
        error = {"kind": "error", "type": "TypeError", "args": [], "attrs": {}}
        for value in (error, {"kind": "list", "items": [error]}):
            with self.subTest(value=value), self.assertRaises(values.BadWorkerReply):
                bridge._answer(None, {**message, "args": [value]})

    def test_bad_scalar_constructors_are_protocol_errors(self) -> None:
        for payload in ({"kind": "fraction", "n": 1, "d": 0}, {"kind": "decimal", "data": "invalid"}):
            with self.subTest(payload=payload), self.assertRaises(values.BadWorkerReply):
                values.interpret(None, payload)

    def test_module_cleanup_waits_for_the_suite(self) -> None:
        suite = """import unittest
from pathlib import Path
items = [1]
def cleanup():
    if not Path(__file__).is_file():
        raise RuntimeError("cleanup ran after the suite was removed")
    items.clear()
unittest.addModuleCleanup(cleanup)
class T(unittest.TestCase):
    def test_fixture(self):
        self.assertEqual(items, [1])
"""
        self.assertTrue(self._run(suite)["reference"]["ok"])

    def test_passing_module_does_not_cover_an_empty_declared_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "src").mkdir()
            (pack / "tests").mkdir()
            (pack / "tests/a.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n"
            )
            (pack / "tests/b.py").write_text("import unittest\n")
            with self.assertRaisesRegex(job.VSetValidationError, "tests/b.py has no tests"):
                job.run_oracle(pack, reference_tests=["tests/a.py", "tests/b.py"])

    def test_grader_temporary_files_under_an_import_root_are_accounted_for(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(tempfile, "tempdir", tmp),
            mock.patch.object(sys, "path", [*sys.path, tmp]),
        ):
            report = self._grade("def value(): return 2", "self.assertEqual(m.value(), 2)")
            self.assertTrue(report["reference"]["ok"], report)

    def test_early_stop_cannot_credit_unstarted_cases(self) -> None:
        suite = """import unittest
class T(unittest.TestCase):
    def test_a(self):
        self._outcome.result.stop()
    def test_b(self):
        self.fail("unreachable")
"""
        report = self._run(suite)["reference"]
        self.assertEqual([row["status"] for row in report["tests"]], ["ok", "ERROR"])
        self.assertFalse(report["ok"])

    def test_fixture_exit_becomes_a_grading_error(self) -> None:
        suite = (
            "import unittest\nclass T(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls): raise SystemExit(0)\n"
            "    def test_ok(self): pass\n"
        )
        self.assertEqual(self._run(suite)["reference"]["errors"], 1)

    def test_caught_protocol_failure_cannot_pass(self) -> None:
        self.assertFalse(issubclass(values.BadWorkerReply, TypeError))
        for expected in ("TypeError", "Exception"):
            with self.subTest(expected=expected):
                report = self._grade(
                    "import os\ndef bad(): os.write(1, b'[]\\n')\n",
                    f"with self.assertRaises({expected}):\n    m.bad()",
                )
                self.assertEqual(report["reference"]["errors"], 1)
        malformed = self._grade(
            """import os
def bad(): os.write(1, b'{"kind":"list","items":null}\\n')
""",
            "with self.assertRaises(TypeError):\n    m.bad()",
        )
        self.assertEqual(malformed["reference"]["errors"], 1)
        valid = self._grade(
            "def bad(): raise TypeError('invalid argument')\n",
            "with self.assertRaises(TypeError):\n    m.bad()",
        )
        self.assertTrue(valid["reference"]["ok"], valid)


class RuntimeMountTests(unittest.TestCase):
    def test_cache_only_python_library_gets_a_loader_searchable_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "libpython3.15.so.1.0"
            library.touch()
            libc = Path("/lib64/libc.so.6")
            self.assertEqual(runtime_mounts._python_aliases({library, libc}), [
                "--ro-bind", str(library.resolve()), str(libc.with_name(library.name)),
            ])
            self.assertEqual(runtime_mounts._python_aliases({library}), [])
            self.assertEqual(runtime_mounts._python_aliases({libc, libc.with_name(library.name)}), [])

    def test_relocated_extensions_follow_the_loaded_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            extension = root / "_ctypes.so"
            extension.touch()
            (root / "unrelated.so").touch()
            with (
                mock.patch.object(sys.modules["_ctypes"], "__file__", str(extension), create=True),
                mock.patch.object(runtime_mounts.sysconfig, "get_config_var", return_value="/missing/build"),
            ):
                self.assertEqual(runtime_mounts._extensions(), [extension.resolve()])

    def test_loader_selected_library_does_not_require_multiarch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "lib64" / "libseccomp.so.2"
            library.parent.mkdir()
            library.touch()
            with (
                mock.patch.object(runtime_mounts.ctypes, "CDLL"),
                mock.patch.object(runtime_mounts.ctypes.util, "dllist", return_value=[str(library)]),
            ):
                self.assertIn(library, runtime_mounts._worker_files())

    def test_oracle_mounts_only_staged_tree_and_explicit_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp).resolve()
            runtime = ("--ro-bind", "/usr/bin/python", "/usr/bin/python")
            with mock.patch.object(sandbox, "runtime_mounts", return_value=runtime):
                argv = sandbox._bwrap_prefix("bwrap", tree, {}, oracle=True)
        self.assertNotIn("--bind", argv)
        sources = [argv[i + 1] for i, flag in enumerate(argv) if flag == "--ro-bind"]
        self.assertEqual(sources, ["/usr/bin/python", str(tree)])
        self.assertIn("--remount-ro", argv)
        self.assertEqual(argv[argv.index("--size") + 1], str(sandbox.SCRATCH_BYTES))

    def test_root_cannot_be_used_as_staging(self) -> None:
        with self.assertRaisesRegex(ValueError, "host root"):
            sandbox._bwrap_prefix("bwrap", Path("/"), {}, oracle=True)

    @unittest.skipUnless(sys.platform == "linux", "Linux runtime mounts")
    def test_runtime_never_includes_a_whole_prefix_or_site_packages(self) -> None:
        mounts = sandbox.runtime_mounts(False)
        sources = {Path(p) for p in mounts[1::3]}
        executable = Path(sys.executable).resolve()
        self.assertIn(executable, sources)
        for path in (Path("/"), Path(sys.base_prefix), Path(sys.prefix), executable.parent):
            self.assertNotIn(path.resolve(), sources)
        self.assertFalse(any("site-packages" in path.parts for path in sources))
