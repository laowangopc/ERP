"""Native procurement reminders and assistant tools keep their security boundary."""
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from tests.test_flows import cmd
from tests.test_purchases import plan, operation
from tests.test_cashbook import proof
from tests.test_purchase_amendments import archived, refresh
from tests.test_purchase_followup import business, pending, purchase_engine
from tests.test_purchase_linked_workflow import completed, reload
from tests.test_agent_conversations import start, turn
from tests.test_agent_read_tools import choice
from tests.test_local_workflow_model import workbench


API = '/api/reminders/admin'


def due_reminder(client, app):
    purchase = plan(client)
    service = app.state.domains['people_admin']
    service.today = lambda: date.fromisoformat(purchase['data']['due'])
    row = pending(purchase_engine(app), purchase, 'selection')
    return purchase, row


def action(client, row, name='read', source='purchase', **values):
    return client.post(API + '/' + row['id'] + '/action?source=' + source,
                       json=cmd(row, action=name, **values))


def test_purchase_inbox_get_does_not_scan_or_write(client, setup):
    purchase = plan(client)
    before = business(setup[1])
    for _ in range(2):
        assert client.get(API).json() == []
        assert client.get(API + '?source=purchase').json() == []
    assert business(setup[1]) == before
    assert purchase_engine(setup[1]).list() == []
    response = client.post(API + '/refresh', json={})
    assert response.status_code == 200, response.text
    matched = [row for row in response.json() if row['data'].get('case_id') == purchase['id']]
    assert len(matched) == 1 and matched[0]['data']['source_type'] == 'purchase'
    assert business(setup[1]) == before
    assert client.post(API + '/refresh', json={}).json() == response.json()


def test_anonymous_purchase_reminders_and_assistants_require_login(client, setup):
    _, row = due_reminder(client, setup[1])
    anonymous = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anonymous.get(API + '?source=purchase').status_code == 401
    assert anonymous.post(API + '/refresh', json={}).status_code == 401
    assert action(anonymous, row).status_code == 401
    assert anonymous.post('/api/agents/admin/ask', json={
        'question': '有哪些待办？', 'synthetic': True}).status_code == 401


@pytest.mark.parametrize('guard', ['missing_csrf', 'foreign_origin'])
def test_purchase_reminder_actions_keep_csrf_and_origin_guard(client, setup, guard):
    _, row = due_reminder(client, setup[1])
    engine = purchase_engine(setup[1])
    before = engine.list()
    if guard == 'missing_csrf':
        saved = client.headers.pop('x-csrf-token')
    else:
        client.headers['origin'] = 'http://foreign.example.invalid'
    try:
        assert action(client, row).status_code == 403
        assert client.post(API + '/refresh', json={}).status_code == 403
    finally:
        if guard == 'missing_csrf':
            client.headers['x-csrf-token'] = saved
        else:
            client.headers.pop('origin')
    assert engine.list() == before


@pytest.mark.parametrize('source,status', [('workflow', 404), ('asset', 404), ('invalid', 422)])
def test_purchase_reminder_cannot_use_other_source_engine(client, setup, source, status):
    _, row = due_reminder(client, setup[1])
    before = purchase_engine(setup[1]).list()
    assert action(client, row, source=source).status_code == status
    assert purchase_engine(setup[1]).list() == before


@pytest.mark.parametrize('domain', ['finance', 'people', 'legal', 'unknown'])
def test_purchase_reminder_cannot_cross_domain(client, setup, domain):
    _, row = due_reminder(client, setup[1])
    result = client.post(f'/api/reminders/{domain}/{row["id"]}/action?source=purchase',
                         json=cmd(row, action='read'))
    assert result.status_code == 404, result.text
    assert purchase_engine(setup[1]).store.get(row['id']) == row


def test_purchase_route_read_followup_and_replay_never_approve(client, setup):
    purchase, row = due_reminder(client, setup[1])
    before = business(setup[1])
    payload = cmd(row, action='read')
    url = API + '/' + row['id'] + '/action?source=purchase'
    first = client.post(url, json=payload)
    assert first.status_code == 200, first.text
    assert client.post(url, json=payload).json() == first.json()
    read = first.json()
    assert not read['data']['unread'] and read['data']['status'] == 'open'
    assert client.post(url, json={**payload, 'action': 'followup', 'note': '虚构同键不同内容'}).status_code == 409
    followed = action(client, read, name='followup', note='虚构已联系补充报价')
    assert followed.status_code == 200, followed.text
    assert sum(item['action'] == 'followup' for item in followed.json()['data']['history']) == 1
    assert business(setup[1]) == before
    assert refresh(client, purchase)['data']['procurement']['approval'] is None


def test_purchase_route_rechecks_source_before_accepting_old_action(client, setup):
    purchase, row = due_reminder(client, setup[1])
    operation(client, purchase, 'cancel')
    before = purchase_engine(setup[1]).list()
    assert action(client, row, name='snooze', note='虚构旧提醒不能再延期', until='2026-09-22').status_code == 409
    # The rejected command's scan rolls back; a later explicit refresh derives closure.
    assert purchase_engine(setup[1]).list() == before
    result = client.post(API + '/refresh', json={})
    assert result.status_code == 200
    changed = next(item for item in result.json() if item['id'] == row['id'])
    assert changed['data']['status'] == 'closed' and changed['data']['closed_reason'] == 'cancelled'


