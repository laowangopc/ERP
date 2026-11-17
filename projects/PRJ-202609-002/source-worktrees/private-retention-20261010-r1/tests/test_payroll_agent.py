"""H10 payroll progress reuses native checks without disclosing or changing wages."""
from datetime import date
import json
import sqlite3
from uuid import uuid4

import pytest

from agents.semantic_intent import allowed_intents, route_deterministic
from tests.test_agent_read_tools import choice
from tests.test_finance_account_agent import snapshot
from tests.test_flows import active, cmd, key, post
from tests.test_local_workflow_model import active_template, workbench
from tests.test_payroll_preparation import (
    BASE, batch, context, inputs, line, prepared, source_cmd, statement, upload,
)

TOOL = 'people.payroll_summary'
ALIASES = ('工资资料', '薪酬准备', '工资准备进度', '工资结算核对', '薪酬核对进度',
           '工资资料缺什么', '工资资料归档', '工资批次进度')


def projection(app):
    return app.state.agent_hub.read_tools.payroll_summary()


def ask(client, question='工资资料准备进度', **values):
    response = client.post('/api/agents/people/ask', json={
        'question': question, 'synthetic': True, **values})
    assert response.status_code == 200, response.text
    return response.json()


def private_free(value, *records):
    raw = json.dumps(value, ensure_ascii=False)
    for row in records:
        assert row['id'] not in raw
        for field in ('name', 'code', 'note', 'content_base64', 'reference'):
            secret = row['data'].get(field)
            if isinstance(secret, str) and secret:
                assert secret not in raw
    for field in ('employee_id', 'original_id', 'content_base64', 'filename', 'sha256',
                  'originals', 'gross', 'deductions', 'net', 'source_fingerprint', 'history'):
        assert json.dumps(field) + ':' not in raw


def settled(client, person, *, archive=False):
    row, _, _ = prepared(client, person)
    row, ref = upload(client, row, '测试不得外发的结算原件.txt', b'PRIVATE-FICTIONAL-PAYROLL')
    row = statement(client, row, person, ref)
    row = post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row))
    if archive:
        row = post(client, BASE + '/' + row['id'] + '/archive', source_cmd(client, row))
    return row


def test_owner_and_scoped_tool_share_native_stages_and_read_only_counts(client, setup):
    person = active(client)
    rows = [batch(client), prepared(client, person)[0], settled(client, person),
            settled(client, person, archive=True)]
    row = batch(client)
    rows.append(post(client, BASE + '/' + row['id'] + '/cancel', cmd(row, note='测试取消本批', confirmed=True)))
    before = snapshot(setup[1])
    answer = ask(client)
    assert answer['tool_call']['name'] == TOOL and answer['model_summary'] is None
    token = client.post('/api/tools/token/people').json()['token']
    response = client.post('/api/people/tools/run', json={'name': TOOL},
        headers={'Authorization': 'Bearer ' + token})
    assert response.status_code == 200, response.text
    tool = answer['payroll_summary']
    assert tool == response.json()
    s = tool['summary']
    assert s['stages'] == {'draft': 1, 'prepared': 1, 'reconciled': 1, 'archived': 1, 'cancelled': 1}
    assert s['registered_batches'] == s['checked_batches'] == 5
    assert s['pending_batches'] == 3 and s['ready']['archive'] == 1
    assert s['difference_batches'] == 1 and s['coverage_complete'] is True
    assert tool['as_of'] == '2026-09-14'
    assert tool['payment_verified'] is tool['professional_approval_verified'] is False
    assert answer['mutated'] is False and answer['requires_human_confirmation'] is True
    assert snapshot(setup[1]) == before
    private_free(answer, person, *rows)


def test_empty_is_not_payroll_completion_or_proof_of_no_obligation(client, setup):
    before = snapshot(setup[1])
    answer = ask(client)
    assert answer['tool_call']['name'] == TOOL
    assert answer['payroll_summary']['summary']['registered_batches'] == 0
    assert '不代表' in answer['answer'] and '工资已发' in answer['warnings'][0]
    assert snapshot(setup[1]) == before


def test_native_get_and_inspect_use_one_readonly_transaction(client, setup, monkeypatch):
    row, person, _ = prepared(client)
    service = setup[1].state.domains['people_admin']
    seen = []
    for method in ('get', 'inspect'):
        native = getattr(service.payroll, method)
        def checked(*args, _native=native, _method=method):
            db = args[-1]
            assert db.in_transaction and db.execute('PRAGMA query_only').fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                db.execute('INSERT INTO identity VALUES(?)', ('no-write',))
            seen.append(_method)
            return _native(*args)
        monkeypatch.setattr(service.payroll, method, checked)
    def fail(*args, **kwargs):
        pytest.fail('summary cannot mutate or run reminder scans')
    monkeypatch.setattr(service.people, 'command', fail)
    monkeypatch.setattr(service.payroll, 'change', fail)
    monkeypatch.setattr(type(setup[1].state.reminders.domains['people']), 'scan', fail)
    before = snapshot(setup[1])
    result = projection(setup[1])
    assert seen == ['get', 'inspect'] and result['summary']['stages']['prepared'] == 1
    assert snapshot(setup[1]) == before
    private_free(result, row, person)


