"""Preview and execution must not disagree or silently drop another query."""
import json
from uuid import uuid4

import httpx
import pytest

from agents.semantic_intent import route_deterministic
from tests.test_finance_account_agent import snapshot
from tests.test_flows import key, post
from tests.test_local_workflow_model import active_template, workbench
from tests.test_recruitment import candidate

ADJUSTMENTS=('有哪些红冲发票？','查看红字发票','作废发票','发票更正',
             '红冲的发票','红字票据','作废的票据','发票的红冲关系','票据红冲','红字/作废发票')
COMPOUND=(
    ('people','查看招聘进度和请假情况',{'people.recruitment_summary','people.time_summary'}),
    ('people','请假情况、候选人待办',{'people.recruitment_summary','people.time_summary'}),
    ('people','周期办理和招聘汇总',{'people.recurring_summary','people.recruitment_summary'}),
    ('finance','账户汇总和发票收件箱',{'finance.account_summary','finance.receipt.search'}),
    ('finance','费用分析与费用趋势',{'finance.spending_analysis','finance.spending_metrics'}),
    ('finance','红冲发票和普通发票',{'finance.receipt.adjustments','finance.receipt.search'}),
    ('finance','发票收件箱以及红字票',{'finance.receipt.adjustments','finance.receipt.search'}),
    ('finance','周期办理及账户登记',{'finance.recurring_summary','finance.account_summary'}),
    ('legal','履约汇总和周期任务',{'legal.obligation_summary','legal.recurring_summary'}),
)
SINGLE=(
    ('finance','发票收件箱','finance.receipt.search'),
    ('finance','账户登记情况和对账进度','finance.account_summary'),
    ('finance','费用趋势和经营指标','finance.spending_metrics'),
    ('finance','预算和现金流情况','finance.spending_analysis'),
    ('people','请假加班年度汇总','people.time_summary'),
    ('people','招聘进度和今天要跟进几人','people.recruitment_summary'),
    ('people','录用进度和面试进度','people.recruitment_summary'),
    ('legal','合同汇总和义务汇总','legal.obligation_summary'),
    ('admin','周期任务和定期办理','admin.recurring_summary'),
)

def query(c, domain, endpoint, question, **selected):
    response=c.post(f'/api/agents/{domain}/{endpoint}',json={
        'question':question,'synthetic':True,**selected})
    assert response.status_code==200,response.text
    return response.json()

@pytest.mark.parametrize('question',ADJUSTMENTS)
def test_specific_invoice_relationship_is_not_plain_receipt_search(question):
    result=route_deterministic('finance',question)
    assert result['intent']=='finance.receipt.adjustments'
    assert result['needs_clarification'] is False and result['mutated'] is False

@pytest.mark.parametrize('domain,question,expected',COMPOUND)
def test_independent_summary_questions_require_a_choice(domain,question,expected):
    result=route_deterministic(domain,question)
    assert result['intent'] is None and result['needs_clarification'] is True
    assert set(result['candidate_intents'])==expected
    assert set(result['candidate_intents'])<=set(result['allowed_intents'])
    assert result['mutated'] is False and result['requires_human_confirmation'] is True
    assert '先选择' in result['message'] and all(option['question'] for option in result['clarification_options'])

@pytest.mark.parametrize('domain,question,expected',SINGLE)
def test_multiple_aliases_for_one_topic_do_not_create_false_ambiguity(domain,question,expected):
    result=route_deterministic(domain,question)
    assert result['intent']==expected and result['needs_clarification'] is False

@pytest.mark.parametrize('domain,question,expected',[
    ('finance','待核有哪些','finance.receipt.search'),
    ('people','有哪些日期重叠以外的重叠问题','people.time_summary'),
])
def test_existing_short_ask_aliases_remain_available_in_shared_routing(domain,question,expected):
    if domain=='people': question='查看重叠情况'
    result=route_deterministic(domain,question)
    assert result['intent']==expected and result['needs_clarification'] is False

def test_preview_and_execution_agree_on_all_specific_invoices(client,setup):
    before=snapshot(setup[1])
    for question in ADJUSTMENTS:
        preview=query(client,'finance','intent',question)
        answer=query(client,'finance','ask',question)
        assert preview['intent']==answer['tool_call']['name']=='finance.receipt.adjustments'
        assert answer['mutated'] is False
    assert snapshot(setup[1])==before

