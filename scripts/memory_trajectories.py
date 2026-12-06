"""Deterministic relationships between immutable episode evidence."""
from collections import defaultdict
import json
import re
import shlex

from memory_episodes import digest

TRACE_VERSION = 2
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


def verification_anchor(value):
    """Recognize a shared verification entry point when a retry changes flags."""
    try:
        shell = shlex.shlex(value, posix=True, punctuation_chars=';&|')
        shell.whitespace_split = True
        parts = list(shell)
    except ValueError:
        return ''
    if not parts or '||' in parts or '|' in parts:
        return ''
    if '&&' in parts:
        parts = parts[len(parts) - 1 - parts[::-1].index('&&') + 1:]
    if not parts:
        return ''
    executable, args = parts[0].split('/')[-1], parts[1:]
    if re.fullmatch(r'python(?:3(?:\.\d+)?)?', executable) and args[:1] == ['-m']:
        if len(args) < 2 or args[1] not in ('unittest', 'pytest'):
            return ''
        mode = args[1]
        targets = [arg for arg in args[2:] if not arg.startswith('-') and arg != 'discover']
        return ' '.join((mode, *targets)) if targets or 'discover' in args else ''
    if executable == 'node' and '--test' in args:
        targets = [arg for arg in args if arg.endswith(('.js', '.cjs', '.mjs', '.ts'))]
        return ' '.join(('node --test', *targets)) if targets else ''
    if executable in ('python', 'python3', 'ruby', 'bash', 'sh', 'node') and args:
        if re.fullmatch(r'[\w./-]+\.(?:py|rb|sh|[cm]?js)', args[0]):
            return executable + ' ' + args[0].removeprefix('./')
    return ''


def trace_cases(events):
    """Pair a failure with a later success of the same tool invocation in the same workspace."""
    calls, pending, decisions = {}, {}, defaultdict(dict)
    verification_failures = {}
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
        anchor = verification_anchor(input_text)
        group = (*key[:3], anchor)
        code = event['exit_code']
        if code:
            pending[key] = (event, call, len(recent[sid]))
            if anchor:
                verification_failures[group] = key
        elif input_text or call['content'].strip():
            prior = key
            if prior not in pending and anchor:
                candidate = verification_failures.get(group)
                if candidate in pending and 1 < len(recent[sid]) - pending[candidate][2] <= 40:
                    prior = candidate
            if prior in pending:
                failed, failed_call, index = pending.pop(prior)
                diagnostics = recent[sid][index + 1:][-3:]
                recoveries.append({
                    'tool': name, 'command': input_text, 'exit_code': failed['exit_code'],
                    'match': 'exact' if prior == key else 'verification_entry',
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
