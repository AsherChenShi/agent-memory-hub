"""Own only the marked Memory Hub section in shared agent startup files and client bundles."""
import json
import os
import re
from pathlib import Path
from memory_episodes import digest, private_write, vault_lock

try:
    import tomllib
except ImportError:  # Python 3.9 and 3.10
    tomllib = None

PROFILES = {
    'codex': {
        'source': 'docs/startup/codex.md',
        'export': 'exports/codex/AGENTS.md',
        'default_target': '.codex/AGENTS.md',
        'marker': 'codex',
    },
    'claude': {
        'source': 'docs/startup/claude.md',
        'export': 'exports/claude/CLAUDE.md',
        'default_target': '.claude/CLAUDE.md',
        'marker': 'claude',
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
    'claude_code': 'claude',
    'claude-code': 'claude',
    'gemini_cli': 'gemini',
    'gemini-cli': 'gemini',
    'agy': 'antigravity',
    'antigravity-cli': 'antigravity',
    'antigravity_cli': 'antigravity',
}

CLAUDE_LEGACY = (
    '# Shared Memory\n\n'
    'Before architectural changes, unfamiliar project work, or multi-step implementation, '
    'use the `memory.context_pack` MCP tool with agent = "claude-code".\n\n'
    'Save durable learnings as memory proposals via the `memory.propose_write` MCP tool '
    '— never direct writes to the canonical vault.\n'
)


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
    return split_marked(text, *markers(agent))


def split_marked(text, start, end):
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip('\r\n') == start]
    ends = [i for i, line in enumerate(lines) if line.rstrip('\r\n') == end]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError('missing, repeated or misordered Memory Hub markers')
    return ''.join(lines[:starts[0]]), ''.join(lines[starts[0]:ends[0] + 1]), ''.join(lines[ends[0] + 1:])


def update(existing, body, agent='codex'):
    expected = render(body, agent)
    parts = split_managed(existing, agent)
    if parts is not None:
        prefix, _, suffix = parts
        return prefix + expected + suffix
    # Exact legacy-prefix migration preserves every byte following the old Hub
    # export. An unrecognized old section needs review, never duplicate append.
    legacy = (body, CLAUDE_LEGACY) if resolve_profile(agent)[0] == 'claude' else (body,)
    for old_body in legacy:
        for prefix in (old_body, old_body.replace('\n', '\r\n')):
            if existing.startswith(prefix):
                return expected + existing[len(prefix):]
    if re.search(r'^#{1,2} (Shared Memory|Constrained Auto-Approve)', existing, re.M):
        raise ValueError('unrecognized legacy memory section; review before migration')
    separator = '' if not existing or existing.endswith('\n') else '\n'
    return existing + separator + expected


def default_target(agent='codex', home=None):
    _, profile = resolve_profile(agent)
    return Path(home or Path.home()) / profile['default_target']


def read_client_file(path):
    # Disable newline translation so backups and unmanaged text retain their bytes.
    with path.open(encoding='utf-8', newline='') as handle:
        return handle.read()


def reject_symlinks(base, paths):
    for path in paths:
        for candidate in (path, *path.parents):
            if candidate.is_symlink():
                raise ValueError(f'symlink target requires explicit review: {candidate}')
            if candidate == base:
                break


def backup_path(path):
    return path.with_name(path.name + '.bak')


def backup_once(path, before):
    backup = backup_path(path)
    if backup.is_symlink():
        raise ValueError(f'symlink target requires explicit review: {backup}')
    try:
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not backup.is_file():
            raise ValueError(f'backup target must be a regular file: {backup}')
        return
    try:
        with os.fdopen(fd, 'wb') as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(before)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        backup.unlink()
        raise


def write_client_file(path, before, after, *, backup=False):
    if path.is_symlink():
        raise ValueError(f'symlink target requires explicit review: {path}')
    current = read_client_file(path) if path.exists() else None
    if current != before:
        raise ValueError(f'client file changed during synchronization: {path}')
    if before == after:
        return False
    if backup and before is not None:
        backup_once(path, before.encode('utf-8'))
    private_write(path, after)
    return True


