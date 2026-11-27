"""Loss-aware reconstruction and safe execution boundaries for controlled trials."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT=Path(__file__).resolve().parents[1]/'run-controlled-uplink.py'
spec=importlib.util.spec_from_file_location('controlled',SCRIPT)
controlled=importlib.util.module_from_spec(spec);spec.loader.exec_module(controlled)


def sample():
    lines=['CONTROLLED_CONFIG,devices=3,spread=0,deadline=5']
    for i in range(3):
        for event in ['GENERATED','SUBMIT','MAC_TX']:
            lines.append(f'{event},uid={i},worker={i},time=1')
    for i,t in [(0,1.053),(1,6)]:
        lines.extend([f'GATEWAY_RX,uid={i},worker={i},time={t-.002}',f'SERVER_RX,uid={i},worker={i},time={t}'])
    lines.extend(['PHY_FAILURE,uid=2,worker=2,time=1.05,reason=INTERFERENCE',
                  'CONTROLLED_RESULT,generated=3,transmissions=3,received=2,onTime=2'])
    return '\n'.join(lines)


class ControlledTests(unittest.TestCase):
    def test_float_parameters_with_integer_defaults(self):
        controlled.verify_config({'distance':'10.000000000','deadline':'5.000000000',
                                  'seed':'5','run':str(2**64-1)},
                                 {'distance':10,'deadline':5,'RngSeed':5,'RngRun':2**64-1})
        with self.assertRaises(ValueError):
            controlled.verify_config({'distance':'11.000000000'}, {'distance':10})

    def test_loss_and_inclusive_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            log=Path(tmp)/'run.log';log.write_text(sample())
            _,m,rows=controlled.analyze(log)
        self.assertEqual(m['received'],2)
        self.assertEqual(m['on_time_received'],2)
        self.assertEqual(m['Dq_seconds']['D50'],5)
        self.assertIsNone(m['Dq_seconds']['D90'])
        self.assertIsNone(rows[2]['delay_seconds'])
        self.assertEqual(m['phy_failure_events_by_reason'],{'INTERFERENCE':1})

    def test_missing_gateway_or_duplicate_rx_rejected(self):
        for content in [sample().replace('GATEWAY_RX,uid=0,worker=0,time=1.051','IGNORED'),
                        sample()+'\nSERVER_RX,uid=0,worker=0,time=2']:
            with tempfile.TemporaryDirectory() as tmp:
                log=Path(tmp)/'run.log';log.write_text(content)
                with self.assertRaises(ValueError):controlled.analyze(log)

    def test_wrong_summary_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            log=Path(tmp)/'run.log';log.write_text(sample().replace('received=2,onTime=2','received=3,onTime=2'))
            with self.assertRaises(ValueError):controlled.analyze(log)

    def test_preview_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'new'
            r=subprocess.run([sys.executable,str(SCRIPT),'--devices','20','--output',str(out)],capture_output=True,text=True)
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertIn('PREVIEW ONLY',r.stdout)
            self.assertFalse(out.exists())

    def test_invalid_input_cannot_create_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'new'
            r=subprocess.run([sys.executable,str(SCRIPT),'--devices','0','--run','--output',str(out)],capture_output=True,text=True)
            self.assertNotEqual(r.returncode,0)
            self.assertFalse(out.exists())


if __name__=='__main__':unittest.main()
