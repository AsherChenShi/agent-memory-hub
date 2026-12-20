"""Acquire local host transcript turns without sending host logs to an agent."""
from collections import Counter, defaultdict
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat
from memory_projects import MixedRoots, match, registry, registry_for_cwd
from memory_v11 import enabled

from memory_episodes import (
    HARVEST_ORIGIN, HARVEST_SENSITIVITY, _event_json, _first_field, _normalize,
    _workbuddy_fields, _workbuddy_timestamp, digest, identifier, local_path,
    private_write, read_session, serialize_jsonl, vault_lock, workbuddy_turn,
)

CURSOR = "reports/harvest/cursors.json"
ANCHOR_BYTES = 4096
HOST_PATTERNS = {
    "antigravity": (".gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl",),
    "codex": (".codex/sessions/**/*.jsonl", ".codex/archived_sessions/**/*.jsonl"),
    "claude_code": (".claude/projects/**/*.jsonl",),
    "workbuddy": (".workbuddy/projects/**/*.jsonl", ".workbuddy-ai/projects/**/*.jsonl",
                  ".workbuddy/sessions/**/*.jsonl", ".workbuddy-ai/sessions/**/*.jsonl",
                  ".codebuddy/projects/**/*.jsonl"),
}
EXIT = re.compile(r"(?im)^\s*(?:(?:process|command)\s+)?(?:exited with code|exit[ _]code)\s*:?\s*(-?\d+)\b")
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I)


def discover(home):
    for host, patterns in HOST_PATTERNS.items():
        files = {path for pattern in patterns for path in home.glob(pattern)}
        if host == 'workbuddy' and (configured := os.environ.get('WORKBUDDY_CONFIG_DIR')):
            root = Path(configured).expanduser().absolute()
            files.update(path for folder in ('projects', 'sessions') for path in (root / folder).rglob('*.jsonl'))
        snapshots = []
        for path in files:
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and path.resolve() == path:
                    snapshots.append((path, info))
            except OSError:
                continue
        yield host, sorted(snapshots, key=lambda item: (-item[1].st_mtime_ns, str(item[0])))


def as_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get('text'), str):
        return value['text']
    if isinstance(value, list):
        return '\n'.join(as_text(block) for block in value)
    return '' if value is None else _event_json(value)


def structured_exit(value, depth=0):
    if depth > 4:
        return None
    if isinstance(value, str) and value.lstrip().startswith('{'):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if isinstance(value, list):
        items = value
    elif isinstance(value, dict):
        for key in ('exit_code', 'exitCode', 'returncode', 'return_code'):
            if type(value.get(key)) is int:
                return value[key]
        items = [value[key] for key in ('metadata', 'result', 'data', 'output', 'content', 'text', 'structuredContent')
                 if key in value]
    else:
        return None
    for item in items:
        if (code := structured_exit(item, depth + 1)) is not None:
            return code


def exit_code(raw, content):
    if (code := structured_exit(raw)) is not None or (code := structured_exit(content)) is not None:
        return code
    # Host wrappers put the exit status before any command output.
    prefix = re.split(r'(?im)^(?:output|final output):\s*$', content, maxsplit=1)[0][:2048]
    match = EXIT.search(prefix)
    return int(match[1]) if match else None


def message(role, value):
    kind = {'user': 'user_message', 'assistant': 'assistant_message',
            'system': 'system_prompt', 'developer': 'system_prompt'}.get(role)
    content = as_text(value)
    if kind and content.strip():
        return kind, content, {}


def tool(kind, ident, name, value, raw):
    content = as_text(value)
    data = {}
    if isinstance(ident, str) and ident:
        data['tool_call_id'] = ident
    if isinstance(name, str) and name:
        data['tool_name'] = name
    if kind == 'tool_result' and (code := exit_code(raw, content)) is not None:
        data['exit_code'] = code
    return kind, content, data


