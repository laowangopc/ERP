"""Selected-case history advice cites saved evidence, not today's native facts."""
from contextlib import closing
from copy import deepcopy
from uuid import uuid4

import pytest

from core.store import encoded
from tests.test_agent_workflow_guide import ask
from tests.test_agent_conversations import start as conversation, turn
from tests.test_harness_case_tools import grant, tool_client, tool_post
from tests.test_people_lifecycle_sop import BASE, STEPS, do, native, start
from tests.test_lifecycle_retention import history
from tests.test_workflows import action, case, command, complete, definition, post, template
from tests.test_flows import cmd


def snapshots(app):
    return {**{domain:engine.store.export() for domain,engine in app.state.workflows.items()},
        'native_people':app.state.domains['people_admin'].people.export(),
        'native_legal':app.state.domains['legal'].store.export(),
        'native_finance':app.state.cashbook.store.export()}


def bounded(result):
    text=encoded(result)
    for forbidden in ('content_base64','receipt','snapshot','native_id','employeeCode','signedContract'):
        assert forbidden not in text
    assert result['historical_only'] is True
    assert result['current_native_validated'] is False
    assert result['professional_approval_verified'] is False
    assert result['source_authenticity_verified'] is False
    assert result['mutated'] is False


@pytest.mark.parametrize('kind',('probation','assignment','labor'))
def test_actual_captures_answer_history_without_native_or_workflow_write(client,setup,kind):
    _,selection=native(client,kind)
    flow=start(client,kind,selection)
    for step in STEPS:flow=do(client,flow,step=step)
    flow=do(client,flow,op='close')
    before=snapshots(setup[1]);saved=history(client,flow)
    result=ask(client,flow['id'],'之前核对了哪些资料？',domain='people')
    assert result['focus']=='history' and result['tool_call']['name']=='people.workflow_history'
    assert result['history_summary']['confirmed']==result['history_summary']['retained']==4
    assert result['history_summary']['originals']==(2 if kind=='labor' else 1)
    assert result['history_summary']['missing_retention']==0
    assert {item['id'] for item in result['evidence'] if item['kind']=='workflow_history'}=={row['id'] for row in saved['observations']}
    if kind=='labor':assert '核对续签登记结果' in encoded(result['evidence'])
    bounded(result);assert snapshots(setup[1])==before


@pytest.mark.parametrize('domain',('finance','legal','people','admin'))
def test_four_domains_distinguish_retired_and_current_step_records(client,setup,domain):
    base='/api/workflows/'+domain
    flow=case(client,template(client,base,definition()),base,materials={'amount':'200','arrival':'2026-09-14'})
    flow=complete(client,flow,'review',base)
    flow=action(client,flow,'reopen_step',base,step='review')
    flow=complete(client,flow,'review',base)
    before=snapshots(setup[1])
    result=ask(client,flow['id'],'看看之前的确认记录',domain=domain,focus='history')
    assert result['history_summary']['confirmed']==2
    assert result['history_summary']['previous']==1
    assert result['history_summary']['retained']==0
    assert result['history_summary']['raw_retention_supported'] is False
    assert '原件' in result['answer'] and '不代表' in result['answer']
    assert {item['location'] for item in result['history_items']}=={'current','previous'}
    bounded(result);assert snapshots(setup[1])==before


def test_rebinding_keeps_original_observation_identity_and_marks_previous(client,setup):
    _,first=native(client,'probation');_,second=native(client,'probation')
    flow=do(client,start(client,'probation',first),step='prepare')
    old=history(client,flow)['observations'][0]['id']
    flow=post(client,BASE+'/cases/'+flow['id']+'/binding',
        cmd(flow,subject_id=second,confirmed=True,reason='更正合成办理对象'))
    flow=do(client,flow,step='prepare')
    result=ask(client,flow['id'],'原来那次核对的依据是什么？',domain='people')
    assert result['focus']=='history' and result['history_summary']['previous']==1
    assert result['history_summary']['retained']==2
    assert next(item for item in result['history_items'] if item['id']==old)['location']=='previous'
    bounded(result)


def test_history_survives_current_native_original_corruption(client,setup):
    _,selection=native(client,'probation')
    flow=do(client,start(client,'probation',selection),step='prepare')
    ref=history(client,flow)['originals'][0]
    store=setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        row=store.get(ref['native_id'],db);row['data']['content_base64']='YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(row['data']),row['id']))
    before=snapshots(setup[1])
    result=ask(client,flow['id'],'当时核对了什么原件？',domain='people')
    assert result['history_summary']['retained']==result['history_summary']['originals']==1
    bounded(result);assert snapshots(setup[1])==before


