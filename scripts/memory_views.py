"""Deterministic, policy-filtered navigation derived from canonical memory IDs."""
import json
from pathlib import Path
from memory_episodes import clean_content, digest, identifier, private_write, resolve_agent, safe_path, vault_lock

CANONICAL=('wiki/','projects/','profile/','agents/')


def build(root,mcp,project,agent='codex',budget=1500,write=False):
    identifier(project);identifier(agent)
    agents=mcp.load_policy().get('agents',{})
    resolved=resolve_agent(agents,agent)
    if resolved not in agents:
        raise PermissionError('unknown navigation identity')
    budget=max(1,min(int(budget),12000))
    exports=mcp.yaml_like_load((Path(root)/'policies/export-rules.yaml').read_text(encoding="utf-8"))
    allowed=set(exports['targets']['repo_agents_md']['allow'])
    with vault_lock(root):
        mcp.refresh_index()
        conn=mcp.connect_db()
        try:
            rows=conn.execute("SELECT * FROM memories WHERE status='active' AND (project=? OR (scope='global' AND coalesce(project,'')='')) ORDER BY type, title, id",(project,)).fetchall()
        finally:
            conn.close()
        entries=[]
        for row in rows:
            if not row['path'].startswith(CANONICAL) or row['sensitivity'] not in allowed:
                continue
            item=mcp.row_to_item(row,agent)
            if item is not None and item['access']=='allow':
                entries.append(item)
        header='# Memory navigation — '+project+'\n\nDerived index; use memory.get(id_or_path=ID) for details and evidence.\n'
        content=header if len(header.encode())<=budget else ''
        included=[]
        for item in entries:
            title=' '.join(item['title'].split()).replace('`',"'")
            line='\n- '+item['type']+': `'+item['id']+'` — '+title+'\n'
            if len((content+line).encode())<=budget:
                clean_content(line)
                content+=line
                included.append(item)
        manifest={item['id']:{'path':item['path'],'hash':digest(safe_path(root,item['path']).read_text(encoding="utf-8"))} for item in included}
        result={'project':project,'agent':agent,'content':content,'source_ids':list(manifest),
                'source_hashes':manifest,'omitted':len(entries)-len(included),
                'estimated_tokens':len(content.encode()),'budget_estimator':'conservative_utf8_bytes'}
        if write:
            output=safe_path(root,f'exports/{agent}/{project}/MEMORY.md')
            private_write(output,content)
            private_write(output.with_suffix('.json'),json.dumps(result,ensure_ascii=False,indent=2))
            result['path']=output.relative_to(Path(root).resolve()).as_posix()
        return result


def add_parser(groups):
    views=groups.add_parser('views',help='Build navigation from approved, exportable memories only')
    sub=views.add_subparsers(dest='action',required=True)
    build=sub.add_parser('build');build.add_argument('--project',required=True)
    build.add_argument('--agent',default='codex');build.add_argument('--budget',type=int,default=1500)


def dispatch(args,root,mcp):
    return build(root,mcp,args.project,args.agent,args.budget,write=True)
