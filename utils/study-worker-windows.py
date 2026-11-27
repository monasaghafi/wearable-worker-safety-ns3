#!/usr/bin/env python3
"""Window selection, held-out confirmation, and controlled scenario sensitivity.

Preserves simulator and historical results. Fractional windows remain floats.
No claim of universal optimality or independent packet observations is made.
"""
import csv, hashlib, importlib.util, json, math, statistics as st, subprocess, time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'results/window_study_20261027'
BIN=ROOT/'build/scratch/ns3.48-industrial-worker-safety-default'
spec=importlib.util.spec_from_file_location('legacy',ROOT/'utils/analyze-worker-alerts.py')
legacy=importlib.util.module_from_spec(spec);spec.loader.exec_module(legacy)
WINDOWS=[0,.1,.25,.5,.75,1,1.25,1.5,2,2.5,3,3.5,4,4.5,5,6,7.5,10,15,20,30]
METRICS=['pdr','ddr1','ddr5','ddr10']
SCENARIOS={
 'baseline':dict(nDevices=20,nEmergencyWorkers=20,appPeriod=600,radius=500,realisticChannel=False),
 'background50':dict(nDevices=50,nEmergencyWorkers=20,appPeriod=600,radius=500,realisticChannel=False),
 'background100':dict(nDevices=100,nEmergencyWorkers=20,appPeriod=600,radius=500,realisticChannel=False),
 'alerts50':dict(nDevices=50,nEmergencyWorkers=50,appPeriod=600,radius=500,realisticChannel=False),
 'alerts100':dict(nDevices=100,nEmergencyWorkers=100,appPeriod=600,radius=500,realisticChannel=False),
 'traffic60':dict(nDevices=20,nEmergencyWorkers=20,appPeriod=60,radius=500,realisticChannel=False),
 'channel_realistic':dict(nDevices=20,nEmergencyWorkers=20,appPeriod=600,radius=500,realisticChannel=True),
 'radius1000':dict(nDevices=20,nEmergencyWorkers=20,appPeriod=600,radius=1000,realisticChannel=False),
}
OUT.mkdir(exist_ok=True,parents=True)

def csvout(name,rows):
 with (OUT/name).open('w',newline='') as f:
  w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

def analyze_trial(path):
    events = legacy.read_events(path)
    config = next(d for e, d in events if e == 'RUN_CONFIG')
    groups = {}
    for event, data in events:
        if data.get('messageType') == 'EMERGENCY':
            groups.setdefault(int(data['alertId']), []).append((event, data))
    expected = min(int(config['nDevices']), int(config['nEmergencyWorkers']))
    assert len(groups) == expected, (path, 'missing or extra alert identities')
    details = []
    for alert_id, records in sorted(groups.items()):
        def times(event):
            return [float(d['time']) for e, d in records if e == event]
        generated = times('ALERT_GENERATED')
        submits = times('ALERT_SUBMIT')
        tx = times('MAC_TX')
        received = times('SERVER_RX')
        assert len(generated) == len(submits) == 1, (path, alert_id, 'generation/submission')
        assert len({d['uid'] for e, d in records}) == 1, (path, alert_id, 'UID continuity')
        g, a = generated[0], submits[0]
        assert abs(g - 1200) < 1e-8 and g <= a
        assert all(g - 1e-8 <= float(d['generatedTime']) <= g + 1e-8 for e, d in records)
        assert all(abs(float(d['submitTime']) - a) < 1e-8 for e, d in records)
        assert all(a <= t + 1e-8 for t in tx)
        if received:
            assert tx and min(tx) <= min(received)
            assert all(int(d['size']) > 0 for e, d in records if e == 'SERVER_RX')
        waits = [d for e, d in records if e == 'TX_WAIT']
        for d in waits:
            assert abs(float(d['baseWait']) - max(float(d['dutyWait']), float(d['classWait']))) < 2e-8
        detail = {
            'spread': float(config['emergencySpread']), 'run': int(config['run']),
            'alert_id': alert_id, 'worker': int(records[0][1]['worker']),
            'generated_time': g, 'submit_time': a,
            'first_mac_tx': min(tx) if tx else '',
            'server_rx': min(received) if received else '',
            'intentional_wait': a - g,
            'device_wait': min(tx) - a if tx else '',
            'post_tx_delay': min(received) - min(tx) if received else '',
            'total_delay': min(received) - g if received else '',
            'wait_events': len(waits),
            'duty_constraint_events': sum(float(d['dutyWait']) > 1e-9 for d in waits),
            'class_constraint_events': sum(float(d['classWait']) > 1e-9 for d in waits),
            'phy_failures': '|'.join(sorted({d['reason'] for e, d in records if e == 'PHY_FAILURE'})),
            'outcome': 'received' if received else ('no_server_receipt' if tx else 'not_transmitted'),
        }
        details.append(detail)
    rx = [r['total_delay'] for r in details if r['outcome'] == 'received']
    n = len(details)
    result = {'spread': float(config['emergencySpread']), 'run': int(config['run']),
              'generated': n, 'transmitted': sum(r['first_mac_tx'] != '' for r in details),
              'received': len(rx), 'pdr': 100 * len(rx) / n if n else 0,
              'mean_delay_received': st.mean(rx) if rx else '',
              **{f'ddr{d}': 100 * sum(t <= d for t in rx) / n if n else 0 for d in (1, 5, 10)}}
    return result, details


