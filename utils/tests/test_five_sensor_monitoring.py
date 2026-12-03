"""Check actual sensor trace matching and invalid-input window policy."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT=Path(__file__).resolve().parents[1]/'run-five-sensor-monitoring.py'
spec=importlib.util.spec_from_file_location('five',SCRIPT)
five=importlib.util.module_from_spec(spec);spec.loader.exec_module(five)


def log_text(valid=True, *, aligned_age=None):
    flags=31 if valid else 23
    lines=['FIVE_SENSOR_CONFIG,devices=1,samplesPerDevice=3,windowSize=2,period=10,spread=0,deadline=5,edgeProcessingMs=50,actualBiLSTM=0,measurementEnd=21,modeledBandRecovery=6.6816,payloadBytes=22,payloadEncoding=worker_sensor_v1']
    if aligned_age is not None:
        lines[0] += f',timeWindow=1,maxMissing=1,maxSampleAge={aligned_age}'
    for seq in range(3):
        g=1+10*seq;rx=g+.05;count=min(seq+1,2) if valid else 0;ready=count==2
        values=f'generatedMs={g*1000},validity={flags},applicationBytes=22,temperatureC=25.34,humidityPct=45.67,coPpm=25.3,spo2Pct={97.5 if valid else "NA"},heartBpm=72.3'
        lines.append(f'GENERATED,time={g},uid={seq},worker=0,sequence={seq}')
        lines.append(f'SENSOR_ENCODED,time={g},uid={seq},worker=0,sequence={seq},{values}')
        lines.extend([f'SUBMIT,time={g},uid={seq},worker=0',f'MAC_TX,time={g},uid={seq},worker=0'])
        if aligned_age is not None:
            if seq == 1:  # Transmitted, but never received at the gateway.
                continue
            count, ready = 1, seq == 2 and aligned_age >= .05
        lines.append(f'GATEWAY_RX,time={rx},uid={seq},worker=0')
        lines.append(f'SENSOR_DECODED,time={rx},uid={seq},worker=0,sequence={seq},{values}')
        first=(g if seq==0 or aligned_age is not None else g-10) if valid else 0;last=g if valid else 0
        lines.append(f'WINDOW_STATE,time={rx},uid={seq},worker=0,count={count},ready={int(ready)},firstGenerated={first},lastGenerated={last},missingWithinSpan=0')
        end=rx+(.05 if ready else 0)
        for event,t in [('EDGE_START',rx),('EDGE_DONE',end),('RESULT_SUBMIT',end),('MONITOR_RX',end+.002)]:
            lines.append(f'{event},time={t},uid={seq},worker=0')
    delivered = 3 if aligned_age is None else 2
    lines.append(f'FIVE_SENSOR_RESULT,generated=3,transmissions=3,gatewayReceived={delivered},monitorReceived={delivered},onTime={delivered}')
    return '\n'.join(lines)


def analyze(text):
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/'run.log';path.write_text(text)
        return five.analyze(path)


class FiveSensorTests(unittest.TestCase):
    def test_aligned_window_keeps_missing_slot_and_accepts_fresh_input(self):
        _, metrics, rows = analyze(log_text(aligned_age=.05))
        self.assertFalse(rows[0]['window_ready'])
        self.assertEqual(rows[2]['window_missing_sequences'], [1])
        self.assertTrue(rows[2]['window_ready'])
        self.assertEqual(metrics['inference_timing_jobs'], 1)
        self.assertAlmostEqual(metrics['mean_newest_sample_age_at_edge_start_seconds'], .05)

    def test_aligned_window_skips_stale_input_without_losing_monitor_report(self):
        _, metrics, rows = analyze(log_text(aligned_age=.04))
        self.assertFalse(rows[2]['window_ready'])
        self.assertEqual(metrics['inference_timing_jobs'], 0)
        self.assertEqual(metrics['monitor_received'], 2)
        self.assertEqual(metrics['monitor_received_after_modeled_processing'], 0)
        self.assertEqual(metrics['monitor_received_without_ready_window'], 2)

    def test_all_fields_match_at_gateway(self):
        _,metrics,rows=analyze(log_text())
        self.assertEqual(metrics['payload_matches_verified'],3)
        self.assertEqual(metrics['application_payload_bytes'],22)
        self.assertEqual(metrics['inference_timing_jobs'],2)
        self.assertEqual(metrics['monitor_received_after_modeled_processing'], 2)
        self.assertEqual(metrics['on_time_monitor_received_after_modeled_processing'], 2)
        self.assertAlmostEqual(metrics['modeled_report_deadline_delivery_percent_of_generated'], 200 / 3)
        self.assertEqual(rows[0]['sent_coPpm'],25.3)
        self.assertEqual(rows[0]['received_coPpm'],25.3)

    def test_invalid_sensor_stays_missing_and_never_fills_window(self):
        _,metrics,rows=analyze(log_text(False))
        self.assertEqual(metrics['invalid_gateway_samples'],3)
        self.assertEqual(metrics['inference_timing_jobs'],0)
        self.assertIsNone(rows[0]['received_spo2Pct'])
        self.assertIsNone(metrics['freshness_valid_five_sensor_by_worker'][0]['gateway_rx']['mean_seconds_after_first_update'])

    def test_corrupted_decoded_value_rejected(self):
        lines=log_text().splitlines()
        lines=[s.replace('coPpm=25.3','coPpm=25.4') if s.startswith('SENSOR_DECODED') else s for s in lines]
        with self.assertRaises(ValueError):analyze('\n'.join(lines))

    def test_invalid_zero_is_not_accepted_as_missing(self):
        lines=[s.replace('spo2Pct=NA','spo2Pct=0') if s.startswith('SENSOR_DECODED') else s for s in log_text(False).splitlines()]
        with self.assertRaises(ValueError):analyze('\n'.join(lines))

    def test_missing_decode_trace_rejected(self):
        text='\n'.join(s for s in log_text().splitlines() if not s.startswith('SENSOR_DECODED'))
        with self.assertRaises(ValueError):analyze(text)

    def test_preview_and_wrong_payload_cannot_execute(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'new'
            p=subprocess.run([sys.executable,str(SCRIPT),'--samples','3','--output',str(path)],capture_output=True,text=True)
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertIn('PREVIEW ONLY',p.stdout)
            self.assertFalse(path.exists())
            p=subprocess.run([sys.executable,str(SCRIPT),'--payload','20','--run','--output',str(path)],capture_output=True,text=True)
            self.assertNotEqual(p.returncode,0)
            self.assertFalse(path.exists())


if __name__=='__main__':unittest.main()
