"""Own only the marked Memory Hub section in shared agent startup files and client bundles."""
import json
from pathlib import Path
from memory_episodes import digest, private_write, vault_lock

PROFILES = {
    'codex': {
        'source': 'docs/startup/codex.md',
        'export': 'exports/codex/AGENTS.md',
        'default_target': '.codex/AGENTS.md',
        'marker': 'codex',
    },
    'gemini': {
        'source': 'docs/startup/gemini.md',
        'export': 'exports/gemini/GEMINI.md',
        'default_target': '.gemini/GEMINI.md',
        'marker': 'gemini',
    },
    'antigravity': {
        'source': 'docs/startup/antigravity.md',
        'export': 'exports/antigravity/AGENTS.md',
        'default_target': '.gemini/config/plugins/agent-memory/rules/AGENTS.md',
        'marker': 'antigravity',
    },
}

PROFILE_ALIASES = {
    'gemini_cli': 'gemini',
    'gemini-cli': 'gemini',
    'agy': 'antigravity',
    'antigravity-cli': 'antigravity',
    'antigravity_cli': 'antigravity',
}


def resolve_profile(agent='codex'):
    raw = (agent or 'codex').strip()
    key = PROFILE_ALIASES.get(raw, raw)
    if key not in PROFILES:
        raise ValueError(f'unsupported startup agent: {agent}')
    return key, PROFILES[key]


def markers(agent='codex'):
    _, profile = resolve_profile(agent)
    marker = profile['marker']
    return f'<!-- agent-memory:{marker}:start -->', f'<!-- agent-memory:{marker}:end -->'


START, END = markers('codex')


def render(body, agent='codex'):
    start, end = markers(agent)
    return start + '\n' + body.rstrip() + '\n' + end + '\n'


def split_managed(text, agent='codex'):
    start, end = markers(agent)
    starts = [i for i, line in enumerate(text.splitlines(keepends=True)) if line.rstrip('\r\n') == start]
    ends = [i for i, line in enumerate(text.splitlines(keepends=True)) if line.rstrip('\r\n') == end]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError('missing, repeated or misordered Memory Hub markers')
    lines = text.splitlines(keepends=True)
    return ''.join(lines[:starts[0]]), ''.join(lines[starts[0]:ends[0] + 1]), ''.join(lines[ends[0] + 1:])


def update(existing, body, agent='codex'):
    expected = render(body, agent)
    parts = split_managed(existing, agent)
    if parts is not None:
        prefix, _, suffix = parts
        return prefix + expected + suffix
    # Exact legacy-prefix migration preserves every byte following the old Hub
    # export. An unrecognized old section needs review, never duplicate append.
    if existing.startswith(body):
        return expected + existing[len(body):]
    if '## Shared Memory' in existing or '## Constrained Auto-Approve' in existing:
        raise ValueError('unrecognized legacy memory section; review before migration')
    separator = '' if not existing or existing.endswith('\n') else '\n'
    return existing + separator + expected


def default_target(agent='codex'):
    _, profile = resolve_profile(agent)
    return Path.home() / profile['default_target']


def check(root, target=None, agent='codex'):
    key, profile = resolve_profile(agent)
    root = Path(root)
    resolved_target = Path(target).expanduser() if target is not None else default_target(key)
    body = (root / profile['source']).read_text(encoding='utf-8')
    expected = render(body, key)
    installed = resolved_target.read_text(encoding='utf-8') if resolved_target.exists() else ''
    problems = []
    if resolved_target.is_symlink():
        problems.append('startup target symlink requires explicit review')
    try:
        parts = split_managed(installed, key)
        if parts is None:
            problems.append('managed section missing; run startup sync')
        elif parts[1] != expected:
            problems.append('managed section differs from canonical startup source')
    except ValueError as error:
        problems.append(str(error))
    export_path = root / profile['export']
    if not export_path.exists() or export_path.read_text(encoding='utf-8') != expected:
        problems.append('derived export differs from canonical startup source')
    return {'ok': not problems, 'agent': key, 'target': str(resolved_target), 'problems': problems}


