"""Incremental local Dreaming jobs and an opt-in launchd plist generator."""
from contextlib import contextmanager
import memory_runtime_lock as fcntl
import json
from pathlib import Path
import plistlib
import sys
from memory_episodes import digest, identifier, private_write, read_events, safe_path
import memory_dream as dream
import memory_views as views


def fingerprints(events):
    sessions={}
    for event in events:
        # The content hash identifies the original immutable event in both
        # stored transcripts and snapshots with recall output removed.
        identity = {key: value for key, value in event.items() if key not in ('content', 'is_recall_echo')}
        sessions.setdefault(event['session_id'],[]).append(identity)
    return {sid:digest(json.dumps(rows,ensure_ascii=False,sort_keys=True)) for sid,rows in sessions.items()}


@contextmanager
def job_lock(root,project):
    lock=safe_path(root,'indexes/dream-'+identifier(project)+'.lock')
    lock.parent.mkdir(parents=True,exist_ok=True)
    with lock.open('a+b') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle,fcntl.LOCK_UN)


def tick(root,mcp,project,agent='codex',endpoint=None,model=None,backend=None):
    with job_lock(root,project):
        current=fingerprints(read_events(root,project,include_harvest=False))
        seen=set()
        for path in sorted(safe_path(root,'reports/dreams').glob('dream_*/status.json')):
            status=json.loads(path.read_text(encoding="utf-8"))
            if status.get('state')!='analyzed' or status.get('project')!=project or status.get('agent')!=agent:
                continue
            _,_,snapshot=dream.read_run(root,path.parent.name)
            dream.show(root,path.parent.name)  # validates the completed output hash/schema
            seen.update(fingerprints(snapshot['events']).items())
        pending=[sid for sid,hash_value in current.items() if (sid,hash_value) not in seen]
        if not pending:
            views.build(root,mcp,project,agent,write=True)
            return {'state':'unchanged','project':project,'pending_review_only':True}
        batch=pending[:5]
        from memory_inference import load_config
        effective=backend or load_config(root,mcp)['default_backend']
        if effective=='codex-task':
            from memory_native_task import next_job
            return next_job(root,mcp,project,agent)
        prepared=dream.prepare(root,mcp,project,agent,sessions=batch)
        result=dream.analyze(root,prepared['run_id'],endpoint=endpoint,model=model,mcp=mcp,backend=backend)
        views.build(root,mcp,project,agent,write=True)
        return dict(result,pending_review_only=True,sessions=batch,remaining_sessions=len(pending)-len(batch))


def schedule(root,project,agent,endpoint=None,model=None,interval=86400,backend=None,mcp=None):
    identifier(project);identifier(agent)
    if interval<300:
        raise ValueError('schedule interval must be at least 300 seconds')
    # Shares the exact fail-closed transport policy used for real inference.
    from memory_inference import load_config, api_endpoint
    config=load_config(root,mcp) if mcp is not None else None
    selected=backend or (config['default_backend'] if config else 'codex-task')
    if selected not in ('codex-task','api','local'):
        raise ValueError('invalid scheduled backend')
    if selected=='local':
        dream.validate_endpoint(endpoint or '',model)
    if selected=='api':
        if config is None:
            raise ValueError('API schedule requires an inference policy reader')
        api_endpoint(config,endpoint)
    if selected=='codex-task':
        return {'backend':'codex-task','managed_by':'Codex automation',
                'instructions':'docs/codex-memory-task.md','installed':False,'enabled':False}
    root=Path(root).resolve()
    document={'Label':'com.agent-memory.dream.'+project,
        'ProgramArguments':[sys.executable,str(root/'bin/agent-memory-cli'),'dream','tick','--project',project,
                            '--agent',agent,'--backend',selected],
        'WorkingDirectory':str(root),'StartInterval':interval,'RunAtLoad':False,
        'StandardOutPath':str(root/'logs'/('dream-'+project+'.log')),
        'StandardErrorPath':str(root/'logs'/('dream-'+project+'.err.log'))}
    if endpoint:
        document['ProgramArguments'].extend(['--endpoint',endpoint])
    if model:
        document['ProgramArguments'].extend(['--model',model])
    output=safe_path(root,'reports/dreams/schedules/'+project+'.plist')
    private_write(output,plistlib.dumps(document).decode())
    return {'path':str(output),'installed':False,'enabled':False,'interval_seconds':interval}


def add_parser(sub):
    tick=sub.add_parser('tick',help='Analyze unseen imported sessions; never propose or approve')
    for parser in (tick,):
        parser.add_argument('--project',required=True);parser.add_argument('--agent',default='codex')
        parser.add_argument('--endpoint');parser.add_argument('--model');parser.add_argument('--backend',choices=['codex-task','api','local'])
    p=sub.add_parser('schedule',help='Generate a launchd plist without installing/enabling it')
    p.add_argument('--project',required=True);p.add_argument('--agent',default='codex')
    p.add_argument('--endpoint');p.add_argument('--model');p.add_argument('--backend',choices=['codex-task','api','local'])
    p.add_argument('--interval',type=int,default=86400)


def dispatch(args,root,mcp):
    if args.action=='tick':
        return tick(root,mcp,args.project,args.agent,args.endpoint,args.model,args.backend)
    return schedule(root,args.project,args.agent,args.endpoint,args.model,args.interval,args.backend,mcp)
