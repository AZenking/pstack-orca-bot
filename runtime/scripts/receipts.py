"""Offline validation of optional BrowserQA messages."""
from collections import defaultdict
import json

BINDING = ('originItem', 'revision', 'candidateDigest')
VERDICTS = {'Pass', 'Fail', 'Partial', 'Blocked'}
ACTIVE = {'accepted', 'running', 'paused'}
END = {'delivered', 'canceled', 'superseded'}


def parse(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def marker(message, prefix):
    lines = [line[len(prefix):] for line in (message.get('body') or '').splitlines()
             if line.startswith(prefix)]
    if not lines:
        return None
    return parse(lines[0]) if len(lines) == 1 else {}


def binding_ok(data):
    return (isinstance(data, dict) and all(k in data for k in BINDING)
            and (data['originItem'] is None or type(data['originItem']) is int and data['originItem'] > 0)
            and all(isinstance(data[k], str) and data[k].strip() for k in BINDING[1:]))


def same_bot(from_handle, to_handle, owners):
    # A bot may run several chats: a request sent to one chat of the bot can be
    # answered from another chat of the same bot (Orca routes the reply by
    # request id). Only another bot's answer is a routing mistake.
    if owners is None:
        return from_handle == to_handle
    a, b = owners.get(from_handle), owners.get(to_handle)
    return a is not None and a == b


def classify(q, answers, owners=None):
    expected = marker(q, 'QA_REQUEST ')
    if expected is not None and not binding_ok(expected):
        return 'invalid_request', None
    state, verdict = 'no_reply', None
    for m in sorted(answers, key=lambda x: (x['created_at'], x.get('sequence') or 0)):
        if 'delivered_at' in m and not m['delivered_at']:
            return 'delivery_unconfirmed', None
        if not same_bot(m['from_handle'], q['to_handle'], owners) \
                or m.get('thread_id') != (q.get('thread_id') or q['id']):
            return 'routing_mismatch', None
        receipt = marker(m, 'QA_RECEIPT ')
        if receipt is None:
            if expected is None:
                state = 'legacy_reply' if state == 'no_reply' else state
            elif state not in END:
                state = 'unstructured'
            continue
        if (not binding_ok(receipt) or receipt.get('requestId') != q['id']
                or expected and any(expected[k] != receipt[k] for k in BINDING)):
            return 'binding_mismatch', None
        phase = receipt.get('state')
        if not isinstance(phase, str) or phase not in ACTIVE | END:
            return 'invalid_receipt', None
        if phase == 'delivered':
            if (not isinstance(receipt.get('verdict'), str) or receipt['verdict'] not in VERDICTS
                    or not isinstance(receipt.get('evidence'), str) or not receipt['evidence'].strip()):
                return 'invalid_receipt', None
            verdict = receipt['verdict']
        elif phase in END:
            if not receipt.get('reason'):
                return 'invalid_receipt', None
            verdict = None
        elif state in END:
            return 'conflicting_state', None
        state = phase
    return state, verdict


def audit(messages, sessions, senders, history=None, owners=None):
    history = history or {}
    answers = defaultdict(list)
    requests = {}
    for m in messages:
        if m['type'] in ('question', 'handoff') and m.get('to_handle') in sessions:
            requests[m['id']] = m
        payload = parse(m.get('payload'))
        if isinstance(payload.get('requestId'), str) and isinstance(payload.get('botAnswer'), dict):
            answers[payload['requestId']].append(m)
    # A newer version must name the old request explicitly. A same-chat follow-up
    # alone never replaces a candidate, and another sender cannot supersede it.
    replaced = defaultdict(list)
    for q in requests.values():
        meta = marker(q, 'QA_REQUEST ')
        if not binding_ok(meta) or not isinstance(meta.get('supersedes'), str):
            continue
        old = requests.get(meta['supersedes'])
        if not old or old['id'] == q['id'] or old['from_handle'] != q['from_handle']:
            continue
        old_meta = marker(old, 'QA_REQUEST ')
        if (binding_ok(old_meta) and meta['originItem'] is not None
                and meta['originItem'] == old_meta['originItem']
                and q['created_at'] >= old['created_at']):
            replaced[old['id']].append(q['id'])
    rows = []
    for key, q in requests.items():
        state, verdict = classify(q, answers[key], owners)
        binding = marker(q, 'QA_REQUEST ') or {}
        row = dict(requestId=key, created=q['created_at'], state=state,
                   fromHandle=q['from_handle'], sender=senders.get(q['from_handle'], 'unknown'),
                   answers=len(answers[key]), verdict=verdict,
                   originItem=binding.get('originItem'), revision=binding.get('revision'),
                   candidateDigest=binding.get('candidateDigest'))
        if key in replaced:
            row['supersededBy'] = replaced[key]
            if state in ACTIVE | {'no_reply'}:
                row['state'] = 'replacement_pending'
        if state in ('legacy_reply', 'no_reply') and key in history:
            row.update(history[key])
        rows.append(row)
    return sorted(rows, key=lambda r: r['created'])


def check_draft(q, body, row=None, owners=None):
    # Validate the exact intended destination before the Bot calls orchestration reply.
    draft = dict(body=body, created_at='', from_handle=q['to_handle'],
                 thread_id=q.get('thread_id') or q['id'])
    state, _ = classify(q, [draft], owners)
    if state not in ACTIVE | END:
        raise ValueError('draft does not match request')
    if row and row.get('supersededBy') and state != 'superseded':
        raise ValueError('a newer request replaced this candidate')
    if row and row['state'] == 'delivered' and state in ACTIVE:
        raise ValueError('cannot reopen a completed request with an acknowledgement')
    return state
