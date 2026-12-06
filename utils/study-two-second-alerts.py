#!/usr/bin/env python3
"""Tune fixed jitter at 2 s, then compare locked policies on fresh ns-3 runs."""
import argparse
import csv
import importlib.util
import json
from pathlib import Path
from statistics import mean

spec = importlib.util.spec_from_file_location(
    "robustness", Path(__file__).with_name("study-alert-robustness.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)
trial = study.trial

WINDOWS = (0, .5, .75, 1, 1.25, 1.5, 1.75, 2)
TUNING = range(1301, 1311)
VALIDATION = range(1401, 1431)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    print(f"{len(WINDOWS)*len(TUNING)} tuning and {3*len(VALIDATION)} validation trials")
    if not args.run:
        return
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    plan = dict(seed=8, tuning=list(TUNING), validation=list(VALIDATION),
                fixed_windows=WINDOWS, deadline=2, reserve=.5, devices=20,
                alerts=20, ordinary_period=600, radius=500, channel="simple",
                selection="Highest tuning DDR2; ties prefer the shorter window.",
                validation_weights=[0, 1], weighted_max_window=10)
    (root / "plan.json").write_text(json.dumps(plan, indent=2))
    rows = []
    fingerprints = None

    def execute(split, label, index, variant, window, weight):
        nonlocal fingerprints
        folder = root / split / label / str(index)
        config = trial.make_parser().parse_args([
            "--variant", variant, "--window", str(window), "--eligibility-weight", str(weight),
            "--deadline", "2", "--reserve", ".5", "--seed", "8",
            "--run-index", str(index), "--output", str(folder)])
        command, settings = trial.build_command(config)
        trial.execute_experiment(config, command, settings)
        metadata = json.loads((folder / "run_metadata.json").read_text())
        log = folder / "run.log"
        if study.digest(log) != metadata["log_sha256"]:
            raise ValueError(f"Log hash mismatch: {log}")
        current = {key: metadata[key] for key in
                   ("source_sha256", "binary_sha256", "lorawan_libraries_sha256")}
        if fingerprints is not None and current != fingerprints:
            raise ValueError("Sources or build changed during the study")
        fingerprints = current
        metrics = study.measure(log, 2)
        if metrics["generated"] != 20:
            raise ValueError(f"Unexpected alert count: {log}")
        rows.append(dict(split=split, policy=label, run=index, window=window,
                         weight=weight, log_sha256=metadata["log_sha256"], **metrics))
        return metrics

    tuning_means = {}
    for window in WINDOWS:
        sample = [execute("tuning", f"fixed_{window:g}", index, "fixed", window, 1)
                  for index in TUNING]
        tuning_means[window] = mean(row["ddr2"] for row in sample)
        print(f"fixed {window:g} s: tuning DDR2={tuning_means[window]:.1f}%", flush=True)
    selected = max(WINDOWS, key=lambda window: (tuning_means[window], -window))
    (root / "selected.json").write_text(json.dumps(dict(window=selected, tuning_ddr2=tuning_means), indent=2))
    policies = {"tuned_fixed": ("fixed", selected, 1),
                "deadline_only": ("weighted", 10, 0), "full_mac_wait": ("weighted", 10, 1)}
    groups = {}
    for label, (variant, window, weight) in policies.items():
        groups[label] = {index: execute("validation", label, index, variant, window, weight)
                         for index in VALIDATION}
        print(f"{label}: validation DDR2={mean(r['ddr2'] for r in groups[label].values()):.2f}%", flush=True)
    endpoints = ("ddr2", "pdr", "ordinary_delivery")
    summary = dict(tuned_fixed_window=selected, validation_runs=len(VALIDATION),
                   means={label: {key: mean(r[key] for r in group.values()) for key in endpoints}
                          for label, group in groups.items()},
                   contrasts={f"{candidate}_minus_{reference}": {
                       key: study.effect(groups[candidate], groups[reference], key) for key in endpoints}
                       for candidate, reference in [("deadline_only", "tuned_fixed"),
                                                     ("full_mac_wait", "tuned_fixed"),
                                                     ("full_mac_wait", "deadline_only")]},
                   fingerprints=fingerprints,
                   study_sha256={path.name: study.digest(path) for path in
                       [Path(__file__), Path(study.__file__), Path(study.weighted.__file__)]})
    with (root / "trials.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    (root / "summary.json").write_text(json.dumps(summary, indent=2))
    print(root / "summary.json")


if __name__ == "__main__":
    main()
