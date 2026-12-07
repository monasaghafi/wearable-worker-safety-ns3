#!/usr/bin/env python3
"""Per-worker sensor windows at the gateway: how many are usable as model input?

Preview by default; add --run to simulate into a new output directory.
No model is executed; a window is "usable" when the edge policy accepts it.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import statistics
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SEED, RUNS = 6, range(501, 531)
WINDOW = 10
BASE = dict(payloadBytes=22, sf=7, distance=10, deadline=5, edgeProcessingMs=50, reportBytes=16,
            samplesPerDevice=60, period=10, windowSize=WINDOW, invalidSensor=-1, maxSampleAge=11)
# spread = each device's fixed send delay after the common sampling instant (up to one period).
# Sample age is counted from that instant, so the age limit (11 s) must exceed the delay;
# a first run with a 2 s limit mostly measured the send delay and is not reported.
CASES = {
    "devices20": dict(devices=20, spread=10),
    "devices50": dict(devices=50, spread=10),
    "devices100": dict(devices=100, spread=10),
    "synchronized20": dict(devices=20, spread=0),
}
POLICIES = {
    "last_received": dict(timeWindow=0, maxMissing=0),
    "aligned_0_missing": dict(timeWindow=1, maxMissing=0),
    "aligned_1_missing": dict(timeWindow=1, maxMissing=1),
}


def load_script(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "utils" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plan():
    """Return unique (case, policy, run) jobs."""
    return [(case, policy, run) for case in CASES for policy in POLICIES for run in RUNS]


def window_metrics(rows):
    """Usable windows per opportunity; an opportunity is any sample from the tenth onwards."""
    chances = [r for r in rows if r["sequence"] >= WINDOW - 1]
    ready = [r for r in chances if r["window_ready"]]
    gappy = sum(r["window_missing_samples"] > 0 for r in ready)
    return dict(
        gateway_delivery=100 * sum(r["gateway_rx"] is not None for r in rows) / len(rows),
        usable_windows=100 * len(ready) / len(chances),
        usable_with_gaps=100 * gappy / len(ready) if ready else 0.0,
    )


def run_trial(binary, analyze, output, job):
    case, policy, run = job
    settings = dict(BASE, **CASES[case], **POLICIES[policy], RngSeed=SEED, RngRun=run)
    log = output / "runs" / f"{case}_{policy}_seed{SEED}_run{run}.log"
    with log.open("x") as stream:
        subprocess.run([str(binary)] + [f"--{k}={v}" for k, v in settings.items()],
                       cwd=output, stdout=stream, stderr=subprocess.STDOUT, check=True)
    _, _, rows = analyze(log)  # also re-checks every window decision against the log
    return dict(case=case, policy=policy, seed=SEED, run=run, **window_metrics(rows),
                log_sha256=hashlib.sha256(log.read_bytes()).hexdigest())


def summarize(rows, interval):
    out = {}
    for case in CASES:
        for policy in POLICIES:
            group = [r for r in rows if r["case"] == case and r["policy"] == policy]
            out.setdefault(case, {})[policy] = {
                key: dict(mean=statistics.mean(r[key] for r in group),
                          ci95=interval([r[key] for r in group]))
                for key in ("gateway_delivery", "usable_windows", "usable_with_gaps")}
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    jobs = plan()
    print(f"{len(jobs)} trials")
    if not args.run:
        print("Preview only. Add --run to start.")
        return
    version = (ROOT / "VERSION").read_text().strip()
    binary = ROOT / f"build/scratch/ns{version}-worker-five-sensor-monitoring-default"
    if not binary.exists():
        raise ValueError("Build worker-five-sensor-monitoring first")
    output = args.output.resolve()
    (output / "runs").mkdir(parents=True, exist_ok=False)
    analyze = load_script("run-five-sensor-monitoring").analyze
    with ThreadPoolExecutor(os.cpu_count() or 1) as pool:
        rows = list(pool.map(lambda job: run_trial(binary, analyze, output, job), jobs))
    interval = load_script("study-weighted-alerts").paired_interval
    with (output / "trials.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (output / "summary.json").write_text(json.dumps(summarize(rows, interval), indent=2))
    print(f"Results: {output / 'summary.json'}")


if __name__ == "__main__":
    main()