@pytest.mark.parametrize('mutation',('content','capture'))
def test_corrupt_retention_refuses_without_fabricated_history(client,setup,mutation):
    _,selection=native(client,'probation')
    flow=do(client,start(client,'probation',selection),step='prepare')
    saved=history(client,flow);store=setup[1].state.workflows['people'].store
    identifier=saved['originals'][0]['id'] if mutation=='content' else saved['observations'][0]['id']
    with store.connect() as db:
        row=store.get(identifier,db)
        if mutation=='content':row['data']['content_base64']='YnJva2Vu'
        else:row['data']['receipt']['actor']='错误合成人'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(row['data']),identifier))
    before=snapshots(setup[1])
    response=client.post('/api/agents/people/ask',json={'case_id':flow['id'],'question':'当时核对了什么？','focus':'history','synthetic':True})
    assert response.status_code==409,response.text
    assert 'history_items' not in response.text and 'content_base64' not in response.text
    assert snapshots(setup[1])==before


def test_history_explicit_focus_wins_and_no_case_never_reads_unselected_records(client,setup):
    before=snapshots(setup[1])
    result=ask(client,question='查看之前核对的材料',focus='history')
    assert '选择' in result['answer'] and result['evidence']==[]
    assert snapshots(setup[1])==before
    flow=case(client,template(client))
    normal=ask(client,flow['id'],'当时核对了什么？',focus='progress')
    assert normal['focus']=='progress' and 'history_summary' not in normal
    assert ask(client,flow['id'],'历史记录',domain='legal',status=404)['detail']
    assert ask(client,str(uuid4()),'历史记录',status=404)['detail']


def test_history_never_sends_to_configured_advice_model(client,setup,monkeypatch):
    _,selection=native(client,'probation');flow=do(client,start(client,'probation',selection),step='prepare')
    class NoModel:
        model_id='never-call-history-model'
        def __getattr__(self,name):raise AssertionError('History invoked model: '+name)
    monkeypatch.setattr(setup[1].state.agent_hub,'local_model',NoModel())
    result=ask(client,flow['id'],'之前核对的原件是什么？',domain='people')
    assert result['model'] is None and result['model_used'] is False
    bounded(result)


def test_history_conversation_followup_is_persistent_and_rechecks_case_change(client,setup):
    _,selection=native(client,'probation');flow=do(client,start(client,'probation',selection),step='prepare')
    session=conversation(client,flow['id'],domain='people')
    before=snapshots(setup[1])
    first=turn(client,session,'当时核对过哪些资料？',domain='people')
    assert first['data']['turns'][-1]['focus']=='history'
    assert first['data']['turns'][-1]['history_summary']['retained']==1
    second=turn(client,first,'那现在呢？',domain='people')
    assert second['data']['turns'][-1]['focus']=='history'
    assert snapshots(setup[1])==before
    read=client.get('/api/agents/people/conversations/'+session['id'])
    assert read.status_code==200 and read.json()['data']['turns']==second['data']['turns']
    flow=do(client,flow,op='cancel')
    changed=client.get('/api/agents/people/conversations/'+session['id']).json()
    assert all(item['needs_recheck'] for item in changed['data']['turns'])
    refreshed=turn(client,changed,'之前的确认记录',domain='people',focus='history')
    assert refreshed['data']['turns'][-1]['needs_recheck'] is False
    assert refreshed['data']['turns'][-1]['history_summary']['retained']==1
    assert refreshed['current_plan_available'] is False


def test_late_session_revocation_does_not_return_captured_evidence(client,setup,monkeypatch):
    import core.people_lifecycle_history as retention
    _,selection=native(client,'probation');flow=do(client,start(client,'probation',selection),step='prepare')
    original=retention.read_history
    def revoke(*args,**kwargs):
        result=original(*args,**kwargs);setup[1].state.auth.sessions.clear();return result
    monkeypatch.setattr(retention,'read_history',revoke)
    before=snapshots(setup[1])
    response=client.post('/api/agents/people/ask',json={'case_id':flow['id'],'question':'之前的核对资料','synthetic':True})
    assert response.status_code==401,response.text
    assert 'history_items' not in response.text and 'observations' not in response.text
    assert snapshots(setup[1])==before


def test_harness_history_is_case_granted_minimal_and_read_only(client,setup):
    _,selection=native(client,'probation');flow=do(client,start(client,'probation',selection),step='prepare')
    permission=grant(client,flow,'people');before=snapshots(setup[1])
    with closing(tool_client(setup[1],permission)) as local:
        context=local.get('/api/harness-workflows/people/context').json()
        response=tool_post(local,'people','guidance',{'focus':'history','source_token':context['source_token']})
        assert response['view']=='history' and '1 次' in response['answer']
        assert {item['kind'] for item in response['evidence']}=={'workflow_case','workflow_history'}
        assert 'content_base64' not in encoded(response) and 'history_items' not in response
        assert local.get('/api/workflows/people/cases/'+flow['id']+'/lifecycle-history').status_code==401
        assert tool_post(local,'admin','guidance',{'focus':'history','source_token':context['source_token']},status=403)['detail']
    assert snapshots(setup[1])==before


def test_current_guidance_remains_current_not_historical(client):
    flow=case(client,template(client))
    result=ask(client,flow['id'],'还缺什么材料？')
    assert result['focus']=='missing' and '金额' in result['answer']
    assert 'history_summary' not in result
