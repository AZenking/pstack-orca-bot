"""Pstack checks, decision and recovery. Only recover --claim writes local state."""
import argparse
from datetime import datetime, timezone
import hashlib
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import subprocess
import sys

DEFAULT_ROUTING = Path(__file__).resolve().parents[1] / 'model-routing.md'


def git(worktree, *args, binary=False):
    proc = subprocess.run(['git', '--no-optional-locks', '-C', str(worktree), *args], capture_output=True, timeout=15)
    if proc.returncode:
        err = proc.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(f'git {" ".join(args)} failed: {err}')
    return proc.stdout if binary else proc.stdout.decode('utf-8', errors='replace')


def workspace_snapshot(worktree):
    wt = Path(worktree)
    if not wt.exists():
        raise ValueError(f'worktree does not exist: {worktree}')
    wt = Path(git(wt, 'rev-parse', '--show-toplevel').rstrip('\n'))
    head_sha = git(wt, 'rev-parse', 'HEAD').strip()
    status_raw = git(wt, 'status', '--porcelain=v1', '-uall')
    status_lines = [line for line in status_raw.splitlines() if line]
    changed_files = []
    h = hashlib.sha256()
    h.update(f'HEAD:{head_sha}\n'.encode('utf-8'))

    # Hash tracked staged + unstaged diffs in binary mode so whitespace/binary changes never collide
    staged = git(wt, 'diff', '--cached', '--binary', binary=True)
    unstaged = git(wt, 'diff', '--binary', binary=True)
    h.update(b'STAGED:')
    h.update(hashlib.sha256(staged).digest())
    h.update(b'UNSTAGED:')
    h.update(hashlib.sha256(unstaged).digest())

    untracked = git(wt, 'ls-files', '--others', '--exclude-standard', '-z', binary=True)
    untracked_paths = sorted(os.fsdecode(p) for p in untracked.split(b'\x00') if p)
    for rel in untracked_paths:
        changed_files.append(f'?? {rel}')
        fpath = wt / rel
        h.update(os.fsencode(f'UNTRACKED:{rel}:'))
        if fpath.is_symlink():
            h.update(b'LINK:' + hashlib.sha256(os.fsencode(os.readlink(fpath))).digest())
        elif fpath.is_file():
            if fpath.stat().st_mode & 0o111:
                h.update(b'EXEC:')
            h.update(hashlib.sha256(fpath.read_bytes()).digest())
        else:
            h.update(b'<nonfile>')

    for line in status_lines:
        if not line.startswith('?? '):
            changed_files.append(line)

    return {
        'headSha': head_sha,
        'clean': len(status_lines) == 0,
        'statusLines': status_lines,
        'changedFiles': sorted(set(changed_files)),
        'candidateDigest': 'sha256:' + h.hexdigest(),
    }


def parse_routing(path):
    text = Path(path).read_text(encoding='utf-8')
    paused = []
    m_paused = re.search(r'^\s*-\s*`paused_providers`\s*:\s*(.+)$', text, re.M)
    if m_paused:
        val = m_paused.group(1).strip()
        if not val.startswith(('无', 'none', 'None')):
            for tok in re.findall(r'`([^`]+)`', val):
                paused.append(tok)
            if not paused:
                paused = [x.strip() for x in val.split(',') if x.strip()]

    claude_reset_iso = None
    m_reset = re.search(r'`claude-opus-5-5`[^0-9]*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})（([+-]\d{2}:\d{2})）', text)
    if m_reset:
        dt_part = m_reset.group(1).replace(' ', 'T') + ':00' + m_reset.group(2)
        claude_reset_iso = dt_part
    return {'pausedProviders': paused, 'antigravityClaudeResetIso': claude_reset_iso}


def model_family(model_id):
    if not model_id or not isinstance(model_id, str):
        return 'unknown'
    s = model_id.strip()
    if '·' in s:
        s = s.split('·', 1)[1].strip()
    if '/' in s:
        s = s.split('/', 1)[1].strip()
    low = s.lower()
    if low.startswith('step-'):
        return 'stepfun'
    if low.startswith('qwen'):
        return 'alibaba'
    if low.startswith('glm-'):
        return 'zhipu'
    if low.startswith('minimax-'):
        return 'minimax'
    if low.startswith('deepseek-'):
        return 'deepseek'
    if low.startswith('gpt-'):
        return 'openai'
    if low.startswith('claude-'):
        return 'anthropic'
    if low.startswith('gemini-'):
        return 'google'
    return 'unknown'


