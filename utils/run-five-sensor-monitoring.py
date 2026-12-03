#!/usr/bin/env python3
"""Preview by default; explicitly run one periodic sensor-monitor timing trial."""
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
    integer_fields = {'devices', 'payloadBytes', 'sf', 'RngSeed', 'RngRun', 'reportBytes',
                      'samplesPerDevice', 'windowSize', 'invalidSensor', 'timeWindow', 'maxMissing'}
    for key, expected in settings.items():
        actual = config[{'RngSeed': 'seed', 'RngRun': 'run'}.get(key, key)]
        if key in integer_fields:
            matches = int(actual) == expected
        else:
            matches = math.isclose(float(actual), expected, rel_tol=0, abs_tol=1e-8)
        if not matches:
            raise ValueError('Configuration mismatch: ' + key)


def age_of_information(updates, start, end):
    """Time-average age after the first available update; never replace no data with zero."""
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:raise ValueError('Invalid AoI interval')
    updates=sorted((float(t),float(g)) for t,g in updates if t<=end)
    if any(not math.isfinite(t) or not math.isfinite(g) or g>t+1e-9 for t,g in updates):
        raise ValueError('Invalid update timestamp')
    prior=[g for t,g in updates if t<=start]
    if prior:
        cursor=begin=start;latest=max(prior)
    else:
        available=[(t,g) for t,g in updates if t>=start]
        if not available or available[0][0]>=end:
            return dict(mean_seconds_after_first_update=None,observed_seconds=0.0,coverage_fraction=0.0)
        cursor=begin=available[0][0];latest=available[0][1]
    area=0.0
    for t,g in updates:
        if t<cursor:continue
        delta=t-cursor
        area+=(cursor-latest)*delta+delta*delta/2
        cursor=t;latest=max(latest,g)
    delta=end-cursor;area+=(cursor-latest)*delta+delta*delta/2
    return dict(mean_seconds_after_first_update=area/(end-begin),observed_seconds=end-begin,
                coverage_fraction=(end-begin)/(end-start))


