"""Native purchase progress, query-only sources and bounded agent routing."""
from datetime import date
import json
import sqlite3
from types import SimpleNamespace

import pytest

from agents.semantic_intent import route_deterministic
from tests.test_purchases import plan, operation
from tests.test_cashbook import received, proof
from tests.test_purchase_amendments import archived, refresh
from tests.test_purchase_followup import business
from tests.test_flows import request


QUESTION = '采购进度和下一步是什么？'


def ask(client, question=QUESTION):
    response = client.post('/api/agents/admin/ask', json={'question': question, 'synthetic': True})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['tool_call']['name'] == 'admin.purchase_summary', result
    assert result['agent'] == 'admin' and result['mutated'] is False
    return result


def summary(client):
    return ask(client)['purchase_summary']['summary']


def test_empty_summary_is_explicitly_registered_records_not_company_completion(client):
    result = ask(client)
    tool = result['purchase_summary']
    assert tool['available'] and tool['summary']['registered_purchases'] == 0
    assert tool['summary']['coverage_complete'] is True
    assert tool['items'] == [] and result['evidence'] == []
    assert '尚未登记' in result['answer'] and '全部完成' not in result['answer']
    assert result['model_used'] is False and result['model'] is None


def test_native_next_stage_and_legacy_are_distinct_without_writes(client, setup):
    native = plan(client)
    legacy = request(client, 'purchase')
    before = business(setup[1])
    result = ask(client)
    s = result['purchase_summary']['summary']
    assert s['registered_purchases'] == s['checked_purchases'] == 2
    assert s['pending_purchases'] == s['legacy_purchases'] == 1
    assert s['completed_purchases'] == s['needs_review_purchases'] == 0
    assert s['stages']['selection'] == 1 and not s['coverage_complete']
    assert {item['id'] for item in result['evidence']} == {native['id'], legacy['id']}
    item = next(row for row in result['evidence'] if row['id'] == native['id'])
    assert item['kind'] == 'purchase' and item['step'] == 'selection'
    assert item['version'] == refresh(client, native)['version']
    assert '报价' in item['message'] and 'purpose' not in json.dumps(result['purchase_summary'])
    assert business(setup[1]) == before
    assert setup[1].state.domains['people_admin'].admin.list('purchase_reminder') == []


def test_completed_cancelled_and_pending_use_current_eight_stage_checks(client):
    closed, _ = archived(client)
    cancelled = operation(client, plan(client), 'cancel')
    pending = received(client)
    tool = ask(client)['purchase_summary']
    s = tool['summary']
    assert s['registered_purchases'] == s['checked_purchases'] == 3
    assert s['completed_purchases'] == s['cancelled_purchases'] == s['pending_purchases'] == 1
    assert s['needs_review_purchases'] == 0 and s['stages']['financial'] == 1
    assert s['coverage_complete']
    states = {item['id']: item['status'] for item in tool['items']}
    assert states == {closed['id']: 'completed', cancelled['id']: 'cancelled', pending['id']: 'pending'}


def test_archived_cash_basis_change_is_not_counted_completed(client, setup):
    purchase, cash = archived(client)
    proof(client, cash)
    before = business(setup[1])
    result = ask(client)
    s = result['purchase_summary']['summary']
    assert s['completed_purchases'] == 0 and s['needs_review_purchases'] == 1
    assert s['coverage_complete'] is False
    assert result['evidence'][0]['step'] == 'financial'
    assert '重核' in result['answer'] or '重新核对' in result['answer']
    assert business(setup[1]) == before


def test_first_plan_month_not_due_or_payment_month(client):
    purchase = plan(client)
    result = ask(client, '2026年9月采购进度')
    tool = result['purchase_summary']
    assert tool['period'] == '2026-09' and tool['summary']['pending_purchases'] == 1
    assert '首次' in tool['scope_note'] and '付款' in tool['scope_note']
    other = ask(client, '2026年8月采购汇总')['purchase_summary']
    assert other['summary']['outside_period_purchases'] == 1
    assert other['summary']['pending_purchases'] == 0 and other['items'] == []
    assert refresh(client, purchase)['data']['procurement']['approval'] is None