def check(root, target=None, agent='codex'):
    key, profile = resolve_profile(agent)
    root = Path(root)
    resolved_target = Path(target).expanduser() if target is not None else default_target(key)
    body = (root / profile['source']).read_text(encoding='utf-8')
    expected = render(body, key)
    problems = []
    if resolved_target.is_symlink():
        problems.append('startup target symlink requires explicit review')
    else:
        installed = resolved_target.read_text(encoding='utf-8') if resolved_target.exists() else ''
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


def sync(root, target=None, agent='codex', *, backup=False):
    key, profile = resolve_profile(agent)
    root = Path(root).resolve()
    resolved_target = Path(target).expanduser() if target is not None else default_target(key)
    if resolved_target.is_symlink():
        raise ValueError('startup target symlink requires explicit review')
    with vault_lock(root):
        body = (root / profile['source']).read_text(encoding='utf-8')
        expected = render(body, key)
        before = read_client_file(resolved_target) if resolved_target.exists() else None
        after = update(before or '', body, key)
        export = root / profile['export']
        if not export.exists() or export.read_text(encoding='utf-8') != expected:
            private_write(export, expected)
        changed = write_client_file(resolved_target, before, after, backup=backup)
        result = check(root, resolved_target, key)
        result.update(changed=changed, before_hash=digest(before or ''), after_hash=digest(after))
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
    hooks_config = {
        'agent-memory-auto-recall': {
            'PreInvocation': [
                {
                    'type': 'command',
                    'command': 'python3 ./hooks/auto_recall.py',
                    'timeout': 10,
                }
            ]
        }
    }
    auto_recall_script = (
        '#!/usr/bin/env python3\n'
        '"""Antigravity PreInvocation hook: auto-inject agent-memory context pack with per-conversation dedup."""\n\n'
        'import hashlib\n'
        'import json\n'
        'import os\n'
        'import subprocess\n'
        'import sys\n'
        'import tempfile\n'
        'from pathlib import Path\n\n'
        f'MCP_BIN = {json.dumps(mcp_bin)}\n'
        'BUDGET_TOKENS = 2500\n\n\n'
        'def _state_path(conversation_id: str) -> Path:\n'
        '    base = os.environ.get("PLUGIN_DATA") or os.path.join(\n'
        '        tempfile.gettempdir(), "agent-memory-antigravity-recall"\n'
        '    )\n'
        '    digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:24]\n'
        '    return Path(base) / f"recall_{digest}.json"\n\n\n'
        'def _load_state(path: Path) -> dict:\n'
        '    try:\n'
        '        data = json.loads(path.read_text(encoding="utf-8"))\n'
        '        return data if isinstance(data, dict) else {}\n'
        '    except Exception:\n'
        '        return {}\n\n\n'
        'def _save_state(path: Path, state: dict) -> None:\n'
        '    try:\n'
        '        path.parent.mkdir(parents=True, exist_ok=True)\n'
        '        tmp = path.with_suffix(".tmp")\n'
        '        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")\n'
        '        os.chmod(tmp, 0o600)\n'
        '        tmp.replace(path)\n'
        '    except Exception:\n'
        '        pass\n\n\n'
        'def main() -> None:\n'
        '    try:\n'
        '        payload = json.loads(sys.stdin.read() or "{}")\n'
        '    except Exception:\n'
        '        print("{}")\n'
        '        return\n\n'
        '    invocation_num = payload.get("invocationNum")\n'
        '    if isinstance(invocation_num, int) and invocation_num > 1:\n'
        '        print("{}")\n'
        '        return\n\n'
        '    task = (payload.get("lastUserInput") or "").strip()\n'
        '    if not task:\n'
        '        print("{}")\n'
        '        return\n\n'
        '    conversation_id = (payload.get("conversationId") or "").strip()\n'
        '    state_file = _state_path(conversation_id) if conversation_id else None\n'
        '    state = _load_state(state_file) if state_file else {}\n\n'
        '    if state_file and state.get("last_task") == task:\n'
        '        print("{}")\n'
        '        return\n\n'
        '    workspace_paths = payload.get("workspacePaths") or []\n'
        '    cwd = payload.get("cwd") or (workspace_paths[0] if workspace_paths else "")\n\n'
        '    cmd = [\n'
        '        MCP_BIN,\n'
        '        "context-pack",\n'
        '        "--task", task,\n'
        '        "--agent", "antigravity",\n'
        '        "--budget-tokens", str(BUDGET_TOKENS),\n'
        '    ]\n'
        '    if cwd:\n'
        '        cmd.extend(["--cwd", cwd])\n\n'
        '    try:\n'
        '        proc = subprocess.run(\n'
        '            cmd,\n'
        '            capture_output=True,\n'
        '            text=True,\n'
        '            timeout=8,\n'
        '            check=False,\n'
        '        )\n'
        '    except Exception:\n'
        '        print("{}")\n'
        '        return\n\n'
        '    if proc.returncode != 0 or not proc.stdout.strip():\n'
        '        print("{}")\n'
        '        return\n\n'
        '    try:\n'
        '        pack = json.loads(proc.stdout)\n'
        '    except Exception:\n'
        '        print("{}")\n'
        '        return\n\n'
        '    content = (pack.get("content") or "").strip()\n'
        '    source_ids = [str(s) for s in (pack.get("source_ids") or []) if s]\n'
        '    if not content or not source_ids:\n'
        '        if state_file:\n'
        '            state["last_task"] = task\n'
        '            _save_state(state_file, state)\n'
        '        print("{}")\n'
        '        return\n\n'
        '    seen_ids = set(state.get("seen_source_ids") or [])\n'
        '    new_ids = [sid for sid in source_ids if sid not in seen_ids]\n'
        '    if seen_ids and not new_ids:\n'
        '        if state_file:\n'
        '            state["last_task"] = task\n'
        '            _save_state(state_file, state)\n'
        '        print("{}")\n'
        '        return\n\n'
        '    if state_file:\n'
        '        state["last_task"] = task\n'
        '        state["seen_source_ids"] = sorted(seen_ids.union(source_ids))\n'
        '        _save_state(state_file, state)\n\n'
        '    msg = (\n'
        '        "<agent-memory-auto-recall>\\n"\n'
        '        + content\n'
        '        + "\\n</agent-memory-auto-recall>"\n'
        '    )\n'
        '    print(json.dumps({\n'
        '        "injectSteps": [\n'
        '            {"systemMessage": {"systemMessage": msg}}\n'
        '        ]\n'
        '    }, ensure_ascii=False))\n\n\n'
        'if __name__ == "__main__":\n'
        '    main()\n'
    )
    readme = (
        '# Personal Agent Memory — Antigravity Plugin\n\n'
        'Generated from `~/agent-memory` (`agent-memory-cli startup plugin-sync`).\n'
        'Provides the `agent_memory` stdio MCP server, automatic `PreInvocation` memory recall hook (`hooks.json`), '
        'always-on startup rules (`rules/AGENTS.md`), '
        'and the `agent-memory` workflow skill (`skills/agent-memory/SKILL.md`).\n'
    )
    skill = (root / 'docs/startup/antigravity-skill.md').read_text(encoding='utf-8')
    return {
        'plugin.json': json.dumps(plugin_manifest, ensure_ascii=False, indent=2) + '\n',
        'mcp_config.json': json.dumps(mcp_config, ensure_ascii=False, indent=2) + '\n',
        'hooks.json': json.dumps(hooks_config, ensure_ascii=False, indent=2) + '\n',
        'hooks/auto_recall.py': auto_recall_script,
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


def plugin_directory(home=None):
    return default_target('antigravity', home).parent.parent


def plugin_check(root, plugin_dir=None, *, home=None):
    root = Path(root).resolve()
    bundle = Path(plugin_dir).expanduser() if plugin_dir is not None else plugin_directory(home)
    expected_files = antigravity_plugin_files(root)
    problems = []
    try:
        _reject_symlink_chain(bundle, [*expected_files.keys(), 'rules/AGENTS.md'])
    except ValueError as error:
        return {'ok': False, 'plugin_dir': str(bundle), 'problems': [str(error)]}
    for rel, expected in expected_files.items():
        path = bundle / rel
        if not path.exists():
            problems.append(f'missing {rel}')
        elif path.read_text(encoding='utf-8') != expected:
            problems.append(f'{rel} differs from canonical bundle')
    rules_result = check(root, bundle / 'rules/AGENTS.md', agent='antigravity')
    problems.extend(rules_result['problems'])
    return {'ok': not problems, 'plugin_dir': str(bundle), 'problems': problems}


def plugin_sync(root, plugin_dir=None, *, home=None, backup=False):
    root = Path(root).resolve()
    bundle = Path(plugin_dir).expanduser() if plugin_dir is not None else plugin_directory(home)
    expected_files = antigravity_plugin_files(root)
    _reject_symlink_chain(bundle, [*expected_files.keys(), 'rules/AGENTS.md'])
    changed = False
    with vault_lock(root):
        for rel, expected in expected_files.items():
            path = bundle / rel
            current = read_client_file(path) if path.exists() else None
            changed |= write_client_file(path, current, expected, backup=backup)
        rules_sync = sync(root, bundle / 'rules/AGENTS.md', agent='antigravity', backup=backup)
        changed = changed or rules_sync['changed']
        result = plugin_check(root, bundle)
        result['changed'] = changed
        return result


def gemini_mcp_entry(root):
    return {
        'command': str(Path(root).resolve() / 'bin/agent-memory-mcp'),
        'args': ['serve'],
    }


def python_mcp_entry(root):
    return {'command': 'python3', 'args': [str(Path(root).resolve() / 'bin/agent-memory-mcp')]}


MCP_CONFIG_PATHS = {
    'codex': '.codex/config.toml',
    'claude': '.claude.json',
    'gemini': '.gemini/settings.json',
}


def mcp_config_path(agent, home=None):
    return Path(home or Path.home()) / MCP_CONFIG_PATHS[agent]


def _json_mcp_check(path, expected):
    problems = []
    if path.is_symlink():
        problems.append(f'symlink target requires explicit review: {path.name}')
    elif not path.exists():
        problems.append(f'{path.name} missing')
    else:
        try:
            data = json.loads(read_client_file(path))
            if not isinstance(data, dict):
                problems.append(f'{path.name} root must be a JSON object')
            else:
                servers = data.get('mcpServers')
                if not isinstance(servers, dict) or servers.get('agent_memory') != expected:
                    problems.append('mcpServers.agent_memory missing or differs from canonical entry')
        except json.JSONDecodeError as error:
            problems.append(f'invalid {path.name}: {error}')
    return {'ok': not problems, 'settings': str(path), 'problems': problems}


def _json_mcp_sync(root, path, expected, *, backup):
    if path.is_symlink():
        raise ValueError(f'symlink target requires explicit review: {path.name}')
    with vault_lock(root):
        before = read_client_file(path) if path.exists() else None
        data = json.loads(before) if before and before.strip() else {}
        if not isinstance(data, dict):
            raise ValueError(f'{path.name} root must be a JSON object')
        if data.get('mcpServers') is None:
            data['mcpServers'] = {}
        servers = data['mcpServers']
        if not isinstance(servers, dict):
            raise ValueError(f'{path.name} mcpServers must be a JSON object')
        changed = False
        if servers.get('agent_memory') != expected:
            servers['agent_memory'] = expected
            after = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
            changed = write_client_file(path, before, after, backup=backup)
        result = _json_mcp_check(path, expected)
        result['changed'] = changed
        return result


def gemini_mcp_check(root, settings_path=None, *, home=None):
    path = Path(settings_path).expanduser() if settings_path is not None else mcp_config_path('gemini', home)
    return _json_mcp_check(path, gemini_mcp_entry(root))


def gemini_mcp_sync(root, settings_path=None, *, home=None, backup=False):
    path = Path(settings_path).expanduser() if settings_path is not None else mcp_config_path('gemini', home)
    return _json_mcp_sync(root, path, gemini_mcp_entry(root), backup=backup)


def claude_mcp_check(root, home=None):
    return _json_mcp_check(mcp_config_path('claude', home), python_mcp_entry(root))


def claude_mcp_sync(root, home=None, *, backup=False):
    return _json_mcp_sync(root, mcp_config_path('claude', home), python_mcp_entry(root), backup=backup)


CODEX_MCP_MARKERS = ('# agent-memory:codex-mcp:start', '# agent-memory:codex-mcp:end')
TOML_STRING = r'''(?:"(?:\\.|[^"\\\r\n])*"''' + r"|'[^'\r\n]*')"
TOML_IGNORED = re.compile(
    r'''(?s:"""(?:\\.|(?!""").)*"""|''' + r"'''.*?''')|" + TOML_STRING + r"|#[^\r\n]*"
)
TOML_KEY = r'(?:[A-Za-z0-9_-]+|' + TOML_STRING + r')'
TOML_DOTTED = TOML_KEY + r'(?:[ \t]*\.[ \t]*' + TOML_KEY + r')*'
TOML_HEADER = re.compile(r'^[ \t]*(\[|\[\[)[ \t]*(' + TOML_DOTTED + r')[ \t]*\]{1,2}[ \t]*$', re.M)
TOML_ASSIGNMENT = re.compile(r'^[ \t]*(' + TOML_DOTTED + r')[ \t]*=[ \t]*', re.M)
TOML_VALUE = re.compile(TOML_STRING)
TOML_STRING_ARRAY = re.compile(r'\[\s*((?:' + TOML_STRING + r'\s*,\s*)*(?:' + TOML_STRING + r'\s*)?)\]')
CODEX_MCP_KEY = ('mcp_servers', 'agent_memory')


def _toml_string(value):
    if value.startswith('"'):
        # TOML supports eight-digit Unicode escapes in addition to JSON's four.
        value = re.sub(r'\\(?:\\|U[0-9a-fA-F]{8})',
                       lambda match: match[0] if match[0] == r'\\'
                       else json.dumps(chr(int(match[0][2:], 16)))[1:-1], value)
        return json.loads(value)
    return value.strip("'")


def _toml_key(value):
    return tuple(_toml_string(part) for part in re.findall(TOML_KEY, value))


def _codex_toml_entry_legacy(text):
    """Recognize the Codex table on Python versions without tomllib."""
    clean = TOML_IGNORED.sub(
        lambda match: re.sub(r'[^\r\n]', ' ', match[0])
        if match[0].startswith(('#', '"""', "'''")) else match[0],
        text.replace('\r\n', '\n'),
    )
    headers = list(TOML_HEADER.finditer(clean))
    names = [_toml_key(header[2]) for header in headers]
    if names.count(CODEX_MCP_KEY) > 1:
        raise ValueError('repeated mcp_servers.agent_memory TOML table')
    if any(name == CODEX_MCP_KEY and header[1] == '[[' for name, header in zip(names, headers)):
        return {}
    present = any(name[:2] == CODEX_MCP_KEY for name in names)
    entry = {}
    boundaries = [0, *(header.end() for header in headers)]
    ends = [*(header.start() for header in headers), len(clean)]
    for name, start, end in zip([(), *names], boundaries, ends):
        for assignment in TOML_ASSIGNMENT.finditer(clean, start, end):
            key = name + _toml_key(assignment[1])
            if key in (CODEX_MCP_KEY, CODEX_MCP_KEY[:1]):
                # Inline entries are opaque to this scoped parser.
                return {}
            if key[:2] != CODEX_MCP_KEY:
                continue
            present = True
            if name != CODEX_MCP_KEY and len(name) < 2 and CODEX_MCP_KEY in names:
                raise ValueError('repeated mcp_servers.agent_memory TOML declaration')
            field = key[2:]
            if field == ('command',):
                value = TOML_VALUE.match(clean, assignment.end(), end)
                entry['command'] = _toml_string(value[0]) if value else None
            if field == ('args',):
                value = TOML_STRING_ARRAY.match(clean, assignment.end(), end)
                entry['args'] = [_toml_string(arg) for arg in TOML_VALUE.findall(value[1])] if value else None
    return entry if present else None


def _codex_toml_entry(text):
    if tomllib is None:
        return _codex_toml_entry_legacy(text)
    servers = tomllib.loads(text).get('mcp_servers', {})
    if not isinstance(servers, dict):
        raise ValueError('mcp_servers must be a TOML table')
    if 'agent_memory' not in servers:
        return None
    entry = servers['agent_memory']
    return entry if isinstance(entry, dict) else {}


def _references_mcp(entry):
    args = entry.get('args')
    values = [entry.get('command'), *(args if isinstance(args, list) else [])]
    return any(isinstance(value, str) and Path(value).name == 'agent-memory-mcp' for value in values)


def _codex_mcp_update(root, before):
    parts = split_marked(before, *CODEX_MCP_MARKERS)
    if parts is None:
        entry = _codex_toml_entry(before)
        if entry is not None:
            if _references_mcp(entry):
                return before, True
            raise ValueError('unmanaged mcp_servers.agent_memory does not reference agent-memory-mcp')

    expected = python_mcp_entry(root)
    start, end = CODEX_MCP_MARKERS
    # ASCII escapes for non-BMP characters are not valid TOML surrogate pairs.
    args = json.dumps(expected['args'], ensure_ascii=False).replace('\x7f', r'\u007f')
    block = f'{start}\n[mcp_servers.agent_memory]\ncommand = "python3"\nargs = {args}\n{end}\n'
    if parts:
        prefix, _, suffix = parts
        after = prefix + block + suffix
    else:
        separator = '\n' if before and not before.endswith('\n') else ''
        after = before + separator + block
    entry = _codex_toml_entry(after)
    if entry is None or any(entry.get(key) != value for key, value in expected.items()):
        raise ValueError('managed mcp_servers.agent_memory is outside the TOML table layout')
    return after, False


def codex_mcp_check(root, home=None):
    path = mcp_config_path('codex', home)
    result = {'ok': False, 'settings': str(path), 'already_present': False, 'problems': []}
    try:
        if path.is_symlink():
            raise ValueError('Codex config symlink requires explicit review')
        before = read_client_file(path) if path.exists() else ''
        after, already_present = _codex_mcp_update(root, before)
        result.update(ok=before == after, already_present=already_present)
        if before != after:
            result['problems'].append('mcp_servers.agent_memory missing or differs from canonical entry')
    except ValueError as error:
        result['problems'].append(str(error))
    return result


def codex_mcp_sync(root, home=None, *, backup=False):
    path = mcp_config_path('codex', home)
    if path.is_symlink():
        raise ValueError('Codex config symlink requires explicit review')
    with vault_lock(root):
        before = read_client_file(path) if path.exists() else None
        after, already_present = _codex_mcp_update(root, before or '')
        changed = write_client_file(path, before, after, backup=backup)
        return {'ok': True, 'settings': str(path), 'changed': changed,
                'already_present': already_present, 'problems': []}


def add_parser(groups):
    startup = groups.add_parser('startup', help='Check/sync managed startup sections and Antigravity/Gemini wiring')
    sub = startup.add_subparsers(dest='action', required=True)
    for action in ('check', 'sync'):
        parser = sub.add_parser(action)
        parser.add_argument('--agent', default='codex',
                            help='Startup profile: codex (default), claude, gemini, antigravity, or all')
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
