"""Exercise a pinned Python domain without a network connection."""

import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import assemble_domains as domains

REPO = "synth-example"
MODULE = "pipelines/example/__init__.py"
TEST = "tests/test_example.py"
FILES = {MODULE: b"VALUE = 7\n", TEST: b"from pipelines.example import VALUE\n"}
PIN = {
    "commit": "1" * 40,
    "sha256": domains.source_digest(FILES),
    "modules": {"example": ["__init__"]},
    "tests": ["test_example"],
}


def archive(entries):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as output:
        for name, value in entries:
            entry = tarfile.TarInfo(name)
            if value is None:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "elsewhere"
            else:
                entry.size = len(value)
            output.addfile(entry, io.BytesIO(value or b""))
    return data.getvalue()


class Sources(unittest.TestCase):
    def test_source_digest_binds_paths_and_bytes_in_stable_order(self):
        self.assertEqual(domains.source_digest(dict(reversed(FILES.items()))), PIN["sha256"])
        for wrong in ({**FILES, MODULE: b"changed"}, {TEST: FILES[MODULE], MODULE: FILES[TEST]}):
            with self.assertRaisesRegex(ValueError, "digest"):
                domains.validate_sources(REPO, PIN, wrong)

    def test_reject_unexpected_members_links_and_duplicates(self):
        for extra in (("../escape.py", b""), ("tests/data.json", b""),
                      ("tests/link.py", None), (MODULE, b"duplicate")):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                domains.read_archive(archive([*FILES.items(), extra]))

    def test_enforce_inventory_even_with_matching_digest(self):
        for pin in (dict(PIN, modules={}), dict(PIN, tests=["test_unrelated"])):
            with self.assertRaisesRegex(ValueError, "inventory"):
                domains.validate_sources(REPO, pin, FILES)
        files = {**FILES, MODULE: b"import srl_r6110_leftover3_mill\n"}
        with self.assertRaisesRegex(ValueError, "archived"):
            domains.validate_sources(REPO, dict(PIN, sha256=domains.source_digest(files)), files)

    def test_git_is_required_before_reading_pinned_sources(self):
        with (
            mock.patch.object(domains.shutil, "which", return_value=None),
            self.assertRaisesRegex(FileNotFoundError, "Git must be installed"),
        ):
            domains.git(Path("."), "status")

    def test_local_mode_reads_only_the_pinned_tree(self):
        with mock.patch.object(domains, "git", return_value=archive(FILES.items())) as git:
            actual = domains.collect({REPO: PIN}, Path("repos"), REPO)
        self.assertEqual(actual, FILES)
        git.assert_called_once_with(Path("repos") / REPO, "archive", "--format=tar",
                                    PIN["commit"] + ":factory", "pipelines", "tests")

    def test_duplicate_ownership_and_non_commit_revisions_fail(self):
        with mock.patch.object(domains, "git", return_value=archive(FILES.items())):
            with self.assertRaisesRegex(ValueError, "overlapping"):
                domains.collect({REPO: PIN, "synth-other": PIN}, Path("repos"), None)
            with self.assertRaisesRegex(ValueError, "revision"):
                domains.collect({REPO: dict(PIN, commit="main")}, Path("repos"), None)

    def test_lock_rejects_empty_and_ambiguous_ownership(self):
        for payload in (b'{}', b'[]', b'{"owner": {}, "owner": {}}'):
            with self.assertRaises(domains.inventory.MillScriptInventoryError):
                domains.inventory.parse_domain_lock(payload)

    def test_inventory_rejects_malformed_tables_before_path_checks(self):
        for field in ("mill_families", "historical_generator_policy", "match_patterns"):
            invalid = dict(domains.inventory.INVENTORY, **{field: None})
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(domains.inventory.MillScriptInventoryError, field),
            ):
                domains.inventory.check_inventory(inventory=invalid, tracked=())

    def test_committed_lock_covers_external_sources(self):
        lock = json.loads((domains.ROOT / domains.LOCK).read_bytes())
        paths = domains.inventory.domain_sources(domains.ROOT)
        expected_count = sum(
            len(pin["tests"]) + sum(map(len, pin["modules"].values())) for pin in lock.values()
        )
        self.assertEqual(len(paths), expected_count)
        self.assertTrue(paths)
        for repo, pin in lock.items():
            self.assertRegex(repo, r"^synth-[a-z0-9-]+$")
            self.assertRegex(pin["sha256"], r"^[a-f0-9]{64}$")
            self.assertRegex(pin["commit"], r"^[a-f0-9]{40}$")
            for modules in pin["modules"].values():
                self.assertIn("__init__", modules)
            for path in domains.inventory.domain_module_paths(pin):
                self.assertIsNotNone(domains.PYTHON_PATH.fullmatch(path))


class Checkout(unittest.TestCase):
    def test_never_overwrite_a_local_file_or_existing_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            domains.install(root, FILES)
            with self.assertRaises(FileExistsError):
                domains.install(root, {MODULE: b"changed"})
            self.assertEqual((root / MODULE).read_bytes(), FILES[MODULE])
            for dest in (root, root / "outputs/raw/child"):
                with self.assertRaisesRegex(ValueError, "new checkout"):
                    domains.assemble(dest, root, None)

    def test_edit_mode_requires_exact_members_but_allows_changed_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            changed = {**FILES, MODULE: b"VALUE = 11\n"}
            domains.install(root / "factory", changed)
            self.assertEqual(domains.local_changes(root, REPO, PIN), changed)
            (root / "factory" / MODULE).unlink()
            with self.assertRaisesRegex(ValueError, "inventory"):
                domains.local_changes(root, REPO, PIN)

    def test_one_offline_domain_uses_a_separate_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "assembled"
            with (
                mock.patch.object(domains, "git", side_effect=[b"1" * 40, json.dumps({REPO: PIN}).encode()]),
                mock.patch.object(domains, "collect", return_value=FILES) as collect,
                mock.patch.object(domains, "checkout") as checkout,
            ):
                (root / 'neighbor').mkdir()
                tests = domains.assemble(root / 'neighbor/../assembled', root, REPO)
            checkout.assert_called_once_with(domains.ROOT, target, "1" * 40)
            self.assertEqual(tests, ["test_example"])
            self.assertEqual(collect.call_args.args[1:], (root, REPO))
            self.assertEqual((target / TEST).read_bytes(), FILES[TEST])
            self.assertFalse((target / "tests/test_mill_plain_int_guards.py").exists())
            subprocess.run(
                [sys.executable, "-I", "-B", "-c",
                 "import sys; sys.path.insert(0, '.'); from pipelines.example import VALUE"],
                check=True, cwd=target,
            )