def trial(stage,scenario,w,seed,run):
 cfg=SCENARIOS[scenario]
 path=OUT/'runs'/stage/scenario/f'w{w:g}_seed{seed}_run{run}.log'
 path.parent.mkdir(exist_ok=True,parents=True)
 cmd=[str(BIN),*[f'--{k}={str(v).lower()}' for k,v in cfg.items()], '--simulationTime=1800',f'--emergencySpread={w:g}',f'--RngSeed={seed}',f'--RngRun={run}','--print=false']
 if not path.exists():
  partial=path.with_suffix('.partial')
  with partial.open('x') as f:subprocess.run(cmd,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,check=True,timeout=120)
  partial.rename(path)
 events=legacy.read_events(path)
 config=next(d for e,d in events if e=='RUN_CONFIG')
 assert float(config['emergencySpread'])==w and int(config['seed'])==seed and int(config['run'])==run
 for k,v in cfg.items():assert float(config[k])==float(v),(k,config[k],v)
 result,details=analyze_trial(path)
 result.update(stage=stage,scenario=scenario,spread=w,seed=seed,**cfg)
 for metric,d in [('ddr1',1),('ddr5',5),('ddr10',10)]:
  assert result[metric]<=result['pdr']+1e-9
 assert len(details)==cfg['nEmergencyWorkers']
 waits=[a for a in details if float(a['device_wait'] or 0)>1e-9]
 result.update(device_wait_alerts=len(waits),duty_wait_alerts=sum(a['duty_constraint_events']>0 for a in details),class_wait_alerts=sum(a['class_constraint_events']>0 for a in details),interference=sum('INTERFERENCE' in a['phy_failures'] for a in details),no_receivers=sum('NO_MORE_RECEIVERS' in a['phy_failures'] for a in details))
 received=[float(a['total_delay']) for a in details if a['outcome']=='received']
 for a in details:
  if a['outcome']=='received':assert abs(a['total_delay']-sum(a[k] for k in ['intentional_wait','device_wait','post_tx_delay']))<1e-8
 # Fraction of all generated alerts arriving by each point: unconditional CDF.
 cdf={f'by_{t:g}':100*sum(v<=t for v in received)/len(details) for t in [0.1,.25,.5,1,2,3,4,5,7.5,10,15,20,30,40]}
 result.update(cdf)
 record=dict(stage=stage,scenario=scenario,spread=w,seed=seed,run=run,argv=cmd,log=str(path.relative_to(OUT)),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
 return result,record

def execute(jobs):
 rows=[];commands=[];started=time.monotonic()
 with ThreadPoolExecutor(max_workers=4) as pool:
  futures=[pool.submit(trial,*job) for job in jobs]
  for i,f in enumerate(as_completed(futures),1):
   r,c=f.result();rows.append(r);commands.append(c)
   if i%100==0 or i==len(jobs):print(f'{jobs[0][0]}: {i}/{len(jobs)}, {time.monotonic()-started:.1f}s',flush=True)
 return sorted(rows,key=lambda r:(r['scenario'],r['spread'],r['run'])),commands

def summarize(rows):
 out=[]
 for scenario in sorted({r['scenario'] for r in rows}):
  for w in sorted({r['spread'] for r in rows if r['scenario']==scenario}):
   aa=[r for r in rows if r['scenario']==scenario and r['spread']==w]
   for metric in METRICS:
    vals=[r[metric] for r in aa];n=len(vals);mean=st.mean(vals);sd=st.stdev(vals)
    critical={20:2.093024054408263,30:2.045229642132703}[n];half=critical*sd/math.sqrt(n)
    out.append(dict(stage=aa[0]['stage'],scenario=scenario,spread=w,metric=metric,n=n,mean=mean,sd=sd,ci_low=mean-half,ci_high=mean+half))
 return out

# Lock the plan before any discovery/holdout outcome is inspected.
plan=dict(discovery=dict(windows=WINDOWS,seed=2,runs=list(range(101,121))),selection='maximize discovery mean DDR for deadlines 1,5,10; exact ties choose smaller window',confirmation=dict(seed=3,runs=list(range(1001,1031)),windows='union of locked selections and original 0,1,2,5,10,30'),sensitivity=dict(seed=4,runs=list(range(2001,2021)),scenarios=SCENARIOS,windows='same locked union as confirmation'),ablation='remove application jitter (W=0), retaining all MAC constraints; compare with locked W for each deadline',ci='unbounded two-sided t intervals over run-level ratios; no independent packet assumption; pointwise, no multiplicity correction',scope='one-factor scenario contrasts except alerts50/100 jointly change total devices and alerts; one gateway; fixed radius unless specified; no implemented adaptive policy')
planpath=OUT/'design.json'
if planpath.exists():assert json.loads(planpath.read_text())==plan
else:planpath.write_text(json.dumps(plan,indent=2))
# Regression check of reused analyzer; no radio or timing behavior is changed.
for w in [0,1,2,5,10,30]:
 for run in range(1,11):
  r,_=legacy.analyze(ROOT/f'results/timing_analysis_20261026/runs/spread_{w}_run_{run}.log')
  old=next(v for v in csv.DictReader((ROOT/'results/spread_results.csv').open()) if int(v['spread'])==w and int(v['run'])==run)
  for m in METRICS:assert abs(r[m]-float(old[m]))<1e-6
smoke_result,smoke_record=trial('smoke','baseline',0.5,2,101)
assert smoke_result['spread']==0.5
discovery,cmds=execute([('discovery','baseline',w,2,r) for w in WINDOWS for r in range(101,121)])
ds=summarize(discovery);csvout('discovery_runs.csv',discovery);csvout('discovery_summary.csv',ds)
selected={m:min([r for r in ds if r['metric']==m],key=lambda r:(-r['mean'],r['spread']))['spread'] for m in METRICS if m!='pdr'}
lock=dict(selected=selected,selection_source='discovery only',tie_rule='smaller W',seed=2)
locked=OUT/'locked_selection.json'
if locked.exists():assert json.loads(locked.read_text())==lock
else:locked.write_text(json.dumps(lock,indent=2))
print('LOCKED',selected,flush=True)
windows=sorted(set([0,1,2,5,10,30]+list(selected.values())))
confirm,cc=execute([('confirmation','baseline',w,3,r) for w in windows for r in range(1001,1031)]);cmds+=cc
csvout('confirmation_runs.csv',confirm);csvout('confirmation_summary.csv',summarize(confirm))
sensitivity,cc=execute([('sensitivity',s,w,4,r) for s in SCENARIOS for w in windows for r in range(2001,2021)]);cmds+=cc
csvout('sensitivity_runs.csv',sensitivity);csvout('sensitivity_summary.csv',summarize(sensitivity))
# Single-component jitter ablation: compare all equally indexed runs without implying equal RNG draw streams.
ablation=[]
for stage,rr in [('confirmation',confirm),('sensitivity',sensitivity)]:
 for scenario in sorted({r['scenario'] for r in rr}):
  for metric,w in selected.items():
   full={r['run']:r[metric] for r in rr if r['scenario']==scenario and r['spread']==w}
   removed={r['run']:r[metric] for r in rr if r['scenario']==scenario and r['spread']==0}
   delta=[full[k]-removed[k] for k in sorted(full)];n=len(delta);mean=st.mean(delta);half={20:2.093024054408263,30:2.045229642132703}[n]*st.stdev(delta)/math.sqrt(n)
   ablation.append(dict(stage=stage,scenario=scenario,metric=metric,selected_window=w,n=n,full_mean=st.mean(full.values()),no_jitter_mean=st.mean(removed.values()),difference_pp=mean,ci_low_pp=mean-half,ci_high_pp=mean+half))
csvout('jitter_ablation.csv',ablation)
allrows=discovery+confirm+sensitivity
manifest=dict(fractional_smoke=smoke_record,total_new_runs=len(allrows),total_alerts=sum(r['generated'] for r in allrows),selected=selected,confirmation_windows=windows,old_regressions_passed=60,fractional_windows_preserved=True,source_sha256={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in [ROOT/'scratch/industrial-worker-safety.cc',ROOT/'scratch/worker-alert-tag.h',ROOT/'src/lorawan/model/end-device-lorawan-mac.cc',Path(__file__)]},binary_sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(),commands=cmds)
(OUT/'manifest.json').write_text(json.dumps(manifest,indent=2))
print('COMPLETE',len(allrows),'runs',manifest['total_alerts'],'alerts',flush=True)
