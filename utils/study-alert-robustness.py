#!/usr/bin/env python3
"""Evaluate locked alert policies under separate changes to load, deadline and channel."""
import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics

from worker_alert_analysis import analyze_trial

ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "utils" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trial = load_script("run-worker-alert-experiment")
weighted = load_script("study-weighted-alerts")

# Each comparison has a common anchor. Operating deadlines affect weighted scheduling.
SCENARIOS = {
    "base": (20, 20, 5, False),
    "devices40": (40, 20, 5, False),
    "devices80": (80, 20, 5, False),
    "alerts10": (40, 10, 5, False),
    "alerts40": (40, 40, 5, False),
    "deadline2": (20, 20, 2, False),
    "deadline10": (20, 20, 10, False),
    "shadow_buildings": (20, 20, 5, True),
}
# Prior tuning at ordinary period 600 s selected W=4.5 and alpha=0.
POLICIES = {
    "no_spread": ("fixed", 0, 1),
    "tuned_fixed": ("fixed", 4.5, 1),
    "tuned_weighted": ("weighted", 10, 0),
    "full_mac_wait": ("weighted", 10, 1),
}
ENDPOINTS = ("pdr", "ddr2", "ddr5", "ddr10", "operating_ddr", "ordinary_delivery")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure(path, deadline):
    metrics, alerts = analyze_trial(path)
    delays = [alert["total_delay"] for alert in alerts if alert["outcome"] == "received"]
    denominator = len(alerts)
    if not denominator:
        raise ValueError(f"No generated alerts: {path}")

    def ddr(limit):
        return 100 * sum(delay <= limit for delay in delays) / denominator

    normal = trial.summarize_normal_traffic(path)
    generated = normal["normal_generated"]
    return dict(generated=denominator, received=len(delays), pdr=metrics["pdr"],
                ddr2=ddr(2), ddr5=ddr(5), ddr10=ddr(10), operating_ddr=ddr(deadline),
                ordinary_delivery=100 * normal["normal_received"] / generated if generated else None)


