"""Actual supervisor/config functions with fake OS boundaries; never installs or restarts."""
from contextlib import nullcontext
import importlib
import json
from pathlib import Path

import httpx
import pytest

from tests.test_harness_cloud_deployment import installation,configuration,settings,FAKE_KEY

def host_config(cfg):
    return {**cfg,'schema':'function-agents-lan-real/1','mode':'production','address':'192.168.1.10',
        'portal_port':50443,'finance_port':50444,'manifest_sha256':'0'*64}

def test_actual_supervisor_hands_nonsecret_settings_and_fake_key_to_app_not_gateway(installation,monkeypatch):
    host=importlib.import_module('deploy.host')
    root,cfg=installation;cfg=host_config(cfg)
    (root/'install.json').write_text(json.dumps(cfg),encoding='utf-8')
    captured=[];decrypted=[];owned=[];bound=[]
    class FakeSocket:
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def setsockopt(self,*args):pass
        def bind(self,address):bound.append(address)
    class FakeChild:
        def __init__(self,arguments,**kwargs):
            self.pid=50000+len(captured);self.alive=True
            captured.append(dict(arguments=arguments,env=dict(kwargs['env']),stdout=kwargs['stdout']))
        def poll(self):return None if self.alive else 0
        def terminate(self):self.alive=False
        def wait(self,**kwargs):assert not self.alive;return 0
    class FakeJob:
        def add(self,child):owned.append(child)
        def close(self):
            for child in owned:child.alive=False
    class FakeClient:
        def __init__(self,**kwargs):assert kwargs['trust_env'] is False
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def get(self,url):
            assert url=='http://127.0.0.1:50124/health'
            return httpx.Response(200,json=dict(application='function-agents-integration',mode='production'))
    def unprotect(path):
        decrypted.append(path.name)
        return FAKE_KEY if path.name=='siliconflow.dpapi' else 'Synthetic-Test-2026!'
    save=host.write_status
    def status(state,value):
        save(state,value)
        if value['state']=='running':(state/'STOP.request').write_text(value['instance'],encoding='utf-8')
    monkeypatch.setattr(host,'verify_package',lambda package,digest:None)
    monkeypatch.setattr(host,'instance_lock',lambda path:nullcontext())
    monkeypatch.setattr(host.socket,'socket',lambda:FakeSocket())
    monkeypatch.setattr(host,'unprotect',unprotect)
    monkeypatch.setattr(host,'OwnedJob',FakeJob)
    monkeypatch.setattr(host.subprocess,'Popen',FakeChild)
    monkeypatch.setattr(host,'write_status',status)
    monkeypatch.setattr(httpx,'Client',FakeClient)
    host.serve(root)
    assert len(captured)==2 and len(bound)==4 and len(owned)==2
    assert decrypted==['password.dpapi','siliconflow.dpapi']
    app_env,gateway_env=captured[0]['env'],captured[1]['env']
    assert app_env['FUNCTION_SILICONFLOW_API_KEY']==FAKE_KEY
    assert app_env['FUNCTION_MODEL_PROVIDER']=='siliconflow'
    assert app_env['FUNCTION_MODEL_CLOUD_DOMAINS']=='finance,legal,people,admin'
    assert app_env['FUNCTION_MODEL_USAGE_LEDGER_PATH']==str(root/'data/agent/model-usage.jsonl')
    assert app_env['FUNCTION_MODEL_BUDGET_MAX_CALLS']=='5'
    assert 'FUNCTION_LAB_PASSWORD' not in gateway_env and 'FUNCTION_SILICONFLOW_API_KEY' not in gateway_env
    assert FAKE_KEY not in json.dumps(captured[0]['arguments']) and FAKE_KEY not in json.dumps(captured[1]['arguments'])
    assert all(row['stdout'].closed for row in captured)
    assert json.loads((root/'state/host-status.json').read_text(encoding='utf-8'))['state']=='stopped'

def test_duplicate_install_fields_rejected_before_any_secret_or_spawn(installation,monkeypatch):
    host=importlib.import_module('deploy.host');root,_=installation
    (root/'install.json').write_text('{"model_provider":"disabled","model_provider":"siliconflow"}',encoding='utf-8')
    monkeypatch.setattr(host,'unprotect',lambda path:pytest.fail('No credential read allowed'))
    with pytest.raises(ValueError,match='Duplicate'):host.config(root)

def test_fresh_app_ledger_is_redacted_and_in_existing_backup_inventory(installation,monkeypatch):
    from app import create_app
    from core.mode import data_root
    from deploy.recovery import _files
    from production.model_gateway import ModelGateway
    from tests.conftest import PASSWORD
    root,cfg=installation
    env=settings().environment(root,cfg);env['FUNCTION_SILICONFLOW_API_KEY']=FAKE_KEY
    data=data_root(root/'data','production',initialize=True)
    def respond(request):
        return httpx.Response(200,json=dict(choices=[dict(finish_reason='stop',message=dict(role='assistant',content='合成答复'))],
            usage=dict(prompt_tokens=10,completion_tokens=5,total_tokens=15)))
    construct=ModelGateway.from_env
    monkeypatch.setattr(ModelGateway,'from_env',classmethod(lambda cls:construct(environ=env,transport=httpx.MockTransport(respond))))
    app=create_app(data,mode='production',password=PASSWORD)
    app.state.model_gateway.chat('admin',dict(messages=[dict(role='user',content='合成问题，不得写入台账')],max_tokens=128),allow_cloud=True)
    ledger=data/'agent/model-usage.jsonl'
    assert 'agent/model-usage.jsonl' in {name.as_posix() for _,name in _files(data)}
    raw=ledger.read_text(encoding='utf-8')
    assert FAKE_KEY not in raw and '合成问题' not in raw and '合成答复' not in raw
    assert app.state.model_gateway.usage_status()['entries']==1

def test_invalid_data_identity_still_precedes_agent_directory_or_gateway(installation):
    from app import create_app
    from tests.conftest import PASSWORD
    root,_=installation
    with pytest.raises(ValueError,match='data mode marker'):create_app(root/'data',mode='production',password=PASSWORD)
    assert list((root/'data').iterdir())==[]
