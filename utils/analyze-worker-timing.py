#!/usr/bin/env python3
"""Calculate airtime and analyze existing trials. Never run a network simulation."""

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import subprocess

from worker_alert_analysis import analyze_trial, summarize_normal_traffic

ROOT = Path(__file__).resolve().parents[1]


def delivery_curve(delays):
    """Return an empirical delivery sub-CDF; None denotes no server receipt."""
    if not delays:
        raise ValueError("No generated alerts")
    if any(x is not None and (not math.isfinite(x) or x < 0) for x in delays):
        raise ValueError("Invalid delay")
    received = sorted(x for x in delays if x is not None)
    times = sorted(set(received))
    return [(t, sum(x <= t for x in received) / len(delays)) for t in times]


def delivery_quantile(delays, probability):
    """Return earliest observed time reaching a fraction of ALL generated alerts."""
    if not 0 < probability <= 1:
        raise ValueError("Probability must be in (0, 1]")
    curve = delivery_curve(delays)
    return next((t for t, fraction in curve if fraction + 1e-12 >= probability), None)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_trial(folder):
    """Check raw-log integrity and recompute stored delivery and ordinary metrics."""
    metadata = json.loads((folder / "run_metadata.json").read_text())
    if metadata['status'] != 'complete' or sha(folder / 'run.log') != metadata['log_sha256']:
        raise ValueError(f"Incomplete or changed trial: {folder}")
    metrics, rows = analyze_trial(folder / 'run.log')
    stored = json.loads((folder / 'metrics.json').read_text())
    for key, value in metrics.items():
        if isinstance(value, (float, int)):
            if not math.isclose(stored[key], value, abs_tol=1e-8, rel_tol=0):
                raise ValueError(f"Metric mismatch: {folder}: {key}")
        elif stored[key] != value:
            raise ValueError(f"Metric mismatch: {folder}: {key}")
    ordinary = summarize_normal_traffic(folder / 'run.log')
    for key, value in ordinary.items():
        if key in stored and stored[key] != value:
            raise ValueError(f"Ordinary metric mismatch: {folder}: {key}")
    return metadata, rows, ordinary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New output directory')
    args = parser.parse_args()
    # Existing learning validation checks complete matched settings/code across 20 runs.
    spec = importlib.util.spec_from_file_location('learning_summary', ROOT / 'utils/summarize-learning-runs.py')
    summary = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(summary)
    summary.load_groups(ROOT, 401, 410)
    configs = [('spread_0', 'learning_fixed_w0_', range(401, 411)),
               ('spread_4.5', 'learning_fixed_', range(401, 411)),
               ('selected_baseline', 'guard_baseline_', [406, 407]),
               ('selected_priority', 'guard_priority_', [406, 407])]
    groups, manifest, meta_by_name = {}, {}, {}
    for name, prefix, runs in configs:
        rows, ordinary, trials = [], [], []
        for run in runs:
            folder = ROOT / 'results' / f'{prefix}{run}'
            meta, alerts, normal = load_trial(folder)
            rows.extend(alerts)
            ordinary.append(normal)
            trials.append(run)
            meta_by_name[prefix, run] = meta
            manifest[str(folder)] = {f: sha(folder / f) for f in ['run.log', 'run_metadata.json']}
        delays = [float(a['total_delay']) if a['outcome'] == 'received' else None for a in rows]
        groups[name] = {'runs': trials, 'generated': len(rows),
                        'received': sum(x is not None for x in delays),
                        'on_time_5s': sum(x is not None and x <= 5 for x in delays),
                        'quantiles_seconds': {f'D{q}': delivery_quantile(delays, q / 100) for q in [50, 90, 95, 99]},
                        'ordinary_generated': sum(x.get('normal_generated', 0) for x in ordinary) if all(x['normal_traffic_observed'] for x in ordinary) else None,
                        'ordinary_received': sum(x.get('normal_received', 0) for x in ordinary) if all(x['normal_traffic_observed'] for x in ordinary) else None,
                        'curve': delivery_curve(delays)}
    for run in [406, 407]:
        a, b = [meta_by_name[p, run] for p in ['guard_baseline_', 'guard_priority_']]
        if {k for k in a['settings'] if a['settings'][k] != b['settings'][k]} != {'emergencyPriority'}:
            raise ValueError('Priority pair changes additional settings')
        if not (a['settings']['emergencyPriority'] is False and b['settings']['emergencyPriority'] is True):
            raise ValueError('Reversed priority flags')
        for key in ['source_sha256', 'binary_sha256', 'lorawan_libraries_sha256']:
            if a[key] != b[key]:
                raise ValueError('Priority pair uses different builds')
    binary = ROOT / f'build/scratch/ns{(ROOT / "VERSION").read_text().strip()}-worker-airtime-baseline-default'
    source = ROOT / 'scratch/worker-airtime-baseline.cc'
    dependencies = [source, ROOT / 'src/lorawan/model/lora-phy.cc',
                    ROOT / 'src/lorawan/model/lora-frame-header.cc',
                    ROOT / 'src/lorawan/model/lorawan-mac-header.cc']
    if not binary.exists() or any(p.stat().st_mtime > binary.stat().st_mtime for p in dependencies):
        raise ValueError('Build worker-airtime-baseline first')
    # This calculator has no Simulator::Run, network, traffic generation or RNG.
    calculation = subprocess.run([str(binary)], check=True, text=True, capture_output=True).stdout
    airtime = list(csv.DictReader(io.StringIO(calculation)))
    if len(airtime) != 36:
        raise ValueError('Unexpected calculator output')
    anchor = next(r for r in airtime if r['profile'] == 'current_model' and r['application_bytes'] == '10' and r['sf'] == '7')
    if not math.isclose(float(anchor['airtime_seconds']), 0.051456, abs_tol=1e-9):
        raise ValueError('Known airtime anchor failed')
    out = args.output.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'airtime_grid.csv').write_text(calculation)
    result = {'scope': 'Uplink only; analytical zero-queue lower bounds and existing empirical trials.',
              'limits': ['No new network simulation executed.',
                         'Selected priority runs 406/407 are not an unbiased estimate.',
                         'Dq is an empirical threshold, not a guaranteed deadline.',
                         'None means target not reached during the recorded observation.',
                         'MIC reference adds four analytical bytes; current network code is unchanged.',
                         'Server bound adds 2 ms backhaul propagation only; no serialization/radio propagation.',
                         'Airtime does not establish channel availability, coverage or regional admissibility.',
                         'No inference, downlink or worker actuation is included.'],
              'groups': groups, 'input_log_hashes': manifest,
              'calculator': {'source_sha256': sha(source), 'binary_sha256': sha(binary),
                             'dependencies': {str(p): sha(p) for p in dependencies}}}
    (out / 'timing_results.json').write_text(json.dumps(result, indent=2))
    with (out / 'delivery_thresholds.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['group', 'trials', 'generated', 'received', 'on_time_5s', 'D50_s', 'D90_s', 'D95_s', 'D99_s'])
        for name, g in groups.items():
            writer.writerow([name, len(g['runs']), g['generated'], g['received'], g['on_time_5s'],
                             *[v if v is not None else 'NOT_REACHED' for v in g['quantiles_seconds'].values()]])
    plot_results(out, groups, airtime)
    for name, g in groups.items():
        print(name, g['quantiles_seconds'], f"received={g['received']}/{g['generated']}")
    print(f'Output: {out}\nNo network simulations executed; existing trial files unchanged.')


def plot_results(out, groups, airtime):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 11,
                         'axes.spines.top': False, 'axes.spines.right': False})
    fig, axes = plt.subplots(1, 2, figsize=(13, 6))
    for ax, names, title in zip(axes, [['spread_0', 'spread_4.5'], ['selected_baseline', 'selected_priority']],
                               ['Window comparison: 10 trials / setting', 'Priority: two selected paired trials']):
        for name, color in zip(names, ['#728194', '#087f8c']):
            curve = groups[name]['curve']
            xs = [0] + [t for t, _ in curve] + [10]
            ys = [0] + [100 * p for _, p in curve] + [100 * curve[-1][1] if curve else 0]
            ax.step(xs, ys, where='post', label=name.replace('_', ' '), color=color, linewidth=2)
        ax.axvline(5, color='#c77e23', ls='--', label='5 s evaluation deadline')
        ax.set(xlim=(0, 10), ylim=(0, 103), xlabel='Time since generation (s)',
               ylabel='All generated alerts received by time t (%)', title=title)
        ax.grid(alpha=.15)
        ax.legend(loc='lower right', fontsize=9)
    fig.suptitle('Delivery over time: missing alerts remain in the denominator', fontsize=16, weight='bold')
    fig.text(.5, .015, 'Empirical pooled counts, not guarantees or confidence bounds. Priority cases were selected for prior lateness.', ha='center', fontsize=10)
    fig.tight_layout(rect=(0, .06, 1, .93))
    for ext in ['png', 'svg']:
        fig.savefig(out / f'delivery_over_time.{ext}', dpi=220)
    plt.close(fig)
    fig, ax = plt.subplots(figsize=(10, 6))
    for payload, color in zip([10, 23, 50], ['#087f8c', '#19344c', '#c77e23']):
        for profile, style in [('current_model', '-'), ('mic_reference', '--')]:
            rows = [r for r in airtime if int(r['application_bytes']) == payload and r['profile'] == profile]
            ax.plot([int(r['sf']) for r in rows], [1000 * float(r['airtime_seconds']) for r in rows],
                    linestyle=style, marker='o', color=color,
                    label=f'{payload} app bytes / {"model" if profile == "current_model" else "+4-byte MIC reference"}')
    ax.set(yscale='log', xticks=range(7, 13), xlabel='Spreading factor', ylabel='Radio airtime (ms, log scale)',
           title='Analytical airtime: payload and SF sensitivity')
    ax.grid(alpha=.15, which='both')
    ax.legend(fontsize=9)
    fig.text(.5, .02, 'BW 125 kHz; CR 4/5; preamble 8; explicit header; CRC. No queuing, losses or return alert.', ha='center', fontsize=10)
    fig.tight_layout(rect=(0, .06, 1, 1))
    for ext in ['png', 'svg']:
        fig.savefig(out / f'airtime_sensitivity.{ext}', dpi=220)
    plt.close(fig)


if __name__ == '__main__':
    main()
