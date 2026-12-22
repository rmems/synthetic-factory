"""VSET pack intake is bounded before the isolated job starts."""

from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipelines import bind_vset_oracle as binder
from pipelines import vset_constants as packs
from pipelines import vset_oracle_exec as oracle_exec
from pipelines import vset_pack_io as intake
from pipelines.vset_oracle_isolated import _copy_pack
from pipelines.vset_pack_io import pack_snapshot_hash
from pipelines.vset_patch import apply_patch
from tests.vset_testutil import ACCEPT, load_record


class PackLimits(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pack = root / "pack"
        self.pack.mkdir()
        self.stage = root / "stage"

    def test_task_manifests_share_the_intake_budget_but_stay_outside_the_worker(self) -> None:
        metadata = self.stage.with_name("metadata")
        (self.pack / "PACK.json").write_text("{}")
        (self.pack / "tasks").mkdir()
        (self.pack / "tasks/task.json").write_text("{}")
        (self.pack / "source.py").write_text("pass")
        with (
            mock.patch.object(packs, "MAX_PACK_BYTES", 7),
            self.assertRaisesRegex(packs.VSetValidationError, "byte limit"),
        ):
            intake.copy_bounded_pack(self.pack, self.stage, metadata=metadata)
        self.assertFalse(metadata.exists())
        intake.copy_bounded_pack(self.pack, self.stage, metadata=metadata)
        self.assertEqual({path.name for path in self.stage.iterdir()}, {"source.py"})
        self.assertEqual((metadata / "tasks/task.json").read_text(), "{}")
        self.assertEqual((metadata / "PACK.json").read_text(), "{}")

    def test_excess_bytes_refused_before_hash_or_staging(self) -> None:
        (self.pack / "a").write_bytes(b"123")
        (self.pack / "b").write_bytes(b"456")
        with mock.patch.object(packs, "MAX_PACK_BYTES", 5, create=True):
            with (
                mock.patch.object(packs.hashlib, "sha256") as digest,
                self.assertRaisesRegex(packs.VSetValidationError, "byte limit"),
            ):
                pack_snapshot_hash(self.pack)
            digest.assert_not_called()
            with self.assertRaisesRegex(packs.VSetValidationError, "byte limit"):
                _copy_pack(self.pack, self.stage)
            self.assertFalse(self.stage.exists())

    def test_oversized_pack_is_unbound_with_evidence(self) -> None:
        record = load_record(ACCEPT / "issue-patch-validated.json")
        actor = {"model": "reviewer", "version": "1", "run_id": "intake"}
        with (self.pack / "large").open("wb") as handle:
            handle.truncate(32 * 1024 * 1024 + 1)
        with mock.patch.object(binder, "_execute_binding") as execute:
            evidence = binder.bind_vset_oracle(record, self.pack, oracle_actor=actor)
        execute.assert_not_called()
        self.assertEqual(evidence["status_supported"], "unbound")
        self.assertIn("byte limit", evidence["reason"])

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_staged_inventory_binds_empty_directories_and_execute_bits(self) -> None:
        helper = self.pack / "helper"
        helper.write_bytes(b"helper")
        helper.chmod(0o644)

        def pins():
            return pack_snapshot_hash(self.pack), oracle_exec._tree_hash(self.pack)

        before = pins()
        (self.pack / "empty").mkdir()
        with_directory = pins()
        helper.chmod(0o755)
        executable = pins()
        for variants in zip(before, with_directory, executable, strict=True):
            self.assertEqual(len(set(variants)), 3)
        _copy_pack(self.pack, self.stage)
        self.assertTrue((self.stage / "empty").is_dir())
        self.assertEqual(self.stage.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.stage / "helper").stat().st_mode & 0o111, 0o111)
        self.assertEqual(executable[0], oracle_exec._tree_hash(self.stage))

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_new_patch_paths_ignore_umask(self) -> None:
        self.stage.mkdir()
        original = os.umask(0o077)
        try:
            patch = {"files": {"src/new/helper.py": "pass"}}
            apply_patch(self.pack, patch)
            os.umask(0o022)
            apply_patch(self.stage, patch)
        finally:
            os.umask(original)
        self.assertEqual(oracle_exec._tree_hash(self.pack), oracle_exec._tree_hash(self.stage))

    def test_empty_files_and_excluded_directories_count_toward_limit(self) -> None:
        (self.pack / "a").touch()
        (self.pack / "b").touch()
        (self.pack / "tasks").mkdir()
        with mock.patch.object(packs, "MAX_PACK_ENTRIES", 2, create=True):
            with self.assertRaisesRegex(packs.VSetValidationError, "entry"):
                pack_snapshot_hash(self.pack)
            with self.assertRaisesRegex(packs.VSetValidationError, "entry"):
                _copy_pack(self.pack, self.stage)
            self.assertFalse(self.stage.exists())

    def test_exact_limit_streams_with_unchanged_snapshot_pin(self) -> None:
        content = b"abc" * 50_000
        (self.pack / "module").write_bytes(content)
        expected = f"module:{hashlib.sha256(content).hexdigest()}"
        pin = "sha256:" + hashlib.sha256(expected.encode()).hexdigest()
        with (
            mock.patch.object(packs, "MAX_PACK_BYTES", len(content), create=True),
            mock.patch.object(Path, "read_bytes", side_effect=AssertionError("whole-file read")),
        ):
            self.assertEqual(pack_snapshot_hash(self.pack), pin)
            _copy_pack(self.pack, self.stage)
        self.assertEqual((self.stage / "module").read_bytes(), content)

    def test_standalone_runner_preflights_before_freezing_suite_text(self) -> None:
        (self.pack / "module.py").write_bytes(b"pass")
        with (
            mock.patch.object(packs, "MAX_PACK_BYTES", 3, create=True),
            mock.patch.object(oracle_exec, "_freeze_pack", side_effect=AssertionError("early read")),
            self.assertRaisesRegex(packs.VSetValidationError, "byte limit"),
        ):
            oracle_exec.run_oracle(self.pack, reference_tests=[])

    def test_unreadable_pack_preserves_intake_error(self) -> None:
        with self.assertRaisesRegex(packs.VSetValidationError, "cannot inspect"):
            intake.require_bounded_pack(self.stage)
        with self.assertRaisesRegex(packs.VSetValidationError, "unreadable pack"):
            pack_snapshot_hash(self.stage)

    @unittest.skipUnless(os.name == "posix", "POSIX file names")
    def test_root_link_refused_and_newlines_use_versioned_inventory(self) -> None:
        self.stage.symlink_to(self.pack, target_is_directory=True)
        with self.assertRaisesRegex(packs.VSetValidationError, "root"):
            pack_snapshot_hash(self.stage)
        name = "a\nb"
        (self.pack / name).touch()
        legacy = f"{name}:{hashlib.sha256(b'').hexdigest()}"
        self.assertNotEqual(pack_snapshot_hash(self.pack), "sha256:" + hashlib.sha256(legacy.encode()).hexdigest())

    def test_rejects_same_size_rewrite_between_inventory_and_open(self) -> None:
        source = self.pack / "module"
        source.write_bytes(b"a")
        expected = source.stat()
        source.write_bytes(b"b")
        stamp = expected.st_mtime_ns - 2_000_000_000
        os.utime(source, ns=(stamp, stamp))
        with self.assertRaisesRegex(packs.VSetValidationError, "replaced during intake"):
            intake._stream_member(self.pack, Path("module"), expected, bytes)

    def test_stream_bound_survives_stale_metadata(self) -> None:
        source = self.pack / "module"
        source.write_bytes(b"abc")
        expected = source.stat()
        for content, message in ((b"a", "shrank"), (b"abcd", "exceeds")):
            with (
                self.subTest(content=content),
                mock.patch.object(intake, "_require_unchanged"),
                self.assertRaisesRegex(packs.VSetValidationError, message),
            ):
                source.write_bytes(content)
                intake._stream_member(self.pack, Path("module"), expected, bytes)

    def test_file_growth_after_preflight_refuses_copy(self) -> None:
        source = self.pack / "source"
        source.write_bytes(b"a")
        original = os.mkdir

        def grow_before_staging(path, *args, **kwargs):
            source.write_bytes(b"ab")
            return original(path, *args, **kwargs)

        with (
            mock.patch.object(os, "mkdir", side_effect=grow_before_staging),
            self.assertRaisesRegex(packs.VSetValidationError, "changed during intake"),
        ):
            _copy_pack(self.pack, self.stage)
        self.assertEqual((self.stage / "source").stat().st_size, 0)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFOs")
    def test_special_file_refused_without_opening(self) -> None:
        os.mkfifo(self.pack / "pipe")
        with self.assertRaisesRegex(packs.VSetValidationError, "regular files"):
            pack_snapshot_hash(self.pack)
