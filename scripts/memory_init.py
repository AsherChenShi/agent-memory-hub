"""Set up local Memory Hub clients and check vault health."""
import errno
import json
import os
from pathlib import Path
import sys
import tempfile

import memory_obsidian as obsidian
import memory_packs
import memory_startup as startup
from memory_episodes import vault_lock

HOOK = Path('.git/hooks/pre-commit')
HOOK_SOURCE = Path('scripts/hooks/pre-commit')
INDEX_TARGETS = (
    Path('indexes/memory.sqlite'), Path('indexes/memory.sqlite-wal'),
    Path('indexes/memory.sqlite-shm'), Path('indexes/memory.sqlite-journal'),
    Path('indexes/memory-write.lock'),
)
OBSIDIAN_APP = Path('/Applications/Obsidian.app')
AGENTS = ('codex', 'claude', 'antigravity', 'gemini', 'workbuddy')
OBSIDIAN_TARGETS = (
    *(Path('obsidian') / name for name in obsidian.VIEWS),
    *(Path('.obsidian') / name for name in ('graph.json', 'bookmarks.json', obsidian.COMMUNITY_PLUGINS)),
    *(Path('.obsidian') / obsidian.PLUGIN_DIR / name for name in obsidian.PLUGIN_FILES),
)
MCP_SYNC = {
    'codex': startup.codex_mcp_sync,
    'claude': startup.claude_mcp_sync,
    'gemini': startup.gemini_mcp_sync,
}
MCP_CHECK = {
    'codex': startup.codex_mcp_check,
    'claude': startup.claude_mcp_check,
    'gemini': startup.gemini_mcp_check,
}


def installed_agents(home=None):
    workbuddy = startup.workbuddy_roots(home, installed_only=True)
    home = Path(home or Path.home()).expanduser().absolute()
    gemini = home / '.gemini'
    bundle = startup.plugin_directory(home)
    antigravity = (gemini / 'antigravity').is_dir() or bundle.is_dir()
    # The Antigravity bundle alone creates a .gemini directory.
    gemini_cli = gemini.is_dir() and (
        not bundle.is_dir() or any(path.name not in ('config', 'antigravity') for path in gemini.iterdir())
    )
    present = {
        'codex': (home / '.codex').is_dir(),
        'claude': (home / '.claude').is_dir() or (home / '.claude.json').is_file(),
        'antigravity': antigravity,
        'gemini': gemini_cli,
        'workbuddy': bool(workbuddy),
    }
    return [agent for agent in AGENTS if present[agent]]


def select_agents(home, agents):
    if agents is None:
        return installed_agents(home) or list(AGENTS)
    names = [name.strip() for name in agents.split(',')]
    if not all(names):
        raise ValueError('--agents requires a comma-separated list of agent names')
    return list(dict.fromkeys(startup.resolve_profile(name)[0] for name in names))


def mcp_targets(root, home, agent):
    if agent == 'antigravity':
        bundle = startup.plugin_directory(home)
        return [bundle / name for name in startup.antigravity_plugin_files(root)]
    return [startup.mcp_config_path(agent, home)]


def install_hook(root):
    target = root / HOOK
    try:
        if not target.parent.is_dir():
            return 'skipped_missing'
        expected = (root / HOOK_SOURCE).read_bytes()
        before = target.read_bytes() if target.exists() else None
        if before == expected and os.access(target, os.X_OK):
            return 'unchanged'
        fd, name = tempfile.mkstemp(prefix='.pre-commit-', dir=target.parent)
        try:
            with os.fdopen(fd, 'wb') as handle:
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), 0o755)
                handle.write(expected)
            if before is not None and b'# agent-memory managed hook' not in before:
                startup.backup_once(target, before)
            os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)
    except OSError as error:
        if isinstance(error, PermissionError) or error.errno == errno.EROFS:
            return 'skipped_readonly'
        raise
    return 'installed'


