"""Synthetic controller/gateway tests, never claiming real SDK/provider quality."""
from dataclasses import asdict
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from app import create_app
from agents.harness_case_tools import bound_source
from agents.harness_process import HarnessRuntimeConfig, HarnessUnavailable
from production.model_gateway import DataPolicyError, ProviderResponseError
from tests.test_cloud_chat import gateway, envelope, SECRET
from tests.test_harness_case_tools import selected
from tests.test_harness_sessions import begin, ask, resume
from tests.conftest import PASSWORD

MESSAGES=[{'role':'user','content':'【合成测试】核对选中事项的下一步'}]


def tool_reply(domain='admin', **changes):
    return envelope(choices=[{'finish_reason':'tool_calls','message':{
        'role':'assistant','content':None,'tool_calls':[{'id':'call-one','type':'function',
            'function':{'name':domain+'.case_context','arguments':'{}'}}]}}], **changes)


@pytest.mark.parametrize('domain',['finance','legal','people','admin'])
def test_cloud_tools_only_offer_three_server_built_read_schemas_and_account_usage(tmp_path,domain):
    service,ledger,seen=gateway(tmp_path,lambda _:httpx.Response(200,json=tool_reply(domain)))
    reply=service.chat_tools(domain,MESSAGES,allow_cloud=True)
    assert reply.message['tool_calls'][0]['function']['name']==domain+'.case_context'
    assert reply.finish_reason=='tool_calls' and ledger.usage_summary()['entries']==1
    sent=json.loads(seen[0].content)
    assert {tool['function']['name'] for tool in sent['tools']}=={domain+'.case_'+op for op in ('context','guidance','plan')}
    assert sent['parallel_tool_calls'] is False and sent['stream'] is False
    assert sent['model']==service.config.reasoning_model
    assert 'approve' not in json.dumps(sent['tools']) and 'execute' not in json.dumps(sent['tools'])


@pytest.mark.parametrize('message',[
    {'role':'assistant','content':None,'tool_calls':[{'id':'one','type':'function','function':{'name':'admin.pay','arguments':'{}'}}]},
    {'role':'assistant','content':None,'tool_calls':[{'id':'one','type':'function','function':{'name':'legal.case_context','arguments':'{}'}}]},
    {'role':'assistant','content':None,'tool_calls':[{'id':'one','type':'function','function':{'name':'admin.case_context','arguments':'{"path":"D:/private"}'}}]},
    {'role':'assistant','content':None,'tool_calls':[{'id':'one','type':'function','function':{'name':'admin.case_plan','arguments':'{"source_token":"a","source_token":"b"}'}}]},
    {'role':'assistant','content':SECRET},
])
def test_cloud_tools_reject_foreign_write_or_unverifiable_calls_after_accounting(tmp_path,message):
    value=envelope(choices=[{'finish_reason':'tool_calls','message':message}])
    service,ledger,seen=gateway(tmp_path,lambda _:httpx.Response(200,json=value))
    with pytest.raises(ProviderResponseError):service.chat_tools('admin',MESSAGES,allow_cloud=True)
    assert len(seen)==1 and ledger.usage_summary()['total_tokens']==40


def test_tool_gateway_no_consent_no_scope_and_unknown_usage_remain_fail_closed(tmp_path):
    service,ledger,seen=gateway(tmp_path,lambda _:httpx.Response(200,json=tool_reply(usage={})),domains=('finance',))
    with pytest.raises(DataPolicyError):service.chat_tools('finance',MESSAGES)
    with pytest.raises(DataPolicyError):service.chat_tools('legal',MESSAGES,allow_cloud=True)
    assert not seen
    with pytest.raises(ProviderResponseError):service.chat_tools('finance',MESSAGES,allow_cloud=True)
    assert ledger.usage_summary()['unsettled_calls']==1 and len(seen)==1


class CloudFactory:
    model_provider='siliconflow'
    def __init__(self):self.app=None;self.workers=[];self.last_http=None
    def __call__(self,values):
        worker=CloudControllerWorker(values,self);self.workers.append(worker);return worker


class CloudControllerWorker:
    def __init__(self,values,factory):self.values=values;self.factory=factory;self.alive=True
    def ask(self,question):
        app=self.factory.app;domain=self.values['domain']
        row=app.state.workflows[domain].case(self.values['case_id'])
        response=broker_request(self.factory,self.values,row,question=question)
        self.factory.last_http=response
        if response.status_code!=200:raise HarnessUnavailable()
        return {'status':'completed','answer':response.json()['choices'][0]['message']['content'],
            'events':[{'type':'synthetic-controller-only'}],
            'source_token':bound_source(domain,row),'case_version':row['version']}
    def cancel(self):pass
    def close(self):self.alive=False


def broker_request(factory,values,row,*,question='核对合成事项',client_host='127.0.0.1',**changes):
    domain=values['domain']
    payload={'case_id':row['id'],'case_version':row['version'],'source_token':bound_source(domain,row),
             'messages':[{'role':'user','content':question}],'max_tokens':1024,**changes}
    client=TestClient(factory.app,base_url='http://127.0.0.1',client=(client_host,50101))
    try:
        return client.post('/api/harness-model/'+domain+'/chat',json=payload,
                           headers={'Authorization':'Bearer '+values['token']})
    finally:
        client.close()


