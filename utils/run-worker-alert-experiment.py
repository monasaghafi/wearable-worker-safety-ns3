#!/usr/bin/env python3
"""Preview or execute one explicitly configured worker-alert experiment.

The default is a preview: it does not invoke ns-3 or create output files.
Use --run and a new --output directory to execute one trial.
"""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import shlex
import subprocess
import sys

from worker_alert_analysis import analyze_trial, summarize_normal_traffic


ROOT = Path(__file__).resolve().parents[1]
ALERT_GENERATION_SECONDS = 1200
COMPILED_SOURCES = [
    "scratch/industrial-worker-safety.cc",
    "scratch/worker-alert-policy.h",
    "scratch/worker-alert-tag.h",
    "scratch/worker-traffic-guard.h",
    "src/lorawan/model/end-device-lorawan-mac.cc",
    "src/lorawan/model/end-device-lorawan-mac.h",
    "src/lorawan/model/logical-lora-channel-helper.cc",
    "src/lorawan/model/logical-lora-channel-helper.h",
    "src/lorawan/model/periodic-sender.cc",
    "src/lorawan/model/periodic-sender.h",
]
VARIANTS = {
    "fixed": ("legacy", False, False, True),
    "deadline-only": ("slack", True, False, True),
    "full": ("slack", True, True, True),
    "no-deadline": ("slack", False, True, True),
    "no-jitter": ("slack", True, True, False),
    "weighted": ("slack", True, True, True),
}