def test_current_source_change_reopens_warning_without_rewriting_old_stage(client, setup):
    person = active(client)
    row = settled(client, person, archive=True)
    assert projection(setup[1])['summary']['needs_recheck_batches'] == 0
    active(client)
    before = snapshot(setup[1])
    result = projection(setup[1])
    s = result['summary']
    assert s['stages']['archived'] == s['source_changed_batches'] == s['needs_recheck_batches'] == 1
    assert s['pending_batches'] == 1 and s['ready']['archive'] == 0
    assert '重新核对' in ask(client)['answer'] and snapshot(setup[1]) == before
    private_free(result, person, row)


def test_damaged_payroll_original_is_not_an_all_clear(client, setup):
    row, person, ref = prepared(client)
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        db.execute("UPDATE records SET data=json_set(data,'$.content_base64',?) WHERE id=?",
                   ('PRIVATE-DAMAGED-ORIGINAL', ref))
    before = snapshot(setup[1])
    result = projection(setup[1])
    assert result['summary']['problem_batches'] == result['summary']['needs_recheck_batches'] == 1
    assert result['summary']['ready']['reconcile'] == 0
    assert 'PRIVATE-DAMAGED' not in json.dumps(result)
    assert snapshot(setup[1]) == before
    private_free(result, row, person)


@pytest.mark.parametrize('bad', ['PRIVATE_BAD_JSON', '[]', '{"status":"private-unknown"}',
    '{"status":"draft","due":"not-a-date"}'])
def test_unreadable_batch_is_counted_not_silently_omitted(client, setup, bad):
    one, damaged = batch(client), batch(client)
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (bad, damaged['id']))
    result = projection(setup[1])
    s = result['summary']
    assert (s['registered_batches'], s['checked_batches'], s['unreadable_batches']) == (2, 1, 1)
    assert not s['coverage_complete'] and '不能据此判断全部完成' in ask(client)['answer']
    assert 'PRIVATE_BAD' not in json.dumps(result) and 'private-unknown' not in json.dumps(result)
    private_free(result, one, damaged)


@pytest.mark.parametrize('budget', ['batch', 'source'])
def test_work_budget_makes_unchecked_coverage_visible(client, setup, monkeypatch, budget):
    import core.payroll_summary as module
    person = active(client)
    rows = [batch(client), batch(client)]
    if budget == 'batch':
        monkeypatch.setattr(module, 'MAX_BATCHES', 1)
    else:
        monkeypatch.setattr(module, 'MAX_SOURCE_ROWS', 0)
        def fail(*args, **kwargs):
            pytest.fail('over-budget source must not be scanned by native inspection')
        monkeypatch.setattr(setup[1].state.domains['people_admin'].payroll, 'inspect', fail)
    before = snapshot(setup[1])
    result = projection(setup[1])
    s = result['summary']
    assert s['omitted_batches'] == (1 if budget == 'batch' else 2)
    assert s['checked_batches'] + s['unreadable_batches'] + s['omitted_batches'] == s['registered_batches'] == 2
    assert not s['coverage_complete'] and '未核对' in ask(client)['answer']
    assert snapshot(setup[1]) == before
    private_free(result, person, *rows)


@pytest.mark.parametrize('fault', ['no-payroll', 'wrong-domain', 'wrong-identity', 'missing-db'])
def test_unavailable_is_not_empty_and_never_creates_database(client, setup, monkeypatch, fault):
    service = setup[1].state.domains['people_admin']
    if fault == 'no-payroll':
        monkeypatch.setattr(service, 'payroll', None)
    elif fault == 'wrong-domain':
        monkeypatch.setattr(service.people, 'domain', 'admin')
    elif fault == 'missing-db':
        monkeypatch.setattr(service.people, 'path', service.people.root / 'never-created.sqlite3')
    else:
        with service.people.connect() as db:
            db.execute('UPDATE identity SET domain=?', ('admin',))
    result = projection(setup[1])
    assert result['available'] is False and result['summary'] is None and result['items'] == []
    assert '不代表' in result['message']
    assert not (service.people.root / 'never-created.sqlite3').exists()


def test_other_malformed_kinds_and_private_materials_are_not_opened(client, setup):
    row = batch(client)
    service = setup[1].state.domains['people_admin']
    with service.people.connect() as db:
        for kind in ('employee_private_material', 'recruitment_candidate', 'payroll_private_unrelated'):
            db.execute('INSERT INTO records(id,kind,version,data) VALUES(?,?,?,?)',
                (str(uuid4()), kind, 1, 'PRIVATE-UNREADABLE-NOT-PAYROLL'))
    result = projection(setup[1])
    assert result['summary']['checked_batches'] == 1
    assert 'PRIVATE-UNREADABLE' not in json.dumps(result)
    private_free(result, row)