def init(root, get_mcp, *, home=None, agents=None, with_obsidian=None, with_packs=None,
         yes=False, dry_run=False):
    root = Path(root).resolve()
    workbuddy_home = home
    home = Path(home or Path.home()).expanduser().absolute()
    selected = select_agents(workbuddy_home, agents)
    if with_obsidian is None:
        with_obsidian = (root / '.obsidian').exists() or OBSIDIAN_APP.exists()
    apply = yes and not dry_run
    actions = []

    def plan(action, targets, *, enabled=True, **details):
        item = {'action': action, 'targets': [str(path) for path in targets],
                'status': 'planned' if enabled else 'skipped_disabled', **details}
        actions.append(item)
        return item

    index = plan('index_refresh', [root / path for path in INDEX_TARGETS])
    packs = memory_packs.select_packs(root, *with_packs.split(',')) if with_packs is not None else []
    if packs:
        pack_plan = plan('packs_install', [root / pack.target_dir for pack in packs],
                         packs=[pack.id for pack in packs])
    hook = plan('git_hooks', [root / HOOK])
    client_plans = {}
    external = []
    internal = [*(root / path for path in INDEX_TARGETS), root / HOOK, startup.backup_path(root / HOOK)]
    for agent in selected:
        export = root / startup.PROFILES[agent]['export']
        internal.append(export)
        if agent == 'workbuddy':
            targets = [path for config in startup.workbuddy_roots(workbuddy_home)
                       for path in startup.workbuddy_bundle_paths(config)]
            client_plans[agent] = plan('startup_bundle', [export, *targets], agent=agent)
            continue
        target = startup.default_target(agent, home)
        config = mcp_targets(root, home, agent)
        rules = plan('startup', [target, export], agent=agent)
        registration = plan('mcp_config', config, agent=agent)
        client_plans[agent] = (target, rules, registration)
        external.extend([target, *config])

    obsidian_files = [root / path for path in OBSIDIAN_TARGETS]
    obsidian_plan = plan('obsidian_sync', obsidian_files, enabled=with_obsidian)
    result = {'ok': True, 'mode': 'apply' if apply else 'dry_run', 'applied': apply,
              'agents': selected, 'actions': actions}
    if not apply:
        return result

    startup.reject_symlinks(home, [*external, *(startup.backup_path(path) for path in external)])
    startup.reject_symlinks(root, internal + (obsidian_files if with_obsidian else []))
    with vault_lock(root):
        mcp = get_mcp()
        if packs:
            installed = memory_packs.install(root, mcp, packs, refresh_views=False)
            pack_plan.update(status='installed', result=installed)
            index_result = installed['index']
        else:
            index_result = mcp.refresh_index()
        index.update(status='refreshed', result=index_result)
        hook['status'] = install_hook(root)
        for agent, client_plan in client_plans.items():
            if agent == 'workbuddy':
                bundle = startup.workbuddy_bundle_sync(root, home=workbuddy_home, backup=True)
                client_plan.update(status='synced', result=bundle)
                continue
            target, rules, registration = client_plan
            if agent == 'antigravity':
                bundle = startup.plugin_sync(root, home=home, backup=True)
                registration.update(status='synced', result=bundle)
                rules['status'] = 'synced'
            else:
                config_result = MCP_SYNC[agent](root, home=home, backup=True)
                registration.update(status='synced', result=config_result)
                rules.update(status='synced', result=startup.sync(root, target, agent, backup=True))
        if with_obsidian:
            obsidian_plan.update(status='synced', result=obsidian.sync_views(root, mcp, configure_vault=True))
    result['ok'] = all(item.get('result', {}).get('ok', True) for item in actions)
    return result


def check_fts5():
    from contextlib import closing
    import sqlite3

    if sys.version_info < (3, 9):
        raise RuntimeError('Python 3.9 or higher is required')
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.execute('CREATE VIRTUAL TABLE smoke USING fts5(content)')
        conn.execute('INSERT INTO smoke VALUES (?)', ('memory hub',))
        if conn.execute('SELECT count(*) FROM smoke WHERE smoke MATCH ?', ('memory',)).fetchone() != (1,):
            raise RuntimeError('SQLite FTS5 query failed')


