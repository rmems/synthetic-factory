"""FAIL_TO_PASS hidden suite for Counter.sub.

A pass is meaningful only when the oracle itself is independently valid.
"""

from __future__ import annotations

import unittest

from counter import Counter


class HiddenSubTests(unittest.TestCase):
    def test_sub_decrements(self) -> None:
        counter = Counter(5)
        self.assertTrue(hasattr(counter, "sub"), "Counter.sub is missing")
        self.assertEqual(counter.sub(2), 3)  # type: ignore[attr-defined]
        self.assertEqual(counter.get(), 3)

    def test_sub_negative_delta_adds(self) -> None:
        counter = Counter(1)
        self.assertTrue(hasattr(counter, "sub"), "Counter.sub is missing")
        self.assertEqual(counter.sub(-4), 5)  # type: ignore[attr-defined]
        self.assertEqual(counter.get(), 5)
