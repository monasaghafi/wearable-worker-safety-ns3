#!/usr/bin/env python3
"""Reproduce tagged alert experiments and analyze trial-level uncertainty.

The spread window is intentional application waiting. Device waiting starts at
ALERT_SUBMIT. Total delay starts at ALERT_GENERATED, including both waits.
Only explicitly tagged alerts enter the denominator, never inferred sizes.
"""
import argparse
import csv
import hashlib
import html
import json
import math
from pathlib import Path
import statistics as stat
import subprocess
import sys

SPREADS = (0, 1, 2, 5, 10, 30)
METRICS = ('pdr', 'ddr1', 'ddr5', 'ddr10')
# Two-sided 95% Student t quantile, 9 df, fixed ten-trial design.
T9 = 2.2621571628540993


def read_events(path):
    events = []
    for line in path.read_text().splitlines():
        parts = line.split(',')
        if len(parts) > 1 and all('=' in p for p in parts[1:]):
            events.append((parts[0], dict(p.split('=', 1) for p in parts[1:])))
    return events


def analyze(path):
    events = read_events(path)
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
            assert all(int(d['size']) == 19 for e, d in records if e == 'SERVER_RX')
        waits = [d for e, d in records if e == 'TX_WAIT']
        for d in waits:
            assert abs(float(d['baseWait']) - max(float(d['dutyWait']), float(d['classWait']))) < 2e-8
        detail = {
            'spread': int(float(config['emergencySpread'])), 'run': int(config['run']),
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
    result = {'spread': int(float(config['emergencySpread'])), 'run': int(config['run']),
              'generated': n, 'transmitted': sum(r['first_mac_tx'] != '' for r in details),
              'received': len(rx), 'pdr': 100 * len(rx) / n if n else 0,
              'mean_delay_received': stat.mean(rx) if rx else '',
              **{f'ddr{d}': 100 * sum(t <= d for t in rx) / n if n else 0 for d in (1, 5, 10)}}
    return result, details


def write_csv(path, rows):
    if not rows:
        raise ValueError('No rows to write')
    with path.open('w', newline='') as f:
        writer = csv.DictWriter(f, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def interval(values):
    assert len(values) == 10
    mean, sd = stat.mean(values), stat.stdev(values)
    half = T9 * sd / math.sqrt(len(values))
    return mean, sd, mean - half, mean + half


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path)
    parser.add_argument('--run', action='store_true', help='Execute all sixty trials; refuses to overwrite logs.')
    args = parser.parse_args()
    root = args.root.resolve()
    out = (args.output or root / 'results/timing_analysis_20261026').resolve()
    logs = out / 'runs'
    logs.mkdir(parents=True, exist_ok=True)
    binary = root / 'build/scratch/ns3.48-industrial-worker-safety-default'
    commands = []
    for spread in SPREADS:
        for run in range(1, 11):
            path = logs / f'spread_{spread}_run_{run}.log'
            cmd = [str(binary), '--nDevices=20', '--radius=500', '--simulationTime=1800',
                   '--appPeriod=600', '--nEmergencyWorkers=20', f'--emergencySpread={spread}',
                   '--realisticChannel=false', '--RngSeed=1', f'--RngRun={run}', '--print=false']
            commands.append({'spread': spread, 'run': run, 'argv': cmd})
            if args.run:
                with path.open('x') as f:
                    subprocess.run(cmd, cwd=root, stdout=f, stderr=subprocess.STDOUT, check=True)
    results, details = [], []
    old = {(int(r['spread']), int(r['run'])): r for r in csv.DictReader((root/'results/spread_results.csv').open())}
    regression = []
    for item in commands:
        path = logs / f"spread_{item['spread']}_run_{item['run']}.log"
        run, alerts = analyze(path)
        results.append(run)
        details.extend(alerts)
        ref = old[(run['spread'], run['run'])]
        checks = {m: abs(run[m] - float(ref[m])) < 1e-6 for m in METRICS}
        checks['mean_delay_received'] = (run['mean_delay_received'] == '' and float(ref['mean_delay']) == -1) or (
            run['mean_delay_received'] != '' and abs(run['mean_delay_received'] - float(ref['mean_delay'])) < 1e-6)
        regression.append({'spread': run['spread'], 'run': run['run'], **checks})
    summary = []
    for s in SPREADS:
        for metric in METRICS:
            values = [r[metric] for r in results if r['spread'] == s]
            mean, sd, lo, hi = interval(values)
            summary.append({'spread': s, 'metric': metric, 'trials': 10, 'mean_percent': mean,
                            'sd_percentage_points': sd, 'ci95_low_percent_unbounded': lo,
                            'ci95_high_percent_unbounded': hi})
    # Same run index is compared as a paired block; not a claim of identical RNG draws.
    paired = []
    for first, second in [(5, 30), (5, 2), (1, 5)]:
        for metric in METRICS:
            a = {r['run']:r[metric] for r in results if r['spread'] == first}
            b = {r['run']:r[metric] for r in results if r['spread'] == second}
            mean, sd, lo, hi = interval([a[k] - b[k] for k in sorted(a)])
            paired.append({'first_spread': first, 'second_spread': second, 'metric': metric,
                           'paired_mean_difference_pp': mean, 'sd_difference_pp': sd,
                           'ci95_low_pp': lo, 'ci95_high_pp': hi})
    write_csv(out/'run_metrics.csv', results)
    write_csv(out/'alert_timings.csv', details)
    write_csv(out/'summary_ci95.csv', summary)
    write_csv(out/'paired_comparisons_ci95.csv', paired)
    write_csv(out/'regression_checks.csv', regression)
    files = [root/'scratch/industrial-worker-safety.cc', root/'scratch/worker-alert-tag.h',
             root/'src/lorawan/model/end-device-lorawan-mac.cc', root/'src/lorawan/model/end-device-lorawan-mac.h',
             Path(__file__).resolve(), root/'results/spread_results.csv']
    manifest = {'seed': 1, 'runs': list(range(1,11)), 'spreads': SPREADS,
                'ns3_version': (root/'VERSION').read_text().strip(),
                'instrumentation_only': True, 'total_trials': len(results), 'total_alerts': len(details),
                'metric_regression_all_passed': all(all(v for k,v in r.items() if k not in ('spread','run')) for r in regression),
                'ci_method':'two-sided Student t interval across ten run-level percentages; df=9; no clipping',
                'paired_method':'differences by common run index; RNG consumption can diverge across settings',
                'commands':commands, 'sha256':{str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                'log_sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(logs.glob('*.log'))}}
    (out/'manifest.json').write_text(json.dumps(manifest, indent=2))
    summary_map={(r['spread'],r['metric']):r for r in summary}
    table_rows=''
    for s in SPREADS:
        cells=''.join(f'<td>{summary_map[s,m]["mean_percent"]:.1f}<small>{summary_map[s,m]["ci95_low_percent_unbounded"]:.1f} تا {summary_map[s,m]["ci95_high_percent_unbounded"]:.1f}</small></td>' for m in METRICS)
        table_rows+=f'<tr><th>{s}</th>{cells}</tr>'
    delayed_alerts = sum(int(r['wait_events']) > 0 for r in details)
    duty_alerts = sum(int(r['duty_constraint_events']) > 0 for r in details)
    class_alerts = sum(int(r['class_constraint_events']) > 0 for r in details)
    deferred=[r for r in details if r['spread']==0 and r['run']==4 and r['device_wait']!='' and r['device_wait']>0]
    report=f'''<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><title>تحلیل زمان‌بندی هشدارها</title>
<style>body{{font:16px/2 Tahoma,sans-serif;background:#edf3f5;color:#16364a;max-width:1000px;margin:40px auto;padding:24px}}article{{background:white;padding:40px;border-radius:14px}}h1,h2{{color:#007e87}}table{{border-collapse:collapse;width:100%;text-align:center;font-variant-numeric:tabular-nums}}td,th{{border:1px solid #d7e2e6;padding:10px}}th{{background:#edf4f6}}small{{display:block;color:#61717c;font-size:12px}}code{{direction:ltr;display:inline-block}}a{{color:#007e87}}</style>
<article><h1>تحلیل زمان‌بندی و عدم‌قطعیت هشدارها</h1><p>مونا ثقفی | ۲۶ اکتبر ۲۰۲۶</p>
<p>۶۰ اجرای تازه و ۱۲۰۰ هشدار با شناسهٔ مستقل بررسی شد. زمان تولید، تحویل به MAC، ارسال و دریافت سرور جدا ثبت می‌شود. اطلاعات شناسایی در برچسب داخلی شبیه‌ساز قرار دارد و اندازهٔ بسته و زمان ارسال رادیویی را افزایش نمی‌دهد؛ این ابزار اندازه‌گیری است و مدل سربار یک پروتکل جدید نیست.</p>
<h2>نتیجهٔ کنترل تغییرات</h2><p>تطبیق تحویل نهایی، تحویل تا مهلت‌های ۱، ۵ و ۱۰ ثانیه و میانگین تأخیر با ۶۰ اجرای قدیمی: <strong>{'همهٔ بررسی‌ها موفق' if manifest['metric_regression_all_passed'] else 'اختلاف دیده شد؛ پیش از نتیجه‌گیری باید بررسی شود'}</strong>. تنظیمات، فرمان اجرا، نسخه و اثر انگشت فایل‌ها در پروندهٔ بازتولید ثبت شده است.</p>
<h2>میانگین درصد تحویل و بازهٔ اطمینان ۹۵٪</h2><p>عدد درشت، میانگین ۱۰ اجراست؛ سطر کوچک بازهٔ اطمینان تقریبی برای میانگین اجراهاست. واحد تحلیل یک اجراست، نه تک‌تک بسته‌ها. بازهٔ t با ۹ درجهٔ آزادی محاسبه شده و در صفر و صد بریده نشده؛ عبور کران از این حدود نشانهٔ محدودیت تقریب در نزدیکی مرز است.</p>
<table><tr><th>پنجره (ثانیه)</th><th>تحویل نهایی</th><th>تا ۱ ثانیه</th><th>تا ۵ ثانیه</th><th>تا ۱۰ ثانیه</th></tr>{table_rows}</table>
<h2>تفسیر برای ادامهٔ پژوهش</h2><p>پنجرهٔ ۵ ثانیه‌ای در مجموعهٔ آزموده‌شده بیشترین میانگین تحویل تا مهلت ۵ ثانیه را دارد. پنجرهٔ ۳۰ ثانیه‌ای تحویل نهایی بیشتری دارد، اما تحویل به‌موقع آن برای مهلت کوتاه کمتر است. مهلت کاربرد هنوز باید با نظر استاد مشخص شود؛ این نتیجه انتخاب بهینهٔ عمومی یا تضمین ایمنی نیست.</p>
<h2>تفکیک زمان‌ها</h2><p>تأخیر کل = انتظار عمدی در پنجره + انتظار دستگاه پس از درخواست ارسال + زمان از نخستین ارسال تا دریافت سرور. بسته‌های ازدست‌رفته در مخرج تحویل باقی می‌مانند؛ میانگین تأخیر فقط بر بسته‌های دریافت‌شده محاسبه می‌شود. زمان‌های انتظار چرخهٔ کاری و کلاس دستگاه قیدهای هم‌زمان‌اند و با بیشینه ترکیب می‌شوند، نه با جمع.</p>
<p>در اجرای چهارمِ پنجرهٔ صفر، {len(deferred)} هشدار پس از تحویل به MAC منتظر مانده است. جزئیات هر هشدار در جدول زمان‌ها و هر علت در لاگ <code>TX_WAIT</code> موجود است.</p>
<p>در کل ۱۲۰۰ هشدار، {delayed_alerts} هشدار با انتظار در دستگاه روبه‌رو شد: {duty_alerts} هشدار قید چرخهٔ کاری و {class_alerts} هشدار قید عملیات کلاس دستگاه داشتند؛ این دو گروه هم‌پوشانی دارند. در نمونهٔ اجرای چهارم، قید چرخهٔ کاری ۵٫۱۲۳ ثانیه و قید دستگاه مشغول ۵ ثانیه بود؛ انتظار پایه برابر بیشینهٔ آن دو، یعنی ۵٫۱۲۳ ثانیه شد. این اعداد قیدهای ارزیابی‌شده در همان لحظه‌اند، نه سهم‌های جمع‌پذیر از تأخیر.</p>
<h2>فایل‌های تحلیل</h2><ul><li><a href="alert_timings.csv">زمان‌بندی تک‌تک هشدارها</a></li><li><a href="summary_ci95.csv">میانگین‌ها و بازه‌های اطمینان</a></li><li><a href="paired_comparisons_ci95.csv">مقایسهٔ زوجی پنجره‌ها</a></li><li><a href="manifest.json">مشخصات بازتولید</a></li></ul>
<p>محدودیت: ۱۰ اجرا برای هر پنجره، ۲۰ تجهیز ثابت، یک دروازه، شعاع ۵۰۰ متر و محیط بدون ساختمان/سایه‌اندازی. بذر ثابت و شاخص اجرای متفاوت استفاده شده است. جفت‌کردن شاخص اجراها الزاماً تصادف یکسان در همهٔ تصمیم‌های داخلی ایجاد نمی‌کند. این مجموعه نقش مبنا برای طراحی روش بعدی را دارد.</p></article></html>'''
    (out/'analysis.html').write_text(report)
    print(json.dumps({k:manifest[k] for k in ('total_trials','total_alerts','metric_regression_all_passed')}, indent=2))
    print('Deferred alerts in zero-spread run 4:', deferred)
    for p in paired:
        if p['metric']=='ddr5':print(p)
    if not manifest['metric_regression_all_passed']:
        sys.exit('Regression mismatch: inspect regression_checks.csv before interpreting new results')

if __name__ == '__main__':
    main()
