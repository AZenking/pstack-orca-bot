"""Decision and recovery for a single Orca checkpoint. No Orca mutation commands."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def decision(action, reason, **details):
    return dict(ok=action in ('advance', 'stop'), action=action, reason=reason,
                canAdvance=action == 'advance', **details)


def text(value):
    return isinstance(value, str) and bool(value.strip()) and value.strip().lower() not in ('unknown', 'null', '未知')


def validate(data):
    for k in ('originItem', 'itemVersion'):
        if type(data.get(k)) is not int or data[k] < 1:
            raise ValueError(f'缺少有效 {k}')
    if not text(data.get('revision')) or not text(data.get('expectedDigest')):
        raise ValueError('需要明确版次和候选摘要')
    if data['revision'] != data['revision'].strip():
        raise ValueError('需要明确版次和候选摘要')
    checks = data.get('requiredChecks')
    if not isinstance(checks, list) or not checks or any(c not in ('qa','jenkins','review') for c in checks):
        raise ValueError('原检查点须明确列出 requiredChecks')
    if len(set(checks)) != len(checks):
        raise ValueError('检查清单重复')
    if 'runId' in data and data.get('noRun'):
        raise ValueError('noRun 与 runId 冲突')
    for flag in ('paused', 'noRun', 'approvalRequired', 'repairAuthorized', 'dispatchUnconfirmed'):
        if flag in data and type(data[flag]) is not bool:
            raise ValueError('开关必须为布尔值')
    if 'runId' in data or 'taskId' in data:
        if not all(text(data.get(k)) and not data[k].startswith('-') for k in ('runId','taskId')):
            raise ValueError('有 Run 时必须同时指定 runId、taskId')
    if type(data.get('reworkCount')) is not int or data['reworkCount'] < 0:
        raise ValueError('缺少原任务累计返工次数 reworkCount')
    if 'qa' in checks and not text(data.get('qaRequestId')):
        raise ValueError('缺少原始 qaRequestId')


def decide(data, native, postflight):
    validate(data)
    item = native.get('item')
    if not isinstance(item, dict) or item.get('number') != data['originItem']:
        return decision('reconcile', 'Item 归属不明')
    status = str(item.get('status')).replace('_', '-')
    if status in ('done', 'canceled'):
        return decision('stop', '原 Item 已结束，禁止重派', itemStatus=status)
    if status == 'needs-you' or native.get('pendingGate') is True:
        return decision('needs_you', '原生审批待处理')
    if type(item.get('version')) is not int or item.get('version') != data['itemVersion']:
        return decision('reconcile', 'Item 已更新，重新读取检查点', currentVersion=item.get('version'))
    if status not in ('in-progress', 'waiting'):
        return decision('reconcile', 'Item 尚未启动或状态未知')
    if data.get('paused') is True:
        return decision('wait', '任务已暂停')
    if data.get('pendingIntent') or data.get('dispatchUnconfirmed'):
        return decision('reconcile', '上次派发结果不明，先核对请求回执')
    if 'runId' in data:
        if (native.get('runId'), native.get('taskId')) != (data['runId'], data['taskId']):
            return decision('reconcile', 'Run 或 Task 不匹配')
        if native.get('pendingGate') is not False:
            return decision('reconcile', '原生审批状态未知')
        state = native.get('execution')
        if state == 'active':
            return decision('wait', '原任务仍在执行，继续等待')
        if state != 'completed':
            return decision('reconcile', '原执行失败、失联或未确认终止，核对 Dispatch')
    elif data.get('noRun') is not True or any(k in native for k in ('runId','taskId','execution')):
        return decision('reconcile', '未核对原 Run，独立 Item 须明确 noRun')
    if status == 'waiting' and data.get('waitReason') != 'evidence':
        return decision('wait', '尚未确认 Item 等待原因已解除')
    if data.get('approvalRequired') and not text(data.get('approvalRef')):
        return decision('needs_you', '当前步骤缺少明确授权记录')
    if data.get('blocker') in ('permission', 'environment', 'quota'):
        return decision('needs_you', '权限、环境或配额阻塞，不计入代码返工')
    if data.get('blocker'):
        return decision('reconcile', '存在未处理阻塞')
    checks = set(data['requiredChecks'])
    audit = data.get('qaAudit')
    if 'qa' in checks:
        if not isinstance(audit, dict) or any(audit.get(k) != v for k, v in (
                ('requestId', data['qaRequestId']), ('originItem', data['originItem']),
                ('revision', data['revision']), ('candidateDigest', data['expectedDigest']))):
            return decision('reconcile', 'QA 审计缺失或请求绑定不匹配')
        if audit.get('supersededBy') or audit.get('state') in ('superseded', 'replacement_pending', 'canceled'):
            return decision('reconcile', '请求已关闭或替换，查找当前请求')
        if audit.get('state') in ('accepted', 'running', 'paused', 'no_reply'):
            return decision('wait', 'QA 尚未交付，沿用原请求')
    if 'jenkins' in checks and not data.get('jenkinsOutput'):
        return decision('reconcile', '需核对原构建，禁止重新触发')
    report = postflight(data)
    if set(report['checks']) != checks:
        return decision('reconcile', '实际检查与原检查点不一致')
    if report['candidateMatched'] is not True:
        return decision('reconcile', '候选快照已变更，旧证据失效')
    if 'qa' in checks and not report.get('delivered'):
        return decision('reconcile', '未核实本轮交付', errors=report['errors'])
    reviews = []
    if 'review' in checks:
        reviews = data.get('reviews', [data.get('review')])
        if not report.get('independentReview') or not reviews or not all(
                isinstance(r, dict) and text(r.get('evidence'))
                and r.get('candidateDigest') == data['expectedDigest']
                and all(r.get(k) == data[k] for k in ('originItem','revision'))
                and r.get('verdict') in ('Pass','Fail','Partial','Blocked') for r in reviews):
            return decision('reconcile', '独立审查结论、版本或证据不足')
        if len({r['verdict'] for r in reviews}) > 1:
            return decision('reconcile', '审查结论冲突，须核对证据并裁决')
    if report['errors'] != report.get('verdictErrors', []):
        return decision('reconcile', '存在未解决的核验错误', errors=report['errors'])
    verdicts = [report.get('verdict')] + [r['verdict'] for r in reviews]
    if 'Blocked' in verdicts or 'Partial' in verdicts:
        return decision('needs_you', '验收或审查受阻、不完整，需明确处理范围')
    if 'Fail' in verdicts:
        if data['reworkCount'] >= 2 or data.get('repairAuthorized') is not True or not text(data.get('approvalRef')):
            return decision('needs_you', '已达返工上限或未授权返工')
        return decision('rework', '当前版本有已核实的失败证据', nextRound=data['reworkCount'] + 1)
    if not report['ok']:
        return decision('reconcile', '核验未通过')
    return decision('advance', '本轮指定检查已通过，可复用证据', checks=report['checks'])


def read_orca(*args):
    cli = os.environ.get('ORCA_CLI_COMMAND') or ('orca-dev' if os.getenv('ORCA_DEV_REPO_ROOT')
                                                else 'orca-ide' if sys.platform.startswith('linux') else 'orca')
    proc = subprocess.run([cli, *args, '--json'], capture_output=True, timeout=20)
    if proc.returncode:
        raise RuntimeError('Orca 只读查询失败 ' + ' '.join(args[:2]))
    return json.loads(proc.stdout)['result']


def read_item(data, read):
    return read('bot','item','show',str(data['originItem']))['item']


def run_state(data, read):
    run, task = data['runId'], data['taskId']
    def query(command, *args):
        return read('orchestration', command, '--run', run, '--full', *args)
    gates = query('gate-list', '--task', task)
    tasks = query('task-list')
    if (gates['runId'] != run or tasks['runId'] != run or gates['count'] != len(gates['gates'])
            or tasks['count'] != len(tasks['tasks'])):
        raise ValueError('原生记录范围不完整')
    rows = [t for t in tasks['tasks'] if t['id'] == task and t['run_id'] == run]
    if len(rows) != 1:
        raise ValueError('原 Task 缺失或重复')
    if 'parentTask' in data and rows[0].get('parent_id') != data['parentTask']:
        raise ValueError('审查子任务归属不符')
    pending = any(g.get('status') != 'resolved' for g in gates['gates'])
    workers, seen, cursor = [], set(), []
    while True:
        page = query('worker-list', *cursor)
        if page['scope']['run'] != run:
            raise ValueError('Worker 所属 Run 不匹配')
        workers.extend(page['workers'])
        if not page['page']['hasMore']:
            break
        token = page['page']['nextCursor']
        if not text(token) or token in seen:
            raise ValueError('Worker 分页不完整')
        seen.add(token)
        cursor = ['--cursor', token]
    if len(workers) != page['page']['total'] or len({w['dispatchId'] for w in workers}) != len(workers):
        raise ValueError('Worker 快照不一致')
    related = [w for w in workers if w['taskId'] == task]
    if any(w['runId'] != run for w in related):
        raise ValueError('Dispatch 所属 Run 不匹配')
    # Only an explicit, fully settled retry chain can supersede failed attempts.
    effective = related
    chain = data.get('dispatchChain')
    if chain is not None:
        by_id = {w['dispatchId']: w for w in related}
        if (not isinstance(chain, list) or not chain or len(set(chain)) != len(chain)
                or set(chain) != set(by_id)
                or any(by_id[d]['terminalState'] != 'released'
                       or by_id[d]['dispatchStatus'] not in ('failed','stopped','canceled')
                       or by_id[d]['workerState'] not in ('failed','stopped','canceled')
                       for d in chain[:-1])):
            effective = []
        else:
            effective = [by_id[chain[-1]]]
    state = 'unknown'
    if any(w['terminalState'] == 'active' or w['workerState'] == 'running' for w in related):
        state = 'active'
    elif (rows[0]['status'] == 'completed' and effective
          and all(w['dispatchStatus'] == 'completed' and w['workerState'] == 'succeeded'
                  and w['terminalState'] in ('released','reclaimable','retained') for w in effective)):
        state = 'completed'
    return dict(runId=run, taskId=task, execution=state, pendingGate=pending,
                dispatchIds=sorted(w['dispatchId'] for w in related))


def refresh_qa(data, contract, read):
    # Read the original message and its answers from a single inbox snapshot.
    key = data['qaRequestId']
    from settings import settings
    chats = read('bot', 'chats', '--bot', settings()['qaBot'] or 'BrowserQA', '--all')['chats']
    sessions = {'orca_session_id:' + chat['id'] for chat in chats if not chat['closed']}
    messages = read('orchestration', 'inbox', '--limit', '4000', '--full')['messages']
    if 'expectedSupersedes' in data:
        originals = [contract.marker(m, 'QA_REQUEST ') for m in messages if m.get('id') == key]
        if (len(originals) != 1 or not originals[0]
                or originals[0].get('supersedes') != data['expectedSupersedes']):
            raise ValueError('QA 替代关系与检查点不符')
    rows = contract.audit(messages, sessions, {})
    previous = data.get('expectedSupersedes')
    if previous:
        predecessors = [r for r in rows if r['requestId'] == previous]
        if len(predecessors) != 1 or predecessors[0].get('supersededBy') != [key]:
            raise ValueError('旧请求缺失、协调者不符或存在竞争替代')
    matches = [r for r in rows if r['requestId'] == key]
    if len(matches) != 1:
        raise ValueError('当前可见范围内没有唯一目标请求')
    row = matches[0]
    fresh = dict(data, qaAudit=row, qaReceiptLine=None)
    if row['state'] == 'delivered':
        replies = []
        for msg in messages:
            payload = contract.parse(msg.get('payload'))
            if payload.get('requestId') == key and isinstance(payload.get('botAnswer'), dict):
                rec = contract.marker(msg, 'QA_RECEIPT ')
                if rec and rec.get('state') == 'delivered':
                    replies.append(msg)
        if not replies:
            raise ValueError('缺少实际交付消息')
        last = max(replies, key=lambda m: (m['created_at'], m.get('sequence') or 0))
        fresh['deliveryId'] = last['id']
        fresh['qaReceiptLine'] = next(line for line in last['body'].splitlines()
                                      if line.startswith('QA_RECEIPT '))
    return fresh


def recover(data, postflight, contract, read=read_orca):
    validate(data)
    item = read_item(data, read)
    native = dict(item=item)
    if item['status'] in ('done', 'canceled', 'needs-you', 'needs_you') or item['version'] != data['itemVersion']:
        return decide(data, native, postflight)
    if 'runId' in data:
        native.update(run_state(data, read))
    if ('qa' in data['requiredChecks'] and not native.get('pendingGate') and not data.get('paused')
            and native.get('execution', 'completed') == 'completed'):
        data = refresh_qa(data, contract(), read)
    result = decide(data, native, postflight)
    if result['action'] in ('advance','rework'):
        if 'qa' in data['requiredChecks']:
            current = refresh_qa(data, contract(), read)
            if any(current.get(k) != data.get(k) for k in ('qaAudit','qaReceiptLine','deliveryId')):
                return decision('reconcile', '核验期间 QA 回执已变化')
            result['deliveryId'] = data['deliveryId']
        latest = read_item(data, read)
        if latest['version'] != item['version'] or latest['status'] != item['status']:
            return decision('reconcile', '核验期间 Item 已变化')
        if 'runId' in data and run_state(data, read) != {k:v for k,v in native.items() if k != 'item'}:
            return decision('reconcile', '核验期间执行状态已变化')
        if data.get('worktree') and decide(data, native, postflight)['action'] != result['action']:
            return decision('reconcile', '核验期间工作区已变化')
    return result


def reserve(data, result, directory):
    """Only a local coordinator may claim a recommendation. Never retry a lost claim."""
    if result['action'] not in ('advance', 'rework'):
        return result
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077 or directory.stat().st_uid != os.getuid():
        raise ValueError('领取目录必须为当前用户所有且权限为 700')
    # One claim per original item/revision, independent of session, Run and changed inputs.
    key = json.dumps([data['originItem'], data['revision']], separators=(',', ':'))
    name = hashlib.sha256(key.encode()).hexdigest()
    try:
        with (directory / name).open('x') as out:
            json.dump(dict(item=data['originItem'], revision=data['revision'],
                           action=result['action'], createdAt=int(time.time())), out)
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError:
        return decision('reconcile', '本版已有领取记录，核对原意图和 Dispatch，禁止重发', claimId=name)
    return dict(result, claimed=True, claimId=name)


def resume(data, postflight, contract, *, wait, interval, directory=None,
           read=read_orca, clock=time.monotonic, sleep=time.sleep):
    if not 0 <= wait <= 3600 or not 1 <= interval <= 300:
        raise ValueError('wait 范围为 0–3600 秒，interval 范围为 1–300 秒')
    validate(data)
    deadline = clock() + wait
    while True:
        if wait and clock() >= deadline:
            return decision('reconcile', '等待超时，核对原任务，禁止重发', timedOut=True)
        try:
            result = recover(data, postflight, contract, read)
        except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            return decision('reconcile', '恢复记录缺失、不可读或格式无效，禁止重发', errorType=type(exc).__name__)
        if wait and clock() >= deadline and result['action'] in ('advance', 'rework', 'wait'):
            return decision('reconcile', '等待超时，核对原任务，禁止重发', timedOut=True)
        if result['action'] != 'wait' or not wait or data.get('paused'):
            if directory is not None:
                return reserve(data, result, directory)
            return result
        remaining = deadline - clock()
        if remaining <= 0:
            return decision('reconcile', '等待超时，核对原任务，禁止重发', timedOut=True)
        sleep(min(interval, remaining))
