#!/usr/bin/env python3
"""Preview by default; explicitly run one sensor-edge-monitor timing trial."""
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
    integer_fields = {'devices', 'payloadBytes', 'sf', 'RngSeed', 'RngRun', 'reportBytes'}
    for key, expected in settings.items():
        actual = config[{'RngSeed': 'seed', 'RngRun': 'run'}.get(key, key)]
        if key in integer_fields:
            matches = int(actual) == expected
        else:
            matches = math.isclose(float(actual), expected, rel_tol=0, abs_tol=1e-8)
        if not matches:
            raise ValueError('Configuration mismatch: ' + key)


def analyze(path):
    """Reconstruct sensor identities across radio, FIFO service and monitor receipt."""
    from collections import Counter
    import statistics
    events=read_events(path)
    configs=[d for e,d in events if e=='EDGE_CONFIG']
    summaries=[d for e,d in events if e=='EDGE_RESULT']
    if len(configs)!=1 or len(summaries)!=1:
        raise ValueError('Expected one edge configuration and final summary')
    config,summary=configs[0],summaries[0]
    if config.get('actualBiLSTM')!='0' or config.get('edgeQueue')!='single_FIFO':
        raise ValueError('Unexpected inference model')
    n=int(config['devices']); records={}; reasons=Counter()
    stages={'GENERATED':'generated','SUBMIT':'submitted','MAC_TX':'first_tx',
            'GATEWAY_RX':'gateway_rx','EDGE_START':'edge_start','EDGE_DONE':'edge_done',
            'RESULT_SUBMIT':'result_submit','MONITOR_RX':'monitor_rx'}
    ordered=list(stages.values())
    for event,d in events:
        if 'uid' not in d:continue
        uid=d['uid'];t=float(d['time'])
        if event=='GENERATED':
            if uid in records:raise ValueError('Duplicate generation')
            records[uid]=dict(uid=uid,worker=int(d['worker']),**{k:None for k in ordered},phy_failures=[])
        if uid not in records:raise ValueError('Event without prior sensor generation')
        row=records[uid]
        if not math.isfinite(t) or int(d['worker'])!=row['worker']:
            raise ValueError('Invalid event time or worker identity')
        if event in stages:
            key=stages[event]
            if row[key] is not None:raise ValueError('Duplicate pipeline stage: '+event)
            row[key]=t
        elif event=='PHY_FAILURE':
            row['phy_failures'].append(d['reason']);reasons[d['reason']]+=1
    if len(records)!=n or {row['worker'] for row in records.values()}!=set(range(n)):
        raise ValueError('Missing or extra sensor workers')
    service=float(config['edgeProcessingMs'])/1000
    jobs=[];received=[]
    components={'application_wait':('generated','submitted'),'mac_wait':('submitted','first_tx'),
                'radio_to_gateway':('first_tx','gateway_rx'),'edge_queue':('gateway_rx','edge_start'),
                'edge_processing':('edge_start','edge_done'),'result_link':('result_submit','monitor_rx')}
    for row in records.values():
        for before,after in zip(ordered,ordered[1:]):
            if row[after] is not None and (row[before] is None or row[after]+1e-9<row[before]):
                raise ValueError('Invalid stage sequence: '+after)
        if row['submitted'] is None or not 0<=row['submitted']-row['generated']<=float(config['spread'])+1e-8:
            raise ValueError('Invalid application offset')
        if row['edge_start'] is not None:jobs.append((row['edge_start'],row['edge_done']))
        if row['edge_done'] is not None and not math.isclose(row['edge_done']-row['edge_start'],service,abs_tol=2e-9,rel_tol=0):
            raise ValueError('Processing duration differs from configured assumption')
        if row['result_submit'] is not None and abs(row['result_submit']-row['edge_done'])>1e-9:
            raise ValueError('Unexpected result submission delay')
        for key,(before,after) in components.items():
            row[key+'_seconds']=row[after]-row[before] if row[after] is not None else None
        row['total_seconds']=row['monitor_rx']-row['generated'] if row['monitor_rx'] is not None else None
        row['phy_failures']='|'.join(row['phy_failures'])
        row['outcome']='monitor_received' if row['monitor_rx'] is not None else ('no_gateway_receipt' if row['gateway_rx'] is None else 'pipeline_incomplete')
        if row['monitor_rx'] is not None:
            if not math.isclose(sum(row[k+'_seconds'] for k in components),row['total_seconds'],abs_tol=1e-8,rel_tol=0):
                raise ValueError('Delay components do not sum to total')
            received.append(row)
    previous_end=-math.inf
    for start,end in sorted(jobs):
        if end is None:raise ValueError('Unfinished edge job')
        if start+1e-9<previous_end:raise ValueError('Overlapping jobs in single FIFO processor')
        previous_end=end
    rows=sorted(records.values(),key=lambda x:x['worker'])
    delays=sorted(row['total_seconds'] for row in received)
    gateway_count=sum(row['gateway_rx'] is not None for row in rows)
    tx=sum(row['first_tx'] is not None for row in rows)
    ontime=sum(t<=float(config['deadline']) for t in delays)
    for key,expected in [('generated',n),('transmissions',tx),('gatewayReceived',gateway_count),('monitorReceived',len(delays)),('onTime',ontime)]:
        if int(summary[key])!=expected:raise ValueError('Summary mismatch: '+key)
    metrics=dict(generated=n,transmitted_unique=tx,gateway_received=gateway_count,
                 gateway_delivery_percent=100*gateway_count/n,monitor_received=len(delays),
                 monitor_delivery_percent=100*len(delays)/n,deadline_seconds=float(config['deadline']),
                 on_time_monitor_received=ontime,deadline_delivery_percent=100*ontime/n,
                 assumed_edge_processing_ms=float(config['edgeProcessingMs']),actual_BiLSTM_executed=False,
                 component_means_seconds_monitor_received={k:statistics.mean(row[k+'_seconds'] for row in received) if received else None for k in components},
                 mean_total_seconds_monitor_received=statistics.mean(delays) if delays else None,
                 phy_failure_events_by_reason=dict(reasons),
                 Dq_seconds={f'D{q}':delays[math.ceil(q*n/100)-1] if math.ceil(q*n/100)<=len(delays) else None for q in [50,90,95,99]})
    return config,metrics,rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag, default in [('devices',1), ('payload',10), ('sf',7), ('seed',5), ('run-index',401), ('report-bytes',16)]:
        p.add_argument('--'+flag, type=int, default=default)
    for flag, default in [('distance',10), ('spread',0), ('deadline',5), ('processing-ms',0)]:
        p.add_argument('--'+flag, type=float, default=default)
    p.add_argument('--run', action='store_true')
    p.add_argument('--output', type=Path)
    a = p.parse_args()
    if not (1<=a.devices<=200 and 1<=a.payload<=50 and 7<=a.sf<=12 and 1<=a.seed<=2**32-1 and 1<=a.run_index<=2**64-1 and 1<=a.report_bytes<=1400):
        p.error('Invalid device count, payload, SF, seed or run index')
    if not all(math.isfinite(x) for x in [a.distance,a.spread,a.deadline,a.processing_ms]) or not (1<=a.distance<=100 and 0<=a.spread<=30 and 0<a.deadline<=60 and 0<=a.processing_ms<=1000):
        p.error('Require distance 1-100 m, spread 0-30 s, deadline (0,60] s, processing 0-1000 ms')
    settings = dict(devices=a.devices,payloadBytes=a.payload,sf=a.sf,distance=a.distance,
                    spread=a.spread,deadline=a.deadline,RngSeed=a.seed,RngRun=a.run_index,
                    edgeProcessingMs=a.processing_ms,reportBytes=a.report_bytes)
    binary = ROOT/f'build/scratch/ns{(ROOT/"VERSION").read_text().strip()}-worker-edge-monitoring-default'
    command = [str(binary)] + [f'--{k}={v}' for k,v in settings.items()]
    if not a.run:
        print('PREVIEW ONLY: no simulation executed; no output created.')
        print(json.dumps(settings, indent=2))
        return 0
    if a.output is None:
        p.error('--run requires --output with a NEW directory')
    source = ROOT/'scratch/worker-edge-monitoring.cc'
    sources = [source, ROOT/'scratch/worker-edge-queue.h']
    for sub in ['model','helper']:
        for ext in ['*.cc','*.h']:
            sources.extend(sorted((ROOT/'src/lorawan'/sub).glob(ext)))
    if not binary.exists() or any(f.stat().st_mtime>binary.stat().st_mtime for f in sources):
        raise ValueError('Build worker-edge-monitoring before running')
    out = (a.output if a.output.is_absolute() else ROOT/a.output).resolve()
    out.mkdir(parents=True,exist_ok=False)
    digest = lambda f: hashlib.sha256(f.read_bytes()).hexdigest()
    metadata = dict(status='running',settings=settings,argv=command,
                    source_sha256={str(f.relative_to(ROOT)):digest(f) for f in sources},
                    binary_sha256=digest(binary),lorawan_libraries_sha256={f.name:digest(f) for f in (ROOT/'build/lib').glob('*lorawan*.*') if f.is_file()},
                    analysis_source_sha256=digest(Path(__file__)),
                    model_assumptions=['One received packet creates one FIFO processing job.',
                                       'Processing duration is a supplied hypothesis, not measured inference.',
                                       'Synthetic result payload; no prediction or hazard classification.',
                                       'Unconfirmed uplink, no joins, ADR control or return alerts.',
                                       'Raw point-to-point result link; no IP/TCP/MQTT overhead.',
                                       'Monitor receipt is measured; dashboard rendering is not modeled.'])
    manifest = out/'run_metadata.json'
    manifest.write_text(json.dumps(metadata,indent=2))
    try:
        with (out/'run.log').open('x') as stream:
            subprocess.run(command,cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT,check=True)
        config, metrics, rows = analyze(out/'run.log')
        verify_config(config, settings)
        (out/'metrics.json').write_text(json.dumps(metrics,indent=2))
        with (out/'samples.csv').open('x',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=rows[0].keys());writer.writeheader();writer.writerows(rows)
        metadata.update(status='complete',log_sha256=digest(out/'run.log'))
    except Exception as error:
        metadata.update(status='failed',error=str(error))
        raise
    finally:
        manifest.write_text(json.dumps(metadata,indent=2))
    print(f'Completed sensor-edge-monitor trial: {out}')
    print(json.dumps(metrics,indent=2))
    return 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,subprocess.CalledProcessError) as error:
        print(f'ERROR: {error}',file=sys.stderr)
        sys.exit(1)
