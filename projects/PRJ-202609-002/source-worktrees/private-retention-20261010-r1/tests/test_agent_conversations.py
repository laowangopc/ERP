"""Persisted, domain-local SOP guidance must not reuse stale advice."""

from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient

from agents.conversations import AgentConversations, MAX_TURNS, _source_token
from app import create_app
from tests.test_workflows import BASE, PASSWORD, case, command, definition, post, template


def start(client, case_id, domain='admin', key=None, status=200):
    response = client.post(f'/api/agents/{domain}/conversations', json={
        'case_id': case_id, 'key': key or str(uuid4()), 'synthetic': True})
    assert response.status_code == status, response.text
    return response.json()


def turn(client, session, question='下一步做什么？', domain='admin', key=None,
         focus=None, status=200, version=None):
    response = client.post(f"/api/agents/{domain}/conversations/{session['id']}/turns", json={
        'version': session['version'] if version is None else version,
        'key': key or str(uuid4()), 'question': question, 'focus': focus,
        'synthetic': True})
    assert response.status_code == status, response.text
    return response.json()


def test_conversation_rechecks_current_case_after_material_change_and_restart(client, setup):
    row = case(client, template(client, BASE, definition()))
    session = start(client, row['id'])
    assert session['case']['id'] == row['id'] and session['data']['turns'] == []
    assert session['plan'][0]['title'] == '核对申请'
    first = turn(client, session)
    assert first['version'] == 2
    assert first['data']['turns'][0]['needs_recheck'] is False
    assert '金额' in first['data']['turns'][0]['answer']
    assert 'source_token' not in first['data']['turns'][0]
    assert first['data_boundary'].startswith('这条对话保存在内网中心主机')

    again_app = create_app(setup[2], password=PASSWORD, today=lambda: date(2026, 9, 14))
    again = TestClient(again_app, base_url='http://127.0.0.1')
    login = again.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert login.status_code == 200
    again.headers['x-csrf-token'] = login.json()['csrf']
    loaded = again.get(f"/api/agents/admin/conversations/{session['id']}")
    assert loaded.status_code == 200 and loaded.json()['data']['turns'] == first['data']['turns']
    listed = again.get('/api/agents/admin/conversations', params={'case_id': row['id']})
    assert listed.status_code == 200 and listed.json()[0]['turn_count'] == 1
    assert set(listed.json()[0]) == {'id', 'case_id', 'version', 'turn_count', 'last_at'}

    row = post(again, BASE + '/cases/' + row['id'] + '/materials',
               command(row, materials={'amount': '200.00'}, reason='补齐虚构金额', confirmed=True))
    stale = again.get(f"/api/agents/admin/conversations/{session['id']}").json()
    assert stale['case']['version'] == row['version']
    assert stale['data']['turns'][0]['needs_recheck'] is True
    current = turn(again, stale, question='现在下一步是什么？')
    assert current['data']['turns'][0]['needs_recheck'] is True
    assert current['data']['turns'][1]['needs_recheck'] is False
    assert '下一步可核对“核对申请”' in current['data']['turns'][1]['answer']
    assert len(current['plan']) == 4
    assert again.get(BASE + '/cases/' + row['id']).json()['version'] == row['version']


def test_conversation_create_and_turn_are_idempotent_and_versioned(client):
    row = case(client, template(client, BASE, definition()))
    create_key = str(uuid4())
    session = start(client, row['id'], key=create_key)
    assert start(client, row['id'], key=create_key)['id'] == session['id']
    key = str(uuid4())
    first = turn(client, session, key=key)
    repeated = turn(client, session, key=key)
    assert repeated['version'] == first['version']
    assert len(repeated['data']['turns']) == 1
    assert turn(client, session, key=key, question='现在进度？', status=409)['detail']
    assert turn(client, session, question='现在进度？', status=409)['detail']
    second = turn(client, first, question='还缺什么？', focus='missing')
    assert second['version'] == 3 and len(second['data']['turns']) == 2
    assert second['data']['turns'][1]['focus'] == 'missing'


def test_short_followup_uses_last_topic_but_new_unrelated_question_asks_to_clarify(client):
    row = case(client, template(client, BASE, definition()))
    first = turn(client, start(client, row['id']), question='下一步怎么做？')
    followup = turn(client, first, question='那现在呢？')
    assert followup['data']['turns'][-1]['focus'] == 'next'
    assert '金额' in followup['data']['turns'][-1]['answer']
    unrelated = turn(client, followup, question='这是什么？')
    assert unrelated['data']['turns'][-1]['focus'] == 'clarify'
    assert '不能可靠判断' in unrelated['data']['turns'][-1]['answer']


