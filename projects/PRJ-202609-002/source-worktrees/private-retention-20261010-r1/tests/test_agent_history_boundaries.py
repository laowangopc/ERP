"""History must neither invent legacy originals nor commit a revoked chat turn."""
from contextlib import closing
import json
from pathlib import Path

import pytest

from core.store import encoded
from tests.test_agent_workflow_guide import ask
from tests.test_agent_conversations import start as conversation
from tests.test_agent_workflow_history import snapshots
from tests.test_people_lifecycle_sop import do, native, start
from tests.test_harness_case_tools import grant, tool_client
from tests.test_workflows import case, template


def test_history_conversation_rolls_back_if_login_revoked_during_read(client,setup,monkeypatch):
    import core.people_lifecycle_history as retention
    _,selection=native(client,'probation');flow=do(client,start(client,'probation',selection),step='prepare')
    session=conversation(client,flow['id'],domain='people')
    service=setup[1].state.agent_hub._conversations['people']
    before=service.store.export();business_before=snapshots(setup[1])
    read=retention.read_history
    def revoke(*args,**kwargs):
        value=read(*args,**kwargs);setup[1].state.auth.sessions.clear();return value
    monkeypatch.setattr(retention,'read_history',revoke)
    response=client.post('/api/agents/people/conversations/'+session['id']+'/turns',json={
        'question':'之前核对的资料','focus':'history','synthetic':True,
        'version':session['version'],'key':'revoked-history-turn-test'})
    assert response.status_code==401,response.text
    assert service.store.export()==before,'Revoked authorization must not commit the new conversation turn'
    assert snapshots(setup[1])==business_before


def test_harness_revoked_mid_history_read_never_returns_evidence(client,setup,monkeypatch):
    import core.people_lifecycle_history as retention
    _,selection=native(client,'probation');flow=do(client,start(client,'probation',selection),step='prepare')
    permission=grant(client,flow,'people');read=retention.read_history
    def revoke(*args,**kwargs):
        value=read(*args,**kwargs)
        setup[1].state.harness_case_tools.grants[permission['grant_id']]['revoked']=True
        return value
    with closing(tool_client(setup[1],permission)) as local:
        context=local.get('/api/harness-workflows/people/context').json()
        monkeypatch.setattr(retention,'read_history',revoke)
        response=local.post('/api/harness-workflows/people/guidance',json={'focus':'history','source_token':context['source_token']})
        assert response.status_code==401,response.text
        assert 'workflow_history' not in response.text


def test_legacy_history_explicitly_reports_four_missing_captures(client,setup,monkeypatch):
    fixture=json.loads(Path(__file__).with_name('fixtures').joinpath('lifecycle-legacy-probation.json').read_text(encoding='utf-8'))
    assert fixture['mode']=='synthetic-only'
    assert fixture['source_packet']['sha256']=='ec7db18287ced11020c43b4ea597360a6ad0779f3a7db4b6f1db058d261675ef'
    engine=setup[1].state.workflows['people'];flow=fixture['case_record']
    with engine.store.connect() as db:
        assert db.execute('SELECT count(*) FROM records').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM events').fetchone()[0]==0
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(flow['id'],flow['kind'],flow['version'],encoded(flow['data']),None))
        for event in fixture['case_events']:
            db.execute('INSERT INTO events VALUES(?,?,?,?,?,?,?)',tuple(event[key] for key in ('seq','object_id','action','version','at','previous','digest')))
    def no_today(*args,**kwargs):raise AssertionError('History invoked current native source')
    monkeypatch.setattr(engine.business,'inspect_case',no_today)
    monkeypatch.setattr(engine.business,'original',no_today)
    before=snapshots(setup[1])
    result=ask(client,flow['id'],'之前核对的原件是否留存？',domain='people',focus='history')
    assert result['history_summary']['confirmed']==result['history_summary']['missing_retention']==4
    assert result['history_summary']['retained']==result['history_summary']['originals']==0
    assert '不能用今天的原件补填' in result['answer']
    assert snapshots(setup[1])==before


@pytest.mark.parametrize('domain',('finance','legal','people','admin'))
def test_wrong_workflow_identity_refuses_history_in_each_domain(client,setup,domain):
    flow=case(client,template(client,'/api/workflows/'+domain),'/api/workflows/'+domain)
    store=setup[1].state.workflows[domain].store
    with store.connect() as db:db.execute("UPDATE identity SET domain='unrelated:workflow'")
    before=store.export()
    assert ask(client,flow['id'],'之前的办理记录',domain=domain,focus='history',status=409)['detail']
    assert store.export()==before
