import copy
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock
import urllib.error
import test_memory_foundation as foundation
import test_memory_dream as dream_tests
sys.path.insert(0,str(foundation.ROOT/'scripts'))
import memory_dream as dream
import memory_inference as infer
import memory_schedule as schedule
import secret_backend

class InferenceTests(unittest.TestCase):
    def setUp(self):
        dream_tests.DreamTests.setUp(self)
        shutil.copy2(foundation.ROOT/'policies/inference.yaml',self.root/'policies/inference.yaml')
        self.m.load_policy=lambda:{'agents':{'codex':{'allowed_scopes':['global','project'],
            'max_sensitivity':'project-public','sensitive_access':'reference_only','cloud_processing':True}}}
        self.config=infer.load_config(self.root,self.m)
        self.run=dream.prepare(self.root,self.m,'ours')['run_id']
        self.snapshot=dream.read_run(self.root,self.run)[2]

    def test_default_is_native_task_and_does_not_launch_another_model_process(self):
        self.assertEqual(self.config['default_backend'],'codex-task')
        with self.assertRaisesRegex(ValueError,'scheduled agent'):
            dream.analyze(self.root,self.run,mcp=self.m)
        self.assertEqual(dream.read_run(self.root,self.run)[1]['state'],'prepared')
        self.assertEqual(list(self.root.glob('inbox/proposals/*.md')),[])

    def test_remote_boundary_blocks_private_unknown_and_missing_agent_authorization_before_any_call(self):
        for level in ('local-private','confidential','secret','unknown'):
            snapshot=copy.deepcopy(self.snapshot);snapshot['events'][0]['sensitivity']=level
            with self.subTest(level=level),mock.patch.object(infer,'api_infer') as client:
                with self.assertRaises(PermissionError):infer.infer(self.root,self.m,snapshot)
                client.assert_not_called()
        self.m.load_policy=lambda:{'agents':{'codex':{'cloud_processing':False}}}
        with self.assertRaises(PermissionError):infer.infer(self.root,self.m,self.snapshot)

    def test_private_memory_and_secret_content_are_refused(self):
        snapshot=copy.deepcopy(self.snapshot)
        snapshot['memories']['private']={'metadata':{'sensitivity':'local-private'},'body':'private'}
        with self.assertRaises(PermissionError):infer.authorize_remote(self.m,snapshot,self.config)
        snapshot=copy.deepcopy(self.snapshot)
        snapshot['events'][0]['content']='sk-proj-'+'Ab93Cd72Ef61'+'Gh50Ij49Kl38Mn27'
        with self.assertRaises(ValueError):infer.authorize_remote(self.m,snapshot,self.config)

    def test_invalid_policy_and_input_budget_fail_closed(self):
        config=copy.deepcopy(self.config);config['max_input_bytes']=1
        with self.assertRaises(ValueError):infer.authorize_remote(self.m,self.snapshot,config)
        path=self.root/'policies/inference.yaml'
        path.write_text(path.read_text().replace('[public, project-public]','[public, local-private]'))
        with self.assertRaises(ValueError):infer.load_config(self.root,self.m)

    def test_api_endpoint_requires_explicit_https_origin_and_no_credentials_or_redirect(self):
        for endpoint in ('http://api.openai.com/v1/responses','https://other.test/v1/responses',
                         'https://api.openai.com@other.test/v1/responses',
                         'https://api.openai.com/v1/responses?token=REDACTED'):
            with self.subTest(endpoint=endpoint),self.assertRaises(ValueError):infer.api_endpoint(self.config,endpoint)
        self.assertEqual(infer.api_endpoint(self.config),'https://api.openai.com/v1/responses')
        with self.assertRaises(ValueError):infer.NoRedirect().redirect_request(None,None,None,None,None,None)

    def test_api_uses_keychain_and_structured_responses_without_tools_or_storage(self):
        result={'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':'{"changes":[]}'}]}],
                'usage':{'input_tokens':10,'output_tokens':3}}
        response=io.BytesIO(json.dumps(result).encode())
        opener=mock.Mock();opener.open.return_value=response
        with mock.patch.object(secret_backend,'resolve',return_value=('service','account',{})),\
             mock.patch.object(secret_backend,'keychain_get',return_value='SAMPLE_CREDENTIAL') as credential,\
             mock.patch.object(infer.urllib.request,'build_opener',return_value=opener):
            out=infer.api_infer(self.snapshot,self.config,model='synthetic')
        self.assertEqual(out['response'],{'changes':[]})
        request=opener.open.call_args[0][0]
        payload=json.loads(request.data)
        self.assertFalse(payload['store'])
        self.assertNotIn('tools',payload)
        self.assertEqual(payload['text']['format']['type'],'json_schema')
        self.assertEqual(request.get_header('Authorization'),'Bearer SAMPLE_CREDENTIAL')
        credential.assert_called_once_with('service','account')
        self.assertNotIn('SAMPLE_CREDENTIAL',json.dumps(out))

    def test_api_incomplete_or_error_and_missing_configuration_are_rejected(self):
        with self.assertRaises(ValueError):infer.api_infer(self.snapshot,self.config)
        opener=mock.Mock();opener.open.side_effect=urllib.error.HTTPError('https://api.openai.com',429,'SAMPLE_DIAGNOSTIC',{},None)
        with mock.patch.object(secret_backend,'resolve',return_value=('service','account',{})),\
             mock.patch.object(secret_backend,'keychain_get',return_value='SAMPLE_CREDENTIAL'),\
             mock.patch.object(infer.urllib.request,'build_opener',return_value=opener):
            with self.assertRaisesRegex(RuntimeError,'HTTP 429') as error:
                infer.api_infer(self.snapshot,self.config,model='synthetic')
        self.assertNotIn('SAMPLE_DIAGNOSTIC',str(error.exception))

    def test_api_incomplete_or_refusal_output_is_not_accepted(self):
        answers=[{'status':'incomplete','output':[]},
                 {'status':'completed','output':[{'type':'message','content':[{'type':'refusal','refusal':'declined'}]}]}]
        for answer in answers:
            opener=mock.Mock();opener.open.return_value=io.BytesIO(json.dumps(answer).encode())
            with self.subTest(status=answer['status']),\
                 mock.patch.object(secret_backend,'resolve',return_value=('service','account',{})),\
                 mock.patch.object(secret_backend,'keychain_get',return_value='SAMPLE_CREDENTIAL'),\
                 mock.patch.object(infer.urllib.request,'build_opener',return_value=opener):
                with self.assertRaises(ValueError):infer.api_infer(self.snapshot,self.config,model='synthetic')

    def test_schedule_respects_configured_api_default(self):
        path=self.root/'policies/inference.yaml'
        path.write_text(path.read_text().replace('default_backend: codex-task','default_backend: api'))
        result=schedule.schedule(self.root,'ours','codex',mcp=self.m)
        import plistlib
        document=plistlib.loads(Path(result['path']).read_bytes())
        arguments=document['ProgramArguments']
        self.assertEqual(arguments[arguments.index('--backend')+1],'api')

    def test_native_schedule_configuration_is_managed_by_the_app(self):
        result=schedule.schedule(self.root,'ours','codex',mcp=self.m)
        self.assertEqual(result['backend'],'codex-task')
        self.assertEqual(result['managed_by'],'Codex automation')
        self.assertFalse(result['installed'])
        self.assertEqual(list(self.root.glob('reports/dreams/schedules/*.plist')),[])

if __name__=='__main__':unittest.main()