def run_preflight(args):
    routing = parse_routing(args.routing_file)
    errors = []
    warnings = []
    agent = (args.agent or '').strip()
    model = (args.model or '').strip()
    effort = (args.effort or '').strip() or None

    if not agent or not model:
        errors.append('缺少 --agent 或 --model')

    for pat in routing['pausedProviders']:
        prefix = pat.rstrip('*')
        if prefix and model.startswith(prefix):
            errors.append(f'渠道已熔断暂停: {pat}')

    if agent in ('codex', 'antigravity') and '/' in model:
        errors.append(f'{agent} 的 --model 必须去掉前缀，收到: {model}')
    if agent == 'omp' and '/' not in model:
        warnings.append(f'omp 模型通常需要渠道前缀，收到: {model}')
    if agent == 'codex' and not effort:
        errors.append('codex 必须显式传入 --effort')

    bare = model.split('/', 1)[-1].lower()
    if bare in ('deepseek-flash', 'deepseek-v4.1-flash') and effort == 'medium':
        errors.append(f'{model} 不支持 medium 档位（仅支持 low / high）')
    if bare in ('gemini-4-carbon', 'claude-opus-5-5', 'claude-sonnet-5-5') and effort in ('xhigh', 'max', 'ultra'):
        errors.append(f'{model} 至多支持 high 档位，禁止使用 {effort}')
    if effort in ('max', 'ultra', 'persistent'):
        errors.append(f'默认禁止使用 {effort} 档位')

    if agent == 'antigravity' and bare.startswith('claude-') and routing['antigravityClaudeResetIso']:
        now_dt = (datetime.fromisoformat(args.now_iso) if args.now_iso
                  else datetime.now(timezone.utc).astimezone())
        reset_dt = datetime.fromisoformat(routing['antigravityClaudeResetIso'])
        if now_dt < reset_dt:
            errors.append(f'antigravity Claude 系配额未到重置时间 ({routing["antigravityClaudeResetIso"]})')

    if args.expert:
        ckpt = args.checkpoint_text or ''
        if 'expert=reserved' in ckpt or 'expert=used' in ckpt:
            errors.append('原任务检查点已记录专家占用（expert=reserved/used），禁止重复派发自动专家')

    snapshot = workspace_snapshot(args.worktree) if args.worktree else None
    return {
        'ok': len(errors) == 0,
        'errors': errors,
        'warnings': warnings,
        'agent': agent,
        'model': model,
        'family': model_family(model),
        'effort': effort,
        'snapshot': snapshot,
    }


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('JSON 含重复字段')
        obj[key] = value
    return obj


def read_payload(source):
    raw = sys.stdin.read() if source == '-' else Path(source).read_text(encoding='utf-8')
    data = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError('检查输入必须是 JSON 对象')
    return data


def known(value):
    return isinstance(value, str) and value.strip().lower() not in ('', 'unknown', 'null', '未知')


def snapshot_matches(snapshot, expected):
    return (expected == snapshot['candidateDigest']
            or (snapshot['clean'] and expected == snapshot['headSha']))


def run_pickup(args):
    source = getattr(args, 'input', None)
    if source:
        data = read_payload(source)
        expected = data.get('expectedDigest')
        if not known(expected) or (args.expected_digest is not None and args.expected_digest != expected):
            raise ValueError('检查点缺少候选摘要或与 --expected-digest 冲突')
        result = run_postflight(dict(data, worktree=args.worktree))
        result.update(drifted=not result['candidateMatched'], expectedDigest=expected,
                      **result['snapshot'])
        return result

    snap = workspace_snapshot(args.worktree)
    expected = args.expected_digest
    drifted = expected is not None and not snapshot_matches(snap, expected)
    return dict(ok=not drifted, drifted=drifted, expectedDigest=expected, **snap)


@lru_cache(maxsize=1)
def browserqa_contract():
    # Reuse the BrowserQA wire contract. No call to collect(), Orca or the network.
    from importlib.util import module_from_spec, spec_from_file_location
    path = Path(__file__).with_name('receipts.py')
    spec = spec_from_file_location('browserqa_receipts', path)
    receipts = module_from_spec(spec)
    spec.loader.exec_module(receipts)
    return receipts


