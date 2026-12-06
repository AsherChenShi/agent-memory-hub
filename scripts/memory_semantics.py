"""Structured semantic and procedural metadata for memory cards."""
import hashlib
import re
import unicodedata

from memory_episodes import harvest_content

ENTITY_TYPES = ('topic', 'protocol', 'tech', 'component', 'skill', 'project',
                'risk', 'control', 'concept', 'module', 'tool')
RELATION_TYPES = ('depends_on', 'mitigates', 'implements', 'supersedes', 'contradicts',
                  'evidenced_by', 'belongs_to', 'mentions', 'replaces', 'part_of')
PROCEDURAL_TYPES = {'runbook', 'pitfall', 'procedural'}
PROCEDURE_FIELDS = ('trigger', 'steps', 'script_entry', 'verify_cmd')
SEMANTIC_FIELDS = ('entities', 'relations')
MODULE = re.compile(r"(?<![\w./-])(?:scripts/[\w./-]+\.(?:py|rb|sh|js|ts)|bin/agent-memory-[\w-]+|memory_[a-z][a-z0-9_]+\.py)\b")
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
    name = ALIASES.get(identity(name), name)
    kind = VOCABULARY.get(name, (kind,))[0]
    entity = {'id': ident, 'name': name, 'type': kind}
    if value.get('inferred') is True:
        entity['inferred'] = True
    return entity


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
    evidence_ids = value.get('evidence_ids', [])
    if not isinstance(evidence_ids, list) or len(evidence_ids) > 8:
        raise ValueError('relation evidence_ids must be a list of at most 8 references')
    if evidence_ids:
        result['evidence_ids'] = [checked_text(ref, 'relation evidence id', 500) for ref in evidence_ids]
    if value.get('inferred') is True:
        result['inferred'] = True
    return result


def semantic_metadata(data, *, strict=False):
    result = {}
    for key, parse, limit in (('entities', entity_record, 64), ('relations', relation_record, 128)):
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


# Terms observed in the vault. Generic workflow tags such as "proposed" stay out.
VOCABULARY = {
    '信息安全': ('topic', 'information security', 'information-security', 'infosec'),
    'AI-security': ('topic', 'AI&Security', 'AI security', 'AI 安全', 'AI安全', '大模型安全'),
    'Agent 安全': ('topic', 'agent-security', 'agent security', 'Agent安全', '智能体安全'),
    'Web 安全': ('topic', 'web-security', 'web security', 'Web安全'),
    '云安全': ('topic', 'cloud-security', 'cloud security'),
    '凭据管理': ('topic', 'secrets-management', 'secrets management', '机密信息管理'),
    '价值投资': ('topic', 'value investment', 'value investing'),
    'Agent Memory Hub': ('project', 'agent-memory', 'agent-memory-hub'),
    'OpenClaw': ('project',),
    'MCP': ('protocol', 'Model Context Protocol'),
    'OIDC': ('protocol', 'OpenID Connect'),
    'OAuth 2.0': ('protocol', 'OAuth2', 'OAuth'),
    'mTLS': ('protocol', 'mutual TLS', '双向 TLS'),
    'WebAuthn': ('protocol',),
    'Token Exchange': ('protocol', 'token-exchange'),
    'JSONL': ('tech',),
    'JWT': ('tech',),
    'SQLite': ('tech',),
    'FTS5': ('tech',),
    'BM25': ('tech',),
    '向量检索': ('tech', 'vector search', 'vector retrieval', '向量召回'),
    'Embedding': ('tech', 'embeddings', '文本嵌入'),
    'RAG': ('tech', 'retrieval-augmented generation', '检索增强生成'),
    'LLM': ('tech', 'large language model', '大语言模型'),
    'Keychain': ('tech',),
    'Obsidian': ('tech',),
    'Kubernetes': ('tech', 'k8s'),
    'Nacos': ('tech',),
    'Codex': ('tech', 'Codex CLI'),
    'Claude Code': ('tech',),
    'Antigravity': ('tech',),
    'MCP Registry': ('component', 'mcp-registry'),
    'MCP Gateway': ('component', 'mcp-gateway', 'MCP 网关', 'MCP网关'),
    '远程 MCP 授权': ('component', 'remote MCP authorization', 'MCP 身份授权', 'MCP 认证授权'),
    '检索索引': ('component', 'retrieval index'),
    'MCP Server': ('component', 'mcp-server'),
    'MCP Client': ('component', 'mcp-client'),
    'LLM Gateway': ('component', 'llm-gateway', 'LLM 网关', '大模型网关'),
    'KMS': ('component', 'key management service'),
    'HSM': ('component', 'hardware security module'),
    'Sidecar': ('component', 'sidecar-agent'),
    'Dreaming': ('component',),
    'Context Pack': ('component', 'context_pack', 'context-pack'),
    'Munger Worldly Wisdom': ('skill', 'munger-worldly-wisdom', '芒格多元思维模型'),
    'OWASP': ('concept',),
    'CISSP': ('concept',),
    'API Key': ('concept', 'API keys', 'API-Key', 'API 密钥', 'API密钥'),
    '服务发现': ('concept', 'service discovery', 'service-discovery', '注册发现'),
    '漂移监控': ('concept', 'drift monitoring', 'drift-monitoring'),
    'Prompt Injection': ('risk', 'prompt-injection', '提示词注入', '提示注入'),
    'Lethal Trifecta': ('risk', 'lethal-trifecta'),
    'XSS': ('risk', '跨站脚本'),
    'CSRF': ('risk', '跨站请求伪造'),
    'IDOR': ('risk', 'BOLA'),
    '最小权限': ('control', 'least privilege', 'least-privilege'),
    '人工审批': ('control', 'human approval', 'human authorization', 'human-in-the-loop', '人工闸'),
    '出站控制': ('control', 'egress control', 'egress-control', '外发控制'),
    '能力约束': ('control', 'capability-constraint', 'capability constraint'),
    '输出侧约束': ('control',),
    '输入侧识别': ('control',),
    'DLP': ('control', 'data loss prevention', '数据防泄漏'),
    '租户隔离': ('control', 'tenant isolation', 'tenant-isolation'),
    '密钥轮换': ('control', 'key rotation', '凭据轮换'),
    '访问控制': ('control', 'access control'),
    '威胁建模': ('control', 'threat modeling', 'threat-modeling'),
}
ALIASES = {identity(alias): name for name, (_, *aliases) in VOCABULARY.items()
           for alias in (name, *aliases)}
