import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "scripts"))
import harness_check as hc


def init_repo(path):
    subprocess.run(['git', 'init', str(path)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(path), 'config', 'user.email', 'test@example.invalid'], check=True)
    subprocess.run(['git', '-C', str(path), 'config', 'user.name', 'Test'], check=True)
    (path / 'app.txt').write_text('v1\n')
    subprocess.run(['git', '-C', str(path), 'add', 'app.txt'], check=True)
    subprocess.run(['git', '-C', str(path), 'commit', '-m', 'init'], check=True, capture_output=True)


def qa_payload(digest='sst-build-174', verdict='Pass', state='delivered'):
    binding = dict(requestId='msg_10', originItem=265, revision='3', candidateDigest=digest)
    rec = dict(binding, state=state, verdict=verdict, evidence='report.md')
    if state in ('canceled', 'superseded'):
        rec['reason'] = 'replaced'
    return dict(qaRequestId='msg_10', originItem=265, revision='3', expectedDigest=digest,
                qaReceiptLine='QA_RECEIPT ' + json.dumps(rec),
                qaAudit=dict(binding, state=state, verdict=verdict if state == 'delivered' else None))


def jenkins_payload(sha='a' * 40):
    return dict(targetSha=sha, jenkinsJob='mock', jenkinsBuild=174,
                jenkinsOutput='JENKINS_JOB=mock\nJENKINS_BUILD=#174\nJENKINS_IDENTITY=CORROBORATED\n'
                              'JENKINS_RESULT=SUCCESS\nJENKINS_CHECKED_OUT_SHA=' + sha + '\n')


