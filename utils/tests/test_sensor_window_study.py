import importlib.util
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "study_sensor_windows", Path(__file__).resolve().parents[1] / "study-sensor-windows.py")
study = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(study)


class SensorWindowStudyTest(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(len(study.plan()), 360)
        self.assertEqual(len(set(study.plan())), 360)

    def test_metrics_count_only_full_window_opportunities(self):
        rows = [dict(sequence=i, gateway_rx=1.0, window_ready=i >= 9,
                     window_missing_samples=0) for i in range(12)]
        rows[10].update(window_missing_samples=1)
        rows[11].update(gateway_rx=None, window_ready=False)
        result = study.window_metrics(rows)
        self.assertAlmostEqual(result["gateway_delivery"], 100 * 11 / 12)
        self.assertAlmostEqual(result["usable_windows"], 100 * 2 / 3)
        self.assertAlmostEqual(result["usable_with_gaps"], 50.0)


if __name__ == "__main__":
    unittest.main()
