"""Explicit, immutable episode imports and a rebuildable, policy-filtered FTS index.

Each normalized event preserves the original speaker/kind. Imported content is
evidence and cannot silently become canonical memory.
"""
from contextlib import contextmanager
import datetime as dt
import memory_runtime_lock as fcntl
import hashlib
import json
import memory_security as security
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading

_LOCK_STATE = threading.local()

from secret_scan import scan_text

KINDS = {'user_message','assistant_message','tool_call','tool_result','system_prompt'}
HARVEST_SENSITIVITY = 'local-private'
HARVEST_ORIGIN = 'local-harvest'
LEVELS = {'public':0,'project-public':1,'local-private':2,'confidential':3,'secret':4}
AGENT_ALIASES = {
    'claude-code': 'claude_code',
    'claude': 'claude_code',
    'gemini-cli': 'gemini_cli',
    'agy': 'antigravity',
    'antigravity-cli': 'antigravity',
    'antigravity_cli': 'antigravity',
    'gemini-app': 'gemini',
    'gemini_app': 'gemini',
    'gemini-web': 'gemini',
    'gemini_web': 'gemini',
    'workbuddy-ai': 'workbuddy',
    'workbuddy_ai': 'workbuddy',
    'codebuddy': 'workbuddy',
}
EPISODE_MAX_BYTES = 8_000_000
WORKBUDDY_TYPES = {
    'message', 'function_call', 'function_call_result', 'session-meta',
    'file-history-snapshot', 'ai-title', 'reasoning', 'resend-fork-notice',
}
WORKBUDDY_TURN_TYPES = {'message', 'function_call', 'function_call_result'}
RECALL_BLOCK = re.compile(r'<agent-memory-auto-recall\b|(?:^\s*|")# Agent Memory Context Pack\b',
                          re.IGNORECASE | re.MULTILINE)
RECALL_TOOL_NAME = r"(?:(?:mcp__)?agent[-_]memory__)?memory[._](?:context_pack|search|get|answer|navigation)"
RECALL_TOOL = re.compile(RECALL_TOOL_NAME, re.IGNORECASE)
RECALL_PAYLOAD = re.compile(
    rf'(?:^\s*|"(?:name|method|tool|tool_name)"\s*:\s*"){RECALL_TOOL_NAME}(?![\w.])',
    re.IGNORECASE | re.MULTILINE,
)


def recall_echo(event):
    content = event.get("content", "")
    return bool(event.get("is_recall_echo") or RECALL_BLOCK.search(content)
                or (event.get("kind") in ("tool_call", "tool_result")
                    and (RECALL_TOOL.fullmatch(event.get("tool_name", "")) or RECALL_PAYLOAD.search(content))))


def mark_recall_echoes(events):
    calls = {(event["session_id"], event["tool_call_id"]) for event in events
             if event["kind"] == "tool_call" and event.get("tool_call_id") and recall_echo(event)}
    return [dict(event, is_recall_echo=True)
            if recall_echo(event) or (event["kind"] == "tool_result"
                and (event["session_id"], event.get("tool_call_id")) in calls)
            else event for event in events]


def local_path(root, relative):
    path = root / relative
    if not path.is_relative_to(root) or ".." in path.relative_to(root).parts:
        raise ValueError("vault runtime path must stay inside the personal vault")
    if path.resolve() != root.resolve() / path.relative_to(root):
        raise ValueError("vault runtime path cannot use symbolic links")
    return path


def resolve_agent(agents, agent):
    if agent in agents:
        return agent
    mapped = AGENT_ALIASES.get(agent) or str(agent).replace('-', '_')
    return mapped if mapped in agents else agent

def digest(value):
    if not isinstance(value, bytes):
        value=value.encode('utf-8')
    return hashlib.sha256(value).hexdigest()

def identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',value):
        raise ValueError('invalid identifier')
    return value

def clean_content(value):
    if not isinstance(value,str) or len(value.encode())>1_000_000:
        raise ValueError('event content must be a string of at most 1 MB')
    security.validate_input("", value)
    # A conservative block, not a promise of general personal-data redaction.
    if scan_text(value,source='episode'):
        raise ValueError('sensitive-looking content refused; sanitize the source locally first')
    if re.search(r'https?://[^\s]*[?&](?:token|key|password|secret|signature|auth|access_token)=',value,re.I):
        raise ValueError('access-bearing URL refused; sanitize locally first')
    return value


