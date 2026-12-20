import unittest

from cart import total


class TotalTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(total([10000]), 11100)

    def test_discount(self):
        self.assertEqual(total([20000, 30000], discount_pct=10), 49950)

    def test_rounds_to_nearest_rupiah(self):
        # 999 * 1.11 = 1108.89, so the customer pays 1109, not 1108
        self.assertEqual(total([999]), 1109)


if __name__ == "__main__":
    unittest.main()
