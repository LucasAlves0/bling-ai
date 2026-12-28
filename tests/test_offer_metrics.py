"""Os percentis da avaliação: medidas que aconteceram, e só quando há bastantes."""

import unittest

from app.offers.metrics import Spread, spread


class SpreadTests(unittest.TestCase):
    def test_nothing_measured_is_not_zero(self):
        self.assertEqual(spread([]), Spread(0))

    def test_a_percentile_needs_enough_measures(self):
        few = spread([3.0, 1.0, 2.0])
        self.assertEqual((few.count, few.mean, few.p50, few.p95, few.p99, few.worst), (3, 2.0, 2.0, None, None, 3.0))
        self.assertEqual(spread(range(1, 21)).p95, 19)
        self.assertIsNone(spread(range(1, 100)).p99)

    def test_the_order_does_not_matter(self):
        found = spread(range(100, 0, -1))
        self.assertEqual((found.p50, found.p95, found.p99, found.worst), (50, 95, 99, 100))


if __name__ == "__main__":
    unittest.main()
