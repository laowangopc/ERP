"""Synthetic center configuration and real host functions with fake OS edges."""
from contextlib import contextmanager
import importlib
import json
from pathlib import Path

import httpx
import pytest

from tests.test_model_settings_migration import installation,stopped,settings,snapshot
from tests.test_agent_knowledge import register_knowledge_source,SOURCE


def knowledge():return importlib.import_module('deploy.knowledge_settings')


@pytest.fixture
def company(tmp_path):
    root=tmp_path/'company';file=root/SOURCE;file.parent.mkdir(parents=True)
    file.write_text('---\n版本: v1.0\n状态: 生效\n事实截至: 2026-10-16\n---\n# 合成制度\n核对后更新索引。\n',encoding='utf-8')
    register_knowledge_source(file)
    return root


def enabled(company,**changes):
    return dict(knowledge_enabled=True,knowledge_origin='http://127.0.0.1:19438',knowledge_source_root=str(company),**changes)


def test_disabled_legacy_does_not_read_a_company_directory(installation,monkeypatch):
    root,cfg,_,_=installation;module=knowledge()
    monkeypatch.setattr(module,'KnowledgeGateway',lambda *a,**k:pytest.fail('Legacy defaults must not access company sources'))
    assert module.validate(root,cfg)==dict(knowledge_enabled=False) and module.arguments(root,cfg)==[]


def test_explicit_verified_source_configuration_is_read_only_and_wired(installation,company):
    root,cfg,_,_=installation;cfg.update(enabled(company));before=snapshot(company)
    assert knowledge().validate(root,cfg)==enabled(company)
    assert knowledge().arguments(root,cfg)==['--knowledge-url','http://127.0.0.1:19438','--knowledge-root',str(company)]
    assert snapshot(company)==before


@pytest.mark.parametrize('changes',[dict(knowledge_enabled='true'),dict(knowledge_enabled=1),
    dict(knowledge_enabled=False),dict(mode='synthetic-only'),dict(knowledge_origin=None),
    dict(knowledge_source_root='relative'),dict(knowledge_api_key='forbidden'),dict(knowledge_enabled=None)])
def test_bad_scope_and_options_are_refused_without_writes(installation,company,changes):
    root,cfg,_,_=installation;cfg.update(enabled(company));cfg.update(changes);before=snapshot(root)
    with pytest.raises(ValueError):knowledge().validate(root,cfg)
    assert snapshot(root)==before


@pytest.mark.parametrize('origin',['http://localhost:19438','https://127.0.0.1:19438',
    'http://192.168.1.10:19438','http://127.0.0.1:19438/search','http://user@127.0.0.1:19438','http://127.0.0.1:19438?x=1'])
def test_knowledge_is_an_exact_same_host_service_not_an_arbitrary_endpoint(installation,company,origin):
    root,cfg,_,_=installation;cfg.update(enabled(company));cfg['knowledge_origin']=origin
    with pytest.raises(ValueError):knowledge().validate(root,cfg)


@pytest.mark.parametrize('key',['portal_port','finance_port','portal_backend','finance_backend'])
def test_knowledge_port_cannot_target_any_workbench_port(installation,company,key):
    root,cfg,_,_=installation;cfg.update(enabled(company));cfg['knowledge_origin']='http://127.0.0.1:'+str(cfg[key])
    with pytest.raises(ValueError):knowledge().validate(root,cfg)


def test_unregistered_source_and_installation_data_are_not_a_company_knowledge_root(installation,tmp_path):
    root,cfg,_,_=installation
    for source in (root/'data',tmp_path/'missing',tmp_path):
        value=dict(cfg,**enabled(source))
        with pytest.raises(ValueError):knowledge().validate(root,value)


def test_existing_installation_uses_same_backed_up_transaction_to_enable_and_disable_knowledge(installation,company,stopped):
    root,cfg,_,_=installation;before={name:snapshot(root/name) for name in ('data','secrets')};sources=snapshot(company)
    value=enabled(company)
    preview=stopped.preview(root,settings(),knowledge=value)
    result=stopped.apply(root,settings(),expected_revision=preview['revision'],confirm_cloud=True,knowledge=value)
    assert result['status']=='applied'
    current=json.loads((root/'install.json').read_bytes())
    assert all(current[k]==v for k,v in value.items())
    disabled={'knowledge_enabled':False};preview=stopped.preview(root,settings(),knowledge=disabled)
    assert stopped.apply(root,settings(),expected_revision=preview['revision'],confirm_cloud=True,knowledge=disabled)['status']=='applied'
    current=json.loads((root/'install.json').read_bytes())
    assert current['knowledge_enabled'] is False and 'knowledge_origin' not in current and 'knowledge_source_root' not in current
    assert snapshot(company)==sources and all(snapshot(root/name)==v for name,v in before.items())