def make_parser():
    """Define visible inputs; window and deadline have no implicit defaults."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=VARIANTS, required=True)
    parser.add_argument("--window", type=float, required=True, help="Maximum spread in seconds")
    parser.add_argument("--deadline", type=float, required=True, help="Receipt deadline in seconds")
    parser.add_argument("--reserve", type=float, default=0.0, help="Tunable delivery budget, seconds")
    parser.add_argument("--eligibility-weight", type=float, default=1.0,
                        help="For weighted variant: application share of MAC wait in [0,1]")
    parser.add_argument("--devices", type=int, default=20)
    parser.add_argument("--alerts", type=int, default=20)
    parser.add_argument("--period", type=int, default=600)
    parser.add_argument("--radius", type=float, default=500.0)
    parser.add_argument("--duration", type=float, default=1800.0)
    parser.add_argument("--realistic-channel", action="store_true")
    parser.add_argument("--priority", action="store_true",
                        help="Hold local ordinary traffic until the generated alert's deadline")
    parser.add_argument("--budget-guard", action="store_true", help="Gate ordinary sends by modeled band recovery")
    parser.add_argument("--normal-block-budget", type=float, default=5.0,
                        help="Maximum allowed ordinary airtime/duty-cycle interval, seconds")
    parser.add_argument("--seed", type=int, default=5)
    parser.add_argument("--run-index", type=int, default=401)
    parser.add_argument("--output", type=Path, help="New directory, relative to the ns-3 root")
    parser.add_argument("--run", action="store_true", help="Execute one trial; otherwise preview only")
    return parser


def build_command(args, root=ROOT):
    """Validate parameters and construct argv without executing shell code."""
    for field in ("window", "deadline", "reserve", "radius", "duration", "normal_block_budget"):
        if not math.isfinite(getattr(args, field)):
            raise ValueError(f"{field} must be finite")
    if not math.isfinite(args.eligibility_weight) or not 0 <= args.eligibility_weight <= 1:
        raise ValueError("eligibility-weight must be in [0,1]")
    if args.variant != "weighted" and args.eligibility_weight != 1:
        raise ValueError("Custom eligibility-weight requires --variant weighted")
    if args.window < 0 or args.reserve < 0 or args.deadline <= 0:
        raise ValueError("window/reserve must be non-negative and deadline must be positive")
    if args.normal_block_budget < 0:
        raise ValueError("normal-block-budget must be non-negative")
    if args.radius <= 0:
        raise ValueError("radius must be positive")
    if args.duration <= ALERT_GENERATION_SECONDS + max(args.deadline, args.window):
        raise ValueError("duration must extend beyond both the alert deadline and the submission window")
    if args.devices <= 0 or not 1 <= args.alerts <= args.devices or args.period <= 0:
        raise ValueError("Require devices >= alerts >= 1 and a positive traffic period")
    if not 1 <= args.seed <= 2**32 - 1 or not 1 <= args.run_index <= 2**64 - 1:
        raise ValueError("seed/run-index must be positive and fit the ns-3 RNG parameter types")
    version = (root / "VERSION").read_text().strip()
    binary = root / f"build/scratch/ns{version}-industrial-worker-safety-default"
    policy, deadline_aware, eligibility_aware, jitter = VARIANTS[args.variant]
    settings = {
        "nDevices": args.devices,
        "nEmergencyWorkers": args.alerts,
        "radius": args.radius,
        "simulationTime": args.duration,
        "appPeriod": args.period,
        "realisticChannel": args.realistic_channel,
        "emergencySpread": args.window,
        "alertPolicy": policy,
        "emergencyDeadline": args.deadline,
        "deliveryReserve": args.reserve,
        "deadlineAware": deadline_aware,
        "eligibilityAware": eligibility_aware,
        "jitterEnabled": jitter,
        "eligibilityWeight": args.eligibility_weight,
        "emergencyPriority": args.priority,
        "normalBudgetGuard": args.budget_guard,
        "normalBlockBudget": args.normal_block_budget,
        "RngSeed": args.seed,
        "RngRun": args.run_index,
        "print": False,
    }
    command = [str(binary)] + [f"--{key}={str(value).lower()}" for key, value in settings.items()]
    return command, settings


def summarize_deadline(metrics, alerts, deadline):
    """Include losses in the denominator and accept receipt exactly at the deadline."""
    result = dict(metrics)
    result["deadline_seconds"] = deadline
    received_delays = [alert["total_delay"] for alert in alerts if alert["outcome"] == "received"]
    on_time = sum(delay <= deadline for delay in received_delays)
    result["on_time_received"] = on_time
    result["late_received"] = len(received_delays) - on_time
    result["transmitted_without_receipt"] = sum(alert["outcome"] == "no_server_receipt" for alert in alerts)
    result["never_transmitted"] = sum(alert["outcome"] == "not_transmitted" for alert in alerts)
    result["deadline_delivery_percent"] = 100 * on_time / len(alerts) if alerts else 0.0
    return result


def verify_configuration(log, settings):
    """Reject stale or mismatched logs before writing experimental metrics."""
    from worker_alert_analysis import read_events

    config = next(data for event, data in read_events(log) if event == "RUN_CONFIG")
    for key, expected in settings.items():
        if key == "print":
            continue
        logged_key = {"RngSeed": "seed", "RngRun": "run"}.get(key, key)
        observed = config[logged_key]
        if isinstance(expected, bool):
            valid = observed == str(int(expected))
        elif isinstance(expected, (int, float)):
            valid = math.isclose(float(observed), expected, rel_tol=0.0, abs_tol=1e-8)
        else:
            valid = observed == expected
        if not valid:
            raise ValueError(f"Configuration mismatch for {key}: {observed} != {expected}")


def execute_experiment(args, command, settings, root=ROOT):
    """Run once, retain failures, and never reuse an existing result directory."""
    if args.output is None:
        raise ValueError("--run requires --output with a new directory name")
    binary = Path(command[0])
    if not binary.is_file():
        raise ValueError("Build first: ./ns3 build industrial-worker-safety")
    compiled_sources = COMPILED_SOURCES
    if any((root / rel).stat().st_mtime_ns > binary.stat().st_mtime_ns for rel in compiled_sources):
        raise ValueError("Simulation source is newer than the executable. Rebuild before running.")
    output = args.output if args.output.is_absolute() else root / args.output
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        output.mkdir()
    except FileExistsError as error:
        raise ValueError(f"Output already exists; choose a new --output: {output}") from error
    sources = compiled_sources + ["utils/worker_alert_analysis.py", "utils/run-worker-alert-experiment.py"]
    metadata = {
        "variant": args.variant,
        "settings": settings,
        "argv": command,
        "source_sha256": {rel: hashlib.sha256((root / rel).read_bytes()).hexdigest() for rel in sources},
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "lorawan_libraries_sha256": {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((root / "build/lib").glob("*lorawan*")) if p.is_file()
        },
        "status": "running",
    }
    manifest = output / "run_metadata.json"
    manifest.write_text(json.dumps(metadata, indent=2))
    try:
        with (output / "run.log").open("x") as log:
            subprocess.run(command, cwd=root, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=300)
        verify_configuration(output / "run.log", settings)
        metrics, alerts = analyze_trial(output / "run.log")
        metrics = summarize_deadline(metrics, alerts, args.deadline)
        metrics.update(summarize_normal_traffic(output / "run.log"))
        metrics["variant"] = args.variant
        metrics["seed"] = args.seed
        (output / "metrics.json").write_text(json.dumps(metrics, indent=2))
        with (output / "alerts.csv").open("x", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(alerts[0]))
            writer.writeheader()
            writer.writerows(alerts)
        metadata["status"] = "complete"
        metadata["log_sha256"] = hashlib.sha256((output / "run.log").read_bytes()).hexdigest()
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = str(error)
        raise
    finally:
        manifest.write_text(json.dumps(metadata, indent=2))
    return output, metrics


def main(argv=None):
    """Preview by default; run only after an explicit command-line request."""
    parser = make_parser()
    args = parser.parse_args(argv)
    try:
        command, settings = build_command(args)
        if not args.run:
            print("PREVIEW ONLY - no simulation executed; no output files created.")
            print(json.dumps({"variant": args.variant, "settings": settings}, indent=2))
            print("Command:", shlex.join(command))
            print("To execute one trial, add --run --output results/your_new_run_name")
            return 0
        output, metrics = execute_experiment(args, command, settings)
    except (ValueError, OSError, KeyError, AssertionError, StopIteration,
            subprocess.SubprocessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"Completed one simulation. Output: {output}")
    print(json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