TERM_PATTERN = re.compile(
    r'(?<![A-Za-z0-9_])(?:' + '|'.join(map(re.escape, sorted(ALIASES, key=len, reverse=True)))
    + r')(?![A-Za-z0-9_])', re.I
)

# Each hierarchy edge is attributed to the actual card that mentions its child.
PARENTS = {
    'AI-security': ('belongs_to', '信息安全'),
    'Agent 安全': ('belongs_to', 'AI-security'),
    'Web 安全': ('belongs_to', '信息安全'),
    '云安全': ('belongs_to', '信息安全'),
    '凭据管理': ('belongs_to', '信息安全'),
    'Prompt Injection': ('belongs_to', 'AI-security'),
    'Lethal Trifecta': ('belongs_to', 'Agent 安全'),
    'XSS': ('belongs_to', 'Web 安全'),
    'CSRF': ('belongs_to', 'Web 安全'),
    '远程 MCP 授权': ('part_of', 'MCP'),
    'MCP Server': ('part_of', 'MCP'),
    'MCP Client': ('part_of', 'MCP'),
    'FTS5': ('part_of', 'SQLite'),
}
# Scoped clauses that express a relation across intervening prose. Each rule
# still requires a matching line and records that exact line as its evidence.
SCOPED_CLAUSES = (
    (re.compile(r'MCP 推荐 OAuth[^。]*。?[^。]*远程 MCP[^。]*委托授权', re.I),
     '远程 MCP 授权', 'depends_on', 'OAuth 2.0'),
    (re.compile(r'SQLite FTS5[^。]*可重建派生物', re.I),
     '检索索引', 'depends_on', 'SQLite'),
    (re.compile(r'提示注入.{0,60}兜底靠.{0,10}能力约束'),
     '能力约束', 'mitigates', 'Prompt Injection'),
    (re.compile(r'防线从["“\s]*输入侧识别["”\s]*挪到["“\s]*输出侧约束'),
     '输出侧约束', 'replaces', '输入侧识别'),
)
CONNECTORS = {
    'depends_on': r'depends? on|relies? on|requires?|built on|uses?|依赖|基于|需要|使用|采用',
    'mitigates': r'mitigates?|prevents?|reduces?|缓解|防止|防护|防范|降低|阻断',
    'replaces': r'replaces?|supersedes?|替代|取代|替换|代替',
    'implements': r'implements?|enforces?|实现|执行|落实',
    'belongs_to': r'belongs? to|(?:is )?a subfield of|属于|隶属于',
    'part_of': r'(?:is )?part of|(?:is )?a component of',
}
CONNECTOR = re.compile(
    r"^[\s`*）)]*(?:" + "|".join(f"(?P<{name}>{pattern})" for name, pattern in CONNECTORS.items())
    + r")(?![A-Za-z])(?:\s+(?:the|a|an))?[\s`*（(]*$", re.I
)