@pytest.mark.parametrize('question', ['本月和上月采购进度', '2026年13月采购情况', '近三个月采购汇总'])
def test_unsupported_month_is_clarified_without_reading(client, setup, monkeypatch, question):
    tools = setup[1].state.agent_hub.read_tools
    monkeypatch.setattr(tools, 'purchase_summary', lambda *a, **k: pytest.fail('ambiguous scope read'))
    response = ask(client, question)
    assert response['needs_clarification'] and response['evidence'] == []
    assert response['purchase_summary'] is None


@pytest.mark.parametrize('domain', ['finance', 'people', 'legal'])
def test_other_roles_do_not_gain_procurement_summary(domain):
    result = route_deterministic(domain, '查询采购进度')
    assert 'admin.purchase_summary' not in result['allowed_intents']
    assert result['intent'] != 'admin.purchase_summary'


@pytest.mark.parametrize('question', [QUESTION, '查询采购情况', '哪些采购未结清', '采购汇总', '本月采购进度'])
def test_purchase_questions_are_read_intents(question):
    result = route_deterministic('admin', question)
    assert result['intent'] == 'admin.purchase_summary' and not result['needs_clarification']
    assert result['mutated'] is False


@pytest.mark.parametrize('question', ['我要采购一台电脑', '申请采购办公耗材', '帮我新建采购申请'])
def test_real_purchase_requests_remain_workflow_requests(question):
    result = route_deterministic('admin', question)
    assert result['intent'] == 'admin.workflow.start' and result['request_kind'] == 'workflow'


def test_compound_query_is_not_silently_reduced_to_one_tool():
    result = route_deterministic('admin', '查询采购进度和周期任务')
    assert result['needs_clarification']
    assert set(result['candidate_intents']) == {'admin.purchase_summary', 'admin.recurring_summary'}


def test_selected_case_keeps_case_guidance_boundary():
    result = route_deterministic('admin', '采购进度', has_case=True)
    assert 'admin.purchase_summary' not in result['allowed_intents']


def test_omitted_purchases_are_not_false_complete(client, monkeypatch):
    from core import purchase_summary as module
    plan(client)
    plan(client)
    monkeypatch.setattr(module, 'MAX_PURCHASES', 1)
    s = summary(client)
    assert s['registered_purchases'] == 2 and s['checked_purchases'] == s['omitted_purchases'] == 1
    assert not s['coverage_complete']


@pytest.mark.parametrize('source', ['finance', 'legal'])
def test_missing_sources_are_not_recreated(client, setup, source):
    plan(client)
    app = setup[1]
    store = app.state.cashbook.store if source == 'finance' else app.state.agent_hub.legal.store
    path = store.path
    moved = path.with_name('fixture-unavailable-'+path.name)
    assert path.is_file() and not moved.exists()
    path.rename(moved)
    try:
        tool = ask(client)['purchase_summary']
        assert tool['available'] is False and tool['summary'] is None
        assert not path.exists()
    finally:
        assert not path.exists() and moved.is_file()
        moved.rename(path)


def test_database_reads_use_no_store_connect_or_writes(client, setup, monkeypatch):
    archived(client)
    app = setup[1]
    stores = (app.state.domains['people_admin'].admin, app.state.cashbook.store, app.state.agent_hub.legal.store)
    before = business(app)
    with monkeypatch.context() as scoped:
        for store in stores:
            scoped.setattr(store, 'connect', lambda *a, **k: pytest.fail('writer connection opened'))
        result = ask(client)
        assert result['purchase_summary']['summary']['completed_purchases'] == 1
    assert business(app) == before


@pytest.mark.parametrize('kind', ['identity', 'json', 'size'])
def test_corrupt_or_oversized_source_is_unknown_not_empty(client, setup, monkeypatch, kind):
    from core import purchase_summary as module
    purchase = plan(client)
    path = setup[1].state.domains['people_admin'].admin.path
    if kind == 'size':
        monkeypatch.setattr(module, 'MAX_SOURCE_BYTES', 1)
    else:
        with sqlite3.connect(path) as db:
            if kind == 'identity':
                db.execute("UPDATE identity SET domain='finance'")
            else:
                db.execute('UPDATE records SET data=? WHERE id=?', ('{"status":"archived","status":"requested"}', purchase['id']))
    tool = ask(client)['purchase_summary']
    assert tool['available'] is False and tool['summary'] is None


