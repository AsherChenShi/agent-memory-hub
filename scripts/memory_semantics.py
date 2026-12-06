"""Structured semantic and procedural metadata for memory cards."""
import hashlib
import re
import unicodedata

from memory_episodes import harvest_content

ENTITY_TYPES = ('project', 'module', 'tool', 'protocol', 'concept')
RELATION_TYPES = ('depends_on', 'mitigates', 'implements', 'supersedes', 'contradicts',
                  'evidenced_by', 'belongs_to', 'mentions')
PROCEDURAL_TYPES = {'runbook', 'pitfall', 'procedural'}
PROCEDURE_FIELDS = ('trigger', 'steps', 'script_entry', 'verify_cmd')
SEMANTIC_FIELDS = ('entities', 'relations')
MODULE = re.compile(r"(?<![\w./-])(?:scripts/[\w./-]+\.(?:py|rb|sh|js|ts)|bin/agent-memory-[\w-]+|memory_[a-z][a-z0-9_]+\.py)\b")
KNOWN_TERMS = {
    'MCP': 'protocol', 'OIDC': 'protocol', 'OAuth 2.0': 'protocol', 'JSONL': 'protocol',
    'FTS5': 'tool', 'SQLite': 'tool', 'Obsidian': 'tool', 'Keychain': 'tool', 'WebAuthn': 'protocol',
}


def checked_text(value, name, limit=160):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\0' in value:
        raise ValueError(f'{name} must be non-empty text of at most {limit} characters')
    harvest_content(value)
    return value.strip()


def procedure_metadata(data, *, strict=False):
    result = {}
    for key in PROCEDURE_FIELDS:
        if key not in data or data[key] is None:
            continue
        try:
            value = data[key]
            if key == 'steps':
                if not isinstance(value, list) or not 1 <= len(value) <= 24:
                    raise ValueError('steps must contain 1 to 24 instructions')
                result[key] = [checked_text(step, 'step', 800) for step in value]
            else:
                result[key] = checked_text(value, key, 800)
        except ValueError:
            if strict:
                raise
    return result


def entity_record(value):
    if isinstance(value, str):
        value = {'name': value}
    if not isinstance(value, dict):
        raise ValueError('entity must be text or a mapping')
    name = checked_text(value.get('name', value.get('label', value.get('id'))), 'entity name', 96)
    kind = value.get('type', 'concept')
    if kind not in ENTITY_TYPES or not isinstance(kind, str):
        raise ValueError('unsupported entity type')
    ident = checked_text(value.get('id', name), 'entity id', 96)
    return {'id': ident, 'name': name, 'type': kind}


def relation_record(value):
    if not isinstance(value, dict):
        raise ValueError('relation must be a mapping')
    kind = value.get('relation_type', value.get('type'))
    if kind not in RELATION_TYPES:
        raise ValueError('unsupported relation predicate')
    target = checked_text(value.get('to', value.get('target')), 'relation target')
    source = value.get('from', value.get('source'))
    result = {'relation_type': kind, 'to': target}
    if source:
        result['from'] = checked_text(source, 'relation origin')
    evidence = value.get('evidence_refs', value.get('evidence', []))
    if isinstance(evidence, str):
        evidence = [evidence]
    if not isinstance(evidence, list) or len(evidence) > 8:
        raise ValueError('relation evidence must be a list of at most 8 references')
    if evidence:
        result['evidence_refs'] = [checked_text(ref, 'relation evidence', 500) for ref in evidence]
    return result


def semantic_metadata(data, *, strict=False):
    result = {}
    for key, parse, limit in (('entities', entity_record, 16), ('relations', relation_record, 24)):
        values = data.get(key)
        if values is None:
            continue
        if not isinstance(values, list) or (strict and len(values) > limit):
            if strict:
                raise ValueError(f'{key} must be a list of at most {limit} records')
            continue
        for value in values[:limit]:
            try:
                item = parse(value)
            except ValueError:
                if strict:
                    raise
                continue
            if item not in result.setdefault(key, []):
                result[key].append(item)
    return result


def identity(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def entity_key(entity):
    label = entity['id']
    if entity['type'] == 'module' and label.startswith('scripts/'):
        label = label.removeprefix('scripts/')
    value = hashlib.sha256(identity(label).encode()).hexdigest()[:20]
    return f"entity:{entity['type']}:{value}"


def inferred_entities(metadata, title, path):
    project = metadata.get('project')
    if not project and len(path.parts) >= 3 and path.parts[0] == 'projects':
        project = path.parts[1]
    candidates = [(project, 'project')] if isinstance(project, str) and project.strip() else []
    candidates.extend((value, 'module') for value in dict.fromkeys(MODULE.findall(title)))
    candidates.extend((name, kind) for name, kind in KNOWN_TERMS.items()
                      if re.search(r'(?<![A-Za-z0-9_])' + re.escape(name) + r'(?![A-Za-z0-9_])', title, re.I))
    for name, kind in candidates[:5]:
        try:
            yield entity_record({'name': name, 'type': kind})
        except ValueError:
            continue
