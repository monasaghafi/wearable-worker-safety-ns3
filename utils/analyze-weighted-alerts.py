#!/usr/bin/env python3
"""Audit and plot the completed weighted-slack experiment without rerunning ns-3."""
import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics as st
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'utils'))
from worker_alert_analysis import read_events
spec=importlib.util.spec_from_file_location('weighted_study', ROOT/'utils/study-weighted-alerts.py')
study=importlib.util.module_from_spec(spec);spec.loader.exec_module(study)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('directory',type=Path)
    a=p.parse_args();out=a.directory.resolve()
    summary=json.loads((out/'summary.json').read_text())
    rows=list(csv.DictReader((out/'trials.csv').open()))
    manifests=list(out.glob('*/*/*/*/run_metadata.json'))
    assert len(manifests)==summary['simulations']==len(rows)
    fingerprints=set()
    libraries=set()
    for path in manifests:
        m=json.loads(path.read_text());assert m['status']=='complete'
        assert hashlib.sha256(path.with_name('run.log').read_bytes()).hexdigest()==m['log_sha256']
        assert m['binary_sha256']==summary['binary_sha256']
        fingerprints.add(json.dumps(m['source_sha256'],sort_keys=True))
        libraries.add(json.dumps(m['lorawan_libraries_sha256'],sort_keys=True))
    assert len(fingerprints)==1, 'Sources differ between trials'
    assert len(libraries)==1, 'LoRaWAN libraries differ between trials'
    diagnostics=[]
    for period in summary['plan']['periods_s']:
        base={int(r['run']):r for r in rows if r['split']=='validation' and int(r['period'])==period and r['method']=='fixed'}
        full={int(r['run']):r for r in rows if r['split']=='validation' and int(r['period'])==period and r['method']=='weighted' and float(r['parameter'])==1}
        differences=[float(full[i]['on_time'])-float(base[i]['on_time']) for i in sorted(base)]
        comparisons=[]
        for i in sorted(base):
            b=out/'validation'/f'p{period}'/f"fixed_{float(base[i]['parameter']):g}"/str(i)
            f=out/'validation'/f'p{period}'/'weighted_1'/str(i)
            baseline={int(r['alert_id']):r for r in csv.DictReader((b/'alerts.csv').open())}
            decisions=[d for e,d in read_events(f/'run.log') if e=='POLICY_DECISION']
            alerts={int(r['alert_id']):r for r in csv.DictReader((f/'alerts.csv').open())}
            for d in decisions:
                aid=int(d['alertId']);r=alerts[aid];ref=baseline[aid]
                comparisons.append(dict(wait=float(d['eligibilityWait']),
                    added_submit=float(r['intentional_wait'])-float(ref['intentional_wait']),
                    baseline_on_time=ref['total_delay']!='' and float(ref['total_delay'])<=5,
                    full_on_time=r['total_delay']!='' and float(r['total_delay'])<=5,
                    infeasible=int(d['deadlineInfeasible'])))
        affected=[x for x in comparisons if x['wait']>1e-8]
        diagnostics.append(dict(period=period,validation_alerts=len(comparisons),
            positive_initial_mac_wait=len(affected),estimated_infeasible=sum(x['infeasible'] for x in comparisons),
            mean_added_submission_seconds_affected=st.mean(x['added_submit'] for x in affected) if affected else 0,
            baseline_ontime_full_not=sum(x['baseline_on_time'] and not x['full_on_time'] for x in comparisons),
            full_ontime_baseline_not=sum(x['full_on_time'] and not x['baseline_on_time'] for x in comparisons),
            full_minus_fixed_pp=st.mean(differences),
            exploratory_95_percent_bootstrap_pp=study.paired_interval(differences)))
    result=dict(manifests_verified=len(manifests),consistent_sources=True,consistent_lorawan_libraries=True,all_log_hashes_verified=True,
                diagnostics=diagnostics,causal_limit='Descriptive comparisons; MAC random histories can diverge. No proven causal collision mechanism.',
                endpoint_limit='Weight zero recovers deadline-only offsets and equals fixed 4.5 in this configured setting; zero paired differences are not universal equivalence.')
    (out/'audit.json').write_text(json.dumps(result,indent=2))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig,ax=plt.subplots(figsize=(8,4.7))
    labels=['Fixed (tuned)','Weighted (selected)','Full MAC wait']
    colors=['#4477aa','#228833','#cc6677']
    for j in range(3):
        values=[summary['validation_summary'][3*i+j]['mean_ontime'] for i in range(2)]
        errors=[summary['validation_summary'][3*i+j]['sd_ontime'] for i in range(2)]
        ax.bar([i+(j-1)*.24 for i in range(2)],values,.23,yerr=errors,label=labels[j],color=colors[j],capsize=3)
    ax.set_xticks([0,1],['Normal traffic every 600 s','Normal traffic every 60 s'])
    ax.set_ylabel('Alerts delivered within 5 s (%)');ax.set_ylim(0,105)
    ax.legend(loc='lower left',frameon=False);ax.spines[['top','right']].set_visible(False)
    ax.set_title('Held-out evaluation: 20 devices, 30 runs per method and load')
    fig.text(.12,.015,'Error bars: sample SD across runs, not confidence intervals. Selected weight = 0.',fontsize=9)
    fig.tight_layout(rect=(0,.04,1,1))
    fig.savefig(out/'validation.png',dpi=180);fig.savefig(out/'validation.svg');plt.close(fig)
    print(json.dumps(result,indent=2))

if __name__=='__main__':main()
