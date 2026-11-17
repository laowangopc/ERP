"""Actual Node26/rc.8 SDK + loopback API + synthetic MockTransport provider.

This is not provider, browser, center, restart, or real-business acceptance.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
from threading import Thread
import time
from uuid import uuid4

import httpx
import pytest
import uvicorn

from app import create_app
from agents.harness_case_tools import bound_source
from agents.harness_process import HarnessRuntimeConfig
from tests.test_cloud_chat import gateway, envelope, SECRET
from tests.test_harness_case_tools import selected
from tests.test_harness_sessions import begin, ask
from tests.test_workflows import command, post
from tests.conftest import PASSWORD


@contextmanager
def server(app,listener):
    value=uvicorn.Server(uvicorn.Config(app,log_level='error',access_log=False,log_config=None))
    thread=Thread(target=lambda:value.run(sockets=[listener]),daemon=False);thread.start()
    deadline=time.monotonic()+15
    try:
        while not value.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.02)
        assert value.started,'Owned synthetic server did not become ready'
        yield
    finally:
        value.should_exit=True;thread.join(15);listener.close()
        assert not thread.is_alive(),'Owned synthetic server must close'


@pytest.mark.parametrize('domain,with_incident',[
    ('finance',False),('legal',False),('people',False),('admin',False),('admin',True),
])
def test_real_sdk_cloud_broker_tools_three_turns_and_fresh_source_without_business_writes(tmp_path,domain,with_incident):
    bundle=Path(os.environ['PRJ002_TEST_HARNESS_BUNDLE'])
    node=Path(os.environ['PRJ002_TEST_NODE_EXECUTABLE'])
    assert node.is_file() and (bundle/'node_modules/@deepseek-ai/dsh-session/lib/index.js').is_file()
    holder={};rpc=[];phase=[]
    def responder(request):
        body=json.loads(request.content);phase.append(body)
        assert {tool['function']['name'] for tool in body['tools']}=={domain+'.case_'+op for op in ('context','guidance','plan')}
        wire=json.dumps(body,ensure_ascii=False)
        assert 'SYN-PRIVATE-DO-NOT-FORWARD' not in wire and SECRET not in wire
        app=holder['app'];case=app.state.workflows[domain].case(holder['case_id'])
        if body['messages'][-1]['role']!='tool':
            args={'source_token':bound_source(domain,case),'focus':'next'}
            return httpx.Response(200,json=envelope(choices=[{'finish_reason':'tool_calls','message':{
                'role':'assistant','content':None,'tool_calls':[{'id':'syn-call-'+str(len(phase)),
                    'type':'function','function':{'name':domain+'.case_guidance','arguments':json.dumps(args)}}]}}]))
        return httpx.Response(200,json=envelope('合成SDK答复：请核对当前事项的下一步与缺件。'))
    service,ledger,seen=gateway(tmp_path,responder,calls=30)
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(128)
    origin='http://127.0.0.1:'+str(listener.getsockname()[1])
    config=HarnessRuntimeConfig(node=str(node),sdk_root=str(bundle/'node_modules'),work_dir=str(tmp_path/'workers'),
        native_origin=origin,model_origin=origin,model_id=service.config.reasoning_model,
        model_provider='siliconflow',local_only_confirmed=False)
    root=tmp_path/'data';root.mkdir();(root/'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n',encoding='utf-8')
    app=create_app(root,password=PASSWORD,harness_config=config,model_gateway=service);holder['app']=app
    @app.middleware('http')
    async def record_rpc(request,call_next):
        response=await call_next(request)
        if request.url.path.startswith(('/api/harness-model/','/api/harness-workflows/')):
            rpc.append((request.method,request.url.path,response.status_code))
        return response
    with server(app,listener),httpx.Client(base_url=origin,trust_env=False,timeout=55) as client:
        login=client.post('/api/login',json={'username':'admin','password':PASSWORD})
        assert login.status_code==200
        client.headers['x-csrf-token']=login.json()['csrf']
        case=selected(client,domain,materials={'optional_note':'SYN-PRIVATE-DO-NOT-FORWARD'})
        holder['case_id']=case['id']
        if with_incident:
            post(client,f'/api/workflows/{domain}/cases/{case["id"]}/incidents',command(case,
                kind='blocked',step=None,note='SYN-PRIVATE-DO-NOT-FORWARD',confirmed=True,
                evidence=[{'description':'SYN-PRIVATE-DO-NOT-FORWARD'}]))
        before=client.get(f'/api/workflows/{domain}/export').json()
        conversation=begin(client,case,domain,allow_cloud=True)
        assert conversation['active'] and not seen
        for index in range(2):
            response=client.post(f'/api/agents/{domain}/harness-conversations/{conversation["id"]}/turns',json={
                'version':conversation['version'],'key':str(uuid4()),'synthetic':True,
                'question':'核对当前下一步与缺件'+str(index)})
            assert response.status_code==200,(response.text,rpc[-8:],len(phase))
            conversation=response.json()
            assert len(conversation['turns'])==index+1 and not conversation['turns'][-1]['needs_recheck']
            assert conversation['turns'][-1]['answer'].startswith('合成SDK答复')
        assert client.get(f'/api/workflows/{domain}/export').json()==before
        case=post(client,f'/api/workflows/{domain}/cases/{case["id"]}/materials',command(case,
            materials={'amount':'200.00'},reason='仅合成测试由本人补齐材料',confirmed=True))
        conversation=client.get(f'/api/agents/{domain}/harness-conversations/{conversation["id"]}').json()
        assert all(turn['needs_recheck'] for turn in conversation['turns'])
        before=client.get(f'/api/workflows/{domain}/export').json()
        conversation=ask(client,conversation,domain,question='材料变化后重新核对当前下一步')
        assert not conversation['turns'][-1]['needs_recheck'] and len(conversation['turns'])==3
        assert client.get(f'/api/workflows/{domain}/export').json()==before
        stored=app.state.harness_sessions.stores[domain].get(conversation['id'])
        assert any(event['type']=='turn/end' for event in stored['data']['sdk_events'])
        assert len(seen)==6 and ledger.usage_summary()['entries']==6
        assert ledger.usage_summary()['total_tokens']==240
        token=app.state.harness_sessions.bindings[conversation['id']]['token']
        assert all(token not in request.content.decode('utf-8') for request in seen)
        assert client.post(f'/api/agents/{domain}/harness-conversations/{conversation["id"]}/close',json={}).status_code==200
        assert not app.state.harness_sessions.bindings
        assert not any(code!=200 for method,path,code in rpc)