def check_qa(data, candidate_matched, errors, verdict_errors):
    receipts = browserqa_contract()
    result = dict(receiptValid=False, delivered=False, verdict=None, qaPassed=False)
    req_id = data.get('qaRequestId')
    binding = {k: data[k] for k in ('originItem', 'revision') if k in data}
    binding['candidateDigest'] = data.get('expectedDigest')
    if not known(req_id) or not receipts.binding_ok(binding) or not known(binding['revision']):
        errors.append('缺少有效的原请求 ID、originItem、revision 或 expectedDigest')
        return result
    line = data.get('qaReceiptLine')
    prefix = 'QA_RECEIPT '
    if not isinstance(line, str) or not line.startswith(prefix) or len(line.splitlines()) != 1:
        errors.append('需要单行 QA_RECEIPT')
        return result
    try:
        rec = json.loads(line[len(prefix):], object_pairs_hook=unique_object)
        request = dict(id=req_id, to_handle='browserqa', body='QA_REQUEST ' + json.dumps(binding))
        state = receipts.check_draft(request, line)
    except (ValueError, TypeError):
        errors.append('回执格式、状态、证据或请求绑定无效')
        return result
    result.update(receiptValid=True, state=state)
    row = data.get('qaAudit')
    if (not receipts.binding_ok(row) or row.get('requestId') != req_id
            or any(row[k] != binding[k] for k in receipts.BINDING)):
        errors.append('缺少当前请求的 BrowserQA 审计记录或绑定不匹配')
        return result
    if row.get('supersededBy') or data.get('supersededBy'):
        errors.append('请求已被新版替代，原回执不可复用')
        return result
    if state != 'delivered' or row.get('state') != state or row.get('verdict') != rec['verdict']:
        errors.append('BrowserQA 未交付或审计状态、结论与回执不一致')
        return result
    verdict = rec['verdict']
    result.update(delivered=True, verdict=verdict, qaPassed=candidate_matched and verdict == 'Pass')
    if verdict != 'Pass':
        verdict_errors.append(f'BrowserQA 已交付，验收结论为 {verdict}')
    return result


def check_jenkins(data, errors):
    output = data.get('jenkinsOutput')
    if not isinstance(output, str):
        errors.append('缺少 Jenkins 构建输出')
        return
    fields = {}
    for line in output.splitlines():
        key, sep, value = line.partition('=')
        if sep and key in {'JENKINS_JOB', 'JENKINS_BUILD', 'JENKINS_RESULT',
                           'JENKINS_IDENTITY', 'JENKINS_CHECKED_OUT_SHA'}:
            if key in fields:
                errors.append(f'Jenkins 输出含重复字段 {key}')
                return
            fields[key] = value.strip()
    job, number = data.get('jenkinsJob'), data.get('jenkinsBuild')
    if not known(job) or fields.get('JENKINS_JOB') != job:
        errors.append('Jenkins Job 缺失或不匹配')
    if type(number) is not int or number <= 0 or fields.get('JENKINS_BUILD') != f'#{number}':
        errors.append('Jenkins 构建号缺失或不匹配')
    if fields.get('JENKINS_RESULT') != 'SUCCESS':
        errors.append('Jenkins 构建未成功')
    if fields.get('JENKINS_IDENTITY') not in ('QUEUE', 'REQUEST_ID', 'CORROBORATED'):
        errors.append('Jenkins 归属未确认')
    target = data.get('targetSha')
    if (not known(target) or not re.fullmatch('[0-9a-fA-F]{40}', target)
            or fields.get('JENKINS_CHECKED_OUT_SHA', '').lower() != target.lower()):
        errors.append('Jenkins 缺少完整目标 SHA 或检出版本不符')