@pytest.mark.parametrize('domain', ['admin', 'finance'])
def test_agenthub_current_purchase_tasks_reread_sources_without_business_writes(client, setup, domain):
    purchase, cash = archived(client)
    first = client.post(f'/api/agents/{domain}/ask', json={
        'question': '有哪些待办？', 'synthetic': True})
    assert first.status_code == 200
    assert not any(item['id'] == purchase['id'] for item in first.json()['evidence'])
    proof(client, cash)
    before = business(setup[1])
    response = client.post(f'/api/agents/{domain}/ask', json={
        'question': '现在最需要处理什么？', 'synthetic': True, 'record_id': purchase['id']})
    assert response.status_code == 200, response.text
    data = response.json()
    assert len(data['evidence']) == 1
    item = data['evidence'][0]
    assert item['kind'] == 'purchase' and item['step'] == 'financial'
    assert set(item) == {'id', 'kind', 'step', 'due', 'message'}
    assert data['tool_call']['name'] == domain + '.review_checks' and data['mutated'] is False
    assert data['requires_human_confirmation'] and '没有发送到云端' in data['data_boundary']
    assert cash['id'] not in str(data) and 'content_base64' not in str(data)
    assert business(setup[1]) == before and purchase_engine(setup[1]).list() == []


@pytest.mark.parametrize('domain', ['admin', 'finance'])
def test_scoped_purchase_tool_uses_same_read_only_source_and_guards(client, setup, domain):
    purchase, cash = archived(client)
    proof(client, cash)
    before = business(setup[1])
    token = client.post('/api/tools/token/' + domain).json()['token']
    headers = {'Authorization': 'Bearer ' + token}
    path = '/api/' + domain + '/tools/run'
    good = client.post(path, headers=headers, json={'name': domain + '.review_checks'})
    assert good.status_code == 200, good.text
    matches = [item for item in good.json()['items'] if item['id'] == purchase['id']]
    assert len(matches) == 1 and matches[0]['step'] == 'financial'
    assert good.json()['mutated'] is False
    assert client.post(path, json={'name': domain + '.review_checks'}).status_code == 403
    assert client.post(path, headers=headers, json={'name': domain + '.approve'}).status_code == 403
    assert client.post(path, headers=headers, json={
        'name': domain + '.review_checks', 'arguments': {'purchase_id': purchase['id']}}).status_code == 403
    other = 'finance' if domain == 'admin' else 'admin'
    assert client.post('/api/' + other + '/tools/run', headers=headers,
                       json={'name': other + '.review_checks'}).status_code == 403
    assert business(setup[1]) == before and purchase_engine(setup[1]).list() == []
    client.post('/api/logout')
    assert client.post(path, headers=headers, json={'name': domain + '.review_checks'}).status_code == 403


def test_local_model_selects_purchase_tool_without_receiving_records_or_results(tmp_path):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return choice('admin.review_checks')

    client, app = workbench(tmp_path, responder)
    app.state.domains['people_admin'].today = lambda: date(2026, 9, 14)
    purchase = plan(client)
    before = business(app)
    response = client.post('/api/agents/admin/ask', json={
        'question': '帮我查看当前需要留意的事情', 'synthetic': True})
    assert response.status_code == 200, response.text
    assert response.json()['mode'] == 'local-model-read-tool'
    assert response.json()['evidence'][0]['id'] == purchase['id']
    # A selected read tool is followed by the optional bounded local summary
    # call.  The model still receives neither record identifiers nor source
    # results; this assertion keeps the two-stage contract explicit.
    assert len(observed) == 2
    sent = json.dumps(observed, ensure_ascii=False)
    assert purchase['id'] not in sent and purchase['data']['title'] not in sent
    assert 'content_base64' not in sent and 'selection' not in sent
    assert business(app) == before and purchase_engine(app).list() == []


def test_persisted_sop_conversation_marks_old_advice_stale_when_payment_source_changes(client, setup):
    purchase, cash = archived(client)
    _, workflow = completed(client, purchase)
    session = turn(client, start(client, workflow['id']), question='现在进度如何？', focus='progress')
    assert not session['data']['turns'][0]['needs_recheck']
    proof(client, cash)
    before = business(setup[1])
    loaded = client.get('/api/agents/admin/conversations/' + session['id']).json()
    assert loaded['data']['turns'][0]['needs_recheck']
    assert reload(client, workflow)['business_check']['stale_steps']
    after = turn(client, loaded, question='那现在还缺什么？', focus='blockers')
    assert after['data']['turns'][0]['needs_recheck']
    assert not after['data']['turns'][-1]['needs_recheck']
    assert reload(client, workflow)['data'] == workflow['data']
    assert business(setup[1]) == before

