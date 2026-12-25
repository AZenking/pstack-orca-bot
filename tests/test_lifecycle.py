import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "scripts"))
import lifecycle as lc
import harness_check as hc
from test_harness_check import qa_payload, jenkins_payload


def payload(verdict='Pass', **changes):
    data = dict(qa_payload('mock#174', verdict), requiredChecks=['qa'], itemVersion=7,
                reworkCount=0, noRun=True)
    data.update(changes)
    return data


def native(status='in-progress', **changes):
    return dict(item=dict(number=265, version=7, status=status), **changes)


def decide(data, snap=None):
    return lc.decide(data, snap or native(), hc.run_postflight)


class Orca:
    def __init__(self):
        self.status = 'in-progress'
        self.version = 7
        self.gates = []
        self.inboxes = []
        self.workers = []
        self.calls = []

    def inbox(self, verdict='Pass', replaced=False):
        data = payload(verdict)
        binding = dict(originItem=265, revision='3', candidateDigest='mock#174')
        req = dict(id='msg_10', from_handle='owner', to_handle='orca_session_id:qa',
                   type='question', created_at=1, body='QA_REQUEST ' + json.dumps(binding))
        messages = [req]
        if verdict:
            messages.append(dict(id='reply', from_handle=req['to_handle'], thread_id='msg_10',
                                 type='status', created_at=2, body=data['qaReceiptLine'],
                                 payload=dict(requestId='msg_10',botAnswer={})))
        if replaced:
            messages.append(dict(req, id='msg_11', created_at=3,
                                 body='QA_REQUEST ' + json.dumps(dict(binding, revision='4', supersedes='msg_10'))))
        return messages

    def __call__(self, *args):
        self.calls.append(args)
        if args[:3] == ('bot','item','show'):
            return dict(item=dict(number=265, version=self.version, status=self.status))
        if args[:2] == ('bot','chats'):
            return dict(chats=[dict(id='qa',closed=False)])
        if args[:2] == ('orchestration','inbox'):
            return dict(messages=self.inboxes.pop(0) if self.inboxes else self.inbox())
        if args[1] == 'gate-list':
            return dict(gates=self.gates, runId='run',count=len(self.gates))
        if args[1] == 'task-list':
            return dict(runId='run', count=1, tasks=[dict(id='task', run_id='run',status='completed')])
        if args[1] == 'worker-list':
            n = int(args[-1]) if '--cursor' in args else 0
            return dict(scope=dict(run='run'), workers=self.workers[n:n+1],
                        page=dict(hasMore=n+1<len(self.workers), total=len(self.workers), nextCursor=str(n+1)))
        raise AssertionError('Unexpected Orca command')


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.orca = Orca()

    def resume(self, data, wait=0, **kw):
        return lc.resume(data, hc.run_postflight, hc.browserqa_contract, read=self.orca,
                         interval=1, wait=wait, **kw)

    def test_actions(self):
        for verdict, action in [('Pass','advance'), ('Fail','rework'), ('Partial','needs_you'), ('Blocked','needs_you')]:
            out = decide(payload(verdict, repairAuthorized=True, approvalRef='owner'))
            self.assertEqual(out['action'], action)
            self.assertEqual(out['canAdvance'], action == 'advance')

    def test_no_implicit_repair_or_third_round(self):
        self.assertEqual(decide(payload('Fail'))['action'],'needs_you')
        for n in range(4):
            out = decide(payload('Fail', repairAuthorized=True, approvalRef='owner', reworkCount=n))
            self.assertEqual(out['action'], 'rework' if n < 2 else 'needs_you')

    def test_item_precedence(self):
        for state, action in [('done','stop'), ('canceled','stop'),('needs-you','needs_you'),
                              ('planned','reconcile'),('waiting','wait')]:
            self.assertEqual(decide(payload(), native(state))['action'], action)
        self.assertEqual(decide(payload(waitReason='evidence'),native('waiting'))['action'],'advance')
        for changes in [dict(itemVersion=6), dict(pendingIntent='start'), dict(dispatchUnconfirmed=True),
                        dict(noRun=False), dict(approvalRequired=True), dict(paused=True), dict(blocker='quota')]:
            self.assertFalse(decide(payload(**changes))['canAdvance'])

    def test_jenkins_unknown_blocks_rework(self):
        data = payload('Fail', repairAuthorized=True, approvalRef='owner', requiredChecks=['qa','jenkins'],
                       **jenkins_payload())
        self.assertEqual(decide(data)['action'], 'rework')
        data['jenkinsOutput'] = 'JENKINS_RESULT=UNCONFIRMED'
        self.assertEqual(decide(data)['action'],'reconcile')

    def test_review_needs_bound_result(self):
        data = payload(requiredChecks=['qa','review'], implementerModel='gpt-6',reviewerModel='qwen4')
        self.assertFalse(decide(data)['canAdvance'])
        data['review'] = dict(originItem=265, revision='3', candidateDigest='mock#174',
                              evidence='report', reviewerModel='qwen4', verdict='Pass')
        self.assertTrue(decide(data)['canAdvance'])
        data['review']['revision'] = '2'
        self.assertFalse(decide(data)['canAdvance'])

    def test_live_replaces_cached_pass(self):
        self.orca.inboxes = [self.orca.inbox('Fail'),self.orca.inbox('Fail')]
        self.assertEqual(self.resume(payload())['action'], 'needs_you')
        self.orca.inboxes = [self.orca.inbox(),self.orca.inbox(replaced=True)]
        self.assertEqual(self.resume(payload())['action'], 'reconcile')

    def test_wait_then_delivered_without_resending(self):
        self.orca.inboxes = [self.orca.inbox(None)]
        data = payload()
        del data['qaReceiptLine'], data['qaAudit']
        sleeps = []
        out = self.resume(data, wait=5, sleep=sleeps.append, clock=lambda:0)
        self.assertTrue(out['canAdvance'])
        self.assertEqual(sleeps,[1])
        self.assertTrue(all(x[1] in ('chats','inbox','item') for x in self.orca.calls))

    def test_timeout_and_loss(self):
        self.orca.inboxes = [self.orca.inbox(None)] * 3
        ticks = [0]
        out = self.resume(payload(),wait=2,clock=lambda:ticks[0],sleep=lambda n:ticks.__setitem__(0,ticks[0]+n))
        self.assertTrue(out['timedOut'])
        self.orca = lambda *args: (_ for _ in ()).throw(RuntimeError('offline'))
        self.assertEqual(self.resume(payload())['action'], 'reconcile')

    def test_worker_paging_and_gate(self):
        data = payload(runId='run', taskId='task', noRun=False)
        worker = dict(runId='run',taskId='task',dispatchId='d1',terminalState='released',
                      workerState='succeeded',dispatchStatus='completed')
        self.orca.workers = [worker,dict(worker,dispatchId='d2',terminalState='active')]
        self.assertEqual(self.resume(data)['action'],'wait')
        self.orca.gates = [dict(status='pending')]
        self.assertEqual(self.resume(data)['action'],'needs_you')
        self.orca.gates = [dict(status='resolved')]
        self.orca.workers.pop()
        self.assertEqual(self.resume(data)['action'],'advance')
        worker['dispatchStatus'] = 'unknown'
        self.assertEqual(self.resume(data)['action'],'reconcile')

    def test_concurrent_claim_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = payload('Fail',repairAuthorized=True,approvalRef='owner')
            with ThreadPoolExecutor(max_workers=8) as pool:
                outputs = list(pool.map(lambda _: lc.reserve(data, decide(data), tmp),range(8)))
            self.assertEqual(sum(x.get('claimed',False) for x in outputs),1)
            self.assertEqual(lc.reserve(data, decide(data), tmp)['action'],'reconcile')
            self.assertNotIn('report.md', next(Path(tmp).iterdir()).read_text())

    def test_item_changed_while_reading(self):
        previous = self.orca
        def read(*args):
            value = previous(*args)
            previous.version = 8
            return value
        self.orca = read
        self.assertEqual(self.resume(payload())['action'], 'reconcile')

    def test_recover_does_not_trust_cached_native_or_qa(self):
        data = payload(native=native('done'))
        self.assertEqual(self.resume(data)['action'], 'advance')
        self.orca.status = 'canceled'
        self.assertEqual(self.resume(data)['action'], 'stop')

    def test_claim_only_after_live_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.orca.status = 'needs-you'
            self.assertEqual(self.resume(payload(),directory=tmp)['action'], 'needs_you')
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.orca.status = 'in-progress'
            self.assertTrue(self.resume(payload(),directory=tmp)['claimed'])
            self.assertEqual(self.resume(payload(),directory=tmp)['action'], 'reconcile')

    def test_cli_invalid_checkpoint_and_stop(self):
        for data, code in [({},1), (payload(native=native('done')),0), (payload(native=native()),0)]:
            p = subprocess.run([sys.executable,'-B',hc.__file__,'decide'],input=json.dumps(data),
                               capture_output=True,text=True)
            self.assertEqual(p.returncode,code)
            self.assertEqual(json.loads(p.stdout)['ok'],code==0)


if __name__ == '__main__':
    unittest.main()
