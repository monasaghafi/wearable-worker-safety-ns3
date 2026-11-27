"""Study planning must preserve completed trials and reject inconsistent inputs."""
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT=Path(__file__).resolve().parents[1]/'study-controlled-windows.py'
spec=importlib.util.spec_from_file_location('study',SCRIPT)
study=importlib.util.module_from_spec(spec);spec.loader.exec_module(study)


class StudyTests(unittest.TestCase):
    def test_folder_names_match_existing_trials(self):
        self.assertEqual(study.folder_name(4.5,401),'controlled_n20_w4p5_401')
        self.assertEqual(study.folder_name(0.0,401),'controlled_n20_w0_401')

    def test_only_missing_trials_planned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'results'/study.folder_name(0,401)).mkdir(parents=True)
            with patch.object(study,'check_trial',return_value=({'received':0},{'build':'a'})) as check:
                existing,missing,_=study.plan(root,401,402)
            self.assertEqual(len(existing),1)
            self.assertEqual(len(missing),7)
            self.assertNotIn((0,401),[(w,r) for w,r,_ in missing])
            self.assertEqual(check.call_count,1)

    def test_failed_existing_trial_blocks_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'results'/study.folder_name(0,401)).mkdir(parents=True)
            with patch.object(study,'check_trial',side_effect=ValueError('failed trial')):
                with self.assertRaises(ValueError):study.plan(root,401,402)

    def test_mixed_builds_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for w in [0,2]:(root/'results'/study.folder_name(w,401)).mkdir(parents=True,exist_ok=True)
            with patch.object(study,'check_trial',side_effect=[({},'build-a'),({},'build-b')]):
                with self.assertRaises(ValueError):study.plan(root,401,401)

    def test_default_preview_cannot_execute_simulation(self):
        with patch('sys.argv',[str(SCRIPT)]),patch.object(study,'plan',return_value=([],[],None)),patch.object(study.subprocess,'run') as run,contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(study.main(),0)
        run.assert_not_called()
        self.assertIn('PREVIEW ONLY',output.getvalue())


if __name__=='__main__':unittest.main()
