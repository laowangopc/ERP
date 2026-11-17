"""Recruitment facts are a bounded read, not candidate ranking or an approval."""
from datetime import date
import json, sqlite3
from uuid import uuid4

import pytest

from agents.semantic_intent import allowed_intents, route_deterministic
from tests.test_agent_read_tools import choice
from tests.test_finance_account_agent import snapshot
from tests.test_flows import cmd, key, post
from tests.test_local_workflow_model import active_template, workbench
from tests.test_recruitment import candidate, scheduled, passed, accepted, BASE
from tests.test_recruitment_private_materials import unlock, upload, RAW, NAME

TOOL='people.recruitment_summary'
ALIASES=('招聘进度', '招聘汇总', '招聘情况', '候选人进度', '候选人待办',
         '面试进度', '录用进度', '入职交接进度', '招聘逾期', '招聘跟进')

def projection(app): return app.state.agent_hub.read_tools.recruitment_summary()
def ask(c, question='招聘进度和今天要跟进几人', **changes):
    response=c.post('/api/agents/people/ask', json={'question':question, 'synthetic':True, **changes})
    assert response.status_code==200, response.text
    return response.json()
def private_free(value, *records):
    raw=json.dumps(value, ensure_ascii=False)
    for row in records:
        assert row['id'] not in raw
        for key in ('code', 'name', 'role', 'source_reference', 'approval_reference', 'acceptance_reference'):
            secret=row['data'].get(key)
            if secret: assert secret not in raw
    assert NAME not in raw and RAW.decode() not in raw
    for field in ('candidate_id', 'employee_id', 'history', 'content_base64', 'filename',
                  'sha256', 'originals', 'source_reference', 'approval_reference', 'acceptance_reference'):
        assert json.dumps(field)+':' not in raw

def mixed(c):
    rows=[candidate(c), candidate(c, review_due='2026-09-14'), candidate(c, review_due='2026-09-20')]
    rows += [scheduled(c, candidate(c)), passed(c, scheduled(c, candidate(c))),
             accepted(c, passed(c, scheduled(c, candidate(c))))]
    row=accepted(c, passed(c, scheduled(c, candidate(c))))
    rows.append(post(c, BASE+'/'+row['id']+'/handoff', cmd(row, employee_code='TEST-'+key()[:8],
        start='2026-09-15', probation_end='2026-10-15', note='测试本人核对招聘交接', confirmed=True)))
    row=candidate(c)
    rows.append(post(c, BASE+'/'+row['id']+'/close', cmd(row, reason='测试申请已由本人结束', confirmed=True)))
    return rows

def test_owner_answer_scoped_tool_and_worklist_share_current_counts(client, setup):
    rows=mixed(client); before=snapshot(setup[1]); answer=ask(client)
    assert answer['tool_call']['name']==TOOL
    token=client.post('/api/tools/token/people').json()['token']
    result=client.post('/api/people/tools/run', json={'name':TOOL}, headers={'Authorization':'Bearer '+token})
    assert result.status_code==200, result.text
    tool=answer['recruitment_summary']; assert tool==result.json()
    summary=tool['summary']; queue=client.get('/api/people/recruitment-worklist').json()
    assert summary['stages']==queue['stage_counts']=={
        'applied':3, 'interviewing':1, 'offer_pending':1, 'accepted':1, 'handed_off':1, 'closed':1}
    assert summary['due']=={'overdue':2, 'today':2, 'upcoming':2}
    assert summary['registered_candidates']==summary['checked_candidates']==8
    assert summary['pending_candidates']==6 and summary['no_pending_candidates']==2
    assert summary['coverage_complete'] is True and tool['as_of']=='2026-09-14'
    assert answer['mutated'] is False and answer['requires_human_confirmation'] is True
    assert answer['model_summary'] is None and answer['next_steps']
    assert snapshot(setup[1])==before
    private_free(answer, *rows)

def test_empty_is_not_a_claim_that_company_has_no_recruitment(client, setup):
    before=snapshot(setup[1]); result=ask(client)
    assert result['tool_call']['name']==TOOL and '不代表' in result['answer']
    summary=result['recruitment_summary']['summary']
    assert summary['registered_candidates']==summary['pending_candidates']==0
    assert summary['coverage_complete'] is True and snapshot(setup[1])==before

def test_current_stage_and_today_are_reread_not_cached(client, setup, monkeypatch):
    row=candidate(client, review_due='2026-09-14')
    assert projection(setup[1])['summary']['due']['today']==1
    scheduled(client, row)
    assert projection(setup[1])['summary']['stages']['interviewing']==1
    monkeypatch.setattr(setup[1].state.domains['people_admin'], 'today', lambda:date(2026,9,20))
    before=snapshot(setup[1]); result=projection(setup[1])
    assert result['as_of']=='2026-09-20' and result['summary']['due']['overdue']==1
    assert snapshot(setup[1])==before

