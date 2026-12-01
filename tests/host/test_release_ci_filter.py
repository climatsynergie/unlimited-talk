"""A broken provider status filter must not weaken provenance or CI checks."""
import importlib.util,json,os,re,subprocess,sys,unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2];SHA='a'*40
def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/'scripts'/f'{name}.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
api=load('deploy_staging');worker=load('vmhunter_worker_release')
def record(workflow='ci.yml'):
    return dict(head_sha=SHA,head_branch='main',event='push',status='completed',conclusion='success',
        path='.github/workflows/'+workflow,head_repository={'full_name':api.REPOSITORY})

class ReleaseCIStatusTests(unittest.TestCase):
    def test_both_operators_accept_only_the_full_successful_main_push(self):
        for module,workflow in ((api,'ci.yml'),(worker,'vmhunter-worker.yml')):
            self.assertTrue(module.successful_ci_run([record(workflow)],SHA))
            for change in ({'head_sha':'b'*40},{'head_branch':'qa/other'},{'event':'pull_request'},
                           {'status':'in_progress'},{'conclusion':'failure'},{'conclusion':'cancelled'},
                           {'head_repository':{'full_name':'other/repo'}},{'path':'.github/workflows/untrusted.yml'}):
                with self.subTest(module=module.__name__,change=change):
                    self.assertFalse(module.successful_ci_run([record(workflow)|change],SHA))
            self.assertFalse(module.successful_ci_run([],SHA))

    def test_provider_status_filter_regression_uses_unfiltered_runs_and_stops_before_host_io(self):
        def github(path,token):
            if path=='commits/main':return {'sha':SHA}
            return {'workflow_runs':[] if 'status=' in path else [record()]}
        # The first protected host file marks the point after successful CI
        # verification. It is deliberately not available to this host unit test.
        with patch.object(api,'github',side_effect=github),patch.object(Path,'read_text',side_effect=FileNotFoundError('host boundary')):
            with self.assertRaisesRegex(FileNotFoundError,'host boundary'):
                api.deploy(dict(revision=SHA,image='unused',token='synthetic'))

    def test_workflow_uses_the_same_strict_predicate_without_status_filter(self):
        content=(ROOT/'.github/workflows/deploy-staging.yml').read_text()
        self.assertNotIn('&status=success',content)
        program=re.search(r"python3 -c '(import json,os,sys;[^']+)'",content).group(1)
        for data,expected in (([record()],0),([],1),([record()|{'head_sha':'b'*40}],1),
                              ([record()|{'conclusion':'failure'}],1),([record()|{'event':'pull_request'}],1)):
            result=subprocess.run([sys.executable,'-c',program],input=json.dumps(dict(workflow_runs=data)),text=True,
                capture_output=True,env=os.environ|dict(REQUESTED_REVISION=SHA))
            self.assertEqual(result.returncode,expected,result.stderr)