def analyze(path):
    """Check the received-window model and compute periodic delivery and freshness."""
    import statistics
    from collections import Counter,deque
    events=read_events(path)
    configs=[d for e,d in events if e=='FIVE_SENSOR_CONFIG']
    summaries=[d for e,d in events if e=='FIVE_SENSOR_RESULT']
    if len(configs)!=1 or len(summaries)!=1:raise ValueError('Expected complete periodic log')
    config,summary=configs[0],summaries[0]
    devices=int(config['devices']);count=int(config['samplesPerDevice']);window=int(config['windowSize'])
    period=float(config['period']);n=devices*count
    aligned = bool(int(config.get('timeWindow', 0)))
    max_missing = int(config.get('maxMissing', 0))
    max_age = float(config.get('maxSampleAge', 2))
    if not (0 <= max_missing < window and math.isfinite(max_age) and max_age > 0):
        raise ValueError('Invalid aligned window settings')
    service_ns = round(float(config['edgeProcessingMs']) * 1_000_000)
    available_ns = 0
    if abs(float(config['measurementEnd'])-(1+(count-1)*period))>1e-8:
        raise ValueError('Wrong freshness measurement interval')
    if config.get('payloadEncoding')!='worker_sensor_v1' or int(config['payloadBytes'])!=22:
        raise ValueError('Unexpected five-sensor wire format')
    if config.get('actualBiLSTM')!='0':raise ValueError('Unexpected actual inference flag')
    stages={'GENERATED':'generated','SUBMIT':'submitted','MAC_TX':'first_tx','GATEWAY_RX':'gateway_rx',
            'EDGE_START':'edge_start','EDGE_DONE':'edge_done','RESULT_SUBMIT':'result_submit','MONITOR_RX':'monitor_rx'}
    ordered=list(stages.values());records={};history={};reasons=Counter();jobs=[]
    for event,d in events:
        if 'uid' not in d:continue
        uid=d['uid'];t=float(d['time'])
        if event=='GENERATED':
            if uid in records:raise ValueError('Duplicate generation')
            records[uid]=dict(uid=uid,worker=int(d['worker']),sequence=int(d['sequence']),
                              **{k:None for k in ordered},window_ready=False,window_count=None,
                              window_span_seconds=None,window_missing_samples=None,
                              window_missing_sequences=None,window_newest_generated=None,
                              window_newest_age_at_edge_start=None,
                              phy_failures=[],encoded=None,decoded=None,validity=None)
        if uid not in records:raise ValueError('Event without sensor generation')
        row=records[uid]
        if not math.isfinite(t) or int(d['worker'])!=row['worker']:raise ValueError('Invalid event identity/time')
        if event in stages:
            key=stages[event]
            if row[key] is not None:raise ValueError('Duplicate stage: '+event)
            row[key]=t
        elif event in ['SENSOR_ENCODED','SENSOR_DECODED']:
            key='encoded' if event=='SENSOR_ENCODED' else 'decoded'
            if row[key] is not None or int(d['sequence'])!=row['sequence'] or int(d['applicationBytes'])!=22:
                raise ValueError('Duplicate or mismatched sensor identity/size')
            validity=int(d['validity'])
            if not 0<=validity<=31:raise ValueError('Invalid sensor validity bits')
            generated_ms=int(d['generatedMs'])
            if not -1e-8<=row['generated']-generated_ms/1000<.00100001:
                raise ValueError('Wire generation timestamp differs from source')
            values={}
            for i,name in enumerate(['temperatureC','humidityPct','coPpm','spo2Pct','heartBpm']):
                if validity & (1<<i):
                    value=float(d[name])
                    if not math.isfinite(value):raise ValueError('Non-finite valid sensor value')
                    values[name]=value
                else:
                    if d[name]!='NA':raise ValueError('Invalid sensor must remain NA')
                    values[name]=None
            row[key]=dict(validity=validity,generatedMs=generated_ms,values=values)
            if key=='encoded':
                row['validity']=validity
            elif row['gateway_rx'] is None or row['encoded']!=row['decoded']:
                raise ValueError('Received sensor values differ from encoded values')
        elif event=='WINDOW_STATE':
            if row['gateway_rx'] is None or abs(t-row['gateway_rx'])>1e-9 or row['window_count'] is not None:
                raise ValueError('Invalid received-window event')
            if row['decoded'] is None:raise ValueError('Window updated before sensor decoding')
            h=history.setdefault(row['worker'],deque(maxlen=None if aligned else window))
            if row['decoded']['validity']==31:
                h.append(uid)
                if aligned:
                    ordered_uids = sorted(h, key=lambda x: records[x]['sequence'])
                    newest = records[ordered_uids[-1]]['sequence']
                    h.clear()
                    h.extend(x for x in ordered_uids if newest - records[x]['sequence'] < window)
            seq=[records[x]['sequence'] for x in h];gen=[records[x]['generated'] for x in h]
            missing=max(seq)-min(seq)+1-len(h) if h else 0
            ready=len(h)==window and row['decoded']['validity']==31
            start_ns = max(round(t * 1_000_000_000), available_ns)
            if aligned and seq and max(seq) + 1 >= window:
                newest = max(seq)
                empty = sorted(set(range(newest - window + 1, newest + 1)) - set(seq))
                row['window_missing_sequences'] = empty
                newest_ns = round(max(gen) * 1_000_000_000)
                ready = (row['decoded']['validity'] == 31 and uid in h
                         and len(empty) <= max_missing
                         and (start_ns - newest_ns) / 1_000_000_000 <= max_age)
            if ready:
                available_ns = start_ns + service_ns
            if (int(d['count'])!=len(h) or int(d['ready'])!=int(ready)
                or int(d['missingWithinSpan'])!=missing
                or abs(float(d['firstGenerated'])-(min(gen) if gen else 0))>1e-8
                or abs(float(d['lastGenerated'])-(max(gen) if gen else 0))>1e-8):
                raise ValueError('Received-window reconstruction mismatch')
            row.update(window_ready=ready,window_count=len(h),window_span_seconds=max(gen)-min(gen) if gen else 0,
                       window_missing_samples=missing,window_newest_generated=max(gen) if gen else None)
        elif event=='PHY_FAILURE':
            reasons[d['reason']]+=1;row['phy_failures'].append(d['reason'])
    if len(records)!=n:raise ValueError('Missing generated samples')
    for worker in range(devices):
        rows=[r for r in records.values() if r['worker']==worker]
        if len(rows)!=count or {r['sequence'] for r in rows}!=set(range(count)):
            raise ValueError('Invalid per-worker sequence set')
    components={'application_wait':('generated','submitted'),'mac_wait':('submitted','first_tx'),
                'radio_to_gateway':('first_tx','gateway_rx'),'edge_queue':('gateway_rx','edge_start'),
                'edge_processing':('edge_start','edge_done'),'result_link':('result_submit','monitor_rx')}
    for row in records.values():
        if row['encoded'] is None or (row['gateway_rx'] is not None and row['decoded'] is None):
            raise ValueError('Missing sensor encoding or decoding trace')
        if abs(row['generated']-(1+row['sequence']*period))>1e-8:raise ValueError('Wrong periodic generation time')
        for before,after in zip(ordered,ordered[1:]):
            if row[after] is not None and (row[before] is None or row[after]+1e-9<row[before]):
                raise ValueError('Invalid event sequence: '+after)
        if row['submitted'] is None or not 0<=row['submitted']-row['generated']<=float(config['spread'])+1e-8:
            raise ValueError('Invalid send phase')
        if row['gateway_rx'] is not None and row['window_count'] is None:raise ValueError('Missing window state')
        if row['edge_done'] is not None:
            expected=float(config['edgeProcessingMs'])/1000 if row['window_ready'] else 0
            if abs(row['edge_done']-row['edge_start']-expected)>2e-9:raise ValueError('Wrong inference service duration')
            if row['window_ready']:
                jobs.append((row['edge_start'],row['edge_done']))
                row['window_newest_age_at_edge_start'] = row['edge_start'] - row['window_newest_generated']
                if aligned and row['window_newest_age_at_edge_start'] > max_age + 1e-9:
                    raise ValueError('Stale input at edge service start')
        for key,(before,after) in components.items():row[key+'_seconds']=row[after]-row[before] if row[after] is not None else None
        row['total_seconds']=row['monitor_rx']-row['generated'] if row['monitor_rx'] is not None else None
        row['phy_failures']='|'.join(row['phy_failures'])
        row['outcome']='monitor_received' if row['monitor_rx'] is not None else ('not_transmitted' if row['first_tx'] is None else 'no_monitor_receipt')
    end_previous=-math.inf
    for start,end in sorted(jobs):
        if start+1e-9<end_previous:raise ValueError('Overlapping inference jobs')
        end_previous=end
    rows=sorted(records.values(),key=lambda r:(r['worker'],r['sequence']))
    received=[r for r in rows if r['monitor_rx'] is not None];delays=sorted(r['total_seconds'] for r in received)
    deadline = float(config['deadline'])
    modeled_reports = [r for r in received if r['window_ready']]
    modeled_reports_on_time = sum(r['total_seconds'] <= deadline for r in modeled_reports)
    input_ages = [r['window_newest_age_at_edge_start'] for r in rows
                  if r['window_newest_age_at_edge_start'] is not None]
    gw=sum(r['gateway_rx'] is not None for r in rows);tx=sum(r['first_tx'] is not None for r in rows)
    ontime=sum(t<=deadline for t in delays)
    for key,expected in [('generated',n),('transmissions',tx),('gatewayReceived',gw),('monitorReceived',len(received)),('onTime',ontime)]:
        if int(summary[key])!=expected:raise ValueError('Summary mismatch: '+key)
    freshness=[]
    for worker in range(devices):
        own=[r for r in rows if r['worker']==worker]
        f=dict(worker=worker)
        for stage in ['gateway_rx','monitor_rx']:
            f[stage]=age_of_information([(r[stage],r['generated']) for r in own if r[stage] is not None and r['validity']==31],1,float(config['measurementEnd']))
        ready=[r['gateway_rx']-1 for r in own if r['window_ready']]
        f['first_window_ready_seconds_since_start']=min(ready) if ready else None
        freshness.append(f)
    metrics=dict(generated=n,transmitted_unique=tx,not_transmitted=n-tx,gateway_received=gw,
                 monitor_received=len(received),monitor_delivery_percent=100*len(received)/n,
                 on_time_monitor_received=ontime,deadline_delivery_percent=100*ontime/n,
                 monitor_received_without_ready_window=len(received) - len(modeled_reports),
                 monitor_received_after_modeled_processing=len(modeled_reports),
                 on_time_monitor_received_after_modeled_processing=modeled_reports_on_time,
                 modeled_report_deadline_delivery_percent_of_generated=100 * modeled_reports_on_time / n,
                 inference_timing_jobs=len(jobs),window_size=window,
                 window_policy='sequence_slots' if aligned else 'last_received',
                 window_ready_percent_of_generated=100 * sum(r['window_ready'] for r in rows) / n,
                 mean_newest_sample_age_at_edge_start_seconds=statistics.mean(input_ages) if input_ages else None,
                 window_ready_devices=sum(f['first_window_ready_seconds_since_start'] is not None for f in freshness),
                 nominal_period_seconds=period,modeled_band_recovery_seconds=float(config['modeledBandRecovery']),
                 nominal_period_below_modeled_band_recovery=period<float(config['modeledBandRecovery']),
                 actual_BiLSTM_executed=False,assumed_edge_processing_ms=float(config['edgeProcessingMs']),
                 component_means_seconds_monitor_received={k:statistics.mean(r[k+'_seconds'] for r in received) if received else None for k in components},
                 mean_total_seconds_monitor_received=statistics.mean(delays) if delays else None,
                 phy_failure_events_by_reason=dict(reasons),freshness_valid_five_sensor_by_worker=freshness,
                 application_payload_bytes=22,decoded_samples=gw,payload_matches_verified=gw,
                 fully_valid_gateway_samples=sum(r['gateway_rx'] is not None and r['validity']==31 for r in rows),
                 invalid_gateway_samples=sum(r['gateway_rx'] is not None and r['validity']!=31 for r in rows))
    for row in rows:
        sent=row.pop('encoded');decoded=row.pop('decoded')
        row['wire_generated_ms']=sent['generatedMs']
        for name,value in sent['values'].items():
            row['sent_'+name]=value
            row['received_'+name]=decoded['values'][name] if decoded else None
    return config,metrics,rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag, default in [('devices',1), ('payload',22), ('sf',7), ('seed',5), ('run-index',401), ('report-bytes',16), ('samples',60), ('window-size',50), ('invalid-sensor',-1)]:
        p.add_argument('--'+flag, type=int, default=default)
    for flag, default in [('distance',10), ('spread',0), ('deadline',5), ('processing-ms',0), ('period',2)]:
        p.add_argument('--'+flag, type=float, default=default)
    p.add_argument('--run', action='store_true')
    p.add_argument('--time-window', action='store_true', help='Use sequence-aligned sampling slots')
    p.add_argument('--max-missing', type=int, default=0, help='Maximum empty aligned slots')
    p.add_argument('--max-sample-age', type=float, default=2, help='Newest sample age limit at service start (s)')
    p.add_argument('--output', type=Path)
    a = p.parse_args()
    if (not 0 <= a.max_missing < a.window_size or (a.max_missing and not a.time_window)
        or not math.isfinite(a.max_sample_age) or a.max_sample_age <= 0):
        p.error('Require max-missing < window-size, positive age, and --time-window for gaps')
    if not (1<=a.devices<=200 and a.payload==22 and 7<=a.sf<=12 and 1<=a.seed<=2**32-1 and 1<=a.run_index<=2**64-1 and 1<=a.report_bytes<=1400 and 2<=a.samples<=1000 and 1<=a.window_size<=1000 and a.devices*a.samples<=20000 and -1<=a.invalid_sensor<=4):
        p.error('Invalid device count, payload, SF, seed or run index')
    if not all(math.isfinite(x) for x in [a.distance,a.spread,a.deadline,a.processing_ms,a.period]) or not (1<=a.distance<=100 and 0<=a.spread<=30 and 0<a.deadline<=60 and 0<=a.processing_ms<=1000 and .1<=a.period<=3600 and a.spread<=a.period):
        p.error('Require distance 1-100 m, spread 0-30 s, deadline (0,60] s, processing 0-1000 ms')
    settings = dict(devices=a.devices,payloadBytes=a.payload,sf=a.sf,distance=a.distance,
                    spread=a.spread,deadline=a.deadline,RngSeed=a.seed,RngRun=a.run_index,
                    edgeProcessingMs=a.processing_ms,reportBytes=a.report_bytes,
                    samplesPerDevice=a.samples,period=a.period,windowSize=a.window_size,invalidSensor=a.invalid_sensor,
                    timeWindow=int(a.time_window),maxMissing=a.max_missing,maxSampleAge=a.max_sample_age)
    if not a.run:
        print('PREVIEW ONLY: no simulation executed; no output created.')
        print(json.dumps(settings, indent=2))
        return 0
    if a.output is None:
        p.error('--run requires --output with a NEW directory')
    binary = ROOT/f'build/scratch/ns{(ROOT/"VERSION").read_text().strip()}-worker-five-sensor-monitoring-default'
    command = [str(binary)] + [f'--{k}={v}' for k,v in settings.items()]
    source = ROOT/'scratch/worker-five-sensor-monitoring.cc'
    sources = [source, ROOT/'scratch/worker-edge-queue.h', ROOT/'scratch/worker-sensor-packet.h']
    for sub in ['model','helper']:
        for ext in ['*.cc','*.h']:
            sources.extend(sorted((ROOT/'src/lorawan'/sub).glob(ext)))
    if not binary.exists() or any(f.stat().st_mtime>binary.stat().st_mtime for f in sources):
        raise ValueError('Build worker-five-sensor-monitoring before running')
    out = (a.output if a.output.is_absolute() else ROOT/a.output).resolve()
    out.mkdir(parents=True,exist_ok=False)
    digest = lambda f: hashlib.sha256(f.read_bytes()).hexdigest()
    metadata = dict(status='running',settings=settings,argv=command,
                    source_sha256={str(f.relative_to(ROOT)):digest(f) for f in sources},
                    binary_sha256=digest(binary),lorawan_libraries_sha256={f.name:digest(f) for f in (ROOT/'build/lib').glob('*lorawan*.*') if f.is_file()},
                    analysis_source_sha256=digest(Path(__file__)),
                    model_assumptions=['Only fully valid five-sensor samples enter the inference window; invalid samples remain visible in monitoring.',
                                       'Processing duration is a supplied hypothesis, not measured inference.',
                                       'Sensor payload is an implemented 22-byte proposed format; deterministic illustrative readings, no real prediction.',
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
    print(f'Completed five-sensor monitoring trial: {out}')
    print(json.dumps(metrics,indent=2))
    print('Decoded readings at gateway (up to three received samples; illustrative synthetic data):')
    for row in [r for r in rows if r['gateway_rx'] is not None][:3]:
        readings = ', '.join(f'{name}={row["received_"+name] if row["received_"+name] is not None else "NA"}'
                             for name in ['temperatureC','humidityPct','coPpm','spo2Pct','heartBpm'])
        print(f'worker={row["worker"]}, sample={row["sequence"]}, validity={row["validity"]}, {readings}')
    return 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,subprocess.CalledProcessError) as error:
        print(f'ERROR: {error}',file=sys.stderr)
        sys.exit(1)