def test_native_get_is_in_one_readonly_snapshot_without_scan_or_commands(client, setup, monkeypatch):
    rows=mixed(client); service=setup[1].state.domains['people_admin']; native=service.recruitment.get; seen=[]
    def get(identifier, db):
        assert db.execute('PRAGMA query_only').fetchone()[0]==1 and db.in_transaction
        with pytest.raises(sqlite3.OperationalError): db.execute('INSERT INTO identity VALUES(?)', ('no-write',))
        seen.append(identifier); return native(identifier, db)
    def fail(*args, **kwargs): pytest.fail('summary must never mutate, scan reminders or read private files')
    monkeypatch.setattr(service.recruitment, 'get', get)
    monkeypatch.setattr(service.recruitment, 'checks', fail)
    monkeypatch.setattr(service.people, 'command', fail)
    monkeypatch.setattr(type(setup[1].state.reminders.domains['people']), 'scan', fail)
    before=snapshot(setup[1]); result=projection(setup[1])
    assert set(seen)=={row['id'] for row in rows} and snapshot(setup[1])==before
    private_free(result, *rows)

def test_private_materials_and_other_malformed_kinds_are_not_opened(client, setup):
    row=candidate(client); unlock(client, row); material=upload(client, row).json()
    service=setup[1].state.domains['people_admin']
    with service.people.connect() as db:
        db.execute('INSERT INTO records(id,kind,version,data) VALUES(?,?,?,?)',
            (str(uuid4()), 'employee_private_material', 1, 'PRIVATE-UNREADABLE-NOT-RECRUITMENT'))
    def raw_snapshot():
        with sqlite3.connect(service.people.path.as_uri()+'?mode=ro',uri=True) as db:
            return [db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall()
                    for table in ('identity','records','events','commands')]
    before=raw_snapshot()
    tool=projection(setup[1]); assert tool['summary']['registered_candidates']==1
    private_free(tool, row); assert material['id'] not in json.dumps(tool)
    assert 'PRIVATE-UNREADABLE' not in json.dumps(tool)
    assert raw_snapshot()==before

@pytest.mark.parametrize('fault', ['no-recruitment', 'wrong-domain', 'wrong-identity', 'missing-db'])
def test_unavailable_is_not_empty_and_does_not_create_database(client, setup, monkeypatch, fault):
    service=setup[1].state.domains['people_admin']
    if fault=='no-recruitment': monkeypatch.setattr(service, 'recruitment', None)
    elif fault=='wrong-domain': monkeypatch.setattr(service.people, 'domain', 'admin')
    elif fault=='missing-db': monkeypatch.setattr(service.people, 'path', service.people.root/'not-created.sqlite3')
    else:
        with service.people.connect() as db: db.execute('UPDATE identity SET domain=?', ('admin',))
    result=projection(setup[1]); assert result['available'] is False and result['summary'] is None
    assert result['items']==[] and '不代表' in result['message']
    assert not (service.people.root/'not-created.sqlite3').exists()

@pytest.mark.parametrize('bad', ['PRIVATE_BAD_JSON', '[]', '{"status":"private-unknown"}',
    '{"status":"applied","review_due":"2026-9-14"}',
    '{"status":"interviewing","interview_on":"bad-date"}',
    '{"status":"accepted","handoff_due":17}'])
def test_unreadable_candidates_are_reported_not_silently_complete(client, setup, bad):
    good=candidate(client); damaged=candidate(client); store=setup[1].state.domains['people_admin'].people
    with store.connect() as db: db.execute('UPDATE records SET data=? WHERE id=?', (bad, damaged['id']))
    result=projection(setup[1]); summary=result['summary']
    assert (summary['registered_candidates'], summary['checked_candidates'], summary['unreadable_candidates'])==(2,1,1)
    assert summary['coverage_complete'] is False and '不能据此判断全部完成' in ask(client)['answer']
    assert 'PRIVATE_BAD_JSON' not in json.dumps(result) and 'private-unknown' not in json.dumps(result)
    private_free(result, good, damaged)

def test_global_candidate_budget_keeps_omissions_visible(client, setup, monkeypatch):
    import core.recruitment_summary as module
    monkeypatch.setattr(module, 'MAX_CANDIDATES', 1)
    rows=[candidate(client), candidate(client)]
    before=snapshot(setup[1]); result=projection(setup[1]); s=result['summary']
    assert (s['registered_candidates'], s['checked_candidates'], s['omitted_candidates'])==(2,1,1)
    assert s['coverage_complete'] is False and sum(s['stages'].values())==1
    assert snapshot(setup[1])==before and '未核对' in ask(client)['answer']
    private_free(result, *rows)

@pytest.mark.parametrize('question', ALIASES)
def test_progress_aliases_use_current_native_facts_without_model_calls(tmp_path, question):
    calls=[]; c, app=workbench(tmp_path, lambda r:calls.append(r) or choice(TOOL))
    row=candidate(c); before=snapshot(app); answer=ask(c, question)
    assert answer['tool_call']['name']==TOOL and answer['mode']=='deterministic-local' and not calls
    assert route_deterministic('people', question)['intent']==TOOL
    assert snapshot(app)==before; private_free(answer, row)