def test_composite_api_asks_before_any_ledger_or_model_read(client,setup,monkeypatch):
    before=snapshot(setup[1]);reads=setup[1].state.agent_hub.read_tools
    def forbidden(*args,**kwargs): pytest.fail('choose one topic before any business read')
    for name in ('checks','attention','receipt_search','receipt_adjustments','spending_metrics',
                 'spending_analysis','time_summary','legal_obligation_summary',
                 'finance_account_summary','recruitment_summary','recurring_summary'):
        monkeypatch.setattr(reads,name,forbidden)
    for domain,question,expected in COMPOUND:
        preview=query(client,domain,'intent',question)
        answer=query(client,domain,'ask',question)
        assert preview['intent'] is None and set(preview['candidate_intents'])==expected
        assert answer['mode']=='clarification-local' and answer['needs_clarification'] is True
        assert set(answer['candidate_intents'])==expected
        assert answer['tool_call'] is None and answer['evidence']==[]
        assert answer['model_used'] is False and answer['model'] is None
        assert answer['mutated'] is False and answer['next_steps']
        assert not any(answer.get(field) for field in ('recruitment_summary','receipt_inbox','account_summary'))
    assert snapshot(setup[1])==before
    assert client.get('/api/agent-runs/proposals').json()==[]

def test_configured_model_must_not_choose_a_known_compound_topic(tmp_path):
    calls=[]
    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({
            'intent':'people.time_summary','tool':'people.time_summary','focus':None,
            'confidence':'high','needs_clarification':False})}}]})
    c,app=workbench(tmp_path,respond);before=snapshot(app)
    for endpoint in ('intent','ask'):
        answer=query(c,'people',endpoint,'招聘进度和请假情况')
        assert answer['needs_clarification'] is True
        assert set(answer['candidate_intents'])=={'people.recruitment_summary','people.time_summary'}
    assert calls==[] and snapshot(app)==before

def test_each_single_topic_preview_matches_the_actual_tool(client,setup):
    before=snapshot(setup[1])
    for domain,question,expected in SINGLE:
        preview=query(client,domain,'intent',question)
        answer=query(client,domain,'ask',question)
        assert preview['intent']==answer['tool_call']['name']==expected
    assert snapshot(setup[1])==before

def test_selected_case_is_not_replaced_by_global_multi_query(client,setup):
    template=active_template(client,'people')
    case=post(client,'/api/workflows/people/cases',{'key':key(),'template_id':template['id'],
        'title':'测试已选办理事项','materials':{},'synthetic':True})
    before=snapshot(setup[1])
    answer=query(client,'people','ask','招聘进度和请假情况',case_id=case['id'])
    assert answer['tool_call']['name']=='people.workflow_status'
    assert answer.get('mode')!='clarification-local' and not answer.get('recruitment_summary')
    assert snapshot(setup[1])==before

def test_selected_candidate_is_not_replaced_by_a_summary_choice(client,setup):
    row=candidate(client);before=snapshot(setup[1])
    answer=query(client,'people','ask','招聘进度和请假情况',record_id=row['id'])
    assert answer['tool_call']['name']=='people.review_checks'
    assert answer.get('mode')!='clarification-local'
    assert all(item['id']==row['id'] for item in answer['evidence']) and snapshot(setup[1])==before

def test_missing_selected_case_and_invalid_dual_selection_still_reject(client):
    question='招聘进度和请假情况'
    assert client.post('/api/agents/people/ask',json={'question':question,'synthetic':True,
        'case_id':str(uuid4())}).status_code==404
    assert client.post('/api/agents/people/ask',json={'question':question,'synthetic':True,
        'case_id':str(uuid4()),'record_id':str(uuid4())}).status_code==422

def test_clarification_does_not_bypass_csrf_or_session_guards(client):
    data={'question':'招聘进度和请假情况','synthetic':True}
    csrf=client.headers.pop('x-csrf-token')
    for endpoint in ('intent','ask'):
        assert client.post('/api/agents/people/'+endpoint,json=data).status_code==403
    client.headers['x-csrf-token']=csrf
    assert client.post('/api/logout').status_code==200
    for endpoint in ('intent','ask'):
        assert client.post('/api/agents/people/'+endpoint,json=data).status_code==401
