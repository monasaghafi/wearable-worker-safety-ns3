#!/usr/bin/env python3
"""Tune fixed and weighted submission policies, then evaluate on disjoint runs.

Preview is read-only. This is exploratory protocol research, not a safety guarantee
or a claim that weighted scheduling is novel. The MAC enforces legal send times.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import random
import statistics as st
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'utils'))
spec = importlib.util.spec_from_file_location('alert_trial', ROOT / 'utils/run-worker-alert-experiment.py')
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)


def paired_interval(values, draws=10000):
    """Percentile paired bootstrap over whole runs, in percentage points."""
    rng = random.Random(9137)
    boot = sorted(st.mean(rng.choices(values, k=len(values))) for _ in range(draws))
    return [boot[int(.025 * draws)], boot[int(.975 * draws) - 1]]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--first', type=int, default=801)
    p.add_argument('--tuning-runs', type=int, default=10)
    p.add_argument('--validation-runs', type=int, default=30)
    p.add_argument('--seed', type=int, default=5)
    p.add_argument('--run', action='store_true')
    args = p.parse_args()
    if args.first < 1 or args.tuning_runs < 2 or args.validation_runs < 2:
        p.error('Positive first run and at least two runs per split required')
    output = args.output.resolve()
    plan = dict(devices=20, alerts=20, radius_m=500, periods_s=[600, 60],
                deadline_s=5, reserve_s=.5, fixed_windows_s=[0, 1, 2, 3, 4.5],
                eligibility_weights=[0, .25, .5, .75, 1], weighted_max_window_s=10,
                priority=False, seed=args.seed,
                tuning=list(range(args.first, args.first + args.tuning_runs)),
                validation=list(range(args.first + args.tuning_runs,
                                      args.first + args.tuning_runs + args.validation_runs)),
                selection='Highest tuning mean deadline delivery; ties: smaller window/weight',
                inference='Paired bootstrap of whole-run differences; exploratory, two traffic loads',
                common_random_numbers='Same seed/run and initial application draws; MAC random calls may diverge',
                scope='One topology, synthetic alert burst, no real inference, no guarantee or proven novelty')
    if not args.run:
        print(json.dumps(plan, indent=2))
        print('PREVIEW ONLY: no simulation or files created.')
        return
    output.mkdir(parents=True, exist_ok=False)
    (output / 'plan.json').write_text(json.dumps(plan, indent=2))
    rows = []
    binary = ROOT / f'build/scratch/ns{(ROOT / "VERSION").read_text().strip()}-industrial-worker-safety-default'
    binary_hash = hashlib.sha256(binary.read_bytes()).hexdigest()
    source_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    snapshot_files = trial.COMPILED_SOURCES + ['utils/run-worker-alert-experiment.py',
                                              'utils/worker_alert_analysis.py',
                                              'utils/study-weighted-alerts.py']
    hashes = {}
    for rel in snapshot_files:
        data = (ROOT / rel).read_bytes()
        dest = output / 'source_snapshot' / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        hashes[rel] = hashlib.sha256(data).hexdigest()
    (output / 'source_snapshot_sha256.json').write_text(json.dumps(hashes, indent=2))

    def run(split, period, variant, parameter, index):
        label = f'{variant}_{parameter:g}'
        destination = output / split / f'p{period}' / label / str(index)
        argv = ['--variant', variant, '--window', str(parameter if variant == 'fixed' else 10),
                '--deadline', '5', '--reserve', '.5', '--period', str(period),
                '--seed', str(args.seed), '--run-index', str(index), '--run',
                '--output', str(destination)]
        if variant == 'weighted': argv += ['--eligibility-weight', str(parameter)]
        config = trial.make_parser().parse_args(argv)
        command, settings = trial.build_command(config)
        _, metrics = trial.execute_experiment(config, command, settings)
        from worker_alert_analysis import read_events
        decisions = [d for e, d in read_events(destination / 'run.log') if e == 'POLICY_DECISION']
        row = dict(split=split, period=period, method=variant, parameter=parameter, run=index,
                   on_time=metrics['deadline_delivery_percent'], pdr=metrics['pdr'],
                   mean_received_delay=metrics['mean_delay_received'],
                   normal_generated=metrics['normal_generated'], normal_received=metrics['normal_received'],
                   initial_mac_waits=sum(float(d['eligibilityWait']) > 1e-8 for d in decisions),
                   estimated_infeasible=sum(int(d['deadlineInfeasible']) for d in decisions))
        rows.append(row)
        if len(rows) % 20 == 0: print(f'{len(rows)} simulations completed', flush=True)
        return row

    selections = {}
    for period in plan['periods_s']:
        selections[period] = {}
        for variant, parameters in [('fixed', plan['fixed_windows_s']), ('weighted', plan['eligibility_weights'])]:
            means = {}
            for parameter in parameters:
                sample = [run('tuning', period, variant, parameter, i) for i in plan['tuning']]
                means[parameter] = st.mean(x['on_time'] for x in sample)
            selections[period][variant] = max(parameters, key=lambda x: (means[x], -x))
        # Freeze selections before reading any validation outcome.
        (output / 'selected.json').write_text(json.dumps(selections, indent=2))
        candidates = [('fixed', selections[period]['fixed']), ('weighted', selections[period]['weighted']),
                      ('weighted', 1)]
        for variant, parameter in dict.fromkeys(candidates):
            for i in plan['validation']: run('validation', period, variant, parameter, i)
    if hashlib.sha256(binary.read_bytes()).hexdigest() != binary_hash:
        raise RuntimeError('Executable changed during the study')
    if any(hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() != h for rel, h in hashes.items()):
        raise RuntimeError('Source changed during the study')
    with (output / 'trials.csv').open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    summary = []
    comparisons = []
    for period in plan['periods_s']:
        for variant, parameter in dict.fromkeys([('fixed', selections[period]['fixed']),
                                              ('weighted', selections[period]['weighted']), ('weighted', 1)]):
            a = [r for r in rows if r['split'] == 'validation' and r['period'] == period
                 and r['method'] == variant and r['parameter'] == parameter]
            summary.append(dict(period=period, method=variant, parameter=parameter, n=len(a),
                                mean_ontime=st.mean(r['on_time'] for r in a),
                                sd_ontime=st.stdev(r['on_time'] for r in a),
                                mean_pdr=st.mean(r['pdr'] for r in a),
                                mean_normal_delivery=st.mean(100*r['normal_received']/r['normal_generated'] for r in a)))
        selected = {r['run']: r for r in rows if r['split'] == 'validation' and r['period'] == period
                    and r['method'] == 'weighted' and r['parameter'] == selections[period]['weighted']}
        baseline = {r['run']: r for r in rows if r['split'] == 'validation' and r['period'] == period
                    and r['method'] == 'fixed' and r['parameter'] == selections[period]['fixed']}
        differences = [selected[i]['on_time'] - baseline[i]['on_time'] for i in plan['validation']]
        comparisons.append(dict(period=period, paired_runs=len(differences),
                                mean_difference_pp=st.mean(differences),
                                exploratory_95_percent_bootstrap_pp=paired_interval(differences)))
    result = dict(status='complete', simulations=len(rows), validation_summary=summary,
                  weighted_minus_tuned_fixed=comparisons, binary_sha256=binary_hash,
                  study_source_sha256=source_hash, plan=plan,
                  interpretation='No superiority claim unless supported; tuning and validation are disjoint')
    (output / 'summary.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))

if __name__ == '__main__':
    main()