def test_actual_host_hands_knowledge_pair_to_application_only(installation,company,monkeypatch):
    host=importlib.import_module('deploy.host');root,cfg,_,_=installation;cfg.update(enabled(company))
    (root/'install.json').write_text(json.dumps(cfg),encoding='utf-8')
    (root/'state/PAUSED').write_text('false',encoding='utf-8')
    captured=[];owned=[]
    class Socket:
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def setsockopt(self,*args):pass
        def bind(self,*args):pass
    class Child:
        def __init__(self,args,**kwargs):self.pid=55000+len(captured);self.alive=True;captured.append(list(args))
        def poll(self):return None if self.alive else 0
        def terminate(self):self.alive=False
        def wait(self,**kwargs):assert not self.alive;return 0
    class Job:
        def add(self,child):owned.append(child)
        def close(self):
            for child in owned:child.alive=False
    class Client:
        def __init__(self,**kwargs):assert kwargs['trust_env'] is False
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def get(self,url):return httpx.Response(200,json=dict(application='function-agents-integration',mode='production'))
    write=host.write_status
    def status(state,value):
        write(state,value)
        if value['state']=='running':(state/'STOP.request').write_text(value['instance'],encoding='utf-8')
    monkeypatch.setattr(host.socket,'socket',lambda:Socket())
    monkeypatch.setattr(host.subprocess,'Popen',Child)
    monkeypatch.setattr(host,'OwnedJob',Job)
    monkeypatch.setattr(host,'write_status',status)
    monkeypatch.setattr(host,'unprotect',lambda path:'SYNTHETIC-PASSWORD-OR-KEY-NEVER-REAL')
    monkeypatch.setattr(httpx,'Client',Client)
    host.serve(root)
    assert len(captured)==2
    app,gateway=captured
    assert app[app.index('--knowledge-url')+1]=='http://127.0.0.1:19438'
    assert app[app.index('--knowledge-root')+1]==str(company)
    assert '--knowledge-root' not in gateway and '--knowledge-url' not in gateway


def test_deployment_and_maintenance_entries_declare_knowledge_options():
    base=Path(__file__).absolute().parents[1]
    for relative in ('deploy/Install-Lan.ps1','scripts/Install-Center.ps1','deploy/Configure-Models.ps1','scripts/Configure-Models.ps1'):
        raw=(base/relative).read_text(encoding='utf-8-sig')
        assert '$KnowledgeOrigin' in raw and '$KnowledgeSourceRoot' in raw,relative
    assert "Path('deploy/knowledge_settings.py')" in (base/'scripts/Build-Integration.py').read_text(encoding='utf-8')


@pytest.mark.parametrize('source_changes',[False,True],ids=['verified-answer','changed-source-refused'])
def test_wired_app_uses_real_loopback_retrieval_and_audited_mock_cloud(installation,company,monkeypatch,source_changes):
    # A synthetic retriever thread only. No center service or product restart.
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from threading import Thread
    from fastapi.testclient import TestClient
    from app import create_app
    from production.model_gateway import ModelGateway
    from deploy import model_settings
    from tests.test_agent_knowledge import item
    from tests.conftest import PASSWORD
    root,cfg,_,_=installation;file=company/SOURCE;retrieved=[];model_calls=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            assert self.path=='/search'
            body=json.loads(self.rfile.read(int(self.headers['content-length'])))
            assert body==dict(query='制度更新',top_k=10,max_access='internal',use_dense=False)
            retrieved.append(body)
            value=dict(item(file),content='核对后更新索引。')
            raw=json.dumps(dict(query=body['query'],max_access='internal',results=[value]),ensure_ascii=False).encode('utf-8')
            self.send_response(200);self.send_header('Content-Type','application/json; charset=utf-8')
            self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        cfg.update(settings());cfg.update(enabled(company));cfg['knowledge_origin']='http://127.0.0.1:'+str(server.server_port)
        arguments=knowledge().arguments(root,cfg)
        env=model_settings.environment(root,cfg);env['FUNCTION_SILICONFLOW_API_KEY']='SYNTHETIC-NOT-A-REAL-KEY'
        def reply(request):
            body=json.loads(request.content);model_calls.append(body)
            encoded=json.dumps(body,ensure_ascii=False)
            assert '核对后更新索引' in encoded and str(company) not in encoded and 'source_hash' not in encoded
            if source_changes:file.write_text(file.read_text(encoding='utf-8')+'\n合成修改，必须重新检索。\n',encoding='utf-8')
            content=json.dumps(dict(answer='合成提示：核对生效原文后办理。',citation_indexes=[0],warnings=[],confidence='high'),ensure_ascii=False)
            return httpx.Response(200,json=dict(choices=[dict(finish_reason='stop',message=dict(role='assistant',content=content))],
                usage=dict(prompt_tokens=5,completion_tokens=5,total_tokens=10)))
        construct=ModelGateway.from_env
        monkeypatch.setattr(ModelGateway,'from_env',classmethod(lambda cls:construct(environ=env,transport=httpx.MockTransport(reply))))
        app=create_app(root/'data',mode='production',password=PASSWORD,
            knowledge_url=arguments[1],knowledge_root=Path(arguments[3]))
        with TestClient(app,base_url='http://127.0.0.1') as client:
            login=client.post('/api/login',json=dict(username='admin',password=PASSWORD));assert login.status_code==200
            client.headers['x-csrf-token']=login.json()['csrf']
            local=client.post('/api/agents/knowledge/search',json=dict(query='制度更新'))
            assert local.status_code==200 and model_calls==[]
            answer=client.post('/api/agents/knowledge/search',json=dict(query='制度更新',allow_cloud=True))
            assert answer.status_code==(409 if source_changes else 200),answer.text
            if not source_changes:
                assert answer.json()['mode']=='source-verified-siliconflow-model-answer'
                assert answer.json()['answer_citations']==[SOURCE+':7']
            else:assert '合成提示：核对生效原文后办理' not in answer.text
            assert app.state.model_gateway.usage_status()['entries']==1
        assert len(model_calls)==1 and len(retrieved)==2
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5);assert not thread.is_alive()
