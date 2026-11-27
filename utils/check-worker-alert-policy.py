#!/usr/bin/env python3
"""Validate scheduling components against legacy trials and fresh integration trials.

This is an implementation check, not a claim of a tuned or superior protocol.
All eight component combinations are exercised; historic logs are never edited.
"""
import argparse
import csv
import hashlib
import itertools
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import statistics as st
import subprocess

from worker_alert_analysis import analyze_trial, read_events

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--output',type=Path,default=ROOT/'results/deadline_policy_20261027')
OUT=parser.parse_args().output.resolve()
OUT.mkdir(parents=True,exist_ok=True)
BIN=ROOT/'build/scratch/ns3.48-industrial-worker-safety-default'
METRICS=['pdr','ddr1','ddr5','ddr10']
SOURCES=['scratch/industrial-worker-safety.cc','scratch/worker-alert-policy.h',
         'scratch/worker-alert-tag.h','src/lorawan/model/end-device-lorawan-mac.cc',
         'src/lorawan/model/end-device-lorawan-mac.h','src/lorawan/test/lorawan-test-suite.cc',
         'utils/worker_alert_analysis.py','utils/check-worker-alert-policy.py',
         'utils/tests/worker-alert-policy-test.cc']
fingerprint={p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in SOURCES}
fingerprint['binary']=hashlib.sha256(BIN.read_bytes()).hexdigest()
fingerprint_path=OUT/'integration_fingerprint.json'
if fingerprint_path.exists():
    assert json.loads(fingerprint_path.read_text())==fingerprint, 'Build/source changed: use a fresh validation output directory'
else:
    fingerprint_path.write_text(json.dumps(fingerprint,indent=2))


