#!/usr/bin/env python3
"""Resume a fixed window study. Preview only unless --run is explicitly supplied."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = [0.0, 2.0, 3.0, 4.5]
spec = importlib.util.spec_from_file_location('controlled_trial', ROOT/'utils/run-controlled-uplink.py')
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)


def expected_settings(window, run):
    return dict(devices=20,payloadBytes=10,sf=7,distance=10,spread=window,
                deadline=5,RngSeed=5,RngRun=run)


def folder_name(window, run):
    return f'controlled_n20_w{format(window,"g").replace(".","p")}_{run}'


def fingerprint(meta):
    return {k:meta[k] for k in ['source_sha256','binary_sha256','lorawan_libraries_sha256']}


def check_trial(folder, settings):
    """Reject failed, changed or incompatible directories instead of skipping them."""
    meta=json.loads((folder/'run_metadata.json').read_text())
    if meta['status']!='complete' or meta['settings']!=settings:
        raise ValueError(f'Incomplete or incompatible trial: {folder}')
    digest=hashlib.sha256((folder/'run.log').read_bytes()).hexdigest()
    if digest!=meta['log_sha256']:
        raise ValueError(f'Raw log changed: {folder}')
    config,metrics,_=trial.analyze(folder/'run.log')
    trial.verify_config(config,settings)
    if json.loads((folder/'metrics.json').read_text())!=metrics:
        raise ValueError(f'Stored metrics differ from raw log: {folder}')
    return metrics,fingerprint(meta)


def plan(root, first, last):
    existing,missing,reference=[],[],None
    for w in WINDOWS:
        for run in range(first,last+1):
            folder=root/'results'/folder_name(w,run)
            settings=expected_settings(w,run)
            if folder.exists():
                metrics,version=check_trial(folder,settings)
                if reference is not None and version!=reference:
                    raise ValueError(f'Different code/build among existing trials: {folder}')
                reference=version
                existing.append((w,run,metrics))
            else:
                missing.append((w,run,folder))
    return existing,missing,reference


def check_current_build(reference):
    version=(ROOT/'VERSION').read_text().strip()
    binary=ROOT/f'build/scratch/ns{version}-worker-controlled-uplink-default'
    if not binary.exists():
        raise ValueError('Build worker-controlled-uplink first')
    if reference is None:
        return
    if hashlib.sha256(binary.read_bytes()).hexdigest()!=reference['binary_sha256']:
        raise ValueError('Current binary differs from existing trials; do not mix builds')
    for name,digest in reference['source_sha256'].items():
        source=ROOT/name
        if hashlib.sha256(source.read_bytes()).hexdigest()!=digest:
            raise ValueError('Current source differs from existing trials: '+name)
        if source.stat().st_mtime>binary.stat().st_mtime:
            raise ValueError('Source newer than binary; rebuild before execution')
    libraries={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'build/lib').glob('*lorawan*.*') if p.is_file()}
    if libraries!=reference['lorawan_libraries_sha256']:
        raise ValueError('Current LoRaWAN libraries differ from existing trials')


def print_summary(rows):
    print('\nCOMPLETE STUDY - 20 devices, one alert each, equal-distance ring, no background traffic')
    print('Window_s  Trials  Received/Generated  OnTime5s_pct  SampleSD_pp  Min_pct  Max_pct')
    for w in WINDOWS:
        group=[m for window,_,m in rows if window==w]
        values=[m['deadline_delivery_percent'] for m in group]
        n=sum(m['generated'] for m in group)
        received=sum(m['received'] for m in group)
        sd=statistics.stdev(values) if len(values)>1 else 0
        print(f'{w:8g}  {len(group):6d}  {received:8d}/{n:<9d}  {statistics.mean(values):12.2f}  {sd:11.2f}  {min(values):7.1f}  {max(values):7.1f}')
    print('Sample SD describes run-to-run variation, not a confidence interval.')
    print('Exploratory parameter comparison; best observed setting is not a proven optimum.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--first',type=int,default=401)
    p.add_argument('--last',type=int,default=410)
    p.add_argument('--run',action='store_true',help='Execute missing trials sequentially')
    p.add_argument('--summary',action='store_true',help='Read-only summary; requires a complete study')
    a=p.parse_args()
    if not 1<=a.first<=a.last<=2**64-1:
        p.error('Require valid first <= last run indices')
    if a.run and a.summary:
        p.error('--run and --summary are mutually exclusive')
    rows,missing,reference=plan(ROOT,a.first,a.last)
    print(f'Checked complete trials: {len(rows)}; missing: {len(missing)}; total: {len(WINDOWS)*(a.last-a.first+1)}',flush=True)
    if not a.run:
        if a.summary:
            if missing:
                raise ValueError('Study incomplete; finish missing trials before summary')
            print_summary(rows)
        else:
            for w in WINDOWS:
                runs=[str(r) for window,r,_ in missing if window==w]
                print(f'Window {w:g} s: missing run indices '+(', '.join(runs) if runs else 'none'))
            print('PREVIEW ONLY: no simulation executed; no files created or changed.')
        return 0
    # All existing directories are checked before ANY new simulation starts.
    check_current_build(reference)
    for i,(w,run,folder) in enumerate(missing,1):
        check_current_build(reference)
        print(f'[{i}/{len(missing)}] window={w:g} s, run={run}',flush=True)
        command=[sys.executable,str(ROOT/'utils/run-controlled-uplink.py'),'--devices','20',
                 '--spread',str(w),'--seed','5','--run-index',str(run),'--run','--output',str(folder)]
        subprocess.run(command,cwd=ROOT,check=True)
        _,current=check_trial(folder,expected_settings(w,run))
        if reference is not None and current!=reference:
            raise ValueError('Build changed during study; stopping')
        reference=current
    rows,missing,_=plan(ROOT,a.first,a.last)
    if missing:
        raise ValueError('Study incomplete after execution')
    print_summary(rows)
    return 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,subprocess.CalledProcessError) as error:
        print(f'ERROR: {error}',file=sys.stderr)
        sys.exit(1)