def entity_key(entity):
    label = entity['name']
    kind = {'module': 'component', 'tool': 'tech'}.get(entity['type'], entity['type'])
    if kind == 'component' and label.endswith('.py'):
        label = label.removeprefix('scripts/')
    value = hashlib.sha256(identity(label).encode()).hexdigest()[:20]
    return f"entity:{kind}:{value}"


def mentions(text):
    matches = [(m.start(), m.end(), name, None) for m in TERM_PATTERN.finditer(text)
               if (name := ALIASES.get(identity(m[0])))]
    matches.extend((m.start(), m.end(), m[0], 'component') for m in MODULE.finditer(text))
    return sorted(matches, key=lambda match: match[:2])


def extract(metadata, title, body, path, card_id):
    """Merge explicit assertions with conservative, card-local derived edges."""
    if metadata.get('sensitivity') == 'secret':
        return {}
    declared = semantic_metadata(metadata)
    entities = {entity_key(item): item for item in declared.get('entities', ()) if not item.get('inferred')}
    relations = {}
    anchor = str(card_id)

    def add_entity(name, kind=None):
        try:
            entity = entity_record({'name': name, 'type': kind or VOCABULARY[name][0], 'inferred': True})
        except ValueError:
            return
        key = entity_key(entity)
        if key in entities or len(entities) < 64:
            return entities.setdefault(key, entity)['name']

    def add_relation(predicate, target, source=None, location='', explicit=None):
        if len(relations) >= 128 or not target or source == target:
            return
        relation = dict(explicit or {'relation_type': predicate, 'to': target, 'inferred': True})
        if source:
            relation['from'] = source
        relation['evidence_ids'] = list(dict.fromkeys([anchor, *relation.get('evidence_ids', ())]))[:8]
        if location:
            relation['evidence_refs'] = [f'{anchor}#{location}']
        relations.setdefault((predicate, identity(source or ''), identity(target)), relation)

    for item in declared.get('relations', ()):
        if not item.get('inferred'):
            add_relation(item['relation_type'], item['to'], item.get('from'), explicit=item)

    project = metadata.get('project')
    if not project and path and len(path.parts) >= 3 and path.parts[0] == 'projects':
        project = path.parts[1]
    observed = {}
    if isinstance(project, str) and project.strip():
        if name := add_entity(project, 'project'):
            observed[name] = 'project'
    tags = metadata.get('tags')
    fields = [('title', title), ('summary', metadata.get('summary')), ('topic_key', metadata.get('topic_key'))]
    if isinstance(tags, list):
        fields.extend(('tags', tag) for tag in tags)
    if path and len(path.parts) > 2:
        fields.extend(('path', part) for part in path.parts[1:-1])
    fence = None
    for number, line in enumerate(body.splitlines(), 1):
        line = line.strip()
        marker = re.match(r'^(`{3,}|~{3,})', line)
        if marker:
            char = marker[0][0]
            fence = None if fence == char else (fence or char)
        elif not fence and not line.startswith(('>', '<')):
            fields.append((f'body-L{number}', line))

    for location, value in fields:
        if not isinstance(value, str):
            continue
        value = re.sub(r'https?://[^\s)>]+', '', unicodedata.normalize('NFKC', value[:8000]))
        matches = mentions(value)
        for _, _, label, kind in matches:
            if name := add_entity(label, kind):
                observed.setdefault(name, location)
        for pattern, origin, predicate, target in SCOPED_CLAUSES:
            if pattern.search(value) and add_entity(origin) and add_entity(target):
                observed.setdefault(origin, location)
                observed.setdefault(target, location)
                add_relation(predicate, target, origin, location)
        if matches:
            start, _, target, _ = matches[0]
            fragment = re.sub(r"^(?:#+|[-+*]|\d+\.)\s*", "", value[:start])
            connector = CONNECTOR.fullmatch(fragment)
            if connector and target in observed:
                add_relation(connector.lastgroup, target, location=location)
        for (_, end, left, _), (start, _, right, _) in zip(matches, matches[1:]):
            connector = CONNECTOR.fullmatch(value[end:start])
            if connector and left in observed and right in observed:
                add_relation(connector.lastgroup, right, left, location)

    for name, location in tuple(observed.items()):
        child = name
        while child in PARENTS:
            predicate, parent = PARENTS[child]
            if not add_entity(parent):
                break
            add_relation(predicate, parent, child, location)
            observed.setdefault(parent, location)
            child = parent
    for entity in entities.values():
        name = entity['name']
        location = observed.get(name, 'entities')
        if entity['type'] in {'topic', 'project'}:
            add_relation('belongs_to', name, location=location)
        else:
            add_relation('evidenced_by', anchor, name, location)
    return {'entities': list(entities.values()), 'relations': list(relations.values())}
