"""Offline replay for the reference router and deterministic energy test meter."""

import json
import unittest
from typing import Any
from unittest.mock import patch

from pipelines import energy_preferences, moe_router
from pipelines.oracle_grounded import distill_contract, envelope
from tests.test_energy_preferences import FakeMeter


def energy_records(stamp):
    # The deterministic meter fixes the readings. Host metadata is environment-bound.
    spec = energy_preferences.MeterSpec(meter=FakeMeter(), repeats=2)
    return energy_preferences.build_records(7, 2, spec, produced_at=stamp)


def moe_records(stamp):
    return moe_router.build_records(11, 2, produced_at=stamp)


class ProducedAtReplay(unittest.TestCase):
    def test_moe_rejects_misspelled_timestamp_keyword(self):
        untyped_build: Any = moe_router.build_records
        with self.assertRaisesRegex(TypeError, "unexpected keyword argument 'produce_at'"):
            untyped_build(11, 1, produce_at="2026-09-05T00:00:00Z")

    def test_moe_accepts_custom_id_prefix_with_pinned_timestamp(self):
        stamp = "2026-09-05T00:00:00Z"
        [record] = moe_router.build_records(11, 1, id_prefix="replay", produced_at=stamp)
        self.assertTrue(record["id"].startswith("replay-"))
        self.assertEqual(record["provenance"]["produced_at"], stamp)

    def test_pinned_timestamp_reproduces_record_bytes(self):
        for build in (moe_records, energy_records):
            with self.subTest(builder=build.__name__):
                stamp = "2026-09-05T00:00:00Z"
                first, replay = build(stamp), build(stamp)
                later = build("2026-09-06T00:00:00Z")
                self.assertEqual(len(first), 2)
                self.assertEqual(json.dumps(first, sort_keys=True).encode(),
                                 json.dumps(replay, sort_keys=True).encode())
                for record, changed in zip(first, later, strict=True):
                    self.assertEqual(record["provenance"]["produced_at"], stamp)
                    self.assertNotEqual(record["provenance"]["record_sha256"],
                                        changed["provenance"]["record_sha256"])

    def test_rejects_invalid_timestamp(self):
        for build in (moe_records, energy_records):
            for stamp in ("2026-02-30T00:00:00Z", "2026-09-05T00:00:00+00:99"):
                with (
                    self.subTest(builder=build.__name__, stamp=stamp),
                    self.assertRaisesRegex(distill_contract.ContractError, "produced_at"),
                ):
                    build(stamp)

    def test_timezone_offset_minute_boundary(self):
        for build in (moe_records, energy_records):
            with self.subTest(builder=build.__name__):
                valid = "2026-09-05T00:00:00+00:59"
                self.assertEqual(build(valid)[0]["provenance"]["produced_at"], valid)
                with self.assertRaisesRegex(distill_contract.ContractError, "produced_at"):
                    build("2026-09-05T00:00:00+00:60")

    def test_pinned_batch_never_reads_wall_clock(self):
        for build in (moe_records, energy_records):
            with (
                self.subTest(builder=build.__name__),
                patch.object(envelope, "utc_now_iso", side_effect=AssertionError("unexpected wall clock")),
                patch.object(distill_contract, "utc_now_iso", side_effect=AssertionError("unexpected wall clock")),
            ):
                self.assertEqual(len(build("2026-09-05T00:00:00Z")), 2)

    def test_defaults_to_one_utc_timestamp_per_batch(self):
        stamps = tuple(f"2026-09-05T00:00:0{second}Z" for second in range(4))
        meter = energy_preferences.MeterSpec(meter=FakeMeter(), repeats=2)
        for build, args in (
            (moe_router.build_records, (11, 2)),
            (energy_preferences.build_records, (7, 2, meter)),
        ):
            with (
                self.subTest(builder=build.__module__),
                patch.object(distill_contract, "utc_now_iso", side_effect=stamps) as clock,
                patch.object(envelope, "utc_now_iso", clock),
            ):
                records = build(*args)
                self.assertEqual(clock.call_count, 1)
                self.assertEqual(
                    [record["provenance"]["produced_at"] for record in records],
                    [stamps[0], stamps[0]],
                )
