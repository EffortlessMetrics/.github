"""Source qualification against a disposable policy Git checkout and native API-shaped fixtures."""
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote

import subject as s

B, H, P, G = [v * 40 for v in 'abcd']
N, RID, ATTEMPT, CHECK, JOB = 7, 51, 2, 900, 901
RUN = s.TARGET + f'/actions/runs/{RID}'
ATT = RUN + f'/attempts/{ATTEMPT}'
JOBS = ATT + '/jobs?per_page=100&page=1'
CHECK_URL = s.TARGET + f'/check-runs/{CHECK}'
WPATH = 'opaque-native-run-path'


class Fixture:
    """No GitHub reads or writes. q points at a real local commit in root."""
    def __init__(self, root, phase='pull_request', fork=s.PRODUCT_ID):
        self.root = Path(root)
        self.root.mkdir(exist_ok=True)
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()
        git('init', '-q', '--template=')
        wf = self.root / s.WORKFLOW
        wf.parent.mkdir(parents=True, exist_ok=True)
        wf.write_text('name: policy fixture\n')
        module = self.root / '.github/queue-policy/subject.py'
        module.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(s.__file__,module)
        git('add','--all')
        git('-c','user.name=Test','-c','user.email=fixture@example.invalid','commit','-qm','fixture')
        self.q, self.qt = git('rev-parse','HEAD'), git('rev-parse','HEAD^{tree}')
        self.phase = phase
        pr_mode = phase == 'pull_request'
        sha = H if pr_mode else G
        self.ref = f'refs/pull/{N}/merge' if pr_mode else 'refs/heads/gh-readonly-queue/main/pr-7-' + B
        heads = dict(ref='topic', sha=H, repo={'id':fork})
        bases = dict(ref='main', sha=B, repo={'id':s.PRODUCT_ID})
        self.pr = dict(number=N, id=871, state='open', draft=False, head=heads, base=bases, merge_commit_sha=P)
        self.event = dict(repository={'id':s.PRODUCT_ID,'full_name':s.PRODUCT},
                          action='synchronize' if pr_mode else 'checks_requested')
        if pr_mode:
            self.event.update(number=N, pull_request=deepcopy(self.pr))
        else:
            self.event.update(merge_group=dict(base_ref='refs/heads/main',base_sha=B,head_ref=self.ref,head_sha=G))
        self.env = dict(POLICY_REPOSITORY=s.POLICY, POLICY_PATH=s.WORKFLOW, POLICY_REVISION=self.q,
                        POLICY_CHECK_RUN_ID=str(CHECK), GITHUB_EVENT_NAME=phase, GITHUB_REPOSITORY=s.PRODUCT,
                        GITHUB_REPOSITORY_ID=str(s.PRODUCT_ID), GITHUB_REF=self.ref, GITHUB_SHA=P if pr_mode else G,
                        GITHUB_RUN_ID=str(RID), GITHUB_RUN_ATTEMPT=str(ATTEMPT), GITHUB_WORKFLOW_SHA=G,
                        GITHUB_WORKFLOW_REF=s.PRODUCT+'/some/caller@unrelated')
        self.run = dict(id=RID, run_attempt=ATTEMPT, event=phase, workflow_id=67, path=WPATH, head_sha=sha,
                        head_branch='topic' if pr_mode else self.ref.removeprefix('refs/heads/'), status='in_progress',
                        conclusion=None, repository={'id':s.PRODUCT_ID}, head_repository={'id':fork}, check_suite_id=12,
                        pull_requests=[deepcopy(self.pr)] if pr_mode else [])
        self.rows = {s.TARGET:dict(full_name=s.PRODUCT,id=s.PRODUCT_ID,default_branch='main'),
                     s.SOURCE:dict(full_name=s.POLICY,id=s.POLICY_ID),s.TARGET+'/branches/main':dict(
                         name='main',protected=True,commit={'sha':B}), RUN:self.run, ATT:deepcopy(self.run),
                     s.TARGET+f'/pulls/{N}':self.pr, CHECK_URL:dict(id=CHECK,app={'id':15368},check_suite={'id':12},
                         head_sha=sha,status='in_progress',conclusion=None,
                         details_url=f'https://github.com/{s.PRODUCT}/actions/runs/{RID}/job/{JOB}'),
                     JOBS:dict(total_count=1,jobs=[dict(id=JOB,check_run_url='https://api.github.com'+CHECK_URL,
                               run_id=RID,run_attempt=ATTEMPT,head_sha=sha,status='in_progress',conclusion=None)])}
        for repo,oid,tree,parents in ((s.SOURCE,self.q,self.qt,[]),(s.TARGET,B,'1'*40,[]),(s.TARGET,H,'2'*40,[B]),
                                      (s.TARGET,P,'3'*40,[B,H]),(s.TARGET,G,'4'*40,[B])):
            self.rows[repo+'/git/commits/'+oid] = dict(sha=oid,tree={'sha':tree},parents=[{'sha':i} for i in parents])
        for ref,oid in (('refs/heads/main',B),(f'refs/pull/{N}/head',H),(self.ref,self.env['GITHUB_SHA'])):
            self.rows[self.ref_path(ref)] = dict(ref=ref,object={'type':'commit','sha':oid})

    @staticmethod
    def ref_path(ref):
        return s.TARGET+'/git/ref/'+quote(ref.removeprefix('refs/'),safe='')

    def get(self,path):
        return deepcopy(self.rows[path])

    def resolve(self):
        return s.resolve(self,self.event,self.env,self.root)


