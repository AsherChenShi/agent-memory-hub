"""Serialized, journaled canonical-memory changes; only called by approval CLI."""
import datetime as dt
import json
from pathlib import Path
import re
import sys
from memory_episodes import clean_content, digest, get_event, private_write, safe_path


def recover(root):
    """Roll back interrupted writes before readers rebuild the derived index.

    Caller holds the vault lock. If a human changed a file after interruption,
    refuse recovery rather than overwriting that new content.
    """
    directory=safe_path(root,'inbox/transactions')
    for path in sorted(directory.glob('*.json')):
        entry=json.loads(path.read_text())
        if entry['state']!='prepared':
            continue
        for rel,change in entry['files'].items():
            file=safe_path(root,rel)
            current=file.read_text() if file.exists() else None
            if current not in (change['before'],change['after']):
                raise ValueError('recovery conflict; review transaction '+path.stem)
        for rel,change in entry['files'].items():
            file=safe_path(root,rel)
            if change['before'] is None:
                file.unlink(missing_ok=True)
            else:
                private_write(file,change['before'])
        entry['state']='rolled_back'
        private_write(path,json.dumps(entry,ensure_ascii=False,indent=2))


def append_lineage(body, entries):
    """Add missing links, preserving existing prose and link aliases."""
    linked = {path.removesuffix(".md") for path in re.findall(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]", body)}
    lines = [f"- {label}: {link}" for label, path, link in entries if path.removesuffix(".md") not in linked]
    if not lines:
        return body
    bullets = "\n".join(lines)
    # Approved destinations contain generated proposal IDs. The path and its
    # ID form one high-entropy scanner token; validate other text as usual.
    clean_content(re.sub(r"\bprop_\d{8}T\d{6}_[0-9a-f]{16}\b", "proposal-id", bullets))
    heading = re.search(r"^## Lineage[ \t]*$", body, re.MULTILINE)
    if heading:
        tail = body[heading.end():]
        next_heading = re.search(r"^#{1,2} ", tail, re.MULTILINE)
        end = heading.end() + next_heading.start() if next_heading else len(body)
        rest = body[end:]
        return body[:end].rstrip() + "\n" + bullets + ("\n\n" + rest if rest else "\n")
    return body.rstrip() + "\n\n## Lineage\n" + bullets + "\n"


def approve(root,mcp,proposal,meta,body,target_dir,by):
    """Apply one reviewed proposal. Caller serializes via vault_lock()."""
    clean_content(body)
    clean_content(meta.get('title',''))
    plan=json.loads(meta.get('change_plan') or '{}')
    operation=plan.get('operation','create')
    if operation not in ('create','supersede','merge','retract'):
        raise ValueError('unsupported change operation')
    targets=plan.get('targets',{})
    if operation=='create' and targets or operation!='create' and not targets:
        raise ValueError('invalid change targets')
    if operation in ('supersede','retract') and len(targets)!=1:
        raise ValueError('operation needs exactly one target')
    if operation=='merge' and len(targets)<2:
        raise ValueError('merge needs at least two targets')
    project=meta.get('project','')
    for ref,expected in plan.get('evidence_hashes',{}).items():
        event=get_event(root,mcp,project,ref,meta.get('proposed_by','codex'))
        if event.get('access')!='allow' or event.get('content_hash')!=expected:
            raise ValueError('evidence unavailable or changed')
    target=safe_path(root,str(target_dir.relative_to(Path(root).resolve()))+'/'+proposal.name)
    if target.exists():
        raise ValueError('approved target already exists')
    destination=str(target.relative_to(Path(root).resolve()))
    backlinks = [("Recalled by" if operation == "retract" else "Superseded by",
                  destination, mcp.obsidian_wikilink(destination, meta["id"]))]
    lineage = []
    changes={}
    for ident,target in targets.items():
        relative=target['path']
        if not relative.startswith('wiki/'):
            raise ValueError('correction target must be a wiki memory')
        path=safe_path(root,relative)
        before=path.read_text()
        if digest(before)!=target['hash']:
            raise ValueError('target changed since review; re-run dreaming')
        old,old_body=mcp.split_frontmatter(before)
        if old.get('id')!=ident or old.get('status')!='active' or old.get('project')!=project:
            raise ValueError('target identity/status/project mismatch')
        if old.get('type')=='project_rule' or old.get('authority_level') in ('hard_rule','project_rule'):
            raise ValueError('dreaming cannot replace governing rules')
        old['status']='recalled' if operation=='retract' else 'superseded'
        old['superseded_by']=meta['id']
        old['updated_at']=dt.date.today().isoformat()
        old_body = append_lineage(old_body, backlinks)
        lineage.append((operation.capitalize(), relative, mcp.obsidian_wikilink(relative, ident)))
        changes[relative]={'before':before,'after':mcp.markdown_with_frontmatter(old,old_body)}
    today=dt.date.today().isoformat()
    approved=dict(meta,status='recalled' if operation=='retract' else 'active',approved_by=by,
                  approved_at=today,updated_at=today)
    approved.setdefault('last_validated_at',None)
    approved.setdefault('verification_kind','legacy_unchecked')
    if targets:
        approved['supersedes']=list(targets)
        body = append_lineage(body, lineage)
    source=str(proposal.relative_to(Path(root).resolve()))
    changes[destination]={'before':None,'after':mcp.markdown_with_frontmatter(approved,body)}
    changes[source]={'before':proposal.read_text(),'after':None}
    journal=safe_path(root,'inbox/transactions/'+meta['id']+'.json')
    record={'state':'prepared','operation':operation,'files':changes}
    private_write(journal,json.dumps(record,ensure_ascii=False,indent=2))
    try:
        for relative,change in changes.items():
            path=safe_path(root,relative)
            if change['after'] is None:
                path.unlink()
            else:
                private_write(path,change['after'])
        result=mcp._refresh_index()
        record['state']='committed'
        private_write(journal,json.dumps(record,ensure_ascii=False,indent=2))
    except Exception:
        recover(root)
        mcp._refresh_index()
        raise
    if (Path(root) / "obsidian").is_dir():
        try:
            from memory_obsidian import sync_views
            sync_views(root, mcp, configure_vault=False)
        except Exception as exc:
            print(f"Obsidian view refresh failed after approval: {type(exc).__name__}", file=sys.stderr)
    return {'approved':meta['id'],'from':source,'to':destination,'status':approved['status'],
            'operation':operation,'indexed_total':result['total'],'similar':[]}