def check_layout(root, mcp):
    required = ('profile', 'agents', 'wiki', 'inbox/proposals', 'policies', 'exports')
    missing = [name for name in required if not (root / name).is_dir()]
    if missing:
        raise ValueError('missing directories: ' + ', '.join(missing))
    checked = mcp.lint_policies()
    for path in sorted((root / 'policies').iterdir()):
        if path.suffix not in ('.yaml', '.yml'):
            continue
        try:
            policy = mcp.yaml_like_load(path.read_text(encoding='utf-8'), strict=True)
            if not isinstance(policy, dict) or not policy:
                raise ValueError('expected a nonempty policy mapping')
        except (OSError, ValueError) as error:
            raise ValueError(f'{path.name}: {error}') from error
        if path.name not in checked:
            checked.append(path.name)
    return {'policies': checked}


def check_index(root, mcp):
    startup.reject_symlinks(root, [root / path for path in INDEX_TARGETS])
    stats = mcp.refresh_index()
    pack = mcp.context_pack({'agent': 'codex', 'task': 'doctor smoke check'})
    if not pack.get('content') or pack.get('agent') != 'codex':
        raise ValueError('context pack smoke check failed')
    # An empty focused pack is normal in a new vault with only the agent registry.
    registry = mcp.search_memories(dict(agent="codex", query="registry", status="active", record_log=False))
    return {'total': stats['total'], 'recalled': len(set(pack['source_ids']) |
                                                    {item['id'] for item in registry['items']})}


def check_secrets(root, mcp):
    from secret_scan import scan_text  # noqa: F401
    from secret_backend import VALID_REF_PROVIDERS

    refs = root / 'secrets/refs.yaml'
    if not refs.exists():
        return {'refs': 'absent'}
    parsed = mcp.yaml_like_load(refs.read_text(encoding='utf-8'), strict=True)
    entries = parsed.get('secrets') if isinstance(parsed, dict) else None
    if not isinstance(entries, dict):
        raise ValueError('secrets/refs.yaml must define a secrets mapping')
    for ref in entries.values():
        if (not isinstance(ref, dict) or ref.get('provider', 'auto') not in VALID_REF_PROVIDERS
                or not all(isinstance(ref.get(key), str) and ref[key].strip() for key in ('service', 'account'))):
            raise ValueError('secrets/refs.yaml contains an invalid provider or service/account reference')
    required = parsed.get('required_here', [])
    if not isinstance(required, list) or any(not isinstance(item, str) or item not in entries for item in required):
        raise ValueError('secrets/refs.yaml contains an invalid required_here list')
    return {'refs': 'valid', 'count': len(entries)}


def check_hook(root):
    target = root / HOOK
    startup.reject_symlinks(root, [target])
    if not target.is_file() or not os.access(target, os.X_OK):
        raise ValueError('pre-commit hook missing or non-executable; run init --yes')
    if target.read_bytes() != (root / HOOK_SOURCE).read_bytes():
        raise ValueError('pre-commit hook differs from the managed hook; run init --yes')
    return {'target': str(target)}


def check_clients(root, home):
    clients = {}
    for agent in installed_agents(home):
        try:
            if agent == 'workbuddy':
                clients[agent] = startup.workbuddy_bundle_check(root, home=home, stdio=True)
                continue
            client_home = Path(home or Path.home()).expanduser().absolute()
            target = startup.default_target(agent, client_home)
            startup.reject_symlinks(client_home, [target, *mcp_targets(root, client_home, agent)])
            rules = startup.check(root, target, agent)
            config = (startup.plugin_check(root, home=client_home) if agent == 'antigravity'
                      else MCP_CHECK[agent](root, home=client_home))
            clients[agent] = {'ok': rules['ok'] and config['ok'], 'startup': rules, 'mcp_config': config}
        except (OSError, ValueError) as error:
            clients[agent] = {'ok': False, 'error': str(error)}
    return {'ok': all(client['ok'] for client in clients.values()), 'agents': clients}


