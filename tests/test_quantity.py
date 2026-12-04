# -*- coding: utf-8 -*-
import unittest

from csi_restore.quantity import GIB, MIB, parse_quantity, format_bytes


class ParseQuantityTests(unittest.TestCase):
    def test_binary_suffixes(self):
        self.assertEqual(parse_quantity("1Ki"), 1024)
        self.assertEqual(parse_quantity("500Mi"), 500 * MIB)
        self.assertEqual(parse_quantity("10Gi"), 10 * GIB)
        self.assertEqual(parse_quantity("2Ti"), 2 * 1024 ** 4)

    def test_plain_int_and_float(self):
        self.assertEqual(parse_quantity(1024), 1024)
        self.assertEqual(parse_quantity(None), None)
        self.assertEqual(parse_quantity(3.0), 3)

    def test_decimal_suffix(self):
        self.assertEqual(parse_quantity("1K"), 1000)
        self.assertEqual(parse_quantity("1M"), 1000 ** 2)
        self.assertEqual(parse_quantity("1G"), 1000 ** 3)

    def test_invalid_quantities(self):
        for bad in ("abc", "10Xi", "", "5m", object()):
            with self.assertRaises((ValueError, TypeError)):
                parse_quantity(bad)

    def test_format_bytes(self):
        self.assertEqual(format_bytes(None), "unknown")
        self.assertEqual(format_bytes(10 * GIB), "10Gi")
        self.assertEqual(format_bytes(500 * MIB), "500Mi")
        self.assertEqual(format_bytes(512), "512B")


if __name__ == "__main__":
    unittest.main()
