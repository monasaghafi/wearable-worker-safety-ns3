"""Independent examples for loss-aware empirical timing thresholds."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('timing', Path(__file__).resolve().parents[1] / 'analyze-worker-timing.py')
timing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timing)


class DeliveryTimingTests(unittest.TestCase):
    def test_missing_alerts_prevent_high_quantile(self):
        values = [0.1, 0.2, None, None]
        self.assertEqual(timing.delivery_curve(values), [(0.1, .25), (0.2, .5)])
        self.assertEqual(timing.delivery_quantile(values, .5), .2)
        self.assertIsNone(timing.delivery_quantile(values, .9))

    def test_ties_and_inclusive_target(self):
        self.assertEqual(timing.delivery_curve([1, 1, 2, None]), [(1, .5), (2, .75)])
        self.assertEqual(timing.delivery_quantile([1, 1, 2, None], .5), 1)
        self.assertEqual(timing.delivery_quantile([1, 1, 2, None], .75), 2)

    def test_all_missing_is_not_zero_delay(self):
        self.assertEqual(timing.delivery_curve([None, None]), [])
        self.assertIsNone(timing.delivery_quantile([None, None], .5))

    def test_invalid_data_and_targets(self):
        for data in [[], [-1], [float('nan')], [float('inf')]]:
            with self.assertRaises(ValueError):
                timing.delivery_curve(data)
        for q in [0, -1, 1.01]:
            with self.assertRaises(ValueError):
                timing.delivery_quantile([1], q)


if __name__ == '__main__':
    unittest.main()
