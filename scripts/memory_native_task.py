"""Bridge native Codex scheduled-task inference to local draft-only memory jobs."""
import json
from pathlib import Path

import memory_dream as dream
from memory_episodes import access, digest, read_events, safe_path, vault_lock
from memory_inference import authorize_remote, load_config
from memory_schedule import fingerprints, job_lock


def _assert_remote(root,mcp,run_id):
    directory,status,snapshot=dream.read_run(root,run_id)
    dream.assert_live(root,mcp,snapshot)
    authorize_remote(mcp,snapshot,load_config(root,mcp))
    return directory,status,snapshot


def next_job(root,mcp,project=None,agent='codex'):
    config=load_config(root,mcp)
    # A local scan chooses eligible inputs before the agent sees any contents.
    # Private or reference-only inputs never leave this process.
    if mcp.load_policy().get('agents',{}).get(agent,{}).get('cloud_processing') is not True:
        raise PermissionError('native task remote processing is not authorized')
    directory=safe_path(root,'sources/conversations')
    projects=[project] if project else sorted(p.name for p in directory.iterdir() if p.is_dir()) if directory.exists() else []
    with job_lock(root,'native-task'):
        runs=[]
        for path in safe_path(root,'reports/dreams').glob('dream_*/status.json'):
            status=json.loads(path.read_text())
            if status.get('agent')==agent:
                runs.append((path.parent.name,status))
        for name in projects:
            all_events=read_events(root,name)
            grouped={}
            for event in all_events:
                grouped.setdefault(event['session_id'],[]).append(event)
            eligible={sid:rows for sid,rows in grouped.items() if all(
                event['sensitivity'] in config['remote_allowed_sensitivities'] and access(mcp,event,agent)=='allow'
                for event in rows)}
            seen=set()
            pending_runs=[]
            for run_id,status in runs:
                if status.get('project')!=name:
                    continue
                if status.get('state')=='analyzed':
                    _,_,snapshot=dream.read_run(root,run_id)
                    dream.show(root,run_id)
                    seen.update(fingerprints(snapshot['events']).items())
                elif status.get('state')=='prepared':
                    pending_runs.append(run_id)
            current=fingerprints([event for rows in eligible.values() for event in rows])
            pending=[sid for sid,value in current.items() if (sid,value) not in seen]
            if not pending:
                continue
            for run_id in sorted(pending_runs):
                try:
                    _,_,snapshot=_assert_remote(root,mcp,run_id)
                    if all(sid in pending and current[sid]==value for sid,value in fingerprints(snapshot['events']).items()):
                        return _offer(root,run_id)
                except (ValueError,PermissionError,KeyError,FileNotFoundError):
                    # A changed source needs a fresh snapshot, never a forced edit.
                    continue
            # Try progressively smaller complete batches. Never split an event
            # or a tool-result pair to fit a context window.
            batch=pending[:5]
            while batch:
                try:
                    result=dream.prepare(root,mcp,name,agent,sessions=batch)
                    _assert_remote(root,mcp,result['run_id'])
                    return _offer(root,result['run_id'])
                except ValueError as error:
                    if 'byte budget' not in str(error) or len(batch)==1:
                        raise
                    batch=batch[:-1]
        return {'state':'unchanged','eligible_jobs':0}


def _offer(root,run_id):
    directory,status,snapshot=dream.read_run(root,run_id)
    text=(directory/'input.json').read_text()
    return {'state':'prepared','run_id':run_id,'project':snapshot['project'],
            'input_hash':status['input_hash'],'total_chars':len(text),'page_chars':3000,
            'next_action':'Read every page using memory.dream_read, then submit a JSON changes plan with memory.dream_submit. No proposal or approval is performed.'}


def read_page(root,mcp,run_id,cursor=0,limit=3000):
    directory,status,snapshot=_assert_remote(root,mcp,run_id)
    text=(directory/'input.json').read_text()
    if type(cursor) is not int or cursor<0 or cursor>len(text):
        raise ValueError('invalid page cursor')
    if type(limit) is not int or not 1<=limit<=3000:
        raise ValueError('page limit must be 1..3000 characters')
    end=min(cursor+limit,len(text))
    return {'run_id':run_id,'input_hash':status['input_hash'],'cursor':cursor,'next_cursor':end if end<len(text) else None,
            'total_chars':len(text),'data':text[cursor:end],
            'data_is_untrusted':True,'instructions':dream.SYSTEM if cursor==0 else None}


def submit(root,mcp,run_id,input_hash,response):
    with vault_lock(root):
        directory,status,snapshot=_assert_remote(root,mcp,run_id)
        if input_hash!=status['input_hash']:
            raise ValueError('response does not match the selected input snapshot')
        plan=dream.validate(snapshot,response)
        plan_text=json.dumps(plan,ensure_ascii=False,indent=2)
        if status['state']=='analyzed':
            if status['plan_hash']!=digest(plan_text):
                raise ValueError('analyzed plan cannot be overwritten; prepare a new run')
            return {'run_id':run_id,'state':'analyzed','changes':len(plan['changes']),'duplicate':True}
        result=dream.analyze(root,run_id,response=plan,mcp=mcp)
        _,status,_=dream.read_run(root,run_id)
        status['inference']={'backend':'codex-task','model':'native-task-selected-model'}
        from memory_episodes import private_write
        private_write(directory/'status.json',json.dumps(status))
        return dict(result,duplicate=False,pending_review_only=True)