def sync(root, target=None, agent='codex'):
    key, profile = resolve_profile(agent)
    root = Path(root).resolve()
    resolved_target = Path(target).expanduser() if target is not None else default_target(key)
    if resolved_target.is_symlink():
        raise ValueError('startup target symlink requires explicit review')
    with vault_lock(root):
        body = (root / profile['source']).read_text(encoding='utf-8')
        expected = render(body, key)
        before = resolved_target.read_text(encoding='utf-8') if resolved_target.exists() else ''
        after = update(before, body, key)
        export = root / profile['export']
        if not export.exists() or export.read_text(encoding='utf-8') != expected:
            private_write(export, expected)
        # Refuse a concurrent edit instead of overwriting it.
        if (resolved_target.read_text(encoding='utf-8') if resolved_target.exists() else '') != before:
            raise ValueError('startup file changed during synchronization')
        if after != before:
            private_write(resolved_target, after)
        result = check(root, resolved_target, key)
        result.update(changed=after != before, before_hash=digest(before), after_hash=digest(after))
        return result


def antigravity_plugin_files(root):
    root = Path(root).resolve()
    mcp_bin = str(root / 'bin/agent-memory-mcp')
    plugin_manifest = {
        'name': 'agent-memory',
        'displayName': 'Personal Agent Memory',
        'version': '1.0.0',
        'description': 'Local Markdown/Git Memory Hub integration: MCP recall tools, task context packs, and governed durable-memory proposals.',
        'suggestedPrompts': [
            'Recall project context and pitfalls from agent-memory before starting this task',
            'Search agent-memory for past decisions on this topic',
            'Distill durable learnings from this session and propose them to agent-memory',
        ],
    }
    mcp_config = {
        'mcpServers': {
            'agent_memory': {
                'command': mcp_bin,
                'args': ['serve'],
            }
        }
    }
    readme = (
        '# Personal Agent Memory — Antigravity Plugin\n\n'
        'Generated from `~/agent-memory` (`agent-memory-cli startup plugin-sync`).\n'
        'Provides the `agent_memory` stdio MCP server, always-on startup rules (`rules/AGENTS.md`), '
        'and the `agent-memory` workflow skill (`skills/agent-memory/SKILL.md`).\n'
    )
    skill = (root / 'docs/startup/antigravity-skill.md').read_text(encoding='utf-8')
    return {
        'plugin.json': json.dumps(plugin_manifest, ensure_ascii=False, indent=2) + '\n',
        'mcp_config.json': json.dumps(mcp_config, ensure_ascii=False, indent=2) + '\n',
        'README.md': readme,
        'skills/agent-memory/SKILL.md': skill,
    }


def _reject_symlink_chain(base, relative_paths):
    if base.is_symlink():
        raise ValueError('plugin directory symlink requires explicit review')
    for rel in relative_paths:
        candidate = base / rel
        for parent in [candidate, *candidate.parents]:
            if parent == base.parent:
                break
            if parent.is_symlink():
                raise ValueError(f'symlink inside plugin bundle requires explicit review: {parent}')


def plugin_check(root, plugin_dir=None):
    root = Path(root).resolve()
    bundle = Path(plugin_dir).expanduser() if plugin_dir is not None else (Path.home() / '.gemini/config/plugins/agent-memory')
    expected_files = antigravity_plugin_files(root)
    problems = []
    try:
        _reject_symlink_chain(bundle, [*expected_files.keys(), 'rules/AGENTS.md'])
    except ValueError as error:
        problems.append(str(error))
    for rel, expected in expected_files.items():
        path = bundle / rel
        if not path.exists():
            problems.append(f'missing {rel}')
        elif path.read_text(encoding='utf-8') != expected:
            problems.append(f'{rel} differs from canonical bundle')
    rules_result = check(root, bundle / 'rules/AGENTS.md', agent='antigravity')
    problems.extend(rules_result['problems'])
    return {'ok': not problems, 'plugin_dir': str(bundle), 'problems': problems}


def plugin_sync(root, plugin_dir=None):
    root = Path(root).resolve()
    bundle = Path(plugin_dir).expanduser() if plugin_dir is not None else (Path.home() / '.gemini/config/plugins/agent-memory')
    expected_files = antigravity_plugin_files(root)
    _reject_symlink_chain(bundle, [*expected_files.keys(), 'rules/AGENTS.md'])
    changed = False
    with vault_lock(root):
        for rel, expected in expected_files.items():
            path = bundle / rel
            current = path.read_text(encoding='utf-8') if path.exists() else None
            if current != expected:
                private_write(path, expected)
                changed = True
        rules_sync = sync(root, bundle / 'rules/AGENTS.md', agent='antigravity')
        changed = changed or rules_sync['changed']
        result = plugin_check(root, bundle)
        result['changed'] = changed
        return result


