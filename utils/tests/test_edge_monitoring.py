"""Validate pipeline timing without executing research simulations."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT=Path(__file__).resolve().parents[1]/'run-edge-monitoring.py'
spec=importlib.util.spec_from_file_location('edge',SCRIPT)
edge=importlib.util.module_from_spec(spec);spec.loader.exec_module(edge)


def log_text(service=50, two=False, lost=False):
    n=2 if two or lost else 1
    lines=[f'EDGE_CONFIG,devices={n},spread=2,deadline=5,edgeProcessingMs={service},actualBiLSTM=0,edgeQueue=single_FIFO']
    for i in range(n):
        for event,t in [('GENERATED',1),('SUBMIT',1+i*.01),('MAC_TX',1+i*.01)]:
            lines.append(f'{event},uid={i},worker={i},time={t:.9f}')
    jobs=[(0,1.05,1.05)]
    if two:jobs.append((1,1.06,1.05+service/1000))
    for i,rx,start in jobs:
        end=start+service/1000
        for event,t in [('GATEWAY_RX',rx),('EDGE_START',start),('EDGE_DONE',end),('RESULT_SUBMIT',end),('MONITOR_RX',end+.002)]:
            lines.append(f'{event},uid={i},worker={i},time={t:.9f}')
    if lost:lines.append('PHY_FAILURE,uid=1,worker=1,time=1.061,reason=INTERFERENCE')
    rx=len(jobs)
    lines.append(f'EDGE_RESULT,generated={n},transmissions={n},gatewayReceived={rx},monitorReceived={rx},onTime={rx}')
    return '\n'.join(lines)


def analyze(text):
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/'run.log';p.write_text(text)
        return edge.analyze(p)


class EdgeTests(unittest.TestCase):
    def test_component_sum_and_service(self):
        _,m,rows=analyze(log_text())
        self.assertAlmostEqual(m['mean_total_seconds_monitor_received'],.102)
        self.assertAlmostEqual(rows[0]['edge_processing_seconds'],.05)
        self.assertFalse(m['actual_BiLSTM_executed'])

    def test_queue_delay_is_separate_from_service(self):
        _,m,rows=analyze(log_text(two=True))
        self.assertAlmostEqual(rows[1]['edge_queue_seconds'],.04)
        self.assertAlmostEqual(rows[1]['edge_processing_seconds'],.05)

    def test_missing_sensor_does_not_become_zero_delay(self):
        _,m,rows=analyze(log_text(lost=True))
        self.assertEqual(m['monitor_delivery_percent'],50)
        self.assertIsNone(m['Dq_seconds']['D90'])
        self.assertIsNone(rows[1]['total_seconds'])
        self.assertEqual(rows[1]['outcome'],'no_gateway_receipt')

    def test_zero_service_is_valid_baseline(self):
        _,m,_=analyze(log_text(service=0))
        self.assertAlmostEqual(m['mean_total_seconds_monitor_received'],.052)
        self.assertEqual(m['component_means_seconds_monitor_received']['edge_processing'],0)

    def test_overlapping_service_or_missing_stage_is_rejected(self):
        text=log_text(two=True).replace('EDGE_START,uid=1,worker=1,time=1.100000000','EDGE_START,uid=1,worker=1,time=1.060000000').replace('EDGE_DONE,uid=1,worker=1,time=1.150000000','EDGE_DONE,uid=1,worker=1,time=1.110000000').replace('RESULT_SUBMIT,uid=1,worker=1,time=1.150000000','RESULT_SUBMIT,uid=1,worker=1,time=1.110000000')
        with self.assertRaises(ValueError):analyze(text)
        with self.assertRaises(ValueError):analyze(log_text().replace('EDGE_START,uid=0,worker=0,time=1.050000000','IGNORED'))

    def test_preview_and_invalid_input_do_not_create_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'new'
            result=subprocess.run([sys.executable,str(SCRIPT),'--processing-ms','50','--output',str(out)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('PREVIEW ONLY',result.stdout)
            self.assertFalse(out.exists())
            result=subprocess.run([sys.executable,str(SCRIPT),'--processing-ms','nan','--run','--output',str(out)],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertFalse(out.exists())


if __name__=='__main__':unittest.main()