def run_postflight(payload):
    errors = []
    groups = {
        'qa': {'qaRequestId', 'qaReceiptLine', 'qaAudit'},
        'jenkins': {'jenkinsOutput', 'targetSha', 'jenkinsJob', 'jenkinsBuild'},
        'review': {'implementerModel', 'reviewerModel', 'reviews', 'requiredReviewers', 'review'},
    }
    required = payload.get('requiredChecks', [])
    if not isinstance(required, list) or not all(isinstance(k, str) and k in groups for k in required):
        errors.append('requiredChecks 仅支持 qa、jenkins、review')
        required = []
    checks = {k for k, keys in groups.items() if keys.intersection(payload)} | set(required)
    if not checks:
        errors.append('未指定交付检查，单独核对快照请使用 pickup')

    impl_family = model_family(payload.get('implementerModel'))
    rev_family = model_family(payload.get('reviewerModel'))
    independent = None
    if 'review' in checks:
        count = payload.get('requiredReviewers', 1)
        panel = payload.get('reviews')
        independent = False
        if type(count) is not int or count < 1:
            errors.append('审查人数无效')
        elif 'reviews' in payload or count > 1:
            if (not isinstance(panel, list) or len(panel) != count or 'review' in payload
                    or not all(isinstance(r, dict) for r in panel)):
                errors.append('审查报告数量或格式不符')
            elif not all(all(known(r.get(key)) for r in panel)
                         and len({r[key].strip() for r in panel}) == count
                         for key in ('dispatchId', 'reviewerId', 'evidence')):
                errors.append('审查者、执行记录或证据缺失或重复')
            elif any(r.get('candidateDigest') != payload.get('expectedDigest')
                     or any(r.get(k) != payload.get(k) for k in ('originItem', 'revision'))
                     or r.get('verdict') not in ('Pass','Fail','Partial','Blocked') for r in panel):
                errors.append('审查版本或结论不符')
            else:
                independent = impl_family != 'unknown' and all(
                    model_family(r.get('reviewerModel')) not in ('unknown', impl_family) for r in panel)
        else:
            independent = 'unknown' not in (impl_family, rev_family) and impl_family != rev_family
            if 'review' in payload and (not isinstance(payload['review'], dict)
                    or payload['review'].get('reviewerModel') != payload.get('reviewerModel')):
                independent = False
        if not independent:
            errors.append('无法确认实施与审查来自不同模型厂商')

    snapshot = None
    expected = payload.get('expectedDigest')
    matched = None
    if 'worktree' in payload:
        if not known(payload['worktree']):
            raise ValueError('worktree 必须是非空路径')
        snapshot = workspace_snapshot(payload['worktree'])
        matched = snapshot_matches(snapshot, expected)
        if not matched:
            errors.append('工作区缺少快照基准或候选版本已漂移')
    elif 'qa' in checks or 'expectedDigest' in payload:
        matched = known(expected) and not expected.strip().lower().startswith('sha256:')
        if not matched:
            errors.append('未知候选不能通过验收，本地快照需提供 worktree')

    verdict_errors = []
    if independent and isinstance(payload.get('reviews'), list):
        for review in payload['reviews']:
            if review['verdict'] != 'Pass':
                verdict_errors.append(f"Review {review['dispatchId']} 结论为 {review['verdict']}")
    qa = check_qa(payload, matched, errors, verdict_errors) if 'qa' in checks else {}
    if 'jenkins' in checks:
        check_jenkins(payload, errors)
        target = payload.get('targetSha')
        if snapshot is not None:
            if not snapshot['clean'] or not known(target) or snapshot['headSha'] != target.lower():
                errors.append('本地候选包含未提交改动或 HEAD 与构建目标不符，不能合并验收')
        elif known(expected):
            if re.fullmatch('[a-fA-F0-9]{40}', expected):
                if not known(target) or target.lower() != expected.lower():
                    errors.append('Jenkins 目标与候选提交不一致')
            elif expected != f"{payload.get('jenkinsJob')}#{payload.get('jenkinsBuild')}":
                errors.append('远程候选与 Jenkins Job 和构建号不一致')
    errors.extend(verdict_errors)
    return dict(ok=not errors, errors=errors, verdictErrors=verdict_errors, checks=sorted(checks), implementerFamily=impl_family,
                reviewerFamily=rev_family, independentReview=independent, snapshot=snapshot,
                candidateMatched=matched, **qa)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_pre = sub.add_parser('preflight')
    p_pre.add_argument('--agent', required=True)
    p_pre.add_argument('--model', required=True)
    p_pre.add_argument('--effort')
    p_pre.add_argument('--role')
    p_pre.add_argument('--worktree')
    p_pre.add_argument('--expert', action='store_true')
    p_pre.add_argument('--checkpoint-text', default='')
    p_pre.add_argument('--now-iso')
    p_pre.add_argument('--routing-file', default=str(DEFAULT_ROUTING))

    p_pick = sub.add_parser('pickup')
    p_pick.add_argument('--worktree', required=True)
    p_pick.add_argument('--expected-digest')
    p_pick.add_argument('--input', help='重新核验交接记录，- 表示标准输入')

    p_post = sub.add_parser('postflight')
    p_post.add_argument('--input', default='-')

    for name in ('decide', 'recover'):
        cmd = sub.add_parser(name)
        cmd.add_argument('--input', default='-')
        if name == 'recover':
            cmd.add_argument('--wait', type=int, default=0)
            cmd.add_argument('--interval', type=int, default=15)
            cmd.add_argument('--claim', action='store_true', help='原协调者领取本版唯一的本地处理权')

    args = parser.parse_args()
    if args.cmd == 'preflight':
        res = run_preflight(args)
    elif args.cmd == 'pickup':
        res = run_pickup(args)
    elif args.cmd == 'postflight':
        res = run_postflight(read_payload(args.input))
    else:
        import lifecycle
        data = read_payload(args.input)
        if args.cmd == 'decide':
            native = data.get('native')
            if not isinstance(native, dict):
                raise ValueError('离线判断需要 native 快照')
            res = lifecycle.decide(data, native, run_postflight)
        else:
            directory = Path(__file__).resolve().parents[2] / '.pstack-local' / 'claims' if args.claim else None
            res = lifecycle.resume(data, run_postflight, browserqa_contract, wait=args.wait,
                                   interval=args.interval, directory=directory)
        res['source'] = 'offline' if args.cmd == 'decide' else 'orca'


    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('ok') else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({'ok': False, 'errors': [str(exc)]}, ensure_ascii=False))
        sys.exit(1)