def doctor(root, get_mcp, *, home=None, portable=False):
    root = Path(root).resolve()
    checks = {}

    def run(name, check, *args, skip=False):
        if skip:
            checks[name] = {'ok': True, 'status': 'skipped'}
            return
        try:
            details = check(*args) or {}
            ok = details.get('ok', True)
            checks[name] = {'ok': ok, 'status': 'passed' if ok else 'failed', **details}
        except Exception as error:
            checks[name] = {'ok': False, 'status': 'failed', 'error': str(error)}

    run('python_fts5', check_fts5)
    run('vault_layout', lambda: check_layout(root, get_mcp()))
    run('index_and_recall', lambda: check_index(root, get_mcp()))
    run('secret_hygiene', lambda: check_secrets(root, get_mcp()))
    run('git_pre_commit', check_hook, root, skip=portable)
    run('client_wiring', check_clients, root, home, skip=portable)
    warnings = startup.startup_size_report(root, home=home, include_clients=not portable)['truncation_warnings']
    return {'ok': all(check['ok'] for check in checks.values()), 'portable': portable, 'checks': checks,
            'truncation_warnings': warnings}


def add_parser(groups):
    setup = groups.add_parser('init', help='Preview or apply local agent setup')
    setup.add_argument('--agents', help='Comma-separated list of codex, claude, antigravity, gemini, workbuddy')
    setup.add_argument('--with-packs', '--install-packs', nargs='?', const='all', metavar='PACKS',
                       help='Install a comma-separated list of starter packs or all packs')
    mode = setup.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='Preview all changes (default)')
    mode.add_argument('--yes', action='store_true', help='Apply the setup')
    ui = setup.add_mutually_exclusive_group()
    ui.add_argument('--with-obsidian', dest='with_obsidian', action='store_true', default=None)
    ui.add_argument('--no-obsidian', dest='with_obsidian', action='store_false')

    health = groups.add_parser('doctor', help='Check Memory Hub health')
    health.add_argument('--portable', action='store_true', help='Skip Git hook and client wiring checks')
    for parser in (setup, health):
        parser.add_argument('--home', type=Path, help='Override the home directory for agent settings')
        parser.add_argument('--json', action='store_true', help='Emit JSON')


def dispatch(args, root, get_mcp):
    try:
        if args.group == 'init':
            result = init(root, get_mcp, home=args.home, agents=args.agents,
                          yes=args.yes, dry_run=args.dry_run, with_obsidian=args.with_obsidian,
                          with_packs=args.with_packs)
        else:
            result = doctor(root, get_mcp, home=args.home, portable=args.portable)
    except Exception as error:
        result = {'ok': False, 'error': str(error)}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif 'error' in result:
        print(result['error'], file=sys.stderr)
    elif args.group == 'init':
        print('Memory Hub setup' if result['applied'] else 'Memory Hub setup preview (use --yes to apply)')
        for action in result['actions']:
            label = ' '.join(filter(None, (action.get('agent'), action['action'])))
            print(f"  {label} ({action['status']})")
            for target in action['targets']:
                print(f'    {target}')
    else:
        print('Memory Hub health')
        for name, outcome in result['checks'].items():
            print(f"  {outcome['status']:7} {name}")
            if 'error' in outcome:
                print(f"    {outcome['error']}")
            for agent, client in outcome.get('agents', {}).items():
                if not client['ok']:
                    if 'error' in client:
                        messages = [client['error']]
                    elif 'problems' in client:
                        messages = client['problems']
                    else:
                        messages = dict.fromkeys(client['startup']['problems'] + client['mcp_config']['problems'])
                    for message in messages:
                        print(f'    {agent}: {message}')
        for warning in result['truncation_warnings']:
            print(f"  {warning['level']} {warning['path']} ({warning['lines']} lines, {warning['bytes']} bytes)")
            print(f"    {warning['message']}")
    return 0 if result['ok'] else 1