def effect(candidate, reference, endpoint):
    if candidate.keys() != reference.keys() or not candidate:
        raise ValueError("Incomplete paired comparison")
    values = [candidate[i][endpoint] - reference[i][endpoint] for i in sorted(candidate)
              if candidate[i][endpoint] is not None and reference[i][endpoint] is not None]
    return dict(n=len(values), difference_pp=statistics.mean(values) if values else None,
                exploratory_ci95_pp=weighted.paired_interval(values) if len(values) >= 2 else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scenario", choices=SCENARIOS, action="append")
    parser.add_argument("--first", type=int, default=1201)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--seed", type=int, default=8)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.runs <= 100 or args.first < 1:
        parser.error("Choose 1–100 runs and a positive first index")
    scenarios = {key: SCENARIOS[key] for key in dict.fromkeys(args.scenario or SCENARIOS)}
    indices = list(range(args.first, args.first + args.runs))
    output = args.output.resolve()
    plan = dict(scenarios={k: list(v) for k, v in scenarios.items()},
                policies={k: list(v) for k, v in POLICIES.items()},
                seed=args.seed, indices=indices, period=600, radius=500, reserve=.5,
                pairing="Same run indices. Random streams can diverge across policies and scenarios.",
                channel="Log distance versus log distance plus correlated shadowing and building loss.")
    jobs = []
    for case, (devices, alerts, deadline, realistic) in scenarios.items():
        for policy, (variant, window, weight) in POLICIES.items():
            for index in indices:
                folder = output / case / policy / str(index)
                flags = ["--variant", variant, "--window", str(window), "--eligibility-weight", str(weight),
                         "--deadline", str(deadline), "--reserve", ".5", "--devices", str(devices),
                         "--alerts", str(alerts), "--seed", str(args.seed), "--run-index", str(index),
                         "--output", str(folder)]
                if realistic:
                    flags.append("--realistic-channel")
                config = trial.make_parser().parse_args(flags)
                command, settings = trial.build_command(config)
                jobs.append((case, policy, index, config, command, settings))
    print(f"{len(jobs)} trials across {len(scenarios)} scenarios: {', '.join(scenarios)}")
    if not args.run:
        print("Preview only. Add --run to start.")
        return

    binary = Path(jobs[0][4][0])
    sources = trial.COMPILED_SOURCES + ["utils/worker_alert_analysis.py",
              "utils/run-worker-alert-experiment.py", "utils/study-alert-robustness.py",
              "utils/study-weighted-alerts.py"]
    fingerprints = {rel: digest(ROOT / rel) for rel in sources}
    plan.update(source_sha256=fingerprints, binary_sha256=digest(binary))
    manifest = output / "plan.json"
    if manifest.exists():
        if json.loads(manifest.read_text()) != plan:
            raise ValueError("Existing study uses a different plan or build. Choose a new output directory.")
    else:
        output.mkdir(parents=True, exist_ok=False)
        manifest.write_text(json.dumps(plan, indent=2))

    rows, grouped = [], {}
    library_hashes = None
    for case, policy, index, config, command, settings in jobs:
        path = config.output
        if not path.exists():
            print(f"{case} / {policy} / {index}", flush=True)
            trial.execute_experiment(config, command, settings)
        metadata = json.loads((path / "run_metadata.json").read_text())
        log = path / "run.log"
        if (metadata["status"] != "complete" or metadata["settings"] != settings
                or metadata["binary_sha256"] != plan["binary_sha256"]
                or metadata["log_sha256"] != digest(log)
                or any(fingerprints.get(k) != h for k, h in metadata["source_sha256"].items())):
            raise ValueError(f"Trial failed provenance checks: {path}")
        libraries = metadata["lorawan_libraries_sha256"]
        if library_hashes is not None and library_hashes != libraries:
            raise ValueError("LoRaWAN libraries differ across trials")
        library_hashes = libraries
        row = dict(scenario=case, policy=policy, run=index, **measure(log, config.deadline))
        if row["generated"] != config.alerts:
            raise ValueError(f"Unexpected alert count: {path}")
        rows.append(row)
        grouped.setdefault((case, policy), {})[index] = row
    if digest(binary) != plan["binary_sha256"] or any(digest(ROOT / k) != v for k, v in fingerprints.items()):
        raise ValueError("Build or sources changed during the study")
    comparisons = []
    for case in scenarios:
        for policy in POLICIES:
            if policy == "tuned_fixed":
                continue
            comparisons.append(dict(scenario=case, candidate=policy, reference="tuned_fixed",
                effects={key: effect(grouped[case, policy], grouped[case, "tuned_fixed"], key)
                         for key in ENDPOINTS}))
    for candidate, reference in [("devices40", "base"), ("devices80", "base"),
                                 ("alerts10", "devices40"), ("alerts40", "devices40"),
                                 ("deadline2", "base"), ("deadline10", "base"),
                                 ("shadow_buildings", "base")]:
        if candidate in scenarios and reference in scenarios:
            for policy in POLICIES:
                comparisons.append(dict(policy=policy, scenario=candidate, reference=reference,
                    effects={key: effect(grouped[candidate, policy], grouped[reference, policy], key)
                             for key in ENDPOINTS if key != "operating_ddr" or not candidate.startswith("deadline")}))
    means = [dict(scenario=case, policy=policy, runs=len(sample),
                  **{key: statistics.mean(values) if (values := [
                      row[key] for row in sample.values() if row[key] is not None]) else None
                     for key in ENDPOINTS}) for (case, policy), sample in grouped.items()]
    with (output / "trials.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (output / "summary.json").write_text(json.dumps(dict(means=means, contrasts=comparisons), indent=2))
    print(f"Results: {output / 'summary.json'}")


if __name__ == "__main__":
    main()
