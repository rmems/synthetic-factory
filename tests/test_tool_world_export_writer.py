"""Pinned directory traversal and atomic candidate manifest publication."""

import contextlib
import errno
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tool_world_export_support as support
from tool_world import cli, export
from tool_world import vocabulary as cv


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
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertFalse(out.parent.exists())

    @support.requires_publication
    def test_missing_parents_are_created_for_a_fresh_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "first" / "second" / "candidate"
            manifest = export.export_runs([support.FIXTURE], out, support.COMMIT)
            payload = (out / "episodes.jsonl").read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), support.EPISODES)
            self.assertEqual(json.loads((out / "EXPORT.json").read_bytes()), manifest)

    @support.requires_pinned_writer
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
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertEqual(list((raw / "existing").iterdir()), [])

    @support.requires_publication
    def test_manifest_publication_without_hard_links(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "fresh"
            with mock.patch.object(export.os, "link", side_effect=OSError("unsupported")):
                summary = export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertEqual(json.loads((out / "EXPORT.json").read_bytes()), summary)
            self.assertEqual({p.name for p in out.iterdir()}, {"episodes.jsonl", "EXPORT.json"})

    @support.requires_publication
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
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                status = cli.run(
                    [
                        "export",
                        str(support.FIXTURE),
                        "--out",
                        str(out),
                        "--source-commit",
                        support.COMMIT,
                    ]
                )
            self.assertEqual(status, 2)
            message = stderr.getvalue()
            self.assertTrue(message.startswith(cv.FINDING_DESTINATION_EXISTS), message)
            self.assertIn("publication collision", message)
            self.assertIn(f"Export reserved {out.resolve()}", message)
            self.assertEqual((out / "EXPORT.json").read_bytes(), b"other")

    @support.requires_pinned_writer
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
                export.export_runs([support.FIXTURE], parent / "candidate", support.COMMIT)

    @support.requires_publication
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
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertEqual(swapped, [True])
            self.assertEqual(list(raw.iterdir()), [])
            moved = holder / "moved" / "candidate"
            self.assertEqual(
                hashlib.sha256((moved / "episodes.jsonl").read_bytes()).hexdigest(),
                support.EPISODES,
            )
            self.assertTrue((moved / "EXPORT.json").is_file())

    @support.requires_publication
    def test_concurrent_siblings_share_a_fresh_parent(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / "shared"
            mkdir = os.mkdir
            ready = threading.Barrier(2, timeout=15)

            def synchronized(name, *args, **kwargs):
                if name == parent.name:
                    ready.wait()
                mkdir(name, *args, **kwargs)

            with (
                mock.patch.object(export.os, "mkdir", side_effect=synchronized),
                ThreadPoolExecutor(max_workers=2) as pool,
            ):
                results = [
                    pool.submit(export.export_runs, [support.FIXTURE], parent / n, support.COMMIT)
                    for n in ("one", "two")
                ]
                for result in results:
                    self.assertIs(result.result()["admitted"], False)
            for name in ("one", "two"):
                out = parent / name
                self.assertEqual(
                    hashlib.sha256((out / "episodes.jsonl").read_bytes()).hexdigest(),
                    support.EPISODES,
                )
                self.assertIs(json.loads((out / "EXPORT.json").read_bytes())["admitted"], False)

    @support.requires_pinned_writer
    def test_concurrent_leaf_is_never_reused(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "leaf"
            mkdir = os.mkdir

            def compete(name, *args, **kwargs):
                if name == out.name:
                    mkdir(name, *args, **kwargs)
                mkdir(name, *args, **kwargs)

            with (
                mock.patch.object(export.os, "mkdir", side_effect=compete),
                self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_EXISTS),
            ):
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertEqual(list(out.iterdir()), [])

    @support.requires_pinned_writer
    def test_concurrent_intermediate_symlink_is_not_followed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            other = root / "other"
            other.mkdir()
            mkdir = os.mkdir

            def redirect(name, *args, **kwargs):
                if name == "shared":
                    (root / "shared").symlink_to(other, target_is_directory=True)
                mkdir(name, *args, **kwargs)

            with (
                mock.patch.object(export.os, "mkdir", side_effect=redirect),
                self.assertRaises(NotADirectoryError),
            ):
                export.export_runs([support.FIXTURE], root / "shared" / "leaf", support.COMMIT)
            self.assertEqual(list(other.iterdir()), [])

    @support.requires_publication
    def test_deep_walk_holds_at_most_two_directory_handles(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp).joinpath(*(str(i) for i in range(24)))
            real_open, real_close = os.open, os.close
            held = set()
            counts = []

            def track_open(path, flags, *args, **kwargs):
                fd = real_open(path, flags, *args, **kwargs)
                if flags & os.O_DIRECTORY:
                    held.add(fd)
                    counts.append(len(held))
                return fd

            def track_close(fd):
                real_close(fd)
                held.discard(fd)

            with (
                mock.patch.object(export.os, "open", side_effect=track_open),
                mock.patch.object(export.os, "close", side_effect=track_close),
            ):
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertEqual(held, set())
            self.assertLessEqual(max(counts), 2)
            self.assertTrue((out / "EXPORT.json").is_file())

    @support.requires_pinned_writer
    def test_unsupported_rename_refuses_before_payloads_and_reports_reservation(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            for code in (errno.ENOSYS, errno.EOPNOTSUPP):
                with (
                    self.subTest(code=code),
                    mock.patch.object(
                        export, "rename_noreplace", side_effect=OSError(code, "unsupported")
                    ),
                    self.assertRaisesRegex(
                        cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNAVAILABLE
                    ) as caught,
                ):
                    out = parent / f"leaf-{code}"
                    export.export_runs([support.FIXTURE], out, support.COMMIT)
                self.assertEqual(list(out.iterdir()), [])
                self.assertIn(str(out), " ".join(caught.exception.__notes__))

    @support.requires_publication
    def test_parent_allows_mkdir_but_not_file_renames_or_unlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            out = parent / "candidate"
            rename, unlink = export.rename_noreplace, os.unlink

            def child_rename(fd, source, target):
                if os.path.samefile(parent, fd):
                    raise PermissionError("parent denies rename")
                return rename(fd, source, target)

            def child_unlink(name, *, dir_fd):
                if os.path.samefile(parent, dir_fd):
                    raise PermissionError("parent denies unlink")
                return unlink(name, dir_fd=dir_fd)

            with (
                mock.patch.object(export, "rename_noreplace", side_effect=child_rename),
                mock.patch.object(export.os, "unlink", side_effect=child_unlink),
            ):
                summary = export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertEqual(list(parent.iterdir()), [out])
            self.assertEqual({p.name for p in out.iterdir()}, {"episodes.jsonl", "EXPORT.json"})
            self.assertIs(summary["admitted"], False)
            self.assertEqual(summary["episodes_sha256"], support.EPISODES)

    @support.requires_pinned_writer
    def test_temp_gate_skips_only_unsupported_rename(self):
        for code, expected in ((errno.EOPNOTSUPP, unittest.SkipTest), (errno.EIO, OSError)):
            with (
                self.subTest(code=code),
                mock.patch.object(export, "rename_noreplace", side_effect=OSError(code, "probe")),
                self.assertRaises(expected),
            ):
                support.check_temp_publication()

    @support.requires_pinned_writer
    def test_unsupported_rename_with_failed_probe_cleanup_preserves_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "candidate"
            with (
                mock.patch.object(
                    export, "rename_noreplace", side_effect=OSError(errno.ENOSYS, "unsupported")
                ),
                mock.patch.object(
                    export.os, "unlink", side_effect=PermissionError("append only")
                ) as cleanup,
                self.assertRaisesRegex(
                    cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNAVAILABLE
                ) as raised,
            ):
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            cleanup.assert_called_once()
            self.assertEqual([p.name for p in out.iterdir()], [cleanup.call_args.args[0]])
            self.assertIn("Could not remove probe", " ".join(raised.exception.__notes__))

    @support.requires_pinned_writer
    def test_late_manifest_rename_failures_are_coded_refusals(self):
        for code, finding in (
            (errno.EOPNOTSUPP, cv.FINDING_DESTINATION_UNAVAILABLE),
            (errno.EEXIST, cv.FINDING_DESTINATION_EXISTS),
        ):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as temp:
                out = Path(temp) / "candidate"
                with (
                    mock.patch.object(export, "_check_publication"),
                    mock.patch.object(
                        export, "rename_noreplace", side_effect=OSError(code, "rename failed")
                    ),
                    self.assertRaisesRegex(cv.ToolWorldRefusal, finding),
                ):
                    export.export_runs([support.FIXTURE], out, support.COMMIT)
                self.assertFalse((out / "EXPORT.json").exists())
                self.assertTrue((out / export._PENDING_MANIFEST).is_file())

    @support.requires_pinned_writer
    def test_failed_probe_leaves_a_replacement_directory_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "candidate"
            moved = Path(temp) / "moved"

            def replace_leaf(*_args):
                out.rename(moved)
                out.mkdir()
                raise OSError(errno.EOPNOTSUPP, "unsupported")

            with (
                mock.patch.object(export, "rename_noreplace", side_effect=replace_leaf),
                self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNAVAILABLE),
            ):
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertEqual(list(out.iterdir()), [])
            self.assertEqual(list(moved.iterdir()), [])

    @support.requires_pinned_writer
    def test_failed_probe_never_removes_a_leaf_by_name_after_inspection(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "candidate"
            moved = Path(temp) / "moved"
            remove = os.rmdir

            def replace_then_remove(name, *, dir_fd):
                out.rename(moved)
                out.mkdir()
                remove(name, dir_fd=dir_fd)

            with (
                mock.patch.object(export.os, "rmdir", side_effect=replace_then_remove) as removal,
                mock.patch.object(
                    export, "rename_noreplace", side_effect=OSError(errno.ENOSYS, "unsupported")
                ),
                self.assertRaisesRegex(cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNAVAILABLE),
            ):
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertTrue(out.is_dir())
            removal.assert_not_called()

    @support.requires_pinned_writer
    def test_unlink_error_does_not_replace_the_primary_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "candidate"
            with (
                mock.patch.object(
                    export, "rename_noreplace", side_effect=OSError(errno.ENOSYS, "unsupported")
                ),
                mock.patch.object(
                    export.os, "unlink", side_effect=PermissionError("cleanup denied")
                ),
                self.assertRaisesRegex(
                    cv.ToolWorldRefusal, cv.FINDING_DESTINATION_UNAVAILABLE
                ) as caught,
            ):
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertIn("cleanup denied", " ".join(caught.exception.__notes__))
            self.assertFalse((out / "EXPORT.json").exists())

    @support.requires_pinned_writer
    def test_cli_reports_reservation_if_open_after_mkdir_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "candidate"
            real_open = os.open

            def fail_leaf(name, *args, **kwargs):
                if name == out.name and "dir_fd" in kwargs:
                    raise PermissionError("cannot open reservation")
                return real_open(name, *args, **kwargs)

            with (
                mock.patch.object(export.os, "open", side_effect=fail_leaf),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                status = cli.run(
                    [
                        "export",
                        str(support.FIXTURE),
                        "--out",
                        str(out),
                        "--source-commit",
                        support.COMMIT,
                    ]
                )
            self.assertEqual(status, 2)
            self.assertIn("cannot open reservation", stderr.getvalue())
            self.assertIn(str(out), stderr.getvalue())
            self.assertEqual(list(out.iterdir()), [])

    @support.requires_publication
    def test_probe_unlink_failure_alone_stops_before_payloads(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "candidate"
            with (
                mock.patch.object(
                    export.os, "unlink", side_effect=PermissionError("cleanup denied")
                ),
                self.assertRaisesRegex(PermissionError, "cleanup denied"),
            ):
                export.export_runs([support.FIXTURE], out, support.COMMIT)
            self.assertFalse((out / "episodes.jsonl").exists())
            self.assertFalse((out / "EXPORT.json").exists())

    @support.requires_pinned_writer
    def test_cli_shows_primary_refusal_and_both_cleanup_diagnostics(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "candidate"
            with (
                mock.patch.object(
                    export, "rename_noreplace", side_effect=OSError(errno.ENOSYS, "unsupported")
                ),
                mock.patch.object(
                    export.os, "unlink", side_effect=PermissionError("cleanup denied")
                ),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                status = cli.run(
                    [
                        "export",
                        str(support.FIXTURE),
                        "--out",
                        str(out),
                        "--source-commit",
                        support.COMMIT,
                    ]
                )
            self.assertEqual(status, 2)
            message = stderr.getvalue()
            self.assertTrue(message.startswith(cv.FINDING_DESTINATION_UNAVAILABLE), message)
            self.assertIn("cleanup denied", message)
            self.assertIn(str(out), message)
            self.assertFalse((out / "EXPORT.json").exists())