def codex_turns(record, payload, outgoing):
    kind = payload.get('type')
    if record.get('type') in ('session_meta', 'turn_context'):
        prompt = _first_field(payload, 'base_instructions', 'system_prompt', 'developer_instructions')
        if prompt:
            outgoing.append(message('system', prompt))
    elif record.get('type') == 'response_item':
        if kind == 'message':
            outgoing.append(message(payload.get('role'), payload.get('content')))
        elif kind in ('function_call', 'custom_tool_call', 'local_shell_call', 'web_search_call'):
            outgoing.append(tool('tool_call', payload.get('call_id') or payload.get('id'),
                                 payload.get('name') or kind,
                                 _first_field(payload, 'arguments', 'input', 'action'), payload))
        elif kind in ('function_call_output', 'custom_tool_call_output'):
            output = payload.get('output')
            parsed = output
            if isinstance(output, str) and output.startswith('{'):
                try:
                    parsed = json.loads(output)
                except ValueError:
                    pass
            outgoing.append(tool('tool_result', payload.get('call_id'), payload.get('name'),
                                 output, parsed if isinstance(parsed, dict) else payload))


def claude_turns(record, payload, outgoing):
    if record.get('subtype') in ('system_prompt', 'instructions') or 'system_prompt' in record:
        outgoing.append(message('system', record.get('system_prompt', record.get('content'))))
    role = payload.get('role', record.get('type'))
    blocks = payload.get('content')
    if not isinstance(blocks, list):
        outgoing.append(message(role, blocks))
        return
    text = []
    for block in blocks:
        kind = block.get('type') if isinstance(block, dict) else None
        if kind == 'tool_use':
            outgoing.append(tool('tool_call', block.get('id'), block.get('name'), block.get('input'), block))
        elif kind == 'tool_result':
            result = record.get('toolUseResult')
            outgoing.append(tool('tool_result', block.get('tool_use_id'), None, block.get('content'), result))
        elif kind not in ('thinking', 'redacted_thinking'):
            text.append(block)
    outgoing.insert(0, message(role, text))


def antigravity_turns(record, state, outgoing, scoped):
    kind = record.get('type')
    if kind == 'USER_INPUT':
        outgoing.append(message('user', record.get('content')))
    elif kind == 'SYSTEM_MESSAGE':
        outgoing.append(message('system', record.get('content')))
    elif kind == 'PLANNER_RESPONSE':
        outgoing.append(message('assistant', record.get('content')))
        for i, call in enumerate(record.get('tool_calls') or []):
            if not isinstance(call, dict):
                continue
            ident = str(call.get('id') or f"step-{record.get('step_index', state['offset'])}-{i}")
            name = call.get('name') if isinstance(call.get('name'), str) else None
            state['pending'].append([ident, name])
            args = call.get('args')
            # A tool's target directory need not be the host session's project.
            if isinstance(args, dict) and not scoped:
                cwd = _first_field(args, 'cwd', 'Cwd', 'workdir', 'working_directory')
                if isinstance(cwd, str) and cwd.startswith('/'):
                    state['cwd'] = cwd
                    state.pop('host_cwd', None)
            outgoing.append(tool('tool_call', ident, name, args, call))
    elif kind in ('GENERIC', 'ERROR_MESSAGE', 'TOOL_RESULT') and state['pending']:
        content = as_text(record.get('content', record.get('error')))
        # The native transcript serializes an ordered list of model calls; a
        # shell status selects an outstanding shell call without guessing its ID.
        code = exit_code(record, content)
        index = next((i for i, (_, name) in enumerate(state['pending'])
                      if re.search(r'(?:command|shell|exec|terminal)', name or '', re.I)), None) if code is not None else 0
        if index is not None:
            ident, name = state['pending'].pop(index)
            outgoing.append(tool('tool_result', ident, name, content, record))


