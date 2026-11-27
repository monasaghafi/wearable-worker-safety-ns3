#!/usr/bin/env python3
"""Read-only study audit: deadline sensitivity, loss observations and delay components."""
import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics
from collections import Counter

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('window_study',ROOT/'utils/study-controlled-windows.py')
study=importlib.util.module_from_spec(spec);spec.loader.exec_module(study)
DEADLINES=[0.1,0.5,1,2,3,5]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True,help='New output directory')
    a=p.parse_args()
    checked,missing,_=study.plan(ROOT,401,410)
    if missing:raise ValueError('Complete the 40-trial study first')
    result,loss_rows,hashes={},[],{}
    for w in study.WINDOWS:
        all_rows=[];trial_rows=[];failure_events=Counter()
        for run in range(401,411):
            folder=ROOT/'results'/study.folder_name(w,run)
            _,metrics,rows=study.trial.analyze(folder/'run.log')
            all_rows.extend(rows);trial_rows.append(rows)
            failure_events.update(metrics['phy_failure_events_by_reason'])
            hashes[str(folder/'run.log')]=hashlib.sha256((folder/'run.log').read_bytes()).hexdigest()
            for r in rows:
                if r['server_rx'] is None:
                    loss_rows.append(dict(window=w,run=run,worker=r['worker'],uid=r['uid'],
                                          submitted=r['submitted'],first_tx=r['first_tx'],
                                          failure_observations=r['phy_failures'] or 'NO_RECORDED_REASON'))
        rx=sorted(r['delay_seconds'] for r in all_rows if r['delay_seconds'] is not None)
        loss_groups=Counter(r['phy_failures'] or 'NO_RECORDED_REASON' for r in all_rows if r['server_rx'] is None)
        delivery={}
        for d in DEADLINES:
            fractions=[100*sum(r['delay_seconds'] is not None and r['delay_seconds']<=d for r in rows)/len(rows) for rows in trial_rows]
            delivery[str(d)]=dict(count=sum(t<=d for t in rx),percent=100*sum(t<=d for t in rx)/len(all_rows),sample_sd_pp=statistics.stdev(fractions))
        waits=[r['first_tx']-r['submitted'] for r in all_rows if r['first_tx'] is not None]
        after=[r['server_rx']-r['first_tx'] for r in all_rows if r['server_rx'] is not None]
        result[str(w)]=dict(generated=len(all_rows),received=len(rx),not_received=len(all_rows)-len(rx),
                           lost_packet_groups_by_recorded_reasons=dict(loss_groups),
                           phy_failure_event_counts=dict(failure_events),
                           received_packets_with_failure_observations=sum(r['server_rx'] is not None and bool(r['phy_failures']) for r in all_rows),
                           deadlines=delivery,mean_mac_wait_seconds=statistics.mean(waits),max_mac_wait_seconds=max(waits),
                           mean_post_tx_received_seconds=statistics.mean(after) if after else None,
                           Dq_seconds={f'D{q}':rx[(q*len(all_rows)+99)//100-1] if (q*len(all_rows)+99)//100<=len(rx) else None for q in [50,90,95,99]},
                           curve=[[t,100*(i+1)/len(all_rows)] for i,t in enumerate(rx)])
        assert len(all_rows)==200 and sum(loss_groups.values())==200-len(rx)
    output=a.output.expanduser().resolve();output.mkdir(parents=True,exist_ok=False)
    document=dict(scope='Controlled uplink; equal-distance ring; no background traffic; runs 401-410.',
                  limitations=['Empirical deadline sensitivity, not validated optimality or guarantees.',
                               'Failure traces are observations, not a counterfactual causal proof.',
                               'No radio frequency trace is available in these logs.',
                               'Receive-window, edge processing and return warning are outside this study.'],
                  groups=result,input_log_sha256=hashes,
                  analysis_source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    (output/'audit.json').write_text(json.dumps(document,indent=2))
    with (output/'deadline_sensitivity.csv').open('x',newline='') as stream:
        writer=csv.writer(stream);writer.writerow(['window_s','deadline_s','delivered','generated','delivery_percent','sample_sd_pp'])
        for w,g in result.items():
            for d,m in g['deadlines'].items():writer.writerow([w,d,m['count'],g['generated'],m['percent'],m['sample_sd_pp']])
    with (output/'lost_alerts.csv').open('x',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=loss_rows[0].keys());writer.writeheader();writer.writerows(loss_rows)
    plot(output,result)
    print('Window   Received  Loss observations  Max MAC wait (s)')
    for w,g in result.items():print(w,g['received'],g['lost_packet_groups_by_recorded_reasons'],g['max_mac_wait_seconds'])
    print('\nDeadline(s) | W=0 | W=2 | W=3 | W=4.5 (delivery %)')
    for d in DEADLINES:print(d,[result[str(w)]['deadlines'][str(d)]['percent'] for w in study.WINDOWS])
    print('Output:',output,'\nNo simulations executed. Existing trial files unchanged.')


def plot(output,result):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':11,'axes.spines.top':False,'axes.spines.right':False})
    fig,ax=plt.subplots(figsize=(11,6))
    colors=['#728194','#c77e23','#3866a3','#087f8c']
    for (w,g),color in zip(result.items(),colors):
        curve=g['curve'];xs=[0]+[r[0] for r in curve]+[5];ys=[0]+[r[1] for r in curve]+[100*g['received']/g['generated']]
        ax.step(xs,ys,where='post',label=f'W = {float(w):g} s',color=color,lw=2)
    ax.set(xlim=(0,5),ylim=(0,102),xlabel='Time since alert generation (s)',ylabel='All generated alerts received by time t (%)',title='Deadline sensitivity: 10 trials per transmission window')
    ax.legend();ax.grid(alpha=.15)
    fig.text(.5,.02,'20 alerts/trial; equal-distance ring; fixed SF7; no background traffic. Empirical proportions, not guarantees.',ha='center',fontsize=10)
    fig.tight_layout(rect=(0,.06,1,1))
    for ext in ['png','svg']:fig.savefig(output/f'delivery_curves.{ext}',dpi=220)
    plt.close(fig)
    fig,ax=plt.subplots(figsize=(11,4.7))
    matrix=np.array([[g['deadlines'][str(d)]['percent'] for d in DEADLINES] for g in result.values()])
    image=ax.imshow(matrix,vmin=0,vmax=100,cmap='Blues',aspect='auto')
    for i in range(4):
        for j in range(len(DEADLINES)):ax.text(j,i,f'{matrix[i,j]:g}%',ha='center',va='center',color='white' if matrix[i,j]>55 else '#17324d')
    ax.set(xticks=range(len(DEADLINES)),xticklabels=[str(d) for d in DEADLINES],yticks=range(4),yticklabels=['0','2','3','4.5'],xlabel='Evaluation deadline (s)',ylabel='Transmission window W (s)',title='Which tested window delivers more alerts by each deadline?')
    fig.colorbar(image,ax=ax,label='Generated alerts received (%)')
    fig.text(.5,.02,'Each cell: received by deadline / 200 generated. The largest observed cell is not a proven optimum.',ha='center',fontsize=10)
    fig.tight_layout(rect=(0,.07,1,1))
    for ext in ['png','svg']:fig.savefig(output/f'deadline_matrix.{ext}',dpi=220)
    plt.close(fig)


if __name__=='__main__':main()