class SubjectTests(unittest.TestCase):
    def fixture(self,phase='pull_request',fork=s.PRODUCT_ID):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Fixture(tmp.name,phase,fork)

    def test_both_native_phases_bind_q_separately_from_candidate(self):
        for phase in ('pull_request','merge_group'):
            f=self.fixture(phase)
            result=f.resolve()
            self.assertEqual((result['phase'],result['policy_sha'],result['base'],result['run_attempt']),
                             (phase,f.q,B,ATTEMPT))
            self.assertEqual((result['head'],result['preview'],result['number']),
                             (H,P,N) if phase=='pull_request' else (G,None,None))
            self.assertEqual(result['trees'],{'base':'1'*40,'head':'2'*40,'preview':'3'*40} if phase=='pull_request'
                             else {'base':'1'*40,'head':'4'*40})
            self.assertNotEqual(CHECK,JOB)

    def test_fork_and_empty_native_association_still_require_number_ref_and_two_parents(self):
        f=self.fixture(fork=90000000)
        f.rows[RUN]['pull_requests']=f.rows[ATT]['pull_requests']=[]
        self.assertEqual(f.resolve()['head'],H)
        f.pr['head']['repo']['id']=s.PRODUCT_ID
        with self.assertRaises(ValueError): f.resolve()

    def test_runtime_tuple_and_repository_substitutions_refuse(self):
        f=self.fixture()
        for k,v in [('POLICY_REPOSITORY',s.PRODUCT),('POLICY_PATH','.github/workflows/other.yml'),
                    ('POLICY_REVISION',B),('POLICY_REVISION','main'),('GITHUB_EVENT_NAME','workflow_dispatch'),
                    ('GITHUB_REPOSITORY',s.POLICY),('GITHUB_REPOSITORY_ID',str(s.POLICY_ID)),
                    ('GITHUB_RUN_ATTEMPT','0'),('POLICY_CHECK_RUN_ID','00'),('GITHUB_SHA',H),('GITHUB_REF','refs/heads/topic')]:
            with self.subTest(k=k,v=v), patch.dict(f.env,{k:v}), self.assertRaises((KeyError,ValueError)): f.resolve()

    def test_only_native_ruleset_pr_lifecycle_is_a_source_observation(self):
        f = self.fixture()
        for action in ("ready_for_review", "converted_to_draft", "labeled", "closed"):
            f.event["action"] = action
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "lifecycle"):
                f.resolve()

    def test_dirty_or_different_policy_checkout_fails(self):
        f=self.fixture()
        (f.root/s.WORKFLOW).write_text('changed\n')
        with self.assertRaisesRegex(ValueError,'checkout'): f.resolve()
        subprocess.run(['git','checkout','--',s.WORKFLOW],cwd=f.root,check=True)
        f.rows[s.SOURCE+'/git/commits/'+f.q]['tree']['sha']='f'*40
        with self.assertRaisesRegex(ValueError,'checkout'): f.resolve()

    def test_live_refs_and_p_or_g_parentage(self):
        cases=[('pull_request',s.TARGET+'/branches/main',{'protected':False}),
               ('pull_request',s.TARGET+'/git/commits/'+P,{'parents':[{'sha':H},{'sha':B}]}),
               ('pull_request',s.TARGET+f'/pulls/{N}',{'merge_commit_sha':H}),
               ('pull_request',Fixture.ref_path(f'refs/pull/{N}/head'),{'object':{'type':'commit','sha':B}}),
               ('merge_group',s.TARGET+'/git/commits/'+G,{'parents':[{'sha':B},{'sha':H}]}),
               ('merge_group',Fixture.ref_path('refs/heads/gh-readonly-queue/main/pr-7-'+B),{'object':{'type':'commit','sha':H}})]
        for phase,path,change in cases:
            f=self.fixture(phase);f.rows[path].update(change)
            with self.subTest(phase=phase,path=path), self.assertRaises(ValueError): f.resolve()

    def test_run_attempt_check_and_native_job_cross_joins(self):
        f=self.fixture()
        for path,change in [(RUN,{'run_attempt':1}),(ATT,{'event':'push'}),(ATT,{'path':'other'}),(ATT,{'check_suite_id':44}),
                           (RUN,{'pull_requests':[{'number':195}]}),(CHECK_URL,{'app':{'id':999}}),
                           (CHECK_URL,{'details_url':'https://example.invalid'}),(JOBS,{'jobs':[]}),
                           (JOBS,{'total_count':2}),(JOBS,{'total_count':2,'jobs':f.rows[JOBS]['jobs']*2})]:
            with self.subTest(path=path,change=change), patch.dict(f.rows[path],change), self.assertRaises((ValueError,KeyError)):
                f.resolve()
        job=f.rows[JOBS]['jobs'][0]
        for change in ({'check_run_url':'https://api.github.com/repos/other/check-runs/900'},
                       {'status':'skipped'},{'run_attempt':1},{'head_sha':G}):
            with self.subTest(change=change), patch.dict(job,change), self.assertRaises(ValueError): f.resolve()

    def test_read_transport_rejects_unscoped_repository_and_uses_get(self):
        with patch.object(s.subprocess,'run',return_value=subprocess.CompletedProcess([],0,b'{}')) as proc:
            self.assertEqual(s.API().get(s.TARGET+'/branches/main'),{})
            cmd=proc.call_args.args[0]
            self.assertEqual(cmd[:6],['gh','api','--hostname','github.com','--method','GET'])
            for path in ('/repos/unrelated/project',s.TARGET+'/../other',s.TARGET+'/%2e%2e/other',
                         s.TARGET+'/rulesets',s.SOURCE+'/issues','https://api.github.com'+s.TARGET):
                with self.assertRaises(ValueError): s.API().get(path)
            self.assertEqual(proc.call_count,1)


if __name__=='__main__': unittest.main()
