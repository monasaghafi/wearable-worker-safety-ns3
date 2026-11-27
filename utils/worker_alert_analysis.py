"""Analyze explicitly tagged alerts, supporting variable packet sizes and fractional windows."""
import statistics as st


def summarize_normal_traffic(path):
    """Measure offered ordinary traffic and explicit rejected attempts separately.

    Rejected attempts can include retransmissions of already sent packets. They
    are not automatically classified as lost or never-transmitted packets.
    """
    events = read_events(path)
    config = next(data for event, data in events if event == 'RUN_CONFIG')
    offered = {data['uid'] for event, data in events if event == 'PERIODIC_GENERATED'}
    if not offered and 'normalBudgetGuard' not in config:
        return {'normal_traffic_observed': False}
    transmitted = {data['uid'] for event, data in events if event == 'MAC_TX'} & offered
    received = {data['uid'] for event, data in events if event == 'SERVER_RX'} & offered
    if not received <= transmitted:
        raise ValueError('Ordinary server receipt without a matching first MAC transmission')
    rejected = [data for event, data in events
                if event == 'NORMAL_ADMISSION' and data['allowed'] == '0'
                and data['uid'] in offered]
    reasons = {}
    for data in rejected:
        reasons[data['reason']] = reasons.get(data['reason'], 0) + 1
    return {
        'normal_traffic_observed': True,
        'normal_generated': len(offered),
        'normal_transmitted': len(transmitted),
        'normal_received': len(received),
        'normal_never_transmitted': len(offered - transmitted),
        'normal_not_received': len(offered - received),
        'normal_rejected_attempts': len(rejected),
        'normal_rejected_unique_packets': len({data['uid'] for data in rejected}),
        'normal_rejections_by_reason': reasons,
    }

def read_events(path):
    events = []
    for line in path.read_text().splitlines():
        parts = line.split(',')
        if len(parts) > 1 and all('=' in p for p in parts[1:]):
            events.append((parts[0], dict(p.split('=', 1) for p in parts[1:])))
    return events


def analyze_trial(path):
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

