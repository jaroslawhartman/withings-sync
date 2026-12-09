"""Regression tests for FIT encoding; run with python -m unittest discover -s tests."""

import unittest
from struct import unpack

from withings_sync.fit import FitBaseType, FitEncoder


class ScaledValueTests(unittest.TestCase):
    def test_scaled_values_round_to_nearest(self):
        # 70.96 * 100 == 7095.999999999999 in binary floating point
        for weight, expected in ((70.96, 7096), (70.71, 7071), (72.69, 7269), (80.29, 8029)):
            with self.subTest(weight=weight):
                packed = FitBaseType.pack(FitBaseType.uint16, weight * 100)
                self.assertEqual(unpack("H", packed)[0], expected)

    def test_content_block_encodes_weight_in_hundredths(self):
        _, values = FitEncoder._build_content_block(
            None, [(0, FitBaseType.uint16, 70.96, 100), (13, FitBaseType.uint16, 21.4, 10)]
        )
        self.assertEqual(unpack("HH", values), (7096, 214))


if __name__ == "__main__":
    unittest.main()
