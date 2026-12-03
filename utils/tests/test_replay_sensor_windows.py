import unittest

from replay_sensor_windows import replay


class ReplaySensorWindowsTest(unittest.TestCase):
    def test_clock_records_missing_trailing_samples(self):
        rows = replay([(1.1, 0), (3.1, 1)], 4, 2, 3, 2, 5, 0.25)
        self.assertEqual(rows["clock_aligned"][-1]["missing"], [2, 3])
        self.assertTrue(rows["clock_aligned"][-1]["usable"])
        self.assertEqual(rows["latest_received"][-1]["anchor"], 1)

    def test_stale_data_is_rejected(self):
        rows = replay([(1.1, 0), (3.1, 1)], 4, 2, 3, 2, 3, 0.25)
        self.assertFalse(rows["clock_aligned"][-1]["usable"])

    def test_late_arrival_cannot_change_an_earlier_decision(self):
        rows = replay([(1.1, 0), (5.5, 2)], 4, 2, 3, 2, 5, 0.25)
        self.assertEqual(rows["clock_aligned"][0]["missing"], [1, 2])
        self.assertEqual(rows["clock_aligned"][1]["missing"], [1, 3])

    def test_no_arrivals_yields_no_usable_windows(self):
        rows = replay([], 4, 2, 3, 2, 5, 0.25)
        self.assertFalse(any(row["usable"] for row in rows["clock_aligned"]))


if __name__ == "__main__":
    unittest.main()
