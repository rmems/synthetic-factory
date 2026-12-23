"""The materialized seed catalog must preserve frozen rows and exclude evaluation IDs."""

import hashlib
import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pipelines import build_repair_catalog_v2
from pipelines import repair_catalog_v2_inputs as catalog_v2_inputs
from pipelines.code_repair import catalog, catalog_check, catalog_eligibility, executor
from pipelines.code_repair.vocabulary import RepairRefusal
from pipelines.compose_contract import ComposeError
from pipelines.task_gate import denylist, vocabulary

V1 = catalog_v2_inputs.V1
V2 = V1.with_name("python-repair-v2")


def rows(path):
    return {
        row["program_id"]: row
        for row in map(json.loads, (path / "programs.jsonl").read_bytes().splitlines())
    }


class CatalogV2Tests(unittest.TestCase):
    def test_builder_inputs_reproduce_second_source_and_exclusions(self):
        inputs = catalog_v2_inputs.inputs()
        expected = rows(V2)["tap-b294f8a1b93bb5b0"]
        receipt = expected.pop("lineage")
        self.assertEqual(inputs["extra"], expected)
        self.assertEqual(inputs["denylist_sha256"], receipt["denylist_sha256"])
        self.assertEqual(inputs["denied"], sorted(denylist.load_denylist(None).program_ids))
        self.assertEqual(inputs["parent"], json.loads((V1 / "CATALOG.json").read_bytes()))
        bundle = (V1 / "LICENSE.upstream").read_bytes() + b"\n" + inputs["notice"].encode()
        self.assertEqual(bundle, (V2 / "LICENSE.upstream").read_bytes())

    def test_publication_rolls_back_wrong_catalog_and_accepts_retry(self):
        def files(directory):
            return {name: (directory / name).read_text(encoding="utf-8")
                    for name in build_repair_catalog_v2.FILES}

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "seeds"
            wrong_catalog = files(V1)
            with self.assertRaisesRegex(ValueError, "wrong catalog"):
                build_repair_catalog_v2.publish(destination, wrong_catalog)
            self.assertFalse(destination.exists())
            build_repair_catalog_v2.publish(destination, files(V2))
            for name in build_repair_catalog_v2.FILES:
                self.assertEqual((destination / name).read_bytes(), (V2 / name).read_bytes())

    def test_membership_and_frozen_content(self):
        parent, selected = rows(V1), rows(V2)
        denied = denylist.load_denylist(None)
        held_out = {key for key, row in parent.items() if row["split"] == "held_out"}
        self.assertTrue(held_out)
        self.assertLessEqual(held_out, denied.program_ids)
        self.assertTrue(selected.keys().isdisjoint(denied.program_ids | held_out))
        self.assertEqual(parent.keys() & selected.keys(), parent.keys() - denied.program_ids)
        self.assertEqual(selected.keys() - parent.keys(), {"tap-b294f8a1b93bb5b0"})
        manifest = json.loads((V2 / "CATALOG.json").read_bytes())
        self.assertEqual(manifest["parent_programs_sha256"],
                         hashlib.sha256((V1 / "programs.jsonl").read_bytes()).hexdigest())
        for key, row in selected.items():
            self.assertEqual(row.pop("lineage"), {
                "catalog_sha256": manifest["catalog_sha256"], "denylist_sha256": denied.sha256,
            })
            if key in parent:
                self.assertEqual(row, parent[key], key)

    def test_second_source_loads_and_replays(self):
        loaded = catalog.load_catalog(V2)
        self.assertEqual(catalog_check.catalog_structure_findings(loaded), [])
        program = loaded.program("tap-b294f8a1b93bb5b0")
        self.assertEqual(program.split, "train")
        self.assertEqual(program.upstream["license"], "BSD-3-Clause")
        self.assertEqual(program.text.encode(), catalog_v2_inputs.EXCERPT.read_bytes())
        self.assertEqual((len(program.examples), len(program.cases)), (3, 4))
        self.assertEqual(catalog_check.original_findings(program, executor.Executor()), [])

    def test_seed_reader_enforces_program_ids_and_split_assignments(self):
        loaded = catalog.load_catalog(V2)
        program, *rest = loaded.programs
        denied_id = next(iter(denylist.load_denylist(None).program_ids))
        for change, reason in (
            ({"program_id": denied_id}, "excluded program"),
            ({"split": "held_out"}, "frozen assignment"),
            ({"split": "validation" if program.split == "train" else "train"}, "frozen assignment"),
        ):
            changed = replace(loaded, programs=(replace(program, **change), *rest))
            with self.subTest(change=change), self.assertRaisesRegex(RepairRefusal, reason):
                catalog_eligibility.require_eligible(changed)

    def test_loader_rejects_detached_lineage_and_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "catalog"
            shutil.copytree(V2, copy)
            manifest = copy / "CATALOG.json"
            data = json.loads(manifest.read_bytes())
            del data["split_policy"]
            del data["split_policy_sha256"]
            manifest.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(RepairRefusal, "split_policy"):
                catalog.load_catalog(copy)
            data = json.loads((V2 / "CATALOG.json").read_bytes())
            # Both source receipts and the bundle receipt agree with the wrong notices.
            notices = [b"upstream notice A\n", b"upstream notice B\n"]
            bundle = b"\n".join(notices)
            (copy / "LICENSE.upstream").write_bytes(bundle)
            for source, notice in zip(data["sources"], notices, strict=True):
                source["license_sha256"] = hashlib.sha256(notice).hexdigest()
                source["license_bytes"] = len(notice)
            data["upstream"]["license_sha256"] = hashlib.sha256(bundle).hexdigest()
            manifest.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(RepairRefusal, "reviewed v2 manifest"):
                catalog.load_catalog(copy)
            shutil.copyfile(V2 / "CATALOG.json", manifest)
            shutil.copyfile(V2 / "LICENSE.upstream", copy / "LICENSE.upstream")
            programs = copy / "programs.jsonl"
            pin = data["denylist_sha256"].encode("ascii")
            programs.write_bytes(programs.read_bytes().replace(pin, b"0" * 64, 1))
            with self.assertRaisesRegex(RepairRefusal, "lineage contradicts"):
                catalog.load_catalog(copy)

    def test_reader_rejects_a_rehashed_program_id_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "v2"
            shutil.copytree(V2, copy)
            programs = copy / "programs.jsonl"
            # A one-byte transcription error in the new source ID, followed by a fresh file receipt.
            data = programs.read_bytes().replace(b"tap-b294f8a1b93bb5b0", b"tap-b294f8a1b93bb5b1")
            programs.write_bytes(data)
            manifest = copy / "CATALOG.json"
            meta = json.loads(manifest.read_bytes())
            meta["programs_sha256"] = hashlib.sha256(data).hexdigest()
            manifest.write_text(json.dumps(meta), encoding="utf-8")
            with self.assertRaisesRegex(RepairRefusal, "reviewed v2 manifest"):
                catalog.load_catalog(copy)

    def test_raw_destination_is_refused(self):
        raw = catalog_v2_inputs.ROOT / "outputs/raw/catalog-v2"
        with self.assertRaisesRegex(ComposeError, "immutable raw"):
            build_repair_catalog_v2.publish(raw, {})

    def test_missing_malformed_and_stale_denylist(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "eval-denylist.json"
            with self.assertRaises(vocabulary.GateRefusal):
                catalog_v2_inputs.exclusions(path)
            path.write_bytes(b"{")
            with self.assertRaises(vocabulary.GateRefusal):
                catalog_v2_inputs.exclusions(path)
            # Still a valid, reviewed exclusion document, with one real exclusion missing.
            data = json.loads(denylist.VENDORED_DENYLIST.read_bytes())
            data["program_ids"].pop()
            path.write_bytes((json.dumps(data, indent=2, sort_keys=True) + "\n").encode())
            self.assertTrue(denylist.load_denylist(path).program_ids)
            with self.assertRaisesRegex(ValueError, "changed eval denylist"):
                catalog_v2_inputs.exclusions(path)
