"""Real local APIs and transactions for owner-approved recurring SOP work."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from app import create_app
from tests.conftest import PASSWORD


DOMAINS = ('finance', 'legal', 'people', 'admin')


def key():
    return str(uuid4())


@pytest.fixture
def recurring(tmp_path):
    root = tmp_path / 'recurring'
    root.mkdir()
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    clock = [date(2026, 9, 14)]
    app = create_app(root, password=PASSWORD, today=lambda: clock[0])
    client = TestClient(app, base_url='http://127.0.0.1')
    login = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert login.status_code == 200
    client.headers['x-csrf-token'] = login.json()['csrf']
    return client, app, root, clock


def post(client, path, body, status=200):
    response = client.post(path, json=body)
    assert response.status_code == status, response.text
    return response.json()


def template(client, domain='admin', *, definition=None, previous_id=None):
    definition = definition or {
        'code': 'RECURRING-TEST', 'name': '每期本人核对', 'purpose': '合成周期办理测试',
        'responsible': '测试负责人', 'materials': [{'key': 'basis', 'label': '本期依据'}],
        'steps': [{'key': 'review', 'title': '核对本期依据', 'instructions': '本人核对，不执行外部操作',
                   'materials': ['basis'], 'due_days': 2}],
    }
    row = post(client, f'/api/workflows/{domain}/templates',
               {'key': key(), 'definition': definition, 'previous_id': previous_id})
    return post(client, f'/api/workflows/{domain}/templates/{row["id"]}/action',
                {'key': key(), 'version': row['version'], 'action': 'publish',
                 'confirmed': True, 'note': '本人核对合成模板'})


def schedule_body(tpl, **changes):
    body = {'key': key(), 'template_id': tpl['id'], 'name': '每月材料核对',
            'responsible': '测试负责人', 'cadence': 'monthly', 'interval': 1,
            'start_on': '2026-09-01', 'end_on': None, 'max_runs': 3, 'synthetic': True}
    body.update(changes)
    return body


def create(client, tpl, domain='admin', **changes):
    return post(client, f'/api/workflows/{domain}/schedules', schedule_body(tpl, **changes))


def action(client, row, act, domain='admin', status=200, **changes):
    body = {'key': key(), 'version': row['version'], 'action': act,
            'confirmed': True, 'note': '本人核对本次周期调整'}
    body.update(changes)
    return post(client, f'/api/workflows/{domain}/schedules/{row["id"]}/action', body, status)


def periods(client, row, domain='admin'):
    response = client.get(f'/api/workflows/{domain}/schedules/{row["id"]}/periods')
    assert response.status_code == 200, response.text
    return response.json()


def start_body(period, **changes):
    body = {'key': key(), 'version': period['version'], 'confirmed': True,
            'note': '本人已核对本期办理对象和材料', 'synthetic': True,
            'title': '本期材料核对', 'materials': {'basis': '仅本期新填写的合成事实'},
            'subject_id': None}
    body.update(changes)
    return body


def start(client, period, domain='admin', status=200, **changes):
    return post(client, f'/api/workflows/{domain}/periods/{period["id"]}/start',
                start_body(period, **changes), status)


@pytest.mark.parametrize('domain', DOMAINS)
def test_draft_publish_generate_start_and_link_real_case(recurring, domain):
    client, app, _, clock = recurring
    tpl = template(client, domain)
    rule = create(client, tpl, domain)
    assert rule['data']['status'] == 'draft'
    app.state.reminders.tick()
    assert periods(client, rule, domain) == []
    rule = action(client, rule, 'activate', domain)
    app.state.reminders.tick()
    rows = periods(client, rule, domain)
    assert len(rows) == 1 and rows[0]['data']['due'] == '2026-09-01'
    assert rows[0]['data']['status'] == 'waiting' and rows[0]['data']['case_id'] is None
    assert client.get(f'/api/workflows/{domain}/cases').json() == []
    begun = start(client, rows[0], domain)
    assert begun['data']['status'] == 'started'
    case = client.get(f'/api/workflows/{domain}/cases/{begun["data"]["case_id"]}').json()
    assert case['data']['materials'] == {'basis': '仅本期新填写的合成事实'}
    assert case['data']['created_by'] == 'admin'
    assert case['data']['status'] == 'active' and case['data']['external_action_performed'] is False
    assert case['data']['recurrence'] == {'schedule_id': rule['id'], 'period_id': rows[0]['id'],
                                       'due': '2026-09-01', 'index': 0}
    clock[0] = date(2026, 10, 1)
    app.state.reminders.tick()
    second = periods(client, rule, domain)[1]
    assert second['data']['status'] == 'waiting' and second['data']['case_id'] is None
    assert 'materials' not in second['data'] and 'subject_id' not in second['data']
    assert len(client.get(f'/api/workflows/{domain}/cases').json()) == 1


@pytest.mark.parametrize('cadence,start_on,interval,index,expected', [
    ('daily', '2026-09-01', 3, 2, '2026-09-07'),
    ('weekly', '2026-09-01', 2, 2, '2026-09-29'),
    ('monthly', '2026-01-31', 1, 1, '2026-02-28'),
    ('monthly', '2026-01-31', 1, 2, '2026-03-31'),
    ('monthly', '2024-01-31', 1, 1, '2024-02-29'),
    ('monthly', '2026-01-30', 1, 1, '2026-02-28'),
    ('monthly', '2026-01-30', 1, 2, '2026-03-30'),
    ('monthly', '2026-11-30', 3, 1, '2027-02-28'),
    ('monthly', '2026-11-30', 3, 2, '2027-05-30'),
    ('yearly', '2024-02-29', 1, 1, '2025-02-28'),
    ('yearly', '2024-02-29', 1, 4, '2028-02-29'),
    ('yearly', '2026-09-14', 2, 2, '2030-09-14'),
])
def test_dates_keep_original_calendar_anchor(cadence, start_on, interval, index, expected):
    from core.workflow_recurring import occurrence_date
    assert occurrence_date(date.fromisoformat(start_on), cadence, interval, index).isoformat() == expected


@pytest.mark.parametrize('changes', [
    {'interval': 0}, {'interval': True}, {'interval': 366}, {'cadence': 'arbitrary'},
    {'max_runs': 0}, {'max_runs': True}, {'max_runs': 10001},
    {'start_on': '2026-02-30'}, {'end_on': '2026-08-31'}, {'responsible': ' '},
    {'confirmed': True}, {'materials': {'basis': '不应复制业务材料'}},
])
def test_rule_rejects_invalid_calendar_or_business_payload(recurring, changes):
    client, app, _, _ = recurring
    tpl = template(client)
    before = app.state.workflows['admin'].store.export()
    post(client, '/api/workflows/admin/schedules', schedule_body(tpl, **changes), 422)
    assert app.state.workflows['admin'].store.export() == before


def test_duplicate_rule_and_command_identity_are_not_silent_new_schedules(recurring):
    client, _, _, _ = recurring
    tpl = template(client)
    body = schedule_body(tpl)
    first = post(client, '/api/workflows/admin/schedules', body)
    assert post(client, '/api/workflows/admin/schedules', body) == first
    post(client, '/api/workflows/admin/schedules', schedule_body(tpl), 409)
    post(client, '/api/workflows/admin/schedules', {**body, 'name': '同键不同内容'}, 409)
    assert len(client.get('/api/workflows/admin/schedules').json()) == 1


def test_authentication_csrf_domain_and_mode_fail_closed(recurring):
    client, app, _, _ = recurring
    tpl = template(client)
    anon = TestClient(app, base_url='http://127.0.0.1')
    assert anon.get('/api/workflows/admin/schedules').status_code == 401
    assert anon.post('/api/workflows/admin/schedules', json=schedule_body(tpl)).status_code == 401
    token = client.headers.pop('x-csrf-token')
    assert client.post('/api/workflows/admin/schedules', json=schedule_body(tpl)).status_code == 403
    client.headers['x-csrf-token'] = token
    post(client, '/api/workflows/people/schedules', schedule_body(tpl), 404)
    post(client, '/api/workflows/admin/schedules', schedule_body(tpl, synthetic=False), 422)
    assert client.get('/api/workflows/unknown/schedules').status_code == 404


def test_version_conflict_and_explicit_confirmation_never_activate(recurring):
    client, app, _, _ = recurring
    row = create(client, template(client))
    action(client, row, 'activate', status=422, confirmed=False)
    action(client, row, 'activate', status=409, version=row['version'] + 1)
    app.state.reminders.tick()
    assert periods(client, row) == []
    assert client.get('/api/workflows/admin/schedules/'+row['id']).json()['data']['status'] == 'draft'


def test_bounded_backlog_repeated_scans_parallel_workers_and_new_engine(recurring):
    client, app, root, clock = recurring
    row = action(client, create(client, template(client), cadence='daily', max_runs=100,
                                start_on='2026-09-01'), 'activate')
    clock[0] = date(2026, 12, 20)
    service = app.state.workflow_schedules['admin']
    assert service.advance() == 32
    assert len(periods(client, row)) == 32
    restarted = create_app(root, password=PASSWORD, today=lambda: clock[0])
    other = restarted.state.workflow_schedules['admin']
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda s: s.advance(), [service, other]))
    service.advance()
    rows = periods(client, row)
    assert len(rows) == 100
    assert len({item['data']['due'] for item in rows}) == 100
    assert len({item['data']['index'] for item in rows}) == 100
    assert other.advance() == service.advance() == 0
    assert client.get('/api/workflows/admin/schedules/'+row['id']).json()['data']['status'] == 'exhausted'
    assert client.get('/api/workflows/admin/cases').json() == []


def test_end_date_inclusive_future_scans_and_no_foreign_domain_output(recurring):
    client, app, _, clock = recurring
    row = action(client, create(client, template(client), cadence='weekly', max_runs=None,
                                end_on='2026-09-15'), 'activate')
    clock[0] = date(2026, 9, 30)
    app.state.reminders.tick()
    assert [item['data']['due'] for item in periods(client, row)] == ['2026-09-01', '2026-09-08', '2026-09-15']
    assert all(client.get('/api/workflows/'+domain+'/schedules').json() == []
               for domain in ('finance', 'legal', 'people'))
    future = action(client, create(client, template(client, previous_id=template_id(client, row)),
                                   name='未来季度核对', start_on='2027-01-01'), 'activate')
    app.state.reminders.tick()
    assert periods(client, future) == []


def template_id(client, row):
    return client.get('/api/workflows/admin/schedules/'+row['id']).json()['data']['template_id']


def test_pause_resume_catches_up_retire_keeps_case_and_skip_is_not_completion(recurring):
    client, app, _, clock = recurring
    row = action(client, create(client, template(client), cadence='weekly', max_runs=4), 'activate')
    app.state.reminders.tick()
    first, second = periods(client, row)
    started = start(client, first)
    row = client.get('/api/workflows/admin/schedules/'+row['id']).json()
    row = action(client, row, 'pause')
    clock[0] = date(2026, 9, 30)
    app.state.reminders.tick()
    assert len(periods(client, row)) == 2
    start(client, second, status=409)
    row = action(client, row, 'resume')
    app.state.reminders.tick()
    assert len(periods(client, row)) == 4
    skip = periods(client, row)[1]
    skipped = post(client, '/api/workflows/admin/periods/'+skip['id']+'/skip',
                   {'key': key(), 'version': skip['version'], 'confirmed': True,
                    'note': '本期确实无需办理，保留原因'})
    assert skipped['data']['status'] == 'skipped' and skipped['data']['case_id'] is None
    row = client.get('/api/workflows/admin/schedules/'+row['id']).json()
    action(client, row, 'retire')
    case = client.get('/api/workflows/admin/cases/'+started['data']['case_id']).json()
    assert case['data']['status'] == 'active'
    assert len(client.get('/api/workflows/admin/cases').json()) == 1


def test_start_is_atomic_retry_exact_stale_and_altered_payload_refused(recurring, monkeypatch):
    client, app, _, _ = recurring
    row = action(client, create(client, template(client)), 'activate')
    app.state.reminders.tick()
    period = periods(client, row)[0]
    engine = app.state.workflows['admin']
    before = engine.store.export()
    original = engine._insert

    def failure(db, kind, data, **kwargs):
        result = original(db, kind, data, **kwargs)
        if kind == 'workflow_case':
            raise RuntimeError('synthetic transaction interruption')
        return result

    body = start_body(period)
    with monkeypatch.context() as context:
        context.setattr(engine, '_insert', failure)
        with pytest.raises(RuntimeError, match='synthetic transaction interruption'):
            client.post('/api/workflows/admin/periods/'+period['id']+'/start', json=body)
    assert engine.store.export() == before
    saved = post(client, '/api/workflows/admin/periods/'+period['id']+'/start', body)
    assert post(client, '/api/workflows/admin/periods/'+period['id']+'/start', body) == saved
    post(client, '/api/workflows/admin/periods/'+period['id']+'/start', {**body, 'title': '内容改变'}, 409)
    start(client, period, status=409)
    assert len(engine.cases()) == 1


def test_period_generation_rollback_does_not_advance_cursor(recurring, monkeypatch):
    client, app, _, _ = recurring
    row = action(client, create(client, template(client)), 'activate')
    service = app.state.workflow_schedules['admin']
    engine = app.state.workflows['admin']
    original = engine._insert
    before = engine.store.export()

    def failure(db, kind, data, **kwargs):
        result = original(db, kind, data, **kwargs)
        if kind == 'workflow_period':
            raise RuntimeError('synthetic generation interruption')
        return result

    with monkeypatch.context() as context:
        context.setattr(engine, '_insert', failure)
        with pytest.raises(RuntimeError, match='synthetic generation interruption'):
            service.advance()
    assert engine.store.export() == before
    assert service.advance() == 1 and service.advance() == 0
    assert len(periods(client, row)) == 1


def test_template_replacement_requires_explicit_retarget_preserves_started_case(recurring):
    client, app, _, _ = recurring
    tpl = template(client)
    row = action(client, create(client, tpl, cadence='weekly'), 'activate')
    app.state.reminders.tick()
    first, waiting = periods(client, row)
    started = start(client, first)
    newer = template(client, previous_id=tpl['id'])
    start(client, waiting, status=409)
    assert app.state.workflow_schedules['admin'].advance() == 0
    row = client.get('/api/workflows/admin/schedules/'+row['id']).json()
    assert row['template_check']['valid'] is False
    row = action(client, row, 'retarget', template_id=newer['id'])
    current = periods(client, row)[1]
    assert current['version'] > waiting['version']
    assert current['data']['template_id'] == newer['id']
    assert current['data']['history'][-1]['previous_template_id'] == tpl['id']
    start(client, waiting, status=409)
    start(client, current)
    old = client.get('/api/workflows/admin/cases/'+started['data']['case_id']).json()
    assert old['data']['template_id'] == tpl['id'] and old['data']['template_revision'] == 1


def test_bound_template_does_not_copy_subject_and_reuses_normal_business_gate(recurring):
    client, app, _, _ = recurring
    definitions = client.get('/api/workflows/people/linked-templates').json()
    definition = next(item['definition'] for item in definitions if any(s.get('action', 'record') != 'record' for s in item['definition']['steps']))
    tpl = template(client, 'people', definition=definition)
    row = action(client, create(client, tpl, 'people'), 'activate', 'people')
    app.state.reminders.tick()
    period = periods(client, row, 'people')[0]
    before = app.state.workflows['people'].store.export()
    start(client, period, 'people', status=422, materials={})
    assert app.state.workflows['people'].store.export() == before
    post(client, '/api/workflows/admin/periods/'+period['id']+'/start', start_body(period), 404)


def test_period_reminder_read_snooze_and_attention_keep_owner_action_boundary(recurring):
    client, app, _, _ = recurring
    row = action(client, create(client, template(client)), 'activate')
    app.state.reminders.tick()
    period = periods(client, row)[0]
    notices = client.get('/api/reminders/admin').json()
    notice = next(item for item in notices if item['data']['source_type'] == 'workflow_period')
    assert notice['data']['case_id'] == period['id'] and notice['data']['status'] == 'open'
    before = app.state.workflows['admin'].store.export()
    attention = client.get('/api/reminders/admin/attention').json()['items']
    assert any(item['source_type'] == 'workflow_period' for item in attention)
    assert app.state.workflows['admin'].store.export() == before
    post(client, '/api/reminders/admin/'+notice['id']+'/action?source=workflow_period',
         {'key': key(), 'version': notice['version'], 'action': 'read'})
    assert periods(client, row)[0]['data']['status'] == 'waiting'
    start(client, period)
    app.state.reminders.tick()
    closed = client.get('/api/reminders/admin').json()
    assert next(item for item in closed if item['id'] == notice['id'])['data']['status'] == 'closed'
    assert client.get('/api/workflows/admin/cases').json()[0]['data']['status'] == 'active'


def test_domain_export_empty_restore_continues_cursor_and_original_period_links(recurring, tmp_path):
    from core.store import Store
    client, app, _, clock = recurring
    row = action(client, create(client, template(client)), 'activate')
    app.state.reminders.tick()
    started = start(client, periods(client, row)[0])
    bundle = app.state.workflows['admin'].store.export()
    restored_store = Store(tmp_path/'restored-workflow', 'admin', namespace='workflow')
    restored_store.restore_empty(bundle)
    assert restored_store.export() == bundle
    from core.workflows import Workflows
    from core.workflow_recurring import WorkflowSchedules
    restored_engine = Workflows(tmp_path/'restored-workflow', 'admin', today=lambda: clock[0])
    service = WorkflowSchedules(restored_engine)
    assert service.advance() == 0
    clock[0] = date(2026, 10, 1)
    assert service.advance() == 1 and service.advance() == 0
    restored = service.periods(row['id'])
    assert len(restored) == 2 and restored[0]['data']['case_id'] == started['data']['case_id']
    assert restored[1]['data']['status'] == 'waiting' and restored[1]['data']['case_id'] is None