def bench(tmp_path,*,domains=('finance','legal','people','admin'),responder=None):
    service,ledger,seen=gateway(tmp_path,responder,calls=30,domains=domains)
    factory=CloudFactory();root=tmp_path/'run';root.mkdir()
    (root/'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n',encoding='utf-8')
    app=create_app(root,password=PASSWORD,harness_factory=factory,model_gateway=service)
    factory.app=app
    client=TestClient(app,base_url='http://127.0.0.1')
    login=client.post('/api/login',json={'username':'admin','password':PASSWORD})
    client.headers['x-csrf-token']=login.json()['csrf']
    return client,app,factory,ledger,seen


@pytest.mark.parametrize('domain',['finance','legal','people','admin'])
def test_selected_owner_cloud_session_needs_consent_and_never_mutates_business(tmp_path,domain):
    c,app,factory,ledger,seen=bench(tmp_path)
    row=selected(c,domain);before=c.get(f'/api/workflows/{domain}/export').json()
    begin(c,row,domain,status=403)
    assert not factory.workers and not seen
    session=begin(c,row,domain,allow_cloud=True)
    assert factory.workers[0].values['model_provider']=='siliconflow'
    assert session['cloud_processing'] is True
    result=ask(c,session,domain)
    assert result['active'] and len(result['turns'])==1 and len(seen)==1
    assert c.get(f'/api/workflows/{domain}/export').json()==before
    assert SECRET not in str(result) and factory.workers[0].values['token'] not in str(seen[0].content)
    assert ledger.usage_summary()['entries']==1
    app.state.harness_sessions.close_all()
    assert all(not worker.alive for worker in factory.workers)


@pytest.mark.parametrize('domain',['legal','people','admin'])
def test_cloud_harness_deployment_scope_is_required_before_worker_creation(tmp_path,domain):
    c,app,factory,ledger,seen=bench(tmp_path,domains=('finance',))
    row=selected(c,domain)
    begin(c,row,domain,allow_cloud=True,status=403)
    assert not seen and not factory.workers


def test_public_read_capability_is_not_cloud_permission_and_remote_peer_is_refused(tmp_path):
    c,app,factory,ledger,seen=bench(tmp_path)
    row=selected(c,'admin')
    grant=c.post('/api/agents/admin/case-tools/grants',json={
        'case_id':row['id'],'case_version':row['version'],'confirmed':True}).json()
    values={'token':grant['token'],'domain':'admin'}
    assert broker_request(factory,values,row).status_code==403
    session=begin(c,row,allow_cloud=True)
    values=factory.workers[0].values
    assert broker_request(factory,values,row,client_host='192.168.1.22').status_code==403
    assert broker_request(factory,values,row).status_code==409  # no active SDK turn
    assert not seen
    app.state.harness_sessions.close_all()


def test_cloud_broker_rechecks_revocation_after_model_and_saves_no_late_answer(tmp_path):
    holder={}
    def revoke(_):
        app=holder['app']
        for grant in app.state.harness_case_tools.grants.values():grant['revoked']=True
        return httpx.Response(200,json=envelope('稍后返回的合成答复'))
    c,app,factory,ledger,seen=bench(tmp_path,responder=revoke);holder['app']=app
    row=selected(c,'admin');session=begin(c,row,allow_cloud=True)
    ask(c,session,status=503)
    stored=app.state.harness_sessions.stores['admin'].get(session['id'])
    assert stored['data']['turns']==[] and len(seen)==1 and ledger.usage_summary()['entries']==1
    assert factory.last_http.status_code in (401,403,409)


def test_status_and_resume_require_fresh_cloud_confirmation(tmp_path):
    c,app,factory,ledger,seen=bench(tmp_path)
    status=c.get('/api/agents/harness/status').json()
    assert status['requires_cloud_consent'] is True and status['model_provider']=='siliconflow'
    assert status['allowed_cloud_domains']==['finance','legal','people','admin'] and SECRET not in str(status)
    row=selected(c,'admin');session=begin(c,row,allow_cloud=True)
    app.state.harness_sessions.close_all()
    resume(c,session,status=403)
    resumed=resume(c,session,allow_cloud=True)
    assert resumed['active'] and len(factory.workers)==2 and not seen
    app.state.harness_sessions.close_all()


@pytest.mark.parametrize('provider,origin,confirmed,accepted',[
    ('local','http://127.0.0.1:50123',True,True),
    ('siliconflow','http://127.0.0.1:50124',False,True),
    ('siliconflow','https://api.siliconflow.com',False,False),
    ('siliconflow','http://127.0.0.1:50123',False,False),
    ('siliconflow','http://127.0.0.1:50124',True,False),
])
def test_runtime_config_has_explicit_cloud_broker_mode_without_weakening_local_boundary(tmp_path,provider,origin,confirmed,accepted):
    node=tmp_path/'node.exe';node.write_bytes(b'SYNTHETIC NEVER EXECUTED')
    sdk=tmp_path/'sdk';sdk.mkdir()
    args=dict(node=str(node),sdk_root=str(sdk),work_dir=str(tmp_path/'workers'),
        native_origin='http://127.0.0.1:50124',model_origin=origin,model_id='synthetic/model',
        local_only_confirmed=confirmed,model_provider=provider)
    if accepted:
        config=HarnessRuntimeConfig(**args)
        assert config.model_provider==provider
    else:
        with pytest.raises(ValueError):HarnessRuntimeConfig(**args)
