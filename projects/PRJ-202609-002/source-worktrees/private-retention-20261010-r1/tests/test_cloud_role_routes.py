"""Actual first-party HTTP handlers with synthetic-only MockTransport data."""
from datetime import date
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from app import create_app
from core.mode import data_root
from production.model_gateway import ModelGateway, ProviderConfig
from production.usage_ledger import UsageBudget, UsageLedger
from tests.conftest import PASSWORD
from tests.test_cloud_chat import envelope, SECRET
from tests.test_local_workflow_model import active_template
from tests.test_legal_fact_candidates import TEXT, FACTS, contract, query


def bench(tmp_path, answer, *, domains=('finance','legal','people','admin'), mode='synthetic-only'):
    root = tmp_path/'run'
    if mode == 'production':
        data_root(root, mode, initialize=True)
    else:
        root.mkdir(); (root/'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    seen = []
    def respond(request):
        seen.append(request)
        content = answer(request) if callable(answer) else answer
        return httpx.Response(200, json=envelope(json.dumps(content, ensure_ascii=False)))
    ledger = UsageLedger(tmp_path/'usage.jsonl')
    service = ModelGateway(ProviderConfig(provider='siliconflow', api_key=SECRET, cloud_domains=domains),
        transport=httpx.MockTransport(respond), usage_ledger=ledger,
        usage_budget=UsageBudget(ledger, max_calls=20, max_total_tokens=1_000_000))
    app = create_app(root, password=PASSWORD, mode=mode, today=lambda:date(2026,10,16), model_gateway=service)
    client = TestClient(app, base_url='http://127.0.0.1')
    login = client.post('/api/login', json={'username':'admin','password':PASSWORD})
    client.headers['x-csrf-token'] = login.json()['csrf']
    return client, app, seen, ledger


@pytest.mark.parametrize('domain', ['finance','legal','people','admin'])
def test_actual_workflow_advice_uses_cloud_only_with_request_consent(tmp_path, domain):
    chosen = []
    client, app, seen, ledger = bench(tmp_path, lambda _: {
        'template_id':chosen[0], 'confidence':'high', 'needs_clarification':False})
    template = active_template(client, domain); chosen.append(template['id'])
    payload = {'question':'请匹配合成测试事项', 'synthetic':True}
    refused = client.post(f'/api/agents/{domain}/workflow-suggestion', json=payload)
    assert refused.status_code == 503 and not seen
    result = client.post(f'/api/agents/{domain}/workflow-suggestion', json={**payload,'allow_cloud':True})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body['match']['template_id'] == chosen[0] and body['mode'] == 'siliconflow-model-template-advice'
    assert body['mutated'] is body['proposed'] is False and body['requires_human_confirmation'] is True
    assert '硅基流动' in body['data_boundary']
    assert client.get(f'/api/workflows/{domain}/cases').json() == []
    assert client.get('/api/agent-runs/proposals').json() == []
    assert len(seen) == 1 and ledger.usage_summary()['entries'] == 1


@pytest.mark.parametrize('mode', ['synthetic-only','production'])
def test_contract_cloud_candidates_are_anchored_and_never_saved(tmp_path, mode):
    client, app, seen, ledger = bench(tmp_path, {'candidates':FACTS}, mode=mode)
    row = contract(client, mode=mode, document=True)
    before = app.state.domains['legal'].store.export()
    assert query(client, row).status_code == 503 and not seen
    result = query(client, row, allow_cloud=True)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body['mutated'] is False and body['requires_human_confirmation'] is True
    assert [item['value'] for item in body['candidates']] == ['办公服务协议','测试交付方有限公司','12600.00','2026-11-30','交付办公材料']
    assert all(TEXT[item['start']:item['end']] == item['quote'] for item in body['candidates'])
    assert all(item['method'] == 'siliconflow-model-source-validated' for item in body['candidates'])
    assert '硅基流动' in body['data_boundary'] and app.state.domains['legal'].store.export() == before
    assert len(seen) == 1 and ledger.usage_summary()['entries'] == 1
    sent = json.loads(seen[0].content)
    assert row['id'] not in json.dumps(sent) and 'content_base64' not in json.dumps(sent)


def test_runtime_status_discloses_scope_without_secrets_and_default_stays_local(tmp_path):
    client, app, seen, ledger = bench(tmp_path, {})
    status = client.get('/api/agents/workflow-suggestion/status').json()
    runtime = client.get('/api/runtime').json()
    assert status['provider'] == 'siliconflow' and status['requires_request_consent'] is True
    assert status['allowed_cloud_domains'] == ['finance','legal','people','admin']
    assert runtime['cloud_domains'] == status['allowed_cloud_domains']
    assert runtime['legal_people_admin_processing'] == 'explicit-domain-and-request-consent'
    assert SECRET not in json.dumps(status) + json.dumps(runtime) and not seen


@pytest.mark.parametrize('domain', ['legal','people','admin'])
def test_nonfinance_scope_is_not_inferred_from_consent_in_http_body(tmp_path, domain):
    client, app, seen, ledger = bench(tmp_path, {}, domains=('finance',))
    active_template(client, domain)
    response = client.post(f'/api/agents/{domain}/workflow-suggestion', json={
        'question':'合成测试匹配流程', 'synthetic':True, 'allow_cloud':True})
    assert response.status_code == 503 and not seen and ledger.usage_summary()['entries'] == 0


def test_cloud_contract_hallucinated_quote_is_rejected_and_accounted(tmp_path):
    client, app, seen, ledger = bench(tmp_path, {'candidates':[{'field':'title','quote':'编造的名称','line':2}]})
    row = contract(client)
    before = app.state.domains['legal'].store.export()
    result = query(client, row, allow_cloud=True)
    assert result.status_code == 503 and app.state.domains['legal'].store.export() == before
    assert len(seen) == 1 and ledger.usage_summary()['total_tokens'] == 40


def test_cloud_consent_cannot_be_coerced_and_auth_still_precedes_send(tmp_path):
    client, app, seen, ledger = bench(tmp_path, {})
    template = active_template(client, 'admin')
    payload = {'question':'合成测试匹配流程','synthetic':True,'allow_cloud':'true'}
    assert client.post('/api/agents/admin/workflow-suggestion', json=payload).status_code == 422
    client.headers.pop('x-csrf-token')
    assert client.post('/api/agents/admin/workflow-suggestion', json={**payload,'allow_cloud':True}).status_code in (401,403)
    assert not seen


@pytest.mark.parametrize('domain', ['finance','legal','people','admin'])
def test_read_question_uses_scoped_cloud_plan_and_validated_answer(tmp_path, domain):
    def reply(request):
        message = json.loads(request.content)['messages'][1]['content']
        if 'read_only_context' not in message:
            return {'tool':domain+'.review_checks','focus':None,'confidence':'high'}
        assert 'case_id' not in message and 'record_id' not in message and 'content_base64' not in message
        return {'answer':'请先核对当前事项。','next_steps':['对照已有资料核对'],
                'warnings':['仍需本人确认'],'confidence':'high','evidence_indexes':[]}
    client, app, seen, ledger = bench(tmp_path, reply)
    payload = {'question':'帮我查看目前需要留意的事项','synthetic':True}
    local = client.post(f'/api/agents/{domain}/ask', json=payload)
    assert local.status_code == 200 and not seen
    result = client.post(f'/api/agents/{domain}/ask', json={**payload,'allow_cloud':True})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body['mode'] == 'siliconflow-model-read-answer' and body['answer'] == '请先核对当前事项。'
    assert body['mutated'] is False and body['requires_human_confirmation'] is True
    assert '硅基流动' in body['data_boundary'] and len(seen) == 2
    assert ledger.usage_summary()['entries'] == 2 and client.get('/api/agent-runs/proposals').json() == []


@pytest.mark.parametrize('domain', ['finance','legal','people','admin'])
def test_cloud_intent_remains_in_role_whitelist(tmp_path, domain):
    client, app, seen, ledger = bench(tmp_path, {
        'intent':domain+'.review_checks', 'confidence':'high','needs_clarification':False})
    response = client.post(f'/api/agents/{domain}/intent', json={
        'question':'帮我看一下', 'synthetic':True, 'allow_cloud':True})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['intent'] == domain+'.review_checks' and body['mode'] == 'siliconflow-model-intent-router'
    assert body['mutated'] is False and len(seen) == 1 and '硅基流动' in body['data_boundary']