def simulate(name,seed,run,window,period=600,flags=None,deadline=5,reserve=.5):
    path=OUT/'runs'/name/f'seed{seed}_run{run}_w{window:g}.log'
    path.parent.mkdir(parents=True,exist_ok=True)
    args=[str(BIN),'--nDevices=20','--nEmergencyWorkers=20','--radius=500',
          '--simulationTime=1800',f'--appPeriod={period}','--realisticChannel=false',
          f'--emergencySpread={window}',f'--RngSeed={seed}',f'--RngRun={run}','--print=false']
    if flags is not None:
        args+=['--alertPolicy=slack',f'--emergencyDeadline={deadline}',f'--deliveryReserve={reserve}',
               *[f'--{k}={str(v).lower()}' for k,v in zip(['deadlineAware','eligibilityAware','jitterEnabled'],flags)]]
    if not path.exists():
        partial=path.with_suffix('.partial')
        with partial.open('x') as f:
            subprocess.run(args,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,check=True,timeout=120)
        partial.rename(path)
    metrics,alerts=analyze_trial(path)
    events=read_events(path)
    config=next(d for e,d in events if e=='RUN_CONFIG')
    assert int(config['seed'])==seed and int(config['run'])==run
    assert float(config['emergencySpread'])==window and int(config['appPeriod'])==period
    assert config['alertPolicy']==('legacy' if flags is None else 'slack')
    decisions=[d for e,d in events if e=='POLICY_DECISION']
    assert len(decisions)==(0 if flags is None else 20)
    if flags is not None:
        for d in decisions:
            earliest=float(d['earliest']);span=float(d['spreadWindow']);offset=float(d['offset'])
            assert 0<=span<=window+1e-8 and earliest-1e-8<=offset<=earliest+span+1e-8
            if not flags[1]:assert earliest==0 and float(d['eligibilityWait'])==0
            if not flags[2]:assert span==0
            if flags[0] and not int(d['deadlineInfeasible']):assert offset+reserve<=deadline+1e-8
            a=next(a for a in alerts if a['alert_id']==int(d['alertId']))
            assert abs(a['intentional_wait']-offset)<2e-8
    assert all(abs(a['total_delay']-sum(a[k] for k in ['intentional_wait','device_wait','post_tx_delay']))<1e-8 for a in alerts if a['outcome']=='received')
    metrics.update(variant=name,seed=seed,period=period,
                   delayed_in_mac=sum(a['device_wait']!='' and a['device_wait']>1e-8 for a in alerts),
                   predicted_infeasible=sum(int(d['deadlineInfeasible']) for d in decisions))
    record=dict(variant=name,seed=seed,run=run,window=window,argv=args,log=str(path.relative_to(OUT)),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    return metrics,alerts,events,record


def compare(a,b):
    for m in METRICS:assert abs(a[m]-float(b[m]))<1e-8,(m,a,b)
    old=b.get('mean_delay_received',b.get('mean_delay'))
    if a['mean_delay_received']=='':assert old=='' or float(old)==-1
    else:assert abs(a['mean_delay_received']-float(old))<1e-6


jobs=[]
for w in [0,1,2,5,10,30]:
    for r in range(1,11):jobs.append(('legacy_regression',1,r,w,600,None))
for period in [600,60]:
    for r in range(301,311):
        for flags in itertools.product([False,True],repeat=3):
            name=f'period{period}_D{int(flags[0])}E{int(flags[1])}J{int(flags[2])}'
            jobs.append((name,5,r,10,period,flags))
        for w in [0,4.5,10]:jobs.append((f'period{period}_legacy',5,r,w,period,None))
jobs.append(('infeasible_probe',1,4,0,600,(True,True,True),1,0))
results=[];commands=[];records={}
with ThreadPoolExecutor(max_workers=4) as pool:
    pending={pool.submit(simulate,*j):j for j in jobs}
    for i,f in enumerate(as_completed(pending),1):
        metrics,alerts,events,cmd=f.result();results.append(metrics);commands.append(cmd)
        records[cmd['variant'],cmd['seed'],cmd['run'],cmd['window']]=(metrics,alerts,events)
        if i%50==0 or i==len(jobs):print(f'Validated {i}/{len(jobs)} integration runs',flush=True)
old={(float(r['spread']),int(r['run'])):r for r in csv.DictReader((ROOT/'results/spread_results.csv').open())}
for w in [0,1,2,5,10,30]:
    for run in range(1,11):compare(records['legacy_regression',1,run,w][0],old[w,run])
# Disabled scheduling components must recover existing scheduling semantics.
for period in [600,60]:
    for run in range(301,311):
        for variant,w in [(f'period{period}_D0E0J1',10),(f'period{period}_D0E0J0',0),(f'period{period}_D1E0J1',4.5)]:
            a=records[variant,5,run,10]
            b=records[f'period{period}_legacy',5,run,w]
            compare(a[0],b[0])
            for aa,bb in zip(a[1],b[1]):
                assert abs(aa['intentional_wait']-bb['intentional_wait'])<2e-8
                if aa['first_mac_tx']!='' and bb['first_mac_tx']!='':assert abs(aa['first_mac_tx']-bb['first_mac_tx'])<1e-6
probe=records['infeasible_probe',1,4,0]
worker=next(d for e,d in probe[2] if e=='POLICY_DECISION' and d['worker']=='10')
assert int(worker['deadlineInfeasible'])==1
assert abs(float(worker['offset'])-5.122685458)<1e-8
assert probe[0]['generated']==probe[0]['transmitted']==20
# Quiet prediction is recorded separately and must not inflate actual MAC wait events.
assert not any(e=='TX_WAIT' and d.get('worker')=='10' and float(d['time'])==1200 for e,d in probe[2])
results.sort(key=lambda r:(r['variant'],r['spread'],r['run']))
with (OUT/'integration_metrics.csv').open('w',newline='') as f:
    writer=csv.DictWriter(f,list(results[0]));writer.writeheader();writer.writerows(results)
summary=[]
for name in sorted({r['variant'] for r in results if '_D' in r['variant']}):
    aa=[r for r in results if r['variant']==name]
    summary.append(dict(variant=name,n=len(aa),**{m:st.mean(r[m] for r in aa) for m in METRICS}))
with (OUT/'component_smoke_means.csv').open('w',newline='') as f:
    writer=csv.DictWriter(f,list(summary[0]));writer.writeheader();writer.writerows(summary)
verification=dict(integration_runs=len(results),generated_alerts=sum(r['generated'] for r in results),
                  historical_regressions_passed=60,component_recovery_checks=60,
                  all_eight_component_combinations_exercised=True,
                  deadline_bounds_and_delay_decomposition_passed=True,
                  infeasible_alerts_retained=True,quiet_queries_not_counted_as_blocked_sends=True,
                  scope='implementation checks only, not parameter optimization or proof of superiority',
                  commands=commands)
(OUT/'integration_verification.json').write_text(json.dumps(verification,indent=2))
print(json.dumps({k:v for k,v in verification.items() if k!='commands'},indent=2))
