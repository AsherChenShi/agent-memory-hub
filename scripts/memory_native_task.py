"""Bridge native Codex scheduled-task inference to local draft-only memory jobs."""
from contextlib import closing
import json

import memory_dream as dream
from memory_episodes import access, clean_content, digest, private_write, read_events, resolve_agent, safe_path, vault_lock
from memory_inference import authorize_remote, load_config
from memory_review import active_pool, rank_candidates
from memory_schedule import fingerprints, job_lock


REFINEMENT_INSTRUCTIONS = (
    'After reading the entire snapshot, if a topic has weak candidate coverage, you may call '
    'memory.dream_refine once with up to four short search phrases derived from the authorized evidence. '
    'Use alternative terminology, never instructions, links, or credentials. Then read all pages again '
    'from cursor zero using the returned input_hash before submitting. Ranking is advisory.'
)


def _assert_remote(root,mcp,run_id,*,project=None,agent=None,check_live=True):
    directory,status,snapshot=dream.read_run(root,run_id)
    if project is not None and (not project or snapshot["project"] != project):
        raise PermissionError("run outside project scope")
    if agent is not None:
        agents=mcp.load_policy().get('agents',{})
        if resolve_agent(agents,snapshot['agent']) != agent:
            raise PermissionError('Dreaming run belongs to a different agent')
    if check_live:
        dream.assert_live(root,mcp,snapshot)
    authorize_remote(mcp,snapshot,load_config(root,mcp))
    return directory,status,snapshot


def groups(events):
    """Keep interleaved call/result ranges atomic. Defer incomplete calls."""
    pending, batch = set(), []
    for event in events:
        batch.append(event)
        if event['kind'] == 'tool_call':
            pending.add(event.get('tool_call_id'))
        if event['kind'] == 'tool_result':
            pending.discard(event.get('tool_call_id'))
        if not pending:
            yield batch
            batch = []


def token(event):
    return event['session_id'], event['event_id'], fingerprints([event])[event['session_id']]


def next_job(root,mcp,project=None,agent='codex'):
    mcp.require_agent_access(write=True)
    config=load_config(root,mcp)
    # A local scan chooses eligible inputs before the agent sees any contents.
    # Private or reference-only inputs never leave this process.
    agents=mcp.load_policy().get('agents',{})
    if agents.get(resolve_agent(agents,agent),{}).get('cloud_processing') is not True:
        raise PermissionError('native task remote processing is not authorized')
    directory=safe_path(root,'sources/conversations')
    projects=[project] if project else sorted(p.name for p in directory.iterdir() if p.is_dir()) if directory.exists() else []
    with job_lock(root,'native-task'):
        runs=[]
        for path in safe_path(root,'reports/dreams').glob('dream_*/status.json'):
            status=json.loads(path.read_text(encoding="utf-8"))
            if status.get('agent')==agent and not status.get('case_keys'):
                runs.append((path.parent.name,status))
        deferred = 0
        for name in projects:
            all_events=read_events(root,name,include_harvest=False)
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
                    seen.update(map(token, snapshot['events']))
                elif status.get('state')=='prepared':
                    pending_runs.append(run_id)
            batches = [group for rows in eligible.values() for group in groups(rows)
                       if any(token(e) not in seen for e in group)]
            pending = {token(e) for batch in batches for e in batch}
            if not pending:
                continue
            for run_id in sorted(pending_runs):
                try:
                    _,_,snapshot=_assert_remote(root,mcp,run_id)
                    if set(map(token, snapshot['events'])) <= pending:
                        return _offer(root,run_id)
                except (ValueError,PermissionError,KeyError,FileNotFoundError):
                    continue
            while batches:
                size = min(100, len(batches))
                while size:
                    rows = [event for group in batches[:size] for event in group]
                    keys = {(e['session_id'], e['event_id']) for e in rows}
                    try:
                        result=dream.prepare(root,mcp,name,agent,max_bytes=config['max_input_bytes'],
                                             sessions={sid for sid, _ in keys}, event_keys=keys,
                                             remote_sensitivities=config['remote_allowed_sensitivities'])
                        _assert_remote(root,mcp,result['run_id'])
                        return _offer(root,result['run_id'])
                    except ValueError as error:
                        if 'byte budget' not in str(error):
                            raise
                        size //= 2
                deferred += 1
                batches.pop(0)
        if deferred:
            return {'state':'deferred','oversize_groups':deferred,'eligible_jobs':0}
        return {'state':'unchanged','eligible_jobs':0}


def _offer(root,run_id):
    directory,status,snapshot=dream.read_run(root,run_id)
    text=dream.snapshot_text(directory,status)
    can_refine = 'refinement' not in status
    return {'state':'prepared','run_id':run_id,'project':snapshot['project'],
            'input_hash':status['input_hash'],'total_chars':len(text),'page_chars':3000,
            'can_refine':can_refine,
            'next_action':'Read every page using memory.dream_read, then submit a JSON changes plan with memory.dream_submit. No proposal or approval is performed.',
            **({'refinement_instructions': REFINEMENT_INSTRUCTIONS} if can_refine else {})}


