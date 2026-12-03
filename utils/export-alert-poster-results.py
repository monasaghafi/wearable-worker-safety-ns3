#!/usr/bin/env python3
"""Verify the archived fixed-jitter confirmation study and export poster results."""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys

from worker_alert_analysis import analyze_trial, read_events


WINDOWS = (0, 1, 2, 4.5, 5, 10, 30)
RUNS = range(1001, 1031)
T_95_DF29 = 2.045229642132703
BASELINE = {
    "seed": 3, "nDevices": 20, "nEmergencyWorkers": 20, "nGateways": 1,
    "appPeriod": 600, "radius": 500, "simulationTime": 1800, "realisticChannel": 0,
}


def load_confirmation(source):
    """Check study membership, log hashes and simulated settings before aggregation."""
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    expected = {(window, run) for window in WINDOWS for run in RUNS}
    results = {}
    for entry in manifest["commands"]:
        if entry["stage"] != "confirmation":
            continue
        key = (entry["spread"], entry["run"])
        if entry["scenario"] != "baseline" or entry["seed"] != 3 or key not in expected or key in results:
            raise ValueError(f"Unexpected or duplicate confirmation entry {key}")
        window, run = key
        path = source / f"runs/confirmation/baseline/w{window:g}_seed3_run{run}.log"
        if path.relative_to(source).as_posix() != entry["log"]:
            raise ValueError(f"Unexpected log location for {key}")
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(f"Log hash mismatch for {path.name}")
        config = next(data for event, data in read_events(path) if event == "RUN_CONFIG")
        settings = dict(BASELINE, emergencySpread=window, run=run)
        if any(float(config[name]) != value for name, value in settings.items()):
            raise ValueError(f"Log configuration mismatch for {path.name}")
        if config.get("alertPolicy", "legacy") != "legacy":
            raise ValueError(f"Expected the historical fixed-jitter scheduler in {path.name}")
        metrics, alerts = analyze_trial(path)
        if metrics["generated"] != BASELINE["nEmergencyWorkers"]:
            raise ValueError(f"Unexpected number of alerts in {path.name}")
        metrics.update({
            "on_time": sum(a["outcome"] == "received" and a["total_delay"] <= 5 for a in alerts),
            "interference": sum("INTERFERENCE" in a["phy_failures"].split("|") for a in alerts),
            "no_receiver": sum("NO_MORE_RECEIVERS" in a["phy_failures"].split("|") for a in alerts),
        })
        results[key] = metrics
    if results.keys() != expected:
        raise ValueError(f"Confirmation grid incomplete: missing {sorted(expected - results.keys())}")
    return results, manifest


def interval(values):
    mean = statistics.mean(values)
    half_width = T_95_DF29 * statistics.stdev(values) / math.sqrt(len(values))
    return mean, mean - half_width, mean + half_width


def summarize(results):
    rows = []
    for window in WINDOWS:
        group = [results[window, run] for run in RUNS]
        row = {"window_s": window, "runs": len(group)}
        for name in ("generated", "received", "on_time"):
            row[name] = sum(trial[name] for trial in group)
        for metric in ("pdr", "ddr1", "ddr5", "ddr10"):
            mean, low, high = interval([trial[metric] for trial in group])
            row.update({f"{metric}_percent": mean, f"{metric}_low": low, f"{metric}_high": high})
        rows.append(row)
    paired = interval([results[4.5, run]["ddr5"] - results[5, run]["ddr5"] for run in RUNS])
    no_jitter = [results[0, run] for run in RUNS]
    checks = {
        "paired_4_5_minus_5_s_ddr5_percentage_points": dict(zip(("mean", "ci_low", "ci_high"), paired)),
        "no_jitter": {name: sum(trial[name] for trial in no_jitter)
                      for name in ("generated", "received", "interference", "no_receiver")},
    }
    return rows, checks


def plot(rows, path):
    from reportlab.lib import colors
    from reportlab.pdfgen.canvas import Canvas

    canvas = Canvas(str(path), pagesize=(560, 310))
    ink = colors.HexColor("#183147")
    canvas.setFillColor(ink)
    canvas.setFont("Helvetica-Bold", 17)
    canvas.drawString(40, 280, "Fixed jitter trades delivery time for eventual receipt")
    canvas.setFont("Helvetica", 10)
    canvas.drawString(40, 262, "Held-out confirmation: 30 runs per setting, 20 alerts per run")
    x_values = [78 + 72 * index for index in range(len(rows))]
    bottom, scale = 66, 1.65
    for tick in range(0, 101, 25):
        y = bottom + tick * scale
        canvas.setStrokeColor(colors.HexColor("#D7E1E9"))
        canvas.line(57, y, 535, y)
        canvas.setFillColor(ink)
        canvas.drawRightString(52, y - 3, f"{tick}%")
    for x, row in zip(x_values, rows):
        canvas.drawCentredString(x, 49, f'{row["window_s"]:g}')
    canvas.drawCentredString(290, 32, "Maximum application jitter window (s)")
    for metric, offset, hue, label, legend_x in (
        ("ddr5", -5, "#00796E", "Received within 5 s", 293),
        ("pdr", 5, "#454C8D", "Received by run end", 421),
    ):
        color = colors.HexColor(hue)
        canvas.setStrokeColor(color)
        canvas.setFillColor(color)
        canvas.setLineWidth(1.3)
        for x, row in zip(x_values, rows):
            x += offset
            low = bottom + max(0, row[f"{metric}_low"]) * scale
            high = bottom + min(100, row[f"{metric}_high"]) * scale
            canvas.line(x, low, x, high)
            canvas.line(x - 3, low, x + 3, low)
            canvas.line(x - 3, high, x + 3, high)
            canvas.circle(x, bottom + row[f"{metric}_percent"] * scale, 3.2, stroke=0, fill=1)
        canvas.circle(legend_x, 245, 3.2, stroke=0, fill=1)
        canvas.drawString(legend_x + 8, 242, label)
    canvas.setFillColor(ink)
    canvas.setFont("Helvetica", 8)
    canvas.drawString(40, 13, "Points show run means. Error bars show pointwise 95% t intervals, clipped to 0-100% for display.")
    canvas.save()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Study directory containing manifest.json and runs/")
    parser.add_argument("output", type=Path, help="New output directory")
    parser.add_argument("--pdf", action="store_true", help="Render vector plot (requires reportlab)")
    args = parser.parse_args(argv)
    try:
        if args.pdf:
            import reportlab  # Check the optional dependency before creating the output directory.
        results, manifest = load_confirmation(args.archive)
        rows, checks = summarize(results)
        args.output.mkdir(parents=True, exist_ok=False)
        with (args.output / "confirmation.csv").open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        checks.update({"verified_confirmation_logs": len(results),
                       "binary_sha256": manifest["binary_sha256"],
                       "source_sha256": manifest["source_sha256"]})
        (args.output / "audit.json").write_text(json.dumps(checks, indent=2) + "\n", encoding="utf-8")
        if args.pdf:
            plot(rows, args.output / "alert-delivery.pdf")
    except (AssertionError, KeyError, OSError, StopIteration, ValueError, ImportError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"Verified {len(results)} archived runs. Output: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
