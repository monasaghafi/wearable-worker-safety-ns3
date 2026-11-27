"""Received-window readiness and freshness checks without network simulations."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT=Path(__file__).resolve().parents[1]/'run-periodic-monitoring.py'
spec=importlib.util.spec_from_file_location('periodic',SCRIPT)
periodic=importlib.util.module_from_spec(spec);spec.loader.exec_module(periodic)


def fake_log(lost_middle=False):
    lines=['PERIODIC_CONFIG,devices=1,samplesPerDevice=3,windowSize=2,period=10,spread=0,deadline=5,edgeProcessingMs=50,actualBiLSTM=0,measurementEnd=21,modeledBandRecovery=6.6816']
    history=[]
    for seq in range(3):
        gen=1+seq*10
        for event in ['GENERATED','SUBMIT','MAC_TX']:
            lines.append(f'{event},uid={seq},worker=0,sequence={seq},time={gen:.9f}')
        if lost_middle and seq==1:
            lines.append(f'PHY_FAILURE,uid=1,worker=0,sequence=1,time={gen+.05:.9f},reason=INTERFERENCE')
            continue
        history.append(seq);history=history[-2:]
        ready=len(history)==2;rx=gen+.05;end=rx+(.05 if ready else 0)
        lines.append(f'GATEWAY_RX,uid={seq},worker=0,sequence={seq},time={rx:.9f}')
        lines.append(f'WINDOW_STATE,uid={seq},worker=0,sequence={seq},time={rx:.9f},count={len(history)},ready={int(ready)},firstGenerated={1+history[0]*10},lastGenerated={gen},missingWithinSpan={history[-1]-history[0]+1-len(history)}')
        for event,t in [('EDGE_START',rx),('EDGE_DONE',end),('RESULT_SUBMIT',end),('MONITOR_RX',end+.002)]:
            lines.append(f'{event},uid={seq},worker=0,sequence={seq},time={t:.9f}')
    rx=2 if lost_middle else 3
    lines.append(f'PERIODIC_RESULT,generated=3,transmissions=3,gatewayReceived={rx},monitorReceived={rx},onTime={rx}')
    return '\n'.join(lines)


def analyze(text):
    with tempfile.TemporaryDirectory() as tmp:
        log=Path(tmp)/'run.log';log.write_text(text)
        return periodic.analyze(log)


class PeriodicTests(unittest.TestCase):
    def test_aoi_integrates_sawtooth(self):
        result=periodic.age_of_information([(1,1),(3,3)],1,5)
        self.assertAlmostEqual(result['mean_seconds_after_first_update'],1)
        self.assertEqual(result['coverage_fraction'],1)

    def test_no_data_and_cold_start_not_zero_age(self):
        self.assertIsNone(periodic.age_of_information([],1,5)['mean_seconds_after_first_update'])
        self.assertEqual(periodic.age_of_information([(3,3)],1,5)['coverage_fraction'],.5)

    def test_old_update_does_not_make_information_younger(self):
        result=periodic.age_of_information([(1,1),(3,0)],1,5)
        self.assertAlmostEqual(result['mean_seconds_after_first_update'],2)

    def test_no_processing_before_full_received_window(self):
        _,metrics,rows=analyze(fake_log())
        self.assertEqual(metrics['inference_timing_jobs'],2)
        self.assertEqual(rows[0]['edge_processing_seconds'],0)
        self.assertAlmostEqual(rows[1]['edge_processing_seconds'],.05)
        self.assertAlmostEqual(metrics['freshness_by_worker'][0]['first_window_ready_seconds_since_start'],10.05)

    def test_gapped_window_is_visible(self):
        _,metrics,rows=analyze(fake_log(lost_middle=True))
        self.assertEqual(metrics['gateway_received'],2)
        self.assertEqual(rows[2]['window_missing_samples'],1)
        self.assertEqual(rows[2]['window_span_seconds'],20)
        self.assertIsNone(rows[1]['total_seconds'])

    def test_wrong_window_rejected(self):
        with self.assertRaises(ValueError):analyze(fake_log().replace('count=2,ready=1','count=1,ready=1'))

    def test_preview_no_execution_or_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'new'
            p=subprocess.run([sys.executable,str(SCRIPT),'--period','10','--output',str(out)],capture_output=True,text=True)
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertIn('PREVIEW ONLY',p.stdout)
            self.assertFalse(out.exists())


if __name__=='__main__':unittest.main()