class HarnessCheckTests(unittest.TestCase):
    def test_preflight_routing_and_expert_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            routing = Path(tmp) / 'routing.md'
            routing.write_text(
                '- `paused_providers`: 无\n'
                '- 配额实况：`claude-opus-5-5` 约 2026-12-17 15:44（+08:00）重置\n'
            )

            class Args:
                routing_file = str(routing)
                worktree = None
                role = 'implementer'
                now_iso = '2026-12-15T22:00:00+08:00'
                expert = False
                checkpoint_text = ''
                agent = 'omp'
                model = 'example-provider/step-5'
                effort = 'medium'

            self.assertTrue(hc.run_preflight(Args)['ok'])

            Args.model = 'example-provider/deepseek-flash'
            self.assertFalse(hc.run_preflight(Args)['ok'])

            Args.agent = 'codex'
            Args.model = 'codex/gpt-6.2-sol'
            Args.effort = 'high'
            self.assertFalse(hc.run_preflight(Args)['ok'])

            Args.model = 'gpt-6.2-sol'
            Args.effort = None
            self.assertFalse(hc.run_preflight(Args)['ok'])

            Args.effort = 'high'
            self.assertTrue(hc.run_preflight(Args)['ok'])

            Args.agent = 'antigravity'
            Args.model = 'claude-opus-5-5'
            Args.effort = 'high'
            self.assertFalse(hc.run_preflight(Args)['ok'])

            Args.now_iso = '2026-12-18T10:00:00+08:00'
            self.assertTrue(hc.run_preflight(Args)['ok'])

            Args.expert = True
            Args.checkpoint_text = 'origin=run_1 expert=reserved'
            self.assertFalse(hc.run_preflight(Args)['ok'])

    def test_pickup_detects_untracked_and_staged_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            init_repo(repo)
            snap1 = hc.workspace_snapshot(repo)
            self.assertTrue(snap1['clean'])

            class PickArgs:
                worktree = str(repo)
                expected_digest = snap1['candidateDigest']

            self.assertTrue(hc.run_pickup(PickArgs)['ok'])

            (repo / 'extra.txt').write_text('dirty\n')
            pick2 = hc.run_pickup(PickArgs)
            self.assertFalse(pick2['ok'])
            self.assertTrue(pick2['drifted'])

    def test_postflight_independence_qa_and_jenkins(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            init_repo(repo)
            digest = hc.workspace_snapshot(repo)['candidateDigest']

            bad_family = hc.run_postflight({
                'implementerModel': 'example-provider/step-5',
                'reviewerModel': 'omp · example-provider/step-5',
            })
            self.assertFalse(bad_family['ok'])
            self.assertEqual(bad_family['independentReview'], False)

            good = hc.run_postflight({
                'implementerModel': 'example-provider/step-5',
                'reviewerModel': 'alibaba-token-plan/qwen4-max',
                'worktree': str(repo),
                'expectedDigest': digest,
                **qa_payload(digest=digest),
                **jenkins_payload(hc.workspace_snapshot(repo)['headSha']),
            })
            self.assertTrue(good['ok'], good['errors'])
            self.assertEqual(good['independentReview'], True)

            bad_jenkins = hc.run_postflight({
                'implementerModel': 'example-provider/step-5',
                'reviewerModel': 'zhipu-coding-plan/glm-5.4',
                'jenkinsOutput': 'JENKINS_IDENTITY=UNCONFIRMED\nJENKINS_RESULT=UNCONFIRMED\n',
            })
            self.assertFalse(bad_jenkins['ok'])


    def test_wrong_or_missing_binding(self):
        for key, wrong in [('qaRequestId', 'msg_old'), ('originItem', 266), ('originItem', True),
                           ('revision', '2'), ('revision', 3), ('expectedDigest', 'other')]:
            for remove in (True, False):
                with self.subTest(key=key, remove=remove):
                    data = qa_payload()
                    if remove:
                        del data[key]
                    else:
                        data[key] = wrong
                    self.assertFalse(hc.run_postflight(data)['ok'])

    def test_receipt_is_not_acceptance(self):
        for verdict in ('Pass', 'Fail', 'Partial', 'Blocked'):
            with self.subTest(verdict=verdict):
                out = hc.run_postflight(qa_payload(verdict=verdict))
                self.assertTrue(out['receiptValid'])
                self.assertTrue(out['delivered'])
                self.assertEqual(out['verdict'], verdict)
                self.assertEqual(out['ok'], verdict == 'Pass')
                self.assertEqual(out['qaPassed'], out['ok'])

    def test_inactive_or_unconfirmed(self):
        for state in ('accepted', 'running', 'paused', 'canceled', 'superseded'):
            data = qa_payload(state=state)
            out = hc.run_postflight(data)
            self.assertFalse(out['ok'])
            self.assertFalse(out['delivered'])
        for override in ({'supersededBy': ['msg_11']}, {'state': 'delivery_unconfirmed'},
                         {'state': 'routing_mismatch'}, {'revision': '2'}, {'verdict': 'Fail'},
                         {'requestId': 'msg_other'}, {'candidateDigest': 'old'}):
            data = qa_payload()
            data['qaAudit'].update(override)
            self.assertFalse(hc.run_postflight(data)['ok'])
        data = qa_payload()
        del data['qaAudit']
        self.assertFalse(hc.run_postflight(data)['ok'])

    def test_malformed_and_duplicate_receipt(self):
        line = qa_payload()['qaReceiptLine']
        for bad in (None, {}, 'prefix ' + line, line + '\n' + line, line + ' junk',
                    line.replace('report.md', ' '), line.replace('"Pass"', '"Fail", "verdict": "Pass"')):
            self.assertFalse(hc.run_postflight(dict(qa_payload(), qaReceiptLine=bad))['ok'])
        self.assertFalse(hc.run_postflight(qa_payload('unknown'))['ok'])

    def test_empty_and_missing_required_checks(self):
        for payload in ({}, {'unexpected': 1}, {'requiredChecks': ['qa']},
                        dict(qa_payload(), requiredChecks=['qa', 'jenkins']),
                        dict(qa_payload(), requiredChecks=['unknown']),
                        dict(qa_payload(), targetSha='a' * 40), {'expectedDigest': 'abc'}):
            self.assertFalse(hc.run_postflight(payload)['ok'])

    def test_jenkins_binding(self):
        data = jenkins_payload()
        self.assertTrue(hc.run_postflight(data)['ok'])
        for fields in (dict(jenkinsJob='wrong'), dict(jenkinsBuild=175), dict(targetSha='a'),
                       dict(targetSha='b'*40), dict(jenkinsOutput=None),
                       dict(jenkinsOutput='JENKINS_RESULT=FAILURE\n' + data['jenkinsOutput'])):
            self.assertFalse(hc.run_postflight(dict(data, **fields))['ok'])

    def test_local_candidate_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            init_repo(repo)
            snap = hc.workspace_snapshot(repo)
            for digest in (snap['headSha'], snap['candidateDigest']):
                data = dict(qa_payload(digest), worktree=str(repo))
                self.assertTrue(hc.run_postflight(data)['ok'])
                (repo / 'app.txt').write_text('changed')
                out = hc.run_postflight(data)
                self.assertTrue(out['delivered'])
                self.assertFalse(out['candidateMatched'])
                self.assertFalse(out['qaPassed'])
                self.assertFalse(out['ok'])
                (repo / 'app.txt').write_text('v1\n')
            self.assertFalse(hc.run_postflight(qa_payload(snap['candidateDigest']))['ok'])

    def test_cli_pickup_replays_checkpoint_without_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            init_repo(repo)
            data = qa_payload(hc.workspace_snapshot(repo)['candidateDigest'])
            def pickup():
                result = subprocess.run([sys.executable, '-B', hc.__file__, 'pickup', '--worktree',
                                         str(repo), '--input', '-'], input=json.dumps(data),
                                        capture_output=True, text=True)
                return result.returncode, json.loads(result.stdout)
            self.assertEqual(pickup()[0], 0)
            data['qaAudit']['supersededBy'] = ['msg_new']
            self.assertEqual(pickup()[0], 1)
            del data['qaAudit']['supersededBy']
            (repo / 'app.txt').write_text('v2')
            subprocess.run(['git', '-C', str(repo), 'add', 'app.txt'], check=True)
            code, out = pickup()
            self.assertEqual(code, 1)
            self.assertTrue(out['drifted'])


    def test_cross_bot_different_commits(self):
        for sha, expected in [('a' * 40, True), ('b' * 40, False)]:
            data = dict(qa_payload(sha), **jenkins_payload(), requiredChecks=['qa', 'jenkins'])
            self.assertEqual(hc.run_postflight(data)['ok'], expected)

    def test_checkout_must_cover_local_qa_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            init_repo(repo)
            for dirty in (False, True):
                if dirty:
                    (repo / 'app.txt').write_text('uncommitted')
                snap = hc.workspace_snapshot(repo)
                for target in ('b' * 40, snap['headSha']):
                    data = dict(qa_payload(snap['candidateDigest']), worktree=str(repo),
                                **jenkins_payload(target))
                    out = hc.run_postflight(data)
                    self.assertTrue(out['qaPassed'])
                    self.assertEqual(out['ok'], not dirty and target == snap['headSha'])

    def test_remote_build_binding(self):
        for digest in ('mock#174', 'mock#175', 'other#174', 'sst-build-174'):
            data = dict(qa_payload(digest), **jenkins_payload())
            self.assertEqual(hc.run_postflight(data)['ok'], digest == 'mock#174')

    def test_snapshot_handles_subdirectories_links_and_executable_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            init_repo(repo)
            sub = repo / 'sub'
            sub.mkdir()
            file = repo / 'a'
            file.write_text('same')
            (repo / 'b').write_text('same')
            link = sub / 'link'
            link.symlink_to('../a')
            first = hc.workspace_snapshot(repo)['candidateDigest']
            self.assertEqual(hc.workspace_snapshot(sub)['candidateDigest'], first)
            link.unlink()
            link.symlink_to('../b')
            second = hc.workspace_snapshot(repo)['candidateDigest']
            self.assertNotEqual(first, second)
            file.chmod(0o755)
            self.assertNotEqual(second, hc.workspace_snapshot(repo)['candidateDigest'])

    def test_browserqa_native_audit_and_replacement(self):
        import importlib.util
        path = Path(hc.__file__).with_name('receipts.py')
        spec = importlib.util.spec_from_file_location('native_receipts', path)
        native = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(native)
        data = qa_payload()
        binding = dict(originItem=265, revision='3', candidateDigest=data['expectedDigest'])
        req = dict(id='msg_10', type='question', from_handle='owner', to_handle='qa',
                   created_at='2026-12-01', body='QA_REQUEST ' + json.dumps(binding))
        reply = dict(id='reply', type='status', thread_id='msg_10', from_handle='qa',
                     created_at='2026-12-02', body=data['qaReceiptLine'],
                     payload=dict(requestId='msg_10', botAnswer={}))
        replacement = dict(req, id='msg_11', created_at='2026-12-03',
                           body='QA_REQUEST ' + json.dumps(dict(binding, revision='4', supersedes='msg_10')))
        for messages, valid in [([req, reply], True), ([req, reply, replacement], False),
                                ([req, dict(reply, from_handle='other')], False)]:
            data['qaAudit'] = native.audit(messages, {'qa'}, {'owner': 'open'})[0]
            self.assertEqual(hc.run_postflight(data)['ok'], valid)

    def test_nullable_item_and_unknown_candidate(self):
        data = qa_payload()
        data['originItem'] = data['qaAudit']['originItem'] = None
        data['qaReceiptLine'] = data['qaReceiptLine'].replace('265', 'null')
        self.assertTrue(hc.run_postflight(data)['ok'])
        out = hc.run_postflight(qa_payload('unknown', 'Blocked'))
        self.assertTrue(out['delivered'])
        self.assertFalse(out['ok'])


if __name__ == '__main__':
    unittest.main()
