"""Concurrent direct and package imports of the timestamp helper."""

import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


class TimestampImportRace(unittest.TestCase):
    def test_historical_parity_producer_digests_match_existing_records(self):
        from tests.test_parity_factory_integration import HARDWARE_BATCH, NIR_BATCH, _records

        # isort: split
        import hardware_parity_provenance as hardware
        import nir_equivalence_provenance as nir

        for path, producer in ((HARDWARE_BATCH, hardware), (NIR_BATCH, nir)):
            with self.subTest(fixture=path.name):
                recorded = {row["provenance"]["generator_version"] for row in _records(path)}
                self.assertEqual(recorded, {producer._module_source_digest()})

    def test_direct_import_joins_initializing_package_sibling(self):
        script = textwrap.dedent(r"""
            import importlib
            import sys
            import threading
            from pathlib import Path

            sys.path.insert(0, str(Path.cwd() / "pipelines"))
            import pipelines

            qualified_ready = threading.Event()
            joining = threading.Event()
            release = threading.Event()
            results = {}
            errors = []

            def trace(frame, event, arg):
                if (event == "line"
                        and frame.f_globals.get("__name__") == "pipelines.distillation_timestamps"
                        and not qualified_ready.is_set()):
                    qualified_ready.set()
                    if not release.wait(10):
                        raise RuntimeError("qualified import was not released")
                if (event == "call" and frame.f_code.co_name == "_load_package_sibling"
                        and frame.f_locals.get("name") == "distillation_timestamps"):
                    joining.set()
                return trace

            def load(name):
                try:
                    results[name] = importlib.import_module(name)
                except BaseException as exc:
                    errors.append(repr(exc))

            threading.settrace(trace)
            qualified = threading.Thread(target=load, args=("pipelines.distillation_timestamps",), daemon=True)
            direct = threading.Thread(target=load, args=("distillation_timestamps",), daemon=True)
            qualified.start()
            assert qualified_ready.wait(5), "qualified import did not start"
            direct.start()
            try:
                assert joining.wait(5), "direct import did not join the package sibling"
            finally:
                release.set()
            qualified.join(10)
            direct.join(10)
            assert not qualified.is_alive() and not direct.is_alive(), "import did not complete"
            assert not errors, errors
            assert results["distillation_timestamps"] is results["pipelines.distillation_timestamps"]
        """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