def gemini_mcp_entry(root):
    return {
        'command': str(Path(root).resolve() / 'bin/agent-memory-mcp'),
        'args': ['serve'],
    }


def gemini_mcp_check(root, settings_path=None):
    root = Path(root).resolve()
    path = Path(settings_path).expanduser() if settings_path is not None else (Path.home() / '.gemini/settings.json')
    problems = []
    if path.is_symlink():
        problems.append('gemini settings symlink requires explicit review')
    elif not path.exists():
        problems.append('gemini settings.json missing; run startup gemini-mcp-sync')
    else:
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                problems.append('gemini settings.json root must be a JSON object')
            else:
                servers = data.get('mcpServers')
                if not isinstance(servers, dict) or servers.get('agent_memory') != gemini_mcp_entry(root):
                    problems.append('mcpServers.agent_memory missing or differs from canonical entry')
        except json.JSONDecodeError as error:
            problems.append(f'invalid gemini settings.json: {error}')
    return {'ok': not problems, 'settings': str(path), 'problems': problems}


def gemini_mcp_sync(root, settings_path=None):
    root = Path(root).resolve()
    path = Path(settings_path).expanduser() if settings_path is not None else (Path.home() / '.gemini/settings.json')
    if path.is_symlink():
        raise ValueError('gemini settings symlink requires explicit review')
    with vault_lock(root):
        before = path.read_text(encoding='utf-8') if path.exists() else ''
        if before.strip():
            data = json.loads(before)
            if not isinstance(data, dict):
                raise ValueError('gemini settings.json root must be a JSON object')
        else:
            data = {}
        servers = data.get('mcpServers')
        if servers is None:
            servers = {}
        if not isinstance(servers, dict):
            raise ValueError('gemini settings.json mcpServers must be a JSON object')
        servers = dict(servers)
        servers['agent_memory'] = gemini_mcp_entry(root)
        updated = dict(data)
        updated['mcpServers'] = servers
        after = json.dumps(updated, ensure_ascii=False, indent=2) + '\n'
        if (path.read_text(encoding='utf-8') if path.exists() else '') != before:
            raise ValueError('gemini settings.json changed during synchronization')
        if after != before:
            private_write(path, after)
        result = gemini_mcp_check(root, path)
        result['changed'] = after != before
        return result


def add_parser(groups):
    startup = groups.add_parser('startup', help='Check/sync managed startup sections and Antigravity/Gemini wiring')
    sub = startup.add_subparsers(dest='action', required=True)
    for action in ('check', 'sync'):
        parser = sub.add_parser(action)
        parser.add_argument('--agent', default='codex',
                            help='Startup profile: codex (default), gemini, antigravity, or all')
        parser.add_argument('--target', default=None,
                            help='Explicit target Markdown path (defaults to the agent global startup file)')
    for action in ('plugin-check', 'plugin-sync'):
        parser = sub.add_parser(action, help='Check/sync the Antigravity agent-memory global plugin bundle')
        parser.add_argument('--plugin-dir', default=None)
    for action in ('gemini-mcp-check', 'gemini-mcp-sync'):
        parser = sub.add_parser(action, help='Check/sync mcpServers.agent_memory in ~/.gemini/settings.json')
        parser.add_argument('--settings', default=None)


def dispatch(args, root):
    if args.action in ('plugin-check', 'plugin-sync'):
        fn = plugin_check if args.action == 'plugin-check' else plugin_sync
        return fn(root, args.plugin_dir)
    if args.action in ('gemini-mcp-check', 'gemini-mcp-sync'):
        fn = gemini_mcp_check if args.action == 'gemini-mcp-check' else gemini_mcp_sync
        return fn(root, args.settings)
    fn = check if args.action == 'check' else sync
    if args.agent == 'all':
        if args.target is not None:
            raise ValueError('--target cannot be combined with --agent all')
        results = {name: fn(root, None, name) for name in PROFILES}
        return {'ok': all(item['ok'] for item in results.values()), 'agents': results}
    return fn(root, args.target, args.agent)
