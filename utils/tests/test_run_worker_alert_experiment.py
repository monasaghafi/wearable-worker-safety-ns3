"""Exercise the single-trial workflow without starting the ns-3 simulator."""

from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

UTILS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(UTILS))
spec = importlib.util.spec_from_file_location("single_trial", UTILS / "run-worker-alert-experiment.py")
single_trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(single_trial)


class SingleTrialTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "VERSION").write_text("3.48\n")
        self.args = single_trial.make_parser().parse_args([
            "--variant", "fixed", "--window", "4.5", "--deadline", "2",
            "--devices", "2", "--alerts", "2", "--output", "results/example", "--run",
        ])
        self.command, self.settings = single_trial.build_command(self.args, self.root)
        for rel in single_trial.COMPILED_SOURCES + [
            "utils/worker_alert_analysis.py",
            "utils/run-worker-alert-experiment.py",
        ]:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("test fixture\n")
        (self.root / "build/lib").mkdir(parents=True)
        self.binary = Path(self.command[0])
        self.binary.parent.mkdir(parents=True, exist_ok=True)
        self.binary.write_text("mocked executable; never invoked\n")
        future = time.time_ns() + 1_000_000_000
        os.utime(self.binary, ns=(future, future))

    def simulated_log(self, seed=5):
        config = dict(self.settings)
        config["seed"] = seed
        config["run"] = config.pop("RngRun")
        config.pop("RngSeed")
        config.pop("print")
        lines = ["RUN_CONFIG," + ",".join(
            f"{key}={int(value) if isinstance(value, bool) else value}"
            for key, value in config.items()
        )]
        for worker, submit in [(0, 1200.5), (1, 1200.6)]:
            metadata = (f",messageType=EMERGENCY,alertId={worker},worker={worker}"
                        f",generatedTime=1200.0,submitTime={submit}")
            for event, timestamp in [("ALERT_GENERATED", 1200.0),
                                     ("ALERT_SUBMIT", submit), ("MAC_TX", submit)]:
                lines.append(f"{event},uid={40 + worker},time={timestamp}" + metadata)
            if worker == 0:
                lines.append("SERVER_RX,uid=40,time=1201.9" + metadata + ",size=21")
        return "\n".join(lines) + "\n"

    def test_preview_never_runs_or_creates_output(self):
        destination = self.root / "not_created"
        stream = io.StringIO()
        with patch.object(single_trial.subprocess, "run") as execute, redirect_stdout(stream):
            result = single_trial.main([
                "--variant", "fixed", "--window", "4.5", "--deadline", "5",
                "--output", str(destination),
            ])
        self.assertEqual(result, 0)
        execute.assert_not_called()
        self.assertFalse(destination.exists())
        self.assertIn("PREVIEW ONLY", stream.getvalue())

    def test_custom_deadline_is_inclusive_and_counts_losses(self):
        alerts = [
            {"outcome": "received", "total_delay": 1.9},
            {"outcome": "received", "total_delay": 2.0},
            {"outcome": "received", "total_delay": 2.1},
            {"outcome": "no_server_receipt", "total_delay": ""},
        ]
        result = single_trial.summarize_deadline({}, alerts, 2.0)
        self.assertEqual(result["on_time_received"], 2)
        self.assertEqual(result["late_received"], 1)
        self.assertEqual(result["transmitted_without_receipt"], 1)
        self.assertEqual(result["never_transmitted"], 0)
        self.assertEqual(result["deadline_delivery_percent"], 50.0)

    def test_trial_must_observe_the_entire_deadline_and_submission_window(self):
        self.args.duration = 1204.5
        with self.assertRaisesRegex(ValueError, "submission window"):
            single_trial.build_command(self.args, self.root)
        self.args.window = 0
        self.args.duration = 1202
        with self.assertRaisesRegex(ValueError, "alert deadline"):
            single_trial.build_command(self.args, self.root)

    def test_existing_output_is_preserved(self):
        output = self.root / self.args.output
        output.mkdir(parents=True)
        sentinel = output / "keep.txt"
        sentinel.write_text("keep this result")
        with patch.object(single_trial.subprocess, "run") as execute:
            with self.assertRaisesRegex(ValueError, "already exists"):
                single_trial.execute_experiment(self.args, self.command, self.settings, self.root)
        execute.assert_not_called()
        self.assertEqual(sentinel.read_text(), "keep this result")

    def test_stale_build_is_rejected_before_output_creation(self):
        source = self.root / "scratch/worker-alert-policy.h"
        later = self.binary.stat().st_mtime_ns + 1_000_000_000
        os.utime(source, ns=(later, later))
        with patch.object(single_trial.subprocess, "run") as execute:
            with self.assertRaisesRegex(ValueError, "Rebuild"):
                single_trial.execute_experiment(self.args, self.command, self.settings, self.root)
        execute.assert_not_called()
        self.assertFalse((self.root / self.args.output).exists())

    def test_one_successful_trial_writes_metrics_and_raw_log(self):
        def fake_execute(command, **kwargs):
            self.assertEqual(command, self.command)
            kwargs["stdout"].write(self.simulated_log())
            return subprocess.CompletedProcess(command, 0)

        with patch.object(single_trial.subprocess, "run", side_effect=fake_execute) as execute:
            output, metrics = single_trial.execute_experiment(
                self.args, self.command, self.settings, self.root)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(metrics["pdr"], 50.0)
        self.assertEqual(metrics["deadline_delivery_percent"], 50.0)
        self.assertEqual(metrics["deadline_seconds"], 2.0)
        self.assertEqual(json.loads((output / "run_metadata.json").read_text())["status"], "complete")
        self.assertIn("size=21", (output / "run.log").read_text())
        self.assertTrue((output / "alerts.csv").is_file())

    def test_simulation_failure_keeps_log_and_marks_failure(self):
        def fake_failure(command, **kwargs):
            kwargs["stdout"].write("failed simulation retained\n")
            raise subprocess.CalledProcessError(2, command)

        with patch.object(single_trial.subprocess, "run", side_effect=fake_failure):
            with self.assertRaises(subprocess.CalledProcessError):
                single_trial.execute_experiment(self.args, self.command, self.settings, self.root)
        output = self.root / self.args.output
        self.assertIn("failed simulation", (output / "run.log").read_text())
        self.assertEqual(json.loads((output / "run_metadata.json").read_text())["status"], "failed")
        self.assertFalse((output / "metrics.json").exists())

    def test_mismatched_log_seed_is_not_accepted(self):
        def fake_wrong_log(command, **kwargs):
            kwargs["stdout"].write(self.simulated_log(seed=999))
            return subprocess.CompletedProcess(command, 0)

        with patch.object(single_trial.subprocess, "run", side_effect=fake_wrong_log):
            with self.assertRaisesRegex(ValueError, "RngSeed"):
                single_trial.execute_experiment(self.args, self.command, self.settings, self.root)
        self.assertFalse((self.root / self.args.output / "metrics.json").exists())

    def test_invalid_inputs_are_rejected(self):
        for field, value in [("window", float("nan")), ("deadline", 0),
                             ("alerts", 3), ("seed", 0), ("duration", 1200),
                             ("normal_block_budget", -1)]:
            with self.subTest(field=field):
                previous = getattr(self.args, field)
                setattr(self.args, field, value)
                with self.assertRaises(ValueError):
                    single_trial.build_command(self.args, self.root)
                setattr(self.args, field, previous)

    def test_guard_controls_are_independent_and_off_by_default(self):
        self.assertFalse(self.settings["emergencyPriority"])
        self.assertFalse(self.settings["normalBudgetGuard"])
        self.args.priority = True
        _, settings = single_trial.build_command(self.args, self.root)
        self.assertTrue(settings["emergencyPriority"])
        self.assertFalse(settings["normalBudgetGuard"])
        self.args.priority = False
        self.args.budget_guard = True
        _, settings = single_trial.build_command(self.args, self.root)
        self.assertFalse(settings["emergencyPriority"])
        self.assertTrue(settings["normalBudgetGuard"])

    def test_weighted_policy_is_explicit_and_bounded(self):
        self.args.eligibility_weight = 0.5
        with self.assertRaises(ValueError):
            single_trial.build_command(self.args, self.root)
        self.args.variant = "weighted"
        _, settings = single_trial.build_command(self.args, self.root)
        self.assertEqual(settings["eligibilityWeight"], 0.5)
        self.assertTrue(settings["eligibilityAware"])
        for value in [-1, 1.1, float("nan")]:
            self.args.eligibility_weight = value
            with self.assertRaises(ValueError):
                single_trial.build_command(self.args, self.root)

    def test_normal_rejections_are_not_silently_counted_as_unsent(self):
        from worker_alert_analysis import summarize_normal_traffic
        log = self.root / "normal.log"
        log.write_text("\n".join([
            "RUN_CONFIG,normalBudgetGuard=1",
            "PERIODIC_GENERATED,uid=1", "PERIODIC_GENERATED,uid=2",
            "PERIODIC_GENERATED,uid=3", "MAC_TX,uid=1", "MAC_TX,uid=2",
            "SERVER_RX,uid=1",
            "NORMAL_ADMISSION,uid=1,allowed=0,reason=EMERGENCY_PRIORITY",
            "NORMAL_ADMISSION,uid=3,allowed=0,reason=BAND_RECOVERY_LIMIT",
        ]))
        metrics = summarize_normal_traffic(log)
        self.assertEqual(metrics["normal_generated"], 3)
        self.assertEqual(metrics["normal_transmitted"], 2)
        self.assertEqual(metrics["normal_received"], 1)
        self.assertEqual(metrics["normal_never_transmitted"], 1)
        self.assertEqual(metrics["normal_rejected_unique_packets"], 2)
        self.assertEqual(metrics["normal_rejected_attempts"], 2)


if __name__ == "__main__":
    unittest.main()
