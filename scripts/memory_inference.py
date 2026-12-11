"""Inference providers with an explicit remote-data boundary and local validation."""
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

from memory_episodes import HARVEST_ORIGIN, clean_content, private_write
from memory_review import scope_schema
from memory_semantics import PROCEDURE_FIELDS

BACKENDS=('codex-task','api','local')


def output_schema(strict=False):
    fields={name:{'type':'string'} for name in ('title','type','claim','reason','applicability','verification_kind','operation')}
    fields['operation']['enum']=['create','supersede','merge','retract']
    fields['type']['enum']=['pitfall','decision','procedural','runbook','knowledge_node','preference']
    fields['verification_kind']['enum']=['inferred','user_report','tool_observed']
    for name in ('target_ids','evidence_refs'):
        fields[name]={'type':'array','items':{'type':'string'}}
    required=list(fields)
    if strict:
        required.extend(('review_scope', *PROCEDURE_FIELDS))
    fields['review_scope']=scope_schema(strict=strict)
    for field in PROCEDURE_FIELDS:
        kind = 'array' if field == 'steps' else 'string'
        fields[field] = {'type': [kind, 'null']}
        if field == 'steps':
            fields[field]['items'] = {'type': 'string'}
    item={'type':'object','properties':fields,'required':required,'additionalProperties':False}
    return {'type':'object','properties':{'changes':{'type':'array','items':item}},
            'required':['changes'],'additionalProperties':False}


def load_config(root,mcp):
    path=Path(root)/'policies/inference.yaml'
    if not path.exists():
        raise ValueError('missing policies/inference.yaml')
    config=mcp.yaml_like_load(path.read_text(encoding="utf-8"))
    if config.get('version')!=1 or config.get('default_backend') not in BACKENDS:
        raise ValueError('invalid inference policy')
    levels=config.get('remote_allowed_sensitivities')
    if not isinstance(levels,list) or not levels or not set(levels)<={'public','project-public'}:
        raise ValueError('remote inference policy must restrict data to public/project-public')
    for name,ceiling in [('max_input_bytes',256000),('max_output_bytes',1000000),('timeout_seconds',180)]:
        if type(config.get(name)) is not int or not 0<config[name]<=ceiling:
            raise ValueError('invalid inference budget '+name)
    return config


def authorize_remote(mcp,snapshot,config):
    if snapshot.get('local_harvest'):
        raise PermissionError('local harvest snapshots stay on this machine')
    agent=mcp.load_policy().get('agents',{}).get(snapshot['agent'],{})
    if agent.get('cloud_processing') is not True:
        raise PermissionError('remote inference is not authorized for this agent')
    allowed=set(config['remote_allowed_sensitivities'])
    for event in snapshot['events']:
        if event.get('origin') == HARVEST_ORIGIN or event.get('sensitivity') not in allowed:
            raise PermissionError('episode sensitivity does not permit remote processing')
        clean_content(event['content'])
    for memory in snapshot['memories'].values():
        if memory['metadata'].get('sensitivity') not in allowed:
            raise PermissionError('memory sensitivity does not permit remote processing')
        clean_content(memory['body'])
        for key in ('title','applicability'):
            clean_content(memory['metadata'].get(key,''))
        if 'review_scope' in memory['metadata']:
            clean_content(json.dumps(memory['metadata']['review_scope'], ensure_ascii=False))
    if len(json.dumps(snapshot,ensure_ascii=False).encode())>config['max_input_bytes']:
        raise ValueError('remote inference input exceeds budget')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError('API redirect refused')


def api_endpoint(config,override=None):
    section=config.get('api',{})
    endpoint=override or section.get('endpoint','')
    parsed=urllib.parse.urlsplit(endpoint)
    port=parsed.port
    origin=parsed.scheme+'://'+(parsed.hostname or '').lower()+(':'+str(port) if port and port!=443 else '')
    if (parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.query
            or parsed.fragment or not parsed.path.endswith('/responses')
            or origin not in section.get('allowed_origins',[])):
        raise ValueError('API endpoint must use HTTPS and an explicitly allowed origin')
    return endpoint


def api_infer(snapshot,config,endpoint=None,model=None,*,instructions=None,schema=None,schema_name='memory_plan'):
    from memory_dream import SYSTEM
    import secret_backend
    section=config.get('api',{})
    destination=api_endpoint(config,endpoint)
    selected=model or section.get('model')
    if not selected:
        raise ValueError('configure api.model or pass --model for the API backend')
    service,account,ref=secret_backend.resolve(section['secret_ref'])
    effective=secret_backend.resolve_provider(ref=ref or {'provider':'macos-keychain'})
    if effective=='macos-keychain':
        credential=secret_backend.keychain_get(service,account)
    else:
        credential=secret_backend.get_backend(effective,ref).get(service,account,ref)
    payload={'model':selected,'instructions':instructions or SYSTEM,'input':json.dumps(snapshot,ensure_ascii=False),
        'store':False,'max_output_tokens':4096,
        'text':{'format':{'type':'json_schema','name':schema_name,'strict':True,
                          'schema':schema if schema is not None else output_schema(strict=True)}}}
    request=urllib.request.Request(destination,data=json.dumps(payload).encode(),
        headers={'Content-Type':'application/json','Authorization':'Bearer '+credential})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request,timeout=config['timeout_seconds']) as result:
            raw=result.read(config['max_output_bytes']+1)
    except urllib.error.HTTPError as error:
        raise RuntimeError('API inference failed with HTTP '+str(error.code)+'; no plan accepted') from None
    except urllib.error.URLError:
        raise RuntimeError('API inference connection failed; no plan accepted') from None
    if len(raw)>config['max_output_bytes']:
        raise ValueError('API response exceeds output budget')
    answer=json.loads(raw)
    if answer.get('status')!='completed':
        raise ValueError('API response was not completed')
    texts=[]
    for item in answer.get('output',[]):
        if item.get('type') not in ('message','reasoning'):
            raise ValueError('unexpected API action output')
        if item.get('type')=='message':
            for part in item.get('content',[]):
                if part.get('type')=='output_text':
                    texts.append(part['text'])
                else:
                    raise ValueError('API refused or returned unsupported content')
    return {'response':json.loads(''.join(texts)),'backend':'api','model':selected,'usage':answer.get('usage',{})}


def infer(root,mcp,snapshot,backend=None,endpoint=None,model=None):
    if backend=='local':
        from memory_dream import local_infer
        return {'response':local_infer(endpoint or '',model,snapshot),'backend':'local','model':model}
    config=load_config(root,mcp)
    selected=backend or config['default_backend']
    if selected not in BACKENDS:
        raise ValueError('unknown inference backend')
    if selected=='local':
        from memory_dream import local_infer
        return {'response':local_infer(endpoint or '',model,snapshot),'backend':'local','model':model}
    authorize_remote(mcp,snapshot,config)
    if selected=='codex-task':
        raise ValueError('Codex-task inference is performed by the scheduled agent: use memory.dream_next/read/submit or import its JSON response')
    return api_infer(snapshot,config,endpoint,model)


def describe(root,mcp):
    config=load_config(root,mcp)
    return {'default_backend':config['default_backend'],
            'model_selection':'the Codex scheduled task model; no independent Codex CLI process',
            'required_tools':['memory.dream_next','memory.dream_read','memory.dream_submit'],
            'remote_allowed_sensitivities':config['remote_allowed_sensitivities'],
            'api_endpoint':config['api']['endpoint'],'api_model':config['api'].get('model') or 'must be configured',
            'credentials':'native Codex task session; optional API credential via Keychain SecretRef'}
