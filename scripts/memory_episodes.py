"""Explicit, immutable episode imports and a rebuildable, policy-filtered FTS index.

Only normalized JSONL is accepted. Each event preserves the original speaker/kind;
no content is interpreted as an instruction or silently upgraded to a fact.
"""
from contextlib import contextmanager
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading

_LOCK_STATE = threading.local()

from secret_scan import scan_text

KINDS = {'user_message','assistant_message','tool_call','tool_result'}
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
}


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
    # A conservative block, not a promise of general personal-data redaction.
    if scan_text(value,source='episode'):
        raise ValueError('sensitive-looking content refused; sanitize the source locally first')
    if re.search(r'https?://[^\s]*[?&](?:token|key|password|secret|signature|auth|access_token)=',value,re.I):
        raise ValueError('access-bearing URL refused; sanitize locally first')
    return value

def safe_path(root,relative):
    root=Path(root).resolve()
    path=(root/relative).resolve()
    if root not in path.parents:
        raise ValueError('path must stay inside the vault')
    return path

def private_write(path,text):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,tmp=tempfile.mkstemp(prefix='.pending-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp,path)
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
    with lock.open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        active.add(key)
        _LOCK_STATE.active=active
        try:
            yield
        finally:
            active.remove(key)
            fcntl.flock(handle,fcntl.LOCK_UN)


def _normalize(rows,project,sensitivity):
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
        content=clean_content(row['content'])
        event=dict(session_id=sid,event_id=eid,timestamp=timestamp,project=project,
                   kind=row['kind'],content=content,content_hash=digest(content),
                   sensitivity=sensitivity,scope='project')
        for name in ('agent','cwd','tool_call_id','tool_name'):
            if name in row:
                event[name]=clean_content(row[name])
        if 'exit_code' in row:
            if row['kind']!='tool_result' or type(row['exit_code']) is not int:
                raise ValueError('exit_code belongs to a tool_result and must be integer')
            event['exit_code']=row['exit_code']
        normalized.append(event)
    if not normalized:
        raise ValueError('empty episode')
    calls={e.get('tool_call_id') for e in normalized if e['kind']=='tool_call' and e.get('tool_call_id')}
    for event in normalized:
        if event['kind']=='tool_result' and event.get('tool_call_id') not in calls:
            raise ValueError('tool_result must refer to a tool_call in this episode')
    return normalized

def import_episode(root,file,project,sensitivity='local-private'):
    path=Path(file)
    if path.stat().st_size>8_000_000:
        raise ValueError('episode exceeds 8 MB')
    rows=[json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
    events=_normalize(rows,project,sensitivity)
    session=events[0]['session_id']
    target=safe_path(root,f'sources/conversations/{project}/{session}.jsonl')
    text=''.join(json.dumps(e,ensure_ascii=False,sort_keys=True)+'\n' for e in events)
    with vault_lock(root):
        if target.exists():
            if target.read_text()!=text:
                raise ValueError('immutable session already exists with different content')
            return {'session_id':session,'events':len(events),'duplicate':True,'path':str(target.relative_to(Path(root).resolve()))}
        private_write(target,text)
    return {'session_id':session,'events':len(events),'duplicate':False,'path':str(target.relative_to(Path(root).resolve()))}

def read_events(root,project):
    identifier(project)
    directory=safe_path(root,f'sources/conversations/{project}')
    events=[]
    for path in sorted(directory.glob('*.jsonl')):
        safe_path(root,path.relative_to(Path(root).resolve()))
        rows=[json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        # Revalidate records read from disk, including hashes and classifications.
        normalized=_normalize(rows,project,rows[0]['sensitivity'])
        if normalized!=rows:
            raise ValueError('episode content or metadata hash mismatch')
        events.extend(rows)
    return events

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

def get_event(root,mcp,project,ref,agent='codex'):
    session,event=ref.split(':',1)
    identifier(session);identifier(event)
    for item in read_events(root,project):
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
    episodes=groups.add_parser('episodes',help='Import/search explicitly selected normalized session JSONL')
    sub=episodes.add_subparsers(dest='action',required=True)
    imp=sub.add_parser('import')
    imp.add_argument('--file',required=True);imp.add_argument('--project',required=True)
    imp.add_argument('--sensitivity',choices=list(LEVELS)[:-1],default='local-private')
    for command in ('search','get'):
        p=sub.add_parser(command)
        p.add_argument('--project',required=True);p.add_argument('--agent',default='codex')
        p.add_argument('--query' if command=='search' else '--ref',required=True)

def dispatch(args,root,mcp):
    if args.action=='import':
        return import_episode(root,args.file,args.project,args.sensitivity)
    if args.action=='search':
        return {'items':search(root,mcp,args.project,args.query,args.agent)}
    return get_event(root,mcp,args.project,args.ref,args.agent)
