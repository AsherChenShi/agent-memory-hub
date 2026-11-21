"""Own only the marked Memory Hub section in a shared agent startup file."""
from pathlib import Path
from memory_episodes import digest, private_write, vault_lock

START='<!-- agent-memory:codex:start -->'
END='<!-- agent-memory:codex:end -->'


def render(body):
    return START+'\n'+body.rstrip()+'\n'+END+'\n'


def split_managed(text):
    starts=[i for i,line in enumerate(text.splitlines(keepends=True)) if line.rstrip('\r\n')==START]
    ends=[i for i,line in enumerate(text.splitlines(keepends=True)) if line.rstrip('\r\n')==END]
    if not starts and not ends:
        return None
    if len(starts)!=1 or len(ends)!=1 or starts[0]>=ends[0]:
        raise ValueError('missing, repeated or misordered Memory Hub markers')
    lines=text.splitlines(keepends=True)
    return ''.join(lines[:starts[0]]),''.join(lines[starts[0]:ends[0]+1]),''.join(lines[ends[0]+1:])


def update(existing,body):
    expected=render(body)
    parts=split_managed(existing)
    if parts is not None:
        prefix,_,suffix=parts
        return prefix+expected+suffix
    # Exact legacy-prefix migration preserves every byte following the old Hub
    # export. An unrecognized old section needs review, never duplicate append.
    if existing.startswith(body):
        return expected+existing[len(body):]
    if '## Shared Memory' in existing or '## Constrained Auto-Approve' in existing:
        raise ValueError('unrecognized legacy memory section; review before migration')
    separator='' if not existing or existing.endswith('\n') else '\n'
    return existing+separator+expected


def check(root,target):
    root=Path(root)
    body=(root/'docs/startup/codex.md').read_text()
    expected=render(body)
    installed=Path(target).read_text() if Path(target).exists() else ''
    problems=[]
    try:
        parts=split_managed(installed)
        if parts is None:
            problems.append('managed section missing; run startup sync')
        elif parts[1]!=expected:
            problems.append('managed section differs from canonical startup source')
    except ValueError as error:
        problems.append(str(error))
    if (root/'exports/codex/AGENTS.md').read_text()!=expected:
        problems.append('derived export differs from canonical startup source')
    return {'ok':not problems,'target':str(target),'problems':problems}


def sync(root,target):
    root=Path(root).resolve()
    target=Path(target).expanduser()
    if target.is_symlink():
        raise ValueError('startup target symlink requires explicit review')
    with vault_lock(root):
        body=(root/'docs/startup/codex.md').read_text()
        before=target.read_text() if target.exists() else ''
        after=update(before,body)
        export=root/'exports/codex/AGENTS.md'
        if export.read_text()!=render(body):
            private_write(export,render(body))
        # Refuse a concurrent edit instead of overwriting it.
        if (target.read_text() if target.exists() else '')!=before:
            raise ValueError('startup file changed during synchronization')
        if after!=before:
            private_write(target,after)
        result=check(root,target)
        result.update(changed=after!=before,before_hash=digest(before),after_hash=digest(after))
        return result


def add_parser(groups):
    startup=groups.add_parser('startup',help='Check/sync only the managed Codex startup section')
    sub=startup.add_subparsers(dest='action',required=True)
    for action in ('check','sync'):
        parser=sub.add_parser(action)
        parser.add_argument('--target',default=str(Path.home()/'.codex/AGENTS.md'))


def dispatch(args,root):
    return (check if args.action=='check' else sync)(root,args.target)
