"""Real production API diagnostics must describe the configured scope, not certify release."""
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.mode import data_root
from production.model_gateway import ModelGateway,ProviderConfig
from production.monitoring import RuntimeMonitoring
from tests.conftest import PASSWORD

@pytest.mark.parametrize('provider,domains,local,allowed',[
    ('siliconflow',('finance','legal','people','admin'),[],['finance','legal','people','admin']),
    ('siliconflow',('legal',),['people','admin'],['legal']),
    ('siliconflow',('people',),['legal','admin'],['people']),
    ('siliconflow',('admin',),['legal','people'],['admin']),
    ('siliconflow',('finance',),['legal','people','admin'],['finance']),
    ('disabled',('finance','legal','people','admin'),['legal','people','admin'],[]),
],ids=['all-four','legal-only','people-only','admin-only','finance-only','disabled-not-permission'])
def test_readiness_scope_matches_gateway_but_keeps_acceptance_pending(tmp_path,provider,domains,local,allowed):
    root=data_root(tmp_path/'data','production',initialize=True)
    seen=[]
    def forbidden(request):seen.append(request);raise AssertionError('Readiness must never call a model')
    gateway=ModelGateway(ProviderConfig(provider=provider,api_key='synthetic-not-a-real-key',cloud_domains=domains),
        transport=httpx.MockTransport(forbidden))
    app=create_app(root,mode='production',password=PASSWORD,model_gateway=gateway)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        assert client.post('/api/login',json=dict(username='admin',password=PASSWORD)).status_code==200
        response=client.get('/api/production/readiness');assert response.status_code==200
        state=response.json()
    assert state['ready'] is False and state['acceptance']=='pending-center-host-validation'
    assert state['cloud_request_tested'] is False
    assert state['local_domains']==local
    assert state['allowed_cloud_domains']==allowed
    assert 'synthetic-not-a-real-key' not in json.dumps(state) and str(root) not in json.dumps(state)
    assert seen==[]

@pytest.mark.parametrize('gateway_error',[True,False],ids=['invalid-configuration','missing-controls'])
def test_model_quota_warning_is_not_finance_only(tmp_path,gateway_error):
    gateway=ModelGateway(ProviderConfig(provider='siliconflow',api_key='synthetic-only',cloud_domains=('legal','people','admin')))
    monitor=RuntimeMonitoring(tmp_path,'synthetic-only',model_gateway=gateway,model_gateway_error=gateway_error)
    check=monitor._model_usage()
    text=json.dumps(check,ensure_ascii=False)
    assert '财务请求' not in text and '助手请求' in text


def test_production_login_and_banner_do_not_make_false_local_processing_promises():
    from pathlib import Path
    script=(Path(__file__).absolute().parents[1]/'web/app.js').read_text(encoding='utf-8')
    assert '合同和人员资料仅在中心主机处理' not in script
    assert '合同、人员和行政资料仅在中心主机处理' not in script
    assert '资料按配置和本人授权处理，发送到云端前需确认' in script
    assert '付款、签约和用印仍需你在线下办理' in script