def test_whitespace_normalisation_and_new_recruitment_are_distinct():
    assert route_deterministic('people', '招 聘 进 度')['intent']==TOOL
    result=route_deterministic('people', '我要登记招聘申请')
    assert result['intent']=='people.workflow.start' and result['needs_clarification'] is True

def test_optional_model_only_selects_name_never_receives_or_rewrites_candidate_facts(tmp_path):
    calls=[]; c, app=workbench(tmp_path, lambda r:calls.append(json.loads(r.content)) or choice(TOOL))
    row=candidate(c, name='测试不得发送到模型的候选人'); unlock(c, row); upload(c, row)
    before=snapshot(app); answer=ask(c, '看看人才办理走到哪里了')
    assert answer['tool_call']['name']==TOOL and answer['mode']=='local-model-read-tool'
    assert len(calls)==1 and answer['model_summary'] is None
    context=json.loads(calls[0]['messages'][1]['content'])
    assert set(context)=={'domain','question','has_selected_case','allowed_tools'} and TOOL in context['allowed_tools']
    private_free(calls, row); assert 'registered_candidates' not in json.dumps(calls)
    assert answer['recruitment_summary']['summary']['registered_candidates']==1 and snapshot(app)==before

@pytest.mark.parametrize('domain', ['finance','legal','admin'])
def test_other_domains_cannot_route_or_call_people_summary(client, domain):
    assert TOOL not in allowed_intents(domain) and route_deterministic(domain, '招聘进度')['intent']!=TOOL
    token=client.post('/api/tools/token/'+domain).json()['token']
    for target in ('people',domain):
        assert client.post('/api/'+target+'/tools/run', json={'name':TOOL},
            headers={'Authorization':'Bearer '+token}).status_code==403

def test_selected_case_remains_selected_instead_of_global_recruitment_query(tmp_path):
    calls=[]; c, app=workbench(tmp_path, lambda r:calls.append(json.loads(r.content)) or choice(TOOL))
    template=active_template(c, 'people')
    selected=post(c, '/api/workflows/people/cases', {'key':key(), 'template_id':template['id'],
        'title':'测试已选人力办理记录', 'materials':{}, 'synthetic':True})
    answer=ask(c, '招聘进度', case_id=selected['id'])
    assert answer['tool_call']['name']=='people.workflow_status' and 'recruitment_summary' not in answer
    assert TOOL not in allowed_intents('people', has_case=True)
    for call in calls:
        payload=json.loads(call['messages'][1]['content'])
        if 'allowed_tools' in payload: assert TOOL not in payload['allowed_tools']

def test_selected_native_candidate_is_not_replaced_with_global_counts(client, setup):
    one, two=candidate(client), candidate(client)
    before=snapshot(setup[1]); answer=ask(client, record_id=one['id'])
    assert answer['tool_call']['name']=='people.review_checks' and 'recruitment_summary' not in answer
    assert all(item['id']==one['id'] for item in answer['evidence']) and snapshot(setup[1])==before

@pytest.mark.parametrize('arguments,query', [({'candidate_id':str(uuid4())},''),
    ({},'?candidate_id=private'), ({},'?limit=1')])
def test_tool_cannot_receive_model_arguments_or_extra_query(client, arguments, query):
    token=client.post('/api/tools/token/people').json()['token']
    assert client.post('/api/people/tools/run'+query, json={'name':TOOL,'arguments':arguments},
        headers={'Authorization':'Bearer '+token}).status_code==403

def test_cookie_only_csrf_and_logout_guards(client):
    assert client.post('/api/people/tools/run', json={'name':TOOL}).status_code==403
    csrf=client.headers.pop('x-csrf-token')
    assert client.post('/api/agents/people/ask', json={'question':'招聘进度','synthetic':True}).status_code==403
    client.headers['x-csrf-token']=csrf; token=client.post('/api/tools/token/people').json()['token']
    assert client.post('/api/logout').status_code==200
    assert client.post('/api/people/tools/run', json={'name':TOOL},headers={'Authorization':'Bearer '+token}).status_code==403

def test_tool_rechecks_revocation_after_projection(client, setup, monkeypatch):
    token=client.post('/api/tools/token/people').json()['token']; auth=setup[1].state.auth
    native=setup[1].state.agent_hub.read_tools.recruitment_summary
    def revoked():
        result=native(); auth.sessions.clear(); return result
    monkeypatch.setattr(setup[1].state.agent_hub.read_tools,'recruitment_summary',revoked)
    result=client.post('/api/people/tools/run',json={'name':TOOL},headers={'Authorization':'Bearer '+token})
    assert result.status_code==403 and 'registered_candidates' not in result.text

def test_owner_query_rechecks_logout_after_projection(client, setup, monkeypatch):
    auth=setup[1].state.auth; native=setup[1].state.agent_hub.read_tools.recruitment_summary
    def revoked():
        result=native(); auth.sessions.clear(); return result
    monkeypatch.setattr(setup[1].state.agent_hub.read_tools,'recruitment_summary',revoked)
    response=client.post('/api/agents/people/ask',json={'question':'招聘进度','synthetic':True})
    assert response.status_code==401 and 'registered_candidates' not in response.text
