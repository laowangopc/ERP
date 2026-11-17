"""Shared query words must not silently discard a coordinated people topic."""
import pytest
from types import SimpleNamespace

from agents.semantic_intent import route_deterministic
from tests.test_finance_account_agent import snapshot
from tests.test_flows import key, post
from tests.test_local_workflow_model import active_template

RECRUIT_TIME={'people.recruitment_summary','people.time_summary'}
PAYROLL_TIME={'people.payroll_summary','people.time_summary'}
RECRUIT_PAYROLL={'people.recruitment_summary','people.payroll_summary'}
COMPOUND=(
    ('查询招聘和请假进度',RECRUIT_TIME),
    ('招聘和请假进度',RECRUIT_TIME),
    ('查看面试与考勤状态',RECRUIT_TIME),
    ('了解录用及加班情况',RECRUIT_TIME),
    ('候选人、请假汇总',RECRUIT_TIME),
    ('请查看一下招聘和考勤情况',RECRUIT_TIME),
    ('工资和请假进度',PAYROLL_TIME),
    ('查询薪酬和考勤情况',PAYROLL_TIME),
    ('查询招聘和工资进度',RECRUIT_PAYROLL),
    ('招聘以及薪酬状态',RECRUIT_PAYROLL),
    ('查询招聘和申请请假',{'people.recruitment_summary','people.workflow.start'}),
    ('查询工资与发起员工入职',{'people.payroll_summary','people.workflow.start'}),
)

@pytest.mark.parametrize('question,expected',COMPOUND)
def test_shared_query_words_require_all_topics(question,expected):
    result=route_deterministic('people',question)
    assert result['intent'] is None and result['needs_clarification'] is True
    assert set(result['candidate_intents'])==expected
    assert {x['intent'] for x in result['clarification_options']}==expected
    assert result['mutated'] is False and result['requires_human_confirmation'] is True

@pytest.mark.parametrize('question,intent',(
    ('查询招聘','people.recruitment_summary'),
    ('查看面试情况','people.recruitment_summary'),
    ('查询工资','people.payroll_summary'),
    ('薪酬状态','people.payroll_summary'),
    ('查询候选人的请假情况','people.time_summary'),
    ('请假与考勤情况','people.time_summary'),
))
def test_one_query_or_qualified_person_does_not_invent_another_topic(question,intent):
    result=route_deterministic('people',question)
    assert result['intent']==intent and not result['needs_clarification']

@pytest.mark.parametrize('question',('发起招聘','我要办理员工入职','准备工资资料','申请请假'))
def test_query_extension_never_turns_a_request_into_a_read(question):
    result=route_deterministic('people',question)
    assert result['intent']=='people.workflow.start' and result['needs_clarification'] is True
    assert result['mutated'] is False

def test_bare_recruitment_is_not_an_implicit_summary():
    result=route_deterministic('people','招聘')
    assert result['intent']=='people.workflow.start' and result['needs_clarification'] is True

@pytest.mark.parametrize('endpoint',('intent','ask'))
@pytest.mark.parametrize('allow_cloud',(False,True))
@pytest.mark.parametrize('question',('查询招聘和请假进度','查询招聘和申请请假'))
def test_shared_query_api_stops_before_any_business_or_model_read(client,setup,monkeypatch,endpoint,allow_cloud,question):
    app=setup[1];before=snapshot(app)
    def forbidden(*args,**kwargs):
        pytest.fail('Choose a topic before reading records or consulting any model')
    for name in ('time_summary','recruitment_summary','checks','attention'):
        monkeypatch.setattr(app.state.agent_hub.read_tools,name,forbidden)
    monkeypatch.setattr(app.state.agent_hub,'local_model',SimpleNamespace(
        plan_read_tool=forbidden,answer_read_tool=forbidden))
    response=client.post('/api/agents/people/'+endpoint,json=dict(question=question,synthetic=True,allow_cloud=allow_cloud))
    assert response.status_code==200,response.text
    result=response.json()
    expected=RECRUIT_TIME if question=='查询招聘和请假进度' else {'people.recruitment_summary','people.workflow.start'}
    assert result['intent'] is None and result['needs_clarification'] is True
    assert set(result['candidate_intents'])==expected
    assert result['mutated'] is False
    if endpoint=='ask':
        assert result['mode']=='clarification-local' and result['tool_call'] is None
        assert result['evidence']==[] and result['model_used'] is False and result['model'] is None
    assert snapshot(app)==before and client.get('/api/agent-runs/proposals').json()==[]

def test_selected_case_is_not_replaced_by_a_global_shared_query(client,setup):
    template=active_template(client,'people')
    case=post(client,'/api/workflows/people/cases',dict(key=key(),template_id=template['id'],
        title='合成已选入职事项',materials={},synthetic=True))
    before=snapshot(setup[1])
    response=client.post('/api/agents/people/ask',json=dict(question='查询招聘和请假进度',synthetic=True,case_id=case['id']))
    assert response.status_code==200,response.text
    result=response.json()
    assert result['tool_call']['name']=='people.workflow_status' and not result.get('recruitment_summary')
    assert snapshot(setup[1])==before