def test_token_tool_scope_arguments_and_query_are_restricted(client):
    admin = client.post('/api/tools/token/admin').json()['token']
    headers = {'Authorization': 'Bearer '+admin}
    body = {'name': 'admin.purchase_summary'}
    result = client.post('/api/admin/tools/run', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['tool'] == body['name']
    assert client.post('/api/admin/tools/run?period=2026-09', headers=headers, json=body).status_code == 403
    assert client.post('/api/admin/tools/run', headers=headers, json={**body, 'arguments': {'limit': 1}}).status_code == 403
    other = client.post('/api/tools/token/people').json()['token']
    assert client.post('/api/admin/tools/run', headers={'Authorization': 'Bearer '+other}, json=body).status_code == 403
    assert client.post('/api/people/tools/run', headers={'Authorization': 'Bearer '+other}, json=body).status_code == 403


def test_single_record_selection_is_not_silently_ignored(client, setup, monkeypatch):
    purchase=plan(client)
    other=plan(client)
    monkeypatch.setattr(setup[1].state.agent_hub.read_tools,'purchase_summary',
        lambda *a,**k:pytest.fail('selected record was widened to all purchases'))
    result=client.post('/api/agents/admin/ask',json={'question':'采购进度','record_id':purchase['id'],'synthetic':True})
    assert result.status_code==200
    assert result.json()['tool_call']['name']=='admin.review_checks'
    assert {row['id'] for row in result.json()['evidence']}=={purchase['id']}
    assert other['id'] not in {row['id'] for row in result.json()['evidence']}


def test_model_selected_month_clarification_keeps_actual_model_provenance():
    from agents.hub import AgentHub
    hub=SimpleNamespace(people=SimpleNamespace(today=lambda:date(2026,9,14)),
        local_model=SimpleNamespace(model_id='synthetic-planner'),
        _model_mode=lambda value:value,_model_boundary=lambda value:value)
    result=AgentHub._purchase_reply(hub,'近三个月采购进度',model_selected=True)
    assert result['needs_clarification'] and result['model_used']
    assert result['model']=='synthetic-planner' and '仅问题和工具白名单' in result['data_boundary']
    assert result['purchase_summary'] is None and result['evidence']==[]


@pytest.mark.parametrize('has_case',[False,True])
def test_model_can_only_select_the_tool_without_parameters_or_a_bound_case(has_case):
    import httpx
    from agents.local_workflow_model import LocalWorkflowModel, AdvisorUnavailable
    from tests.test_agent_read_tools import choice
    sent=[]
    def reply(request):
        sent.append(json.loads(request.content))
        return choice('admin.purchase_summary')
    model=LocalWorkflowModel('http://127.0.0.1:11434','synthetic-purchase-planner',transport=httpx.MockTransport(reply))
    if has_case:
        with pytest.raises(AdvisorUnavailable):
            model.plan_read_tool('admin','办公订单分别卡在哪个环节',has_case=True)
        result=None
    else:
        result=model.plan_read_tool('admin','办公订单分别卡在哪个环节',has_case=False)
    message=json.loads(sent[0]['messages'][1]['content'])
    assert ('admin.purchase_summary' in message['allowed_tools']) is not has_case
    assert set(message)=={'domain','question','has_selected_case','allowed_tools'}
    if has_case:assert result is None
    else:assert result['tool']=='admin.purchase_summary' and result['focus'] is None


def test_first_plan_date_comes_from_matching_native_history_not_version_fields():
    from core.purchase_summary import _first_plan_day
    data={'plans':[{'revision':1,'actor':'admin','evidence_ids':['proof']}],
        'history':[{'action':'plan','actor':'admin','evidence_ids':['proof'],'occurred_on':'2026-09-14'}]}
    assert _first_plan_day(data,date(2026,9,14))=='2026-09-14'
    data['history'][0]['occurred_on']='2027-01-01'
    with pytest.raises(ValueError):_first_plan_day(data,date(2026,9,14))
