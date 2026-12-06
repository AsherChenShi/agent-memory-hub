"""Deterministic relationships between immutable episode evidence."""
from collections import defaultdict
import json
import re

from memory_episodes import digest

DECISION = re.compile(r"(?im)^\s*(?:(?:我(?:们)?(?:决定|确认采用)|决定|确认采用|最终采用)\s*[：:]?\s*"
                      r"|(?:we decided to|i decided to|decision:)\s+)([^\r\n]{4,220})")


def evidence_ref(event):
    return event['session_id'] + ':' + event['event_id']


def command(event):
    try:
        payload = json.loads(event['content'])
    except ValueError:
        payload = event['content']
    if isinstance(payload, dict):
        value = next((value for key, value in payload.items()
                      if key.casefold() in {'cmd', 'command', 'commandline', 'command_line'}), None)
    else:
        value = payload
    return value if isinstance(value, str) else ''


def trace_cases(events):
    """Pair a failure with a later success of the same tool invocation in the same workspace."""
    calls, pending, decisions = {}, {}, defaultdict(dict)
    recoveries = []
    recent = defaultdict(list)
    for event in events:
        if event.get('is_recall_echo'):
            continue
        sid, kind = event['session_id'], event['kind']
        ref = evidence_ref(event)
        if kind == 'user_message':
            for match in DECISION.finditer(event['content']):
                text = ' '.join(match[1].strip(" .。").split())
                decisions[text.casefold()].setdefault(sid, (text, ref))
        if kind == 'tool_call' and event.get('tool_call_id'):
            calls[sid, event['tool_call_id']] = event
        if kind != 'tool_result' or 'exit_code' not in event:
            continue
        call = calls.get((sid, event.get('tool_call_id')))
        if not call:
            continue
        name = call.get('tool_name') or event.get('tool_name') or 'tool'
        input_text = command(call)
        signature = digest(input_text or call['content'])
        key = sid, call.get('cwd', ''), name, signature
        code = event['exit_code']
        if code:
            pending[key] = (event, call, len(recent[sid]))
        elif key in pending and (input_text or call['content'].strip()):
            failed, failed_call, index = pending.pop(key)
            diagnostics = recent[sid][index + 1:][-3:]
            recoveries.append({
                'tool': name, 'command': input_text, 'exit_code': failed['exit_code'],
                'evidence_refs': [evidence_ref(failed_call), evidence_ref(failed),
                                  *diagnostics, evidence_ref(call), ref],
            })
        recent[sid].append(ref)
    repeated = [
        {'decision': next(iter(sessions.values()))[0], 'sessions': len(sessions),
         'evidence_refs': [ref for _, ref in list(sessions.values())[:5]]}
        for sessions in decisions.values() if len(sessions) > 1
    ]
    return {
        'recoveries': recoveries, 'repeated_decisions': repeated,
        'unresolved': [{'call_ref': evidence_ref(call), 'result_ref': evidence_ref(result),
                        'exit_code': result['exit_code']} for result, call, _ in pending.values()],
    }
