#!/usr/bin/env python3
"""Compare fixed jitter and the deadline-aware scheduler on matched ns-3 runs."""

import argparse
import csv
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import math
import statistics
import subprocess
import sys


def load_runner():
    spec = spec_from_file_location("alert_runner", Path(__file__).with_name("run-worker-alert-experiment.py"))
    runner = module_from_spec(spec)
    spec.loader.exec_module(runner)
    return runner


def trials():
    for period in (600, 60):
        for run in range(501, 531):
            for variant in ("fixed", "deadline-only", "full"):
                yield period, run, variant


def execute(output):
    runner = load_runner()
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    parser = runner.make_parser()
    for period, run, variant in trials():
        args = parser.parse_args([
            "--variant", variant, "--window", "4.5", "--deadline", "5", "--reserve", "0.5",
            "--seed", "6", "--run-index", str(run), "--period", str(period),
            "--output", str(output / f"period{period}-run{run}-{variant}"), "--run",
        ])
        command, settings = runner.build_command(args)
        _, metrics = runner.execute_experiment(args, command, settings)
        metrics_to_keep = (
            "generated", "received", "on_time_received", "deadline_delivery_percent", "pdr",
            "late_received", "transmitted_without_receipt", "never_transmitted",
            "normal_generated", "normal_received",
        )
        rows.append(dict(period=period, run=run, variant=variant,
                         **{key: metrics[key] for key in metrics_to_keep}))
    with (output / "runs.csv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    indexed = {(row["period"], row["run"], row["variant"]): row for row in rows}
    summary = []
    for period in (600, 60):
        for variant in ("fixed", "deadline-only", "full"):
            group = [indexed[period, run, variant] for run in range(501, 531)]
            key = "deadline_delivery_percent"
            deltas = [row[key] - indexed[period, row["run"], "fixed"][key] for row in group]
            mean = statistics.mean(deltas)
            half = 2.045229642132703 * statistics.stdev(deltas) / math.sqrt(len(deltas))
            normal_generated = sum(row["normal_generated"] for row in group)
            summary.append(dict(
                period=period, variant=variant, runs=len(group),
                ddr5=statistics.mean(row[key] for row in group),
                pdr=statistics.mean(row["pdr"] for row in group),
                normal_delivery=100 * sum(row["normal_received"] for row in group) / normal_generated
                if normal_generated else None,
                paired_ddr5_difference_pp=mean, paired_ddr5_ci_low=mean - half,
                paired_ddr5_ci_high=mean + half,
            ))
    report = {
        "settings": {"seed": 6, "run_indices": [501, 530], "window_s": 4.5,
                     "deadline_s": 5, "reserve_s": 0.5, "priority": False,
                     "recovery_guard": False, "devices": 20, "alerts": 20},
        "summary": summary,
    }
    text = json.dumps(report, indent=2)
    (output / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.run:
        print("PREVIEW ONLY: 180 trials (2 reporting periods, 3 policies, 30 matched run indices).")
        return 0
    if args.output is None:
        parser.error("--run requires --output")
    try:
        execute(args.output)
    except (OSError, ValueError, KeyError, AssertionError, StopIteration, subprocess.SubprocessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