def parse_row(host, record, state, scoped):
    payload = record.get('payload') if host == 'codex' else record.get('message') if host == 'claude_code' else None
    payload = payload if isinstance(payload, dict) else {}
    outgoing = []
    cwd = _first_field(record, 'cwd', 'workingDirectory', 'working_directory') or payload.get('cwd')
    time = _first_field(record, 'timestamp', 'created_at', 'ts', 'createdAt')
    session = _first_field(record, 'sessionId', 'session_id')
    if host == 'codex':
        if record.get('type') == 'session_meta':
            session = payload.get('id')
        codex_turns(record, payload, outgoing)
    elif host == 'claude_code':
        claude_turns(record, payload, outgoing)
    elif host == 'antigravity':
        antigravity_turns(record, state, outgoing, scoped)
    else:
        kind = record.get('type')
        row = _workbuddy_fields(record)
        meta = row.get('meta')
        if isinstance(meta, dict):
            row = meta | row
        cwd = cwd or _first_field(row, 'cwd', 'workingDirectory', 'working_directory')
        if kind == 'session-meta':
            outgoing.append(message('system', _first_field(row, 'system_prompt', 'systemPrompt', 'baseInstructions')))
        elif kind in ('message', 'function_call', 'function_call_result'):
            if turn := workbuddy_turn(kind, row, state['workbuddy_calls'], include_system=True):
                event_kind, content, fields = turn
                code = exit_code(row.get('output'), content)
                if event_kind == 'tool_result' and code is not None:
                    fields.setdefault('exit_code', code)
                outgoing.append(turn)
    if isinstance(cwd, str) and cwd.startswith('/'):
        # Metadata comes from the host envelope. Treat prose and tool payloads as evidence only.
        state['cwd'] = cwd
        if host == 'antigravity':
            state['host_cwd'] = True
    if isinstance(session, str) and session:
        state.setdefault('native_session', session)
    if time is not None:
        state['timestamp'] = _workbuddy_timestamp(time)
    return [event for event in outgoing if event is not None]


def snapshot_identity(file, offset):
    file.seek(max(0, offset - ANCHOR_BYTES))
    return digest(file.read(min(ANCHOR_BYTES, offset)))


def cursor_identity(info):
    return [info.st_dev, info.st_ino]


def session_key(host, native):
    return 'harvest-' + host + '-' + digest(str(native))[:32]


def unchanged(cursor, info):
    return cursor and cursor['file'] == cursor_identity(info) and tuple(cursor['stat']) == (info.st_size, info.st_mtime_ns)


def _legacy_project(project, cwd):
    if not project and cwd:
        leaf = Path(cwd).name
        # Preserve attribution for a working directory outside the registered projects.
        if cwd != str(Path.home()) and leaf and leaf != 'Documents':
            try:
                project = identifier(leaf.lower())
            except ValueError:
                pass
    return project or 'unassigned'


def _unregistered_route(mcp, cwd, detected):
    # Mirror the read order (Git root, then known project). A newly seen
    # repository name is a preview candidate only, never a new assignment.
    resolved = mcp.project_for_cwd(cwd or '') or detected
    if resolved and resolved != detected and resolved not in mcp._known_projects():
        return 'unassigned'
    try:
        return identifier(resolved)
    except ValueError:
        return 'unassigned'


def project_for(mcp, cwd):
    data = registry_for_cwd(mcp.ROOT, cwd)
    if data and (data.guarded or enabled()):
        return match(data, cwd) or 'unassigned'
    project = mcp.detect_project(cwd or '')
    if not enabled():
        return _legacy_project(project, cwd)
    return _unregistered_route(mcp, cwd, project)


