#!/usr/bin/env python3
"""Preview by default; explicitly run one controlled trial into a NEW directory."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
from worker_alert_analysis import read_events
ROOT = Path(__file__).resolve().parents[1]


def verify_config(config, settings):
    """Match by parameter semantics, not Python's default-value types."""
    integer_fields = {'devices', 'payloadBytes', 'sf', 'RngSeed', 'RngRun'}
    for key, expected in settings.items():
        actual = config[{'RngSeed': 'seed', 'RngRun': 'run'}.get(key, key)]
        if key in integer_fields:
            matches = int(actual) == expected
        else:
            matches = math.isclose(float(actual), expected, rel_tol=0, abs_tol=1e-8)
        if not matches:
            raise ValueError('Configuration mismatch: ' + key)


def analyze(path):
    """Reconstruct unique offered/received alerts, including losses in the denominator."""
    events = read_events(path)
    configs = [d for e, d in events if e == 'CONTROLLED_CONFIG']
    summaries = [d for e, d in events if e == 'CONTROLLED_RESULT']
    if len(configs) != 1 or len(summaries) != 1:
        raise ValueError('Expected one configuration and final summary')
    config, summary = configs[0], summaries[0]
    n = int(config['devices'])
    records, reasons = {}, {}
    for event, d in events:
        if 'uid' not in d:
            continue
        uid, t = d['uid'], float(d['time'])
        if event == 'GENERATED':
            if uid in records:
                raise ValueError('Duplicate generation')
            records[uid] = dict(uid=uid, worker=int(d['worker']), generated=t,
                                submitted=None, first_tx=None, gateway_rx=None, server_rx=None,
                                tx_count=0, phy_failures=[])
        if uid not in records:
            raise ValueError('Event without prior generation')
        r = records[uid]
        if not math.isfinite(t) or t < r['generated'] or int(d['worker']) != r['worker']:
            raise ValueError('Invalid event time or worker')
        if event in ['SUBMIT', 'GATEWAY_RX', 'SERVER_RX']:
            key = {'SUBMIT':'submitted', 'GATEWAY_RX':'gateway_rx', 'SERVER_RX':'server_rx'}[event]
            if r[key] is not None:
                raise ValueError('Duplicate submission/reception')
            r[key] = t
        elif event == 'MAC_TX':
            r['tx_count'] += 1
            if r['first_tx'] is None:
                r['first_tx'] = t
        elif event == 'PHY_FAILURE':
            reasons[d['reason']] = reasons.get(d['reason'], 0) + 1
            r['phy_failures'].append(d['reason'])
    if len(records) != n or {r['worker'] for r in records.values()} != set(range(n)):
        raise ValueError('Missing or extra generated workers')
    for r in records.values():
        if r['submitted'] is None or not 0 <= r['submitted'] - r['generated'] <= float(config['spread']) + 1e-8:
            raise ValueError('Invalid application offset')
        for before, after in [('submitted','first_tx'), ('first_tx','gateway_rx'), ('gateway_rx','server_rx')]:
            if r[after] is not None and (r[before] is None or r[after] + 1e-9 < r[before]):
                raise ValueError('Invalid TX/RX sequence')
        r['delay_seconds'] = r['server_rx'] - r['generated'] if r['server_rx'] is not None else None
        r['phy_failures'] = '|'.join(r['phy_failures'])
    rows = sorted(records.values(), key=lambda r:r['worker'])
    received = sorted(r['delay_seconds'] for r in rows if r['delay_seconds'] is not None)
    ontime = sum(t <= float(config['deadline']) for t in received)
    tx = sum(r['tx_count'] for r in rows)
    for key, expected in [('generated',n), ('transmissions',tx), ('received',len(received)), ('onTime',ontime)]:
        if int(summary[key]) != expected:
            raise ValueError('Summary mismatch: ' + key)
    metrics = dict(generated=n, transmitted_unique=sum(r['first_tx'] is not None for r in rows),
                   transmission_events=tx, received=len(received), pdr_percent=100*len(received)/n,
                   deadline_seconds=float(config['deadline']), on_time_received=ontime,
                   deadline_delivery_percent=100*ontime/n, phy_failure_events_by_reason=reasons,
                   Dq_seconds={f'D{q}':received[math.ceil(q*n/100)-1] if math.ceil(q*n/100)<=len(received) else None for q in [50,90,95,99]})
    return config, metrics, rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag, default in [('devices',1), ('payload',10), ('sf',7), ('seed',5), ('run-index',401)]:
        p.add_argument('--'+flag, type=int, default=default)
    for flag, default in [('distance',10), ('spread',0), ('deadline',5)]:
        p.add_argument('--'+flag, type=float, default=default)
    p.add_argument('--run', action='store_true')
    p.add_argument('--output', type=Path)
    a = p.parse_args()
    if not (1<=a.devices<=200 and 1<=a.payload<=50 and 7<=a.sf<=12 and 1<=a.seed<=2**32-1 and 1<=a.run_index<=2**64-1):
        p.error('Invalid device count, payload, SF, seed or run index')
    if not all(math.isfinite(x) for x in [a.distance,a.spread,a.deadline]) or not (1<=a.distance<=100 and 0<=a.spread<=30 and 0<a.deadline<=60):
        p.error('Require distance 1-100 m, spread 0-30 s, deadline (0,60] s')
    settings = dict(devices=a.devices,payloadBytes=a.payload,sf=a.sf,distance=a.distance,
                    spread=a.spread,deadline=a.deadline,RngSeed=a.seed,RngRun=a.run_index)
    binary = ROOT/f'build/scratch/ns{(ROOT/"VERSION").read_text().strip()}-worker-controlled-uplink-default'
    command = [str(binary)] + [f'--{k}={v}' for k,v in settings.items()]
    if not a.run:
        print('PREVIEW ONLY: no simulation executed; no output created.')
        print(json.dumps(settings, indent=2))
        return 0
    if a.output is None:
        p.error('--run requires --output with a NEW directory')
    source = ROOT/'scratch/worker-controlled-uplink.cc'
    sources = [source]
    for sub in ['model','helper']:
        for ext in ['*.cc','*.h']:
            sources.extend(sorted((ROOT/'src/lorawan'/sub).glob(ext)))
    if not binary.exists() or any(f.stat().st_mtime>binary.stat().st_mtime for f in sources):
        raise ValueError('Build worker-controlled-uplink before running')
    out = (a.output if a.output.is_absolute() else ROOT/a.output).resolve()
    out.mkdir(parents=True,exist_ok=False)
    digest = lambda f: hashlib.sha256(f.read_bytes()).hexdigest()
    metadata = dict(status='running',settings=settings,argv=command,
                    source_sha256={str(f.relative_to(ROOT)):digest(f) for f in sources},
                    binary_sha256=digest(binary),lorawan_libraries_sha256={f.name:digest(f) for f in (ROOT/'build/lib').glob('*lorawan*.*') if f.is_file()})
    manifest = out/'run_metadata.json'
    manifest.write_text(json.dumps(metadata,indent=2))
    try:
        with (out/'run.log').open('x') as stream:
            subprocess.run(command,cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT,check=True)
        config, metrics, rows = analyze(out/'run.log')
        verify_config(config, settings)
        (out/'metrics.json').write_text(json.dumps(metrics,indent=2))
        with (out/'alerts.csv').open('x',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=rows[0].keys());writer.writeheader();writer.writerows(rows)
        metadata.update(status='complete',log_sha256=digest(out/'run.log'))
    except Exception as error:
        metadata.update(status='failed',error=str(error))
        raise
    finally:
        manifest.write_text(json.dumps(metadata,indent=2))
    print(f'Completed controlled trial: {out}')
    print(json.dumps(metrics,indent=2))
    return 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,subprocess.CalledProcessError) as error:
        print(f'ERROR: {error}',file=sys.stderr)
        sys.exit(1)