@pytest.mark.parametrize('question', ALIASES)
def test_aliases_route_without_model_calls(tmp_path, question):
    calls = []
    client, app = workbench(tmp_path, lambda r: calls.append(r) or choice(TOOL))
    before = snapshot(app)
    answer = ask(client, question)
    assert answer['tool_call']['name'] == TOOL and answer['mode'] == 'deterministic-local'
    assert not calls and snapshot(app) == before
    assert route_deterministic('people', question)['intent'] == TOOL


def test_model_only_selects_tool_never_receives_or_rewrites_payroll(tmp_path):
    calls = []
    client, app = workbench(tmp_path, lambda r: calls.append(json.loads(r.content)) or choice(TOOL))
    row, person, _ = prepared(client)
    before = snapshot(app)
    answer = ask(client, '这个月的酬劳手续做到哪一步了')
    assert answer['tool_call']['name'] == TOOL and answer['mode'] == 'local-model-read-tool'
    assert len(calls) == 1 and answer['model_summary'] is None
    sent = json.loads(calls[0]['messages'][1]['content'])
    assert set(sent) == {'domain', 'question', 'has_selected_case', 'allowed_tools'}
    assert TOOL in sent['allowed_tools'] and 'registered_batches' not in json.dumps(calls)
    private_free(calls, row, person)
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', ['finance', 'legal', 'admin'])
def test_other_domains_cannot_route_or_call_payroll(client, domain):
    assert TOOL not in allowed_intents(domain)
    assert route_deterministic(domain, '工资资料准备')['intent'] != TOOL
    token = client.post('/api/tools/token/' + domain).json()['token']
    for target in ('people', domain):
        assert client.post('/api/' + target + '/tools/run', json={'name': TOOL},
            headers={'Authorization': 'Bearer ' + token}).status_code == 403


def test_selected_case_or_native_record_is_not_replaced_with_global_counts(tmp_path):
    calls = []
    client, app = workbench(tmp_path, lambda r: calls.append(json.loads(r.content)) or choice(TOOL))
    template = active_template(client, 'people')
    selected = post(client, '/api/workflows/people/cases', {'key': key(), 'template_id': template['id'],
        'title': '测试已选办理记录', 'materials': {}, 'synthetic': True})
    answer = ask(client, case_id=selected['id'])
    assert answer['tool_call']['name'] == 'people.workflow_status' and 'payroll_summary' not in answer
    assert TOOL not in allowed_intents('people', has_case=True)
    row = active(client)
    answer = ask(client, record_id=row['id'])
    assert answer['tool_call']['name'] == 'people.review_checks' and 'payroll_summary' not in answer
    for call in calls:
        sent = json.loads(call['messages'][1]['content'])
        if sent.get('has_selected_case'):
            assert TOOL not in sent['allowed_tools']


def test_compound_topics_require_choice_and_normalisation_is_local(client):
    assert route_deterministic('people', '工 资 资 料')['intent'] == TOOL
    result = ask(client, '工资资料和招聘进度')
    assert set(result['candidate_intents']) == {TOOL, 'people.recruitment_summary'}
    assert result['mode'] == 'clarification-local' and 'payroll_summary' not in result


@pytest.mark.parametrize('arguments,query', [({'employee_id': str(uuid4())}, ''),
    ({}, '?batch_id=private'), ({}, '?limit=1')])
def test_tool_rejects_arguments_and_extra_query(client, arguments, query):
    token = client.post('/api/tools/token/people').json()['token']
    assert client.post('/api/people/tools/run' + query, json={'name': TOOL, 'arguments': arguments},
        headers={'Authorization': 'Bearer ' + token}).status_code == 403


@pytest.mark.parametrize('entry', ['ask', 'tool'])
def test_logout_after_projection_revokes_response(client, setup, monkeypatch, entry):
    token = client.post('/api/tools/token/people').json()['token']
    tools = setup[1].state.agent_hub.read_tools
    native = getattr(tools, 'payroll_summary')
    def revoked():
        result = native()
        setup[1].state.auth.sessions.clear()
        return result
    monkeypatch.setattr(tools, 'payroll_summary', revoked)
    if entry == 'ask':
        response = client.post('/api/agents/people/ask', json={'question': '工资资料', 'synthetic': True})
        assert response.status_code == 401
    else:
        response = client.post('/api/people/tools/run', json={'name': TOOL},
            headers={'Authorization': 'Bearer ' + token})
        assert response.status_code == 403
    assert 'registered_batches' not in response.text


def test_cookie_csrf_and_logged_out_token_cannot_query(client):
    assert client.post('/api/people/tools/run', json={'name': TOOL}).status_code == 403
    csrf = client.headers.pop('x-csrf-token')
    assert client.post('/api/agents/people/ask', json={'question': '工资资料', 'synthetic': True}).status_code == 403
    client.headers['x-csrf-token'] = csrf
    token = client.post('/api/tools/token/people').json()['token']
    assert client.post('/api/logout').status_code == 200
    assert client.post('/api/people/tools/run', json={'name': TOOL},
        headers={'Authorization': 'Bearer ' + token}).status_code == 403