def _scope_project(root, mcp, cwd, drafts, prior, counts):
    """Resolve a batch once, before assigning any of its events to a project."""
    paths = {path for _, _, path, _ in drafts}
    paths.add(cwd)
    try:
        data = registry_for_cwd(root, cwd, prior, batch=paths)
    except MixedRoots:
        counts['scope_conflicts'] += 1
        return None
    if data is not None:
        projects = {match(data, path) or 'unassigned' for path in paths}
    else:
        # Compare existing detection with the leaf fallback without granting
        # project scope to a new directory name or logging any candidate paths.
        detected = {path: mcp.detect_project(path or '') for path in paths}
        routes = {path: _unregistered_route(mcp, path, project)
                  for path, project in detected.items()}
        projects = set(routes.values())
        counts['scope_preview_checked'] += 1
        if any(_legacy_project(project, path) != routes[path]
               for path, project in detected.items()):
            counts['scope_preview_changed'] += 1
    if len(projects) != 1 or (prior and prior not in projects):
        counts['scope_conflicts'] += 1
        return None
    return projects.pop()


def events_from_file(root, mcp, host, path, previous, known_sessions):
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError('source is not a regular file')
        offset = previous.get('offset', 0)
        resumed = (offset > 0 and info.st_size >= offset and previous['file'] == cursor_identity(info)
                   and previous['anchor'] == snapshot_identity(file, offset))
        state = previous.copy() if resumed else {'offset': 0, 'pending': [], 'workbuddy_calls': {}}
        state.update(pending=list(state['pending']), workbuddy_calls=dict(state['workbuddy_calls']))
        data = registry(root)
        scoped = enabled() or bool(data and data.guarded)
        if scoped and host == 'antigravity' and not state.get('host_cwd'):
            # A cursor from legacy mode may contain a tool's target.
            state.pop('cwd', None)
        file.seek(state['offset'])
        drafts, counts = [], Counter()
        while file.tell() < info.st_size:
            start = file.tell()
            line = file.readline(info.st_size - start)
            if not line.endswith(b'\n'):
                # A complete final JSON document does not require a newline.
                try:
                    json.loads(line.decode('utf-8-sig'))
                except ValueError:
                    break
            state['offset'] = file.tell()
            try:
                record = json.loads(line.decode('utf-8-sig'))
                if not isinstance(record, dict):
                    raise ValueError('record must be an object')
                turns = parse_row(host, record, state, scoped)
            except (ValueError, OverflowError, TypeError):
                counts['malformed'] += 1
                continue
            if turns:
                fingerprint = digest(line.rstrip(b'\r\n'))[:16]
                stamp = state.get('timestamp') or dt.datetime.fromtimestamp(
                    info.st_birthtime if hasattr(info, 'st_birthtime') else info.st_mtime, dt.timezone.utc).isoformat()
                drafts.extend((f'e-{start}-{i}-{fingerprint}', stamp, state.get('cwd'), turn)
                              for i, turn in enumerate(turns))
        state.update(file=cursor_identity(info), stat=[info.st_size, info.st_mtime_ns],
                     anchor=snapshot_identity(file, state['offset']))
    native = state.get('native_session')
    if host == 'antigravity':
        native = path.parents[2].name
    elif host == 'codex' and not native:
        matches = UUID.findall(path.stem)
        native = matches[-1] if matches else None
    if native and native == os.environ.get('CODEX_THREAD_ID') and host == 'codex':
        counts['deferred'] += 1
        return previous, counts, []
    sid = session_key(host, native or path)
    project = known_sessions.get(sid)
    if scoped:
        project = _scope_project(root, mcp, state.get('cwd'), drafts, project, counts)
        if project is None:
            # No partial import, reassignment, or cursor advancement. The next
            # scan can retry the same bytes after a reviewed mapping correction.
            return previous, counts, []
    else:
        project = project or project_for(mcp, state.get('cwd', ''))
    state.update(session_id=sid, project=project)
    if not drafts:
        return state, counts, []
    target = local_path(root, f'sources/conversations/{project}/{sid}.jsonl')
    existing = read_session(root, project, sid) if target.exists() else []
    call_names = {e['tool_call_id']: e.get('tool_name') for e in existing
                  if e['kind'] == 'tool_call' and 'tool_call_id' in e}
    seen = {e['event_id'] for e in existing}
    added = []
    for eid, timestamp, cwd, (kind, content, data) in drafts:
        if eid in seen:
            continue
        cid = data.get('tool_call_id')
        if kind == 'tool_result':
            if not cid or cid not in call_names:
                counts['unpaired'] += 1
                continue
            if call_names[cid]:
                data.setdefault('tool_name', call_names[cid])
        cwd = cwd or state.get('cwd')
        row = dict(kind=kind, session_id=sid, event_id=eid, timestamp=timestamp,
                   origin=HARVEST_ORIGIN, content=content, agent=host, **data)
        if cwd:
            row['cwd'] = cwd
        try:
            event, = _normalize([row], project, HARVEST_SENSITIVITY, harvested=True, prior_calls=call_names)
        except ValueError:
            counts['omitted_sensitive_or_invalid'] += 1
            continue
        if kind == 'tool_call' and cid:
            call_names[cid] = data.get('tool_name')
        added.append(event)
        counts[kind] += 1
        if 'exit_code' in event:
            counts['exit_zero' if event['exit_code'] == 0 else 'exit_nonzero'] += 1
    if added:
        private_write(target, serialize_jsonl([*existing, *added]))
        known_sessions[sid] = project
    return state, counts, added