def test_conversation_stays_in_own_domain_and_requires_login(client, setup):
    row = case(client, template(client, BASE, definition()))
    session = start(client, row['id'])
    assert client.get(f"/api/agents/legal/conversations/{session['id']}").status_code == 404
    assert start(client, row['id'], domain='legal', status=404)['detail']
    assert client.get('/api/agents/legal/conversations', params={'case_id': row['id']}).status_code == 404
    assert client.get('/api/agents/admin/conversations', params={'case_id': 'bad-id'}).status_code == 422
    assert turn(client, session, domain='legal', status=404)['detail']
    anon = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anon.get(f"/api/agents/admin/conversations/{session['id']}").status_code == 401
    assert anon.post('/api/agents/admin/conversations', json={
        'case_id': row['id'], 'key': str(uuid4()), 'synthetic': True}).status_code == 401
    assert (setup[2] / 'admin' / 'agent-conversations' / 'test.sqlite3').is_file()
    assert not (setup[2] / 'legal' / 'agent-conversations').exists()
    assert not (setup[2] / 'agent' / 'conversations').exists()


def test_linked_business_observation_changes_saved_answer_freshness():
    base = {'version': 2, 'data': {'status': 'active', 'steps': {}},
            'applicability': {}, 'ready_steps': [], 'missing_materials': [],
            'step_checks': {}, 'business_check': {'stale_steps': []}}
    changed = {**base, 'business_check': {'stale_steps': ['verify']}}
    assert _source_token(base) != _source_token(changed)


def test_conversation_store_can_be_restored_without_public_audit_copy(client, setup, tmp_path):
    row = case(client, template(client, BASE, definition()))
    session = turn(client, start(client, row['id']), question='当前进度？')
    service = setup[1].state.agent_hub._conversations['admin']
    bundle = service.store.export()
    restored = AgentConversations(tmp_path / 'restored', 'admin',
                                  setup[1].state.workflows['admin'], mode='synthetic-only')
    restored.store.restore_empty(bundle)
    after = restored.get(session['id'])
    assert after['data']['turns'] == session['data']['turns']
    assert bundle['payload']['domain'] == 'admin'
    assert bundle['payload']['format'] == 'function-agent-conversation-lab/1'


def test_production_cold_backup_restores_domain_conversation(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore

    root = data_root(tmp_path / 'real', 'production', initialize=True)
    app = create_app(root, password=PASSWORD, mode='production')
    original = TestClient(app, base_url='http://127.0.0.1')
    login = original.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert login.status_code == 200
    original.headers['x-csrf-token'] = login.json()['csrf']
    row = case(original, template(original, BASE, definition()), synthetic=False)
    started = original.post('/api/agents/admin/conversations', json={
        'case_id': row['id'], 'key': str(uuid4()), 'synthetic': False})
    assert started.status_code == 200
    session = started.json()
    answered = original.post(f"/api/agents/admin/conversations/{session['id']}/turns", json={
        'version': session['version'], 'key': str(uuid4()),
        'question': '还缺什么材料？', 'synthetic': False})
    assert answered.status_code == 200
    assert (root / 'admin' / 'agent-conversations' / 'records.sqlite3').is_file()
    assert not (root / 'admin' / 'agent-conversations' / 'test.sqlite3').exists()

    archive = tmp_path / 'conversation-cold-backup.zip'
    backup(root, archive)
    target = tmp_path / 'restored'
    restore(archive, target)
    restored = create_app(target, password=PASSWORD, mode='production')
    after = TestClient(restored, base_url='http://127.0.0.1')
    login = after.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert login.status_code == 200
    after.headers['x-csrf-token'] = login.json()['csrf']
    loaded = after.get(f"/api/agents/admin/conversations/{session['id']}")
    assert loaded.status_code == 200
    assert loaded.json()['data']['turns'] == answered.json()['data']['turns']
    assert loaded.json()['data']['turns'][0]['needs_recheck'] is False


def test_full_conversation_prompts_new_session_without_losing_history(client):
    row = case(client, template(client, BASE, definition()))
    session = start(client, row['id'])
    for _ in range(MAX_TURNS):
        session = turn(client, session)
    assert len(session['data']['turns']) == MAX_TURNS
    assert '新开一次对话' in turn(client, session, status=409)['detail']
    assert len(client.get(f"/api/agents/admin/conversations/{session['id']}").json()['data']['turns']) == MAX_TURNS
