import importlib.util
from pathlib import Path
import sys
import unittest

UTILS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(UTILS))
spec = importlib.util.spec_from_file_location("deadline_burst", UTILS / "study-deadline-burst.py")
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


class PlanTests(unittest.TestCase):
    def test_plan_is_complete_and_unique(self):
        jobs = study.plan()
        keys = {(s, c, w, seed, run) for s, c, _, w, seed, run in jobs}
        self.assertEqual(len(jobs), 900)
        self.assertEqual(len(keys), len(jobs))

    def test_tuning_seed_differs_from_validation(self):
        self.assertNotEqual(study.TUNING_CHECK[0], study.VALIDATION[0])


if __name__ == "__main__":
    unittest.main()