def load_state(root):
    path = local_path(root, CURSOR)
    if not path.exists():
        return {'version': 1, 'files': {}, 'sessions': {}, 'totals': {}, 'projects': {}}
    state = json.loads(path.read_text(encoding='utf-8'))
    if state.get('version') != 1:
        raise ValueError('unsupported harvest cursor version')
    return state


def status(root):
    state = load_state(Path(root).resolve())
    return {'hosts': state['totals'], 'sessions': len(state['sessions']), 'projects': state['projects'],
            'events': sum(host.get('events', 0) for host in state['totals'].values())}


def harvest(root, mcp, *, limit=None, home=None):
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError('limit must be a positive file count per host')
    root = Path(root).resolve()
    home = Path(home or Path.home()).expanduser().resolve()
    hosts = {}
    with vault_lock(root):
        state = load_state(root)
        # Recover source identities if episode replacement succeeded before its cursor was written.
        for path in (root / 'sources/conversations').glob('*/harvest-*.jsonl'):
            state['sessions'].setdefault(path.stem, path.parent.name)
        cursor_path = local_path(root, CURSOR)
        for host, sources in discover(home):
            run = Counter(discovered=len(sources))
            previous_totals = Counter(state['totals'].get(host, {}))
            projects = Counter(state['projects'])
            for path, info in sources:
                key = str(path)
                previous = state['files'].get(key, {})
                if unchanged(previous, info):
                    continue
                if limit is not None and run['scanned'] >= limit:
                    break
                run['scanned'] += 1
                try:
                    cursor, counts, added = events_from_file(root, mcp, host, path, previous, state['sessions'])
                except (OSError, ValueError):
                    run['errors'] += 1
                    continue
                if counts['deferred']:
                    run['deferred'] += 1
                    run['scanned'] -= 1
                    continue
                if counts['scope_conflicts']:
                    # Held sessions cannot consume the per-host allowance on
                    # every scan and indefinitely starve valid sessions.
                    run.update(counts)
                    run['scanned'] -= 1
                    continue
                state['files'][key] = cursor
                counts['events'] = len(added)
                if added:
                    counts['updated_sessions'] = 1
                    projects[cursor['project']] += len(added)
                run.update(counts)
                previous_totals.update(counts)
                state['totals'][host] = dict(previous_totals)
                state['projects'] = dict(projects)
                private_write(cursor_path, _event_json(state))
            hosts[host] = dict(run)
    return {'run': hosts, **status(root)}
