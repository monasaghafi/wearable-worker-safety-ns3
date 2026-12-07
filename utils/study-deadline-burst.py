#!/usr/bin/env python3
"""Fixed-window alert studies behind the poster: deadlines, burst size and sensitivity.

Preview by default; add --run to simulate into a new output directory.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import statistics
import subprocess

from worker_alert_analysis import analyze_trial

ROOT = Path(__file__).resolve().parents[1]
BASE = dict(nDevices=20, nEmergencyWorkers=20, appPeriod=600, radius=500, realisticChannel=False)
DEADLINES = (2, 5, 10)
FIXED = 4.5
TUNED = {2: 2.0, 5: 4.5, 10: 9.5}
RULE = {d: d - 0.5 for d in DEADLINES}
VALIDATION = (10, range(1801, 1831))
# Added check of the tuned windows on a separate seed.
TUNING_CHECK = (9, range(1701, 1731))
TUNING_GRID = [x / 2 for x in range(1, 21)]
SENSITIVITY = (4, range(2001, 2021))
SCENARIOS = {
    "devices50": dict(nDevices=50),
    "devices100": dict(nDevices=100),
    "alerts50": dict(nDevices=50, nEmergencyWorkers=50),
    "traffic60": dict(appPeriod=60),
    "shadow_buildings": dict(realisticChannel=True),
    "radius1000": dict(radius=1000),
}


def load_script(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "utils" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plan():
    """Return unique (study, case, config, window, seed, run) jobs."""
    jobs = []
    for window in sorted({FIXED, *TUNED.values(), *RULE.values()}):
        jobs += [("deadline", "base", BASE, window, VALIDATION[0], i) for i in VALIDATION[1]]
    for alerts in (20, 40):
        config = dict(BASE, nDevices=40, nEmergencyWorkers=alerts)
        jobs += [("burst", f"alerts{alerts}", config, FIXED, VALIDATION[0], i) for i in VALIDATION[1]]
    for window in TUNING_GRID:
        jobs += [("tuning_check", "base", BASE, window, TUNING_CHECK[0], i) for i in TUNING_CHECK[1]]
    for case, change in SCENARIOS.items():
        jobs += [("sensitivity", case, dict(BASE, **change), FIXED, SENSITIVITY[0], i)
                 for i in SENSITIVITY[1]]
    return jobs


def run_trial(binary, output, job):
    study, case, config, window, seed, index = job
    log = output / "runs" / f"{study}_{case}_w{window:g}_seed{seed}_run{index}.log"
    flags = [f"--{k}={str(v).lower()}" for k, v in config.items()]
    command = [str(binary), *flags, "--simulationTime=1800", f"--emergencySpread={window:g}",
               f"--RngSeed={seed}", f"--RngRun={index}", "--print=false"]
    with log.open("x") as stream:
        subprocess.run(command, cwd=output, stdout=stream, stderr=subprocess.STDOUT, check=True)
    _, alerts = analyze_trial(log)
    if len(alerts) != config["nEmergencyWorkers"]:
        raise ValueError(f"Unexpected alert count: {log}")
    delays = [a["total_delay"] for a in alerts if a["outcome"] == "received"]
    row = dict(study=study, case=case, window=window, seed=seed, run=index,
               generated=len(alerts), received=len(delays),
               pdr=100 * len(delays) / len(alerts))
    for limit in DEADLINES:
        row[f"ddr{limit}"] = 100 * sum(d <= limit for d in delays) / len(alerts)
    row["log_sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
    return row


def summarize(rows, interval):
    def pick(study, case="base", window=FIXED):
        found = sorted((r for r in rows if (r["study"], r["case"], r["window"]) == (study, case, window)),
                       key=lambda r: r["run"])
        if not found:
            raise ValueError(f"Missing group: {study}/{case}/{window}")
        return found

    def mean(group, key):
        return statistics.mean(r[key] for r in group)

    def difference(a, b, key):
        values = [x[key] - y[key] for x, y in zip(a, b)]
        return dict(difference_pp=statistics.mean(values), ci95_pp=interval(values))

    deadline = []
    for d in DEADLINES:
        key = f"ddr{d}"
        groups = {name: pick("deadline", window=w)
                  for name, w in (("fixed", FIXED), ("tuned", TUNED[d]), ("rule", RULE[d]))}
        means = {w: mean(pick("tuning_check", window=w), key) for w in TUNING_GRID}
        best = max(TUNING_GRID, key=lambda w: (means[w], -w))
        deadline.append(dict(
            deadline_s=d, fixed_window=FIXED, tuned_window=TUNED[d], rule_window=RULE[d],
            **{name: mean(group, key) for name, group in groups.items()},
            rule_minus_tuned=difference(groups["rule"], groups["tuned"], key),
            tuning_check_best_window=best, tuning_check_best_ddr=means[best],
            tuning_check_reported_window_ddr=means[TUNED[d]]))
    small, large = pick("burst", "alerts20"), pick("burst", "alerts40")
    burst = {name: dict(ddr5=mean(g, "ddr5"), ci95=interval([r["ddr5"] for r in g]))
             for name, g in (("alerts20", small), ("alerts40", large))}
    burst["alerts40_minus_alerts20"] = difference(large, small, "ddr5")
    sensitivity = {case: dict(ddr5=mean(pick("sensitivity", case), "ddr5"),
                              ci95=interval([r["ddr5"] for r in pick("sensitivity", case)]),
                              pdr=mean(pick("sensitivity", case), "pdr"))
                   for case in SCENARIOS}
    return dict(deadline=deadline, burst=burst, sensitivity=sensitivity,
                intervals="95% percentile bootstrap over whole runs; exploratory, pointwise.")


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
    binary = ROOT / f"build/scratch/ns{version}-industrial-worker-safety-default"
    if not binary.exists():
        raise ValueError("Build industrial-worker-safety first")
    output = args.output.resolve()
    (output / "runs").mkdir(parents=True, exist_ok=False)
    with ThreadPoolExecutor(os.cpu_count() or 1) as pool:
        rows = list(pool.map(lambda job: run_trial(binary, output, job), jobs))
    weighted = load_script("study-weighted-alerts")
    with (output / "trials.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (output / "summary.json").write_text(json.dumps(summarize(rows, weighted.paired_interval), indent=2))
    print(f"Results: {output / 'summary.json'}")


if __name__ == "__main__":
    main()