def harvest_content(value):
    # Retain exact technical text and entropy-heavy hashes. Credentials remain in the host log.
    if (not isinstance(value, str)
            or scan_text(value, source='harvest', include_entropy=False)
            or re.search(r'https?://[^\s]*(?:\w+:[^\s/@]+@|[?&](?:token|key|password|secret|signature|auth|access_token)=)', value, re.I)):
        raise ValueError('credential-bearing harvest event')
    return value

def safe_path(root,relative):
    root=Path(root).resolve()
    path=(root/relative).resolve()
    if root not in path.parents:
        raise ValueError('path must stay inside the vault')
    return path

def private_write(path,text,*,overwrite=True):
    path=Path(path)
    content=text.encode('utf-8') if isinstance(text,str) else text
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,tmp=tempfile.mkstemp(prefix='.pending-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            os.replace(tmp,path)
        else:
            os.link(tmp,path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

@contextmanager
def vault_lock(root):
    key=str(Path(root).resolve())
    active=getattr(_LOCK_STATE,'active',set())
    if key in active:
        yield
        return
    directory=safe_path(root,'indexes')
    directory.mkdir(parents=True,exist_ok=True)
    lock=safe_path(root,'indexes/memory-write.lock')
    with lock.open('a+b') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        active.add(key)
        _LOCK_STATE.active=active
        try:
            yield
        finally:
            active.remove(key)
            fcntl.flock(handle,fcntl.LOCK_UN)


def _normalize(rows,project,sensitivity,*,harvested=False,prior_calls=(),check_credentials=True):
    identifier(project)
    if sensitivity not in LEVELS or sensitivity=='secret':
        raise ValueError('invalid episode sensitivity')
    normalized=[]
    session=None
    seen=set()
    for row in rows:
        sid=identifier(row['session_id'])
        eid=identifier(row['event_id'])
        if session is not None and session!=sid:
            raise ValueError('one session per import')
        session=sid
        if eid in seen or row.get('kind') not in KINDS:
            raise ValueError('duplicate event id or unsupported kind')
        seen.add(eid)
        if row.get('project',project)!=project:
            raise ValueError('event project differs from import project')
        timestamp=row['timestamp']
        parsed=dt.datetime.fromisoformat(timestamp.replace('Z','+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('timestamp must include timezone')
        if harvested and (sensitivity != HARVEST_SENSITIVITY or row.get('origin') != HARVEST_ORIGIN):
            raise ValueError('invalid local harvest classification')
        content = (harvest_content(row['content']) if check_credentials else row['content']) if harvested else clean_content(row['content'])
        if not isinstance(content, str):
            raise ValueError('event content must be text')
        if harvested:
            security.validate_input("", content)
        event=dict(session_id=sid,event_id=eid,timestamp=timestamp,project=project,
                   kind=row['kind'],content=content,content_hash=digest(content),
                   sensitivity=sensitivity,scope='project')
        event['trust_tier'] = security.T3
        if harvested:
            event['origin'] = HARVEST_ORIGIN
        if row['kind'] == 'system_prompt':
            if row.get('system_prompt_hash', event['content_hash']) != event['content_hash']:
                raise ValueError('system prompt hash mismatch')
            event['system_prompt_hash'] = event['content_hash']
        for name in ('agent','cwd','tool_call_id','tool_name'):
            if name in row:
                event[name]=(harvest_content if harvested else clean_content)(row[name])
        if 'exit_code' in row:
            if row['kind']!='tool_result' or type(row['exit_code']) is not int:
                raise ValueError('exit_code belongs to a tool_result and must be integer')
            event['exit_code']=row['exit_code']
        event['risk_flags'] = security.risk_flags(security.metadata_text(event))
        normalized.append(event)
    if not normalized:
        raise ValueError('empty episode')
    calls=set(prior_calls) | {e.get('tool_call_id') for e in normalized if e['kind']=='tool_call' and e.get('tool_call_id')}
    for event in normalized:
        if event['kind']=='tool_result' and event.get('tool_call_id') not in calls:
            raise ValueError('tool_result must refer to a tool_call in this episode')
    return normalized

def _read_episode_rows(path):
    with path.open('rb') as source:
        data = source.read(EPISODE_MAX_BYTES + 1)
    if len(data) > EPISODE_MAX_BYTES:
        raise ValueError('episode exceeds 8 MB')
    rows = []
    for line_number, line in enumerate(data.decode('utf-8-sig').split('\n'), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f'invalid episode JSON on line {line_number}: {error.msg}') from error
        if not isinstance(row, dict):
            raise ValueError(f'episode line {line_number} must be a JSON object')
        rows.append((line_number, row))
    return rows


def _workbuddy_fields(row):
    nested = ('data', 'payload', 'metadata') if row.get('type') == 'session-meta' else ('data', 'payload', 'message')
    fields = {}
    for key in nested:
        if isinstance(row.get(key), dict):
            fields.update(row[key])
    fields.update(row)
    return fields


def _is_workbuddy_record(row):
    kind = row.get('type')
    return isinstance(kind, str) and kind in WORKBUDDY_TYPES


def _first_field(row, *keys):
    return next((row[key] for key in keys if row.get(key) not in (None, '')), None)


def _workbuddy_timestamp(value):
    if isinstance(value, (str, int)) and re.fullmatch(r'[0-9]{13}', str(value)):
        parsed = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(milliseconds=int(value))
        return parsed.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    if not isinstance(value, str):
        raise ValueError('missing or unsupported WorkBuddy timestamp')
    parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def _event_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _workbuddy_attachment(block):
    known = {
        'filename': ('filename', 'fileName', 'file_name', 'name'),
        'mime': ('mime', 'mimeType', 'mime_type', 'mediaType'),
        'size': ('size', 'sizeBytes', 'size_bytes', 'byteLength'),
        'blob_id': ('blob_id', 'blobId'),
    }
    values = {key: _first_field(block, *aliases) for key, aliases in known.items()}
    details = [str(values[key]) + suffix for key, suffix in (('mime', ''), ('size', 'B'))
               if values[key] is not None]
    if values['blob_id'] is not None:
        details.append(f"blob_id={values['blob_id']}")
    handled = {key for field, aliases in known.items() for key in aliases if block.get(key) == values[field]}
    extra = {key: value for key, value in block.items() if key != 'type' and key not in handled}
    if extra:
        details.append(_event_json(extra))
    name = values['filename'] or 'image_blob_ref'
    return f"[attachment: {name}" + (f" ({', '.join(details)})" if details else '') + ']'


def _workbuddy_message(content):
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else [content]
    parts = []
    for block in blocks:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            if block.get('type') in ('input_text', 'output_text', 'text') and isinstance(block.get('text'), str):
                parts.append(block['text'])
            elif block.get('type') == 'image_blob_ref':
                parts.append(_workbuddy_attachment(block))
    return '\n'.join(part for part in parts if part.strip())


def _workbuddy_output(value):
    if isinstance(value, str):
        return value
    if (isinstance(value, dict) and value.get('type') in ('text', 'input_text', 'output_text')
            and value.keys() == {'type', 'text'} and isinstance(value['text'], str)):
        return value['text']
    if isinstance(value, list) and value and all(isinstance(block, dict) and
            block.get('type') in ('text', 'input_text', 'output_text') and block.keys() == {'type', 'text'}
            and isinstance(block['text'], str) for block in value):
        return '\n'.join(block['text'] for block in value)
    return _event_json(value)


def _workbuddy_id(value, fallback):
    try:
        return identifier(value)
    except ValueError:
        return fallback


def workbuddy_turn(kind, row, calls, *, include_system=False):
    tool_data = {}
    if kind == 'message':
        role = row.get('role')
        roles = ('user', 'assistant', 'system', 'developer') if include_system else ('user', 'assistant')
        if role not in roles or not (content := _workbuddy_message(row.get('content'))).strip():
            return None
        return (f'{role}_message' if role in ('user', 'assistant') else 'system_prompt'), content, tool_data
    call_id = _first_field(row, 'callId', 'call_id', 'tool_call_id')
    name = _first_field(row, 'name', 'tool_name')
    if kind == 'function_call':
        event_kind = 'tool_call'
        arguments = row.get('arguments', '')
        content = arguments if isinstance(arguments, str) else _event_json(arguments)
        if isinstance(call_id, str) and call_id:
            calls[call_id] = name
    else:
        if not isinstance(call_id, str) or call_id not in calls:
            return None
        event_kind = 'tool_result'
        content = _workbuddy_output(row.get('output'))
        name = name or calls[call_id]
        exit_code = _first_field(row, 'exitCode', 'exit_code')
        if type(exit_code) is int:
            tool_data['exit_code'] = exit_code
    if isinstance(call_id, str) and call_id:
        tool_data['tool_call_id'] = call_id
    if isinstance(name, str):
        tool_data['tool_name'] = name
    return event_kind, content, tool_data


def _normalize_workbuddy_rows(rows, path):
    metadata = {}
    processed = []
    session_keys = ('session_id', 'sessionId')
    cwd_keys = ('cwd', 'workingDirectory', 'working_directory')
    timestamp_keys = ('timestamp', 'ts', 'createdAt', 'created_at')
    for line, row in rows:
        kind = row.get('type')
        if kind == 'session-meta':
            metadata.update(_workbuddy_fields(row))
        elif _is_workbuddy_record(row) and kind in WORKBUDDY_TURN_TYPES:
            processed.append((line, kind, _workbuddy_fields(row)))
    sid = _first_field(metadata, *session_keys)
    if sid is None:
        sid = next((value for _, _, row in processed if (value := _first_field(row, *session_keys)) is not None),
                   _first_field(metadata, 'id') or path.stem)
    session = _workbuddy_id(sid, 'workbuddy-' + digest(str(sid))[:24])
    default_cwd = _first_field(metadata, *cwd_keys)
    default_time = _first_field(metadata, *timestamp_keys)
    calls = {}
    used = set()
    events = []
    for line, kind, row in processed:
        parsed = workbuddy_turn(kind, row, calls)
        if parsed is None:
            continue
        event_kind, content, tool_data = parsed
        tool_data = {key: clean_content(value) if isinstance(value, str) else value
                     for key, value in tool_data.items()}
        raw_sid = _first_field(row, *session_keys)
        if raw_sid is not None and raw_sid != sid:
            raise ValueError(f'WorkBuddy line {line} belongs to a different session')
        timestamp = _first_field(row, *timestamp_keys)
        try:
            timestamp = _workbuddy_timestamp(default_time if timestamp is None else timestamp)
        except (ValueError, OverflowError) as error:
            raise ValueError(f'invalid WorkBuddy timestamp on line {line}') from error
        fallback = f'workbuddy-event-{line}'
        event_id = _workbuddy_id(_first_field(row, 'event_id', 'eventId', 'id'), fallback)
        while event_id in used:
            event_id = fallback + '-' + digest(event_id)[:16]
        used.add(event_id)
        event = dict(session_id=session, event_id=event_id, timestamp=timestamp, kind=event_kind,
                     content=clean_content(content), agent='workbuddy', **tool_data)
        cwd = _first_field(row, *cwd_keys) or default_cwd
        if isinstance(cwd, str) and cwd:
            event['cwd'] = clean_content(cwd)
        events.append(event)
    if not events:
        raise ValueError('WorkBuddy episode has no importable events')
    return events


def normalize_workbuddy_jsonl(file):
    path = Path(file)
    return _normalize_workbuddy_rows(_read_episode_rows(path), path)


def serialize_jsonl(events):
    return ''.join(_event_json(event) + '\n' for event in events)


def write_normalized_workbuddy(file, out=None):
    events = normalize_workbuddy_jsonl(file)
    text = serialize_jsonl(events)
    if len(text.encode('utf-8')) > EPISODE_MAX_BYTES:
        raise ValueError('normalized episode exceeds 8 MB')
    if out is None:
        return text
    out = Path(out).expanduser()
    try:
        private_write(out, text, overwrite=False)
    except FileExistsError as error:
        raise ValueError('normalization output must be a new file') from error
    return {'path': str(out), 'events': len(events)}


def import_episode(root,file,project,sensitivity='local-private',*,input_format='auto'):
    root = Path(root).resolve()
    path = Path(file)
    records = _read_episode_rows(path)
    rows = [row for _, row in records]
    workbuddy = input_format == 'workbuddy' or (input_format == 'auto' and
            any(map(_is_workbuddy_record, rows)) and not any('kind' in row for row in rows))
    if workbuddy:
        rows = _normalize_workbuddy_rows(records, path)
    elif input_format not in ('auto', 'normalized'):
        raise ValueError('unsupported episode format')
    events=_normalize(rows,project,sensitivity)
    session=events[0]['session_id']
    relative = f'sources/conversations/{project}/{session}.jsonl'
    target = local_path(root, relative)
    text=serialize_jsonl(events)
    if workbuddy and len(text.encode('utf-8')) > EPISODE_MAX_BYTES:
        raise ValueError('normalized episode exceeds 8 MB')
    with vault_lock(root):
        if target.exists():
            existing = [json.loads(line) for line in target.read_text(encoding="utf-8").split('\n') if line]
            # Before Phase 1, immutable imports did not have derived security metadata.
            for prior in existing:
                if 'trust_tier' not in prior:
                    prior['risk_flags'] = security.risk_flags(security.metadata_text(prior))
                    prior['trust_tier'] = security.T3
            if existing != events:
                raise ValueError('immutable session already exists with different content')
            return {'session_id':session,'events':len(events),'duplicate':True,'path':relative}
        private_write(target,text,overwrite=False)
    return {'session_id':session,'events':len(events),'duplicate':False,'path':relative}

def read_session(root, project, session):
    path = local_path(Path(root).resolve(), f'sources/conversations/{identifier(project)}/{identifier(session)}.jsonl')
    with path.open(encoding='utf-8') as source:
        rows = [json.loads(line) for line in source if line.strip()]
    if not rows:
        raise ValueError('empty episode file')
    harvested = rows[0].get('origin') == HARVEST_ORIGIN
    normalized = _normalize(rows, project, rows[0]['sensitivity'], harvested=harvested, check_credentials=False)
    if normalized != rows or rows[0]['session_id'] != session:
        raise ValueError('episode content or metadata hash mismatch')
    return rows


def read_events(root,project,*,include_harvest=True):
    identifier(project)
    directory=safe_path(root,f'sources/conversations/{project}')
    events=[]
    for path in sorted(directory.glob('*.jsonl')):
        if include_harvest or not path.stem.startswith('harvest-'):
            events.extend(read_session(root, project, path.stem))
    return mark_recall_echoes(events)

def access(mcp,event,agent):
    agents=mcp.load_policy().get('agents',{})
    policy=agents.get(resolve_agent(agents,agent))
    if not policy or 'project' not in policy.get('allowed_scopes',[]):
        return 'deny'
    sensitivity=event.get('sensitivity','confidential')
    if hasattr(mcp, 'emergency_state'):
        mode = mcp.emergency_state()['mode']
        if mode == 'shutdown' or (mode == 'restricted' and sensitivity != 'public'):
            return 'deny'
    if sensitivity not in LEVELS or sensitivity=='secret':
        return 'deny'
    if event.get('origin') == HARVEST_ORIGIN:
        return 'reference' if LEVELS.get(policy.get('max_sensitivity','public'),0) >= LEVELS[sensitivity] else 'deny'
    if LEVELS[sensitivity]>LEVELS.get(policy.get('max_sensitivity','public'),0):
        return 'reference' if policy.get('sensitive_access')=='reference_only' else 'deny'
    if sensitivity in ('local-private','confidential') and policy.get('sensitive_access')=='reference_only':
        return 'reference'
    return 'allow'

def event_view(mcp,event,agent):
    allowed=access(mcp,event,agent)
    if allowed=='deny':
        return None
    if allowed=='reference':
        return {k:event[k] for k in ('session_id','event_id','project','timestamp','kind','sensitivity')} | {'access':'reference'}
    return dict(event,access='allow')

def verify_local_ref(root, mcp, project, ref, agent, expected):
    """Owner-only comparison. Never declassify a reference in an agent view."""
    session, event_id = ref.split(":", 1)
    if not expected:
        raise ValueError("evidence hash required")
    for event in mark_recall_echoes(read_session(root, project, session)):
        if event["event_id"] == event_id:
            permitted = access(mcp, event, agent)
            if event.get("is_recall_echo"):
                raise ValueError("RECALL_FEEDBACK_LOOP: non_independent_evidence")
            if permitted == "deny":
                raise PermissionError("episode denied")
            if (permitted == "allow" or event.get("origin") == HARVEST_ORIGIN) and event.get("content_hash") == expected:
                return True
            break
    raise ValueError("evidence unavailable or changed")


def get_event(root,mcp,project,ref,agent='codex'):
    session,event=ref.split(':',1)
    identifier(session);identifier(event)
    try:
        rows = read_session(root, project, session)
    except FileNotFoundError as error:
        raise KeyError('evidence event not found') from error
    for item in mark_recall_echoes(rows):
        if item['session_id']==session and item['event_id']==event:
            view=event_view(mcp,item,agent)
            if view is None:
                raise PermissionError('episode denied')
            return view
    raise KeyError('evidence event not found')

def search(root,mcp,project,query,agent='codex',limit=10):
    events=read_events(root,project)
    db=safe_path(root,'indexes/episodes.sqlite')
    db.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE VIRTUAL TABLE IF NOT EXISTS episode_fts USING fts5(content, ref UNINDEXED, project UNINDEXED)')
        # Rebuild just this project from the immutable source files. Only bodies
        # permitted to this caller enter this derived index (no private leakage).
        conn.execute('DELETE FROM episode_fts WHERE project=?',(project,))
        permitted={}
        for event in events:
            if access(mcp,event,agent)=='allow':
                ref=event['session_id']+':'+event['event_id']
                permitted[ref]=event
                conn.execute('INSERT INTO episode_fts VALUES (?,?,?)',(event['content'],ref,project))
        terms=re.findall(r'[\w\u4e00-\u9fff]+',query)[:12]
        if not terms:
            return []
        fts=' OR '.join('"'+term+'"' for term in terms)
        refs=conn.execute('SELECT ref FROM episode_fts WHERE episode_fts MATCH ? AND project=? ORDER BY bm25(episode_fts) LIMIT ?',
                          (fts,project,max(1,min(int(limit),100)))).fetchall()
        return [event_view(mcp,permitted[r[0]],agent) for r in refs]

def add_parser(groups):
    episodes=groups.add_parser('episodes',help='Normalize, import or search explicitly selected session JSONL')
    sub=episodes.add_subparsers(dest='action',required=True)
    imp=sub.add_parser('import')
    imp.add_argument('--file',required=True);imp.add_argument('--project',required=True)
    imp.add_argument('--sensitivity',choices=list(LEVELS)[:-1],default='local-private')
    imp.add_argument('--format', choices=('auto', 'normalized', 'workbuddy'), default='auto')
    normalize = sub.add_parser('normalize', help='Convert WorkBuddy session logs to normalized JSONL')
    normalize.add_argument('--format', choices=('workbuddy',), default='workbuddy')
    normalize.add_argument('--file', required=True)
    normalize.add_argument('--out', help='Write JSONL to a new file instead of stdout')
    harvest = sub.add_parser('harvest', help='Incrementally import episode evidence from local agent logs')
    harvest.add_argument('--limit', type=int, help='Maximum changed files per host')
    sub.add_parser('harvest-status', help='Show local acquisition counts without transcript text')
    for command in ('search','get'):
        p=sub.add_parser(command)
        p.add_argument('--project',required=True);p.add_argument('--agent',default='codex')
        p.add_argument('--query' if command=='search' else '--ref',required=True)

def dispatch(args,root,mcp):
    if args.action in ('harvest', 'harvest-status'):
        import memory_harvester
        mcp.require_agent_access(write=args.action == 'harvest')
        return (memory_harvester.harvest(root, mcp, limit=args.limit) if args.action == 'harvest'
                else memory_harvester.status(root))
    if args.action=='import':
        return import_episode(root,args.file,args.project,args.sensitivity,input_format=args.format)
    if args.action == 'normalize':
        return write_normalized_workbuddy(args.file, args.out)
    if args.action=='search':
        return {'items':search(root,mcp,args.project,args.query,args.agent)}
    return get_event(root,mcp,args.project,args.ref,args.agent)