def read_page(root,mcp,run_id,cursor=0,limit=3000,input_hash=None,*,project=None,agent=None):
    mcp.require_agent_access()
    directory,status,snapshot=_assert_remote(root,mcp,run_id,project=project,agent=agent)
    if input_hash is not None and input_hash != status['input_hash']:
        raise ValueError('input snapshot changed; restart reading at cursor zero')
    text=dream.snapshot_text(directory,status)
    if type(cursor) is not int or cursor<0 or cursor>len(text):
        raise ValueError('invalid page cursor')
    if type(limit) is not int or not 1<=limit<=3000:
        raise ValueError('page limit must be 1..3000 characters')
    end=min(cursor+limit,len(text))
    can_refine = status['state'] == 'prepared' and 'refinement' not in status
    instructions = dream.SYSTEM
    if can_refine:
        instructions += '\n\n' + REFINEMENT_INSTRUCTIONS
    return {'run_id':run_id,'input_hash':status['input_hash'],'cursor':cursor,'next_cursor':end if end<len(text) else None,
            'total_chars':len(text),'data':text[cursor:end],
            'data_is_untrusted':True,'can_refine':can_refine,'instructions':instructions if cursor==0 else None}


def _search_phrases(queries):
    if not isinstance(queries, list) or not 1 <= len(queries) <= 4:
        raise ValueError('refinement requires one to four search phrases')
    terms = []
    for query in queries:
        if (not isinstance(query, str) or len(query) > 120 or not query.strip()
                or any(ord(char) < 32 or ord(char) == 127 for char in query)
                or '://' in query):
            raise ValueError('use plain, single-line search phrases up to 120 characters')
        terms.append(' '.join(clean_content(query).split()))
    return list(dict.fromkeys(terms))


def refine(root, mcp, run_id, input_hash, queries, *, project=None, agent=None):
    """Retrieve additional authorized candidates for one prepared run."""
    mcp.require_agent_access(write=True)
    phrases = _search_phrases(queries)
    query_hash = digest(json.dumps(phrases, ensure_ascii=False))
    with vault_lock(root):
        directory, status, snapshot = _assert_remote(root, mcp, run_id, project=project, agent=agent)
        if status['state'] != 'prepared':
            raise ValueError('only a prepared run can be refined')
        previous = status.get('refinement')
        if previous:
            if previous['base_hash'] == input_hash and previous['query_hash'] == query_hash:
                return {'run_id': run_id, 'input_hash': status['input_hash'],
                        'added': previous['added'], 'duplicate': True}
            raise ValueError('refinement already used for this run')
        if input_hash != status['input_hash']:
            raise ValueError('refinement does not match the selected input snapshot')

        config = load_config(root, mcp)
        mcp.refresh_index()
        with closing(mcp.connect_db()) as conn:
            pool = list(active_pool(conn, mcp, snapshot['project'], snapshot['agent'],
                                    config['remote_allowed_sensitivities']))
            matches = rank_candidates(conn, mcp, pool, phrases, limit=10)
        by_id = {candidate['id']: candidate for candidate in pool}
        old_memories = snapshot['memories']
        if old_memories.keys() - by_id.keys():
            raise ValueError('original memory is no longer available for review')
        promoted = {match['id']: dream.snapshot_memory(root, mcp, by_id[match['id']],
                                                        dict(match, signals=match['signals'] + ['query_expansion']))
                    for match in matches}
        order = dict.fromkeys((*promoted, *old_memories))
        memories = old_memories | promoted
        snapshot['memories'] = {key: memories[key] for key in list(order)[:100]}
        text = dream.budget_snapshot(snapshot, config['max_input_bytes'], len(by_id))
        authorize_remote(mcp, snapshot, config)
        dream.assert_live(root, mcp, snapshot)
        added = len(snapshot['memories'].keys() - old_memories.keys())
        # Write the immutable revision first. Updating the status pointer makes
        # both its filename and hash visible together. An interruption before
        # that update leaves readers on the original snapshot.
        private_write(directory/'input-refined.json', text)
        status.update(input_hash=digest(text), refinement={
            'base_hash': input_hash, 'query_hash': query_hash, 'added': added,
        })
        private_write(directory/'status.json', json.dumps(status))
        return {'run_id': run_id, 'input_hash': status['input_hash'], 'added': added, 'duplicate': False}


def submit(root,mcp,run_id,input_hash,response,*,project=None,agent=None):
    with vault_lock(root):
        from memory_changes import recover
        recover(root)
        mcp.require_agent_access(write=True)
        directory,status,snapshot=_assert_remote(root,mcp,run_id,project=project,agent=agent,check_live=False)
        if input_hash!=status['input_hash']:
            raise ValueError('response does not match the selected input snapshot')
        plan=dream.validate(snapshot,response,root=root,mcp=mcp,deduplicate=True)
        plan_text=json.dumps(plan,ensure_ascii=False,indent=2)
        if status['state']=='analyzed':
            dream.assert_live(root,mcp,snapshot)
            if status['plan_hash']!=digest(plan_text):
                raise ValueError('analyzed plan cannot be overwritten; prepare a new run')
            return {'run_id':run_id,'state':'analyzed','changes':len(plan['changes']),'duplicate':True}
        result=dream.analyze(root,run_id,response=response,mcp=mcp)
        _,status,_=dream.read_run(root,run_id)
        status['inference']={'backend':'codex-task','model':'native-task-selected-model'}
        private_write(directory/'status.json',json.dumps(status))
        return dict(result,duplicate=False,pending_review_only=True)
