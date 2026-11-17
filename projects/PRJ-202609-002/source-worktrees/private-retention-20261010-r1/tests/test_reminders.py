"""Durable in-app delivery is distinct from reading, following up and business completion."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.reminders import Reminders, ReminderRunner, ReminderAction
from core.workflows import Workflows
from tests.test_workflows import template, case, command, post, action, complete, definition, BASE, PASSWORD

API = '/api/reminders/admin'


def reminder(client, row, name, status=200, **fields):
    return post(client, API + '/' + row['id'] + '/action', command(row, action=name, **fields), status)


def scan(client):
    return post(client, API + '/refresh', {})


def build(client, *, days=0):
    spec = definition()
    spec['materials'] = []
    spec['steps'] = [{'key': 'review', 'title': '核对材料', 'instructions': '核对并记录结果', 'due_days': days}]
    return case(client, template(client, spec=spec))


def test_get_is_read_only_and_scan_dedupes(client, setup):
    case_row = build(client)
    assert client.get(API).json() == []
    first = scan(client)
    assert len(first) == 1
    row = first[0]
    assert row['data']['status'] == 'open' and row['data']['unread']
    assert row['data']['notification_count'] == 1
    assert scan(client) == first
    assert client.get(API).json() == first
    assert setup[1].state.workflows['admin'].case(case_row['id'])['version'] == case_row['version']
    assert client.get('/api/reminders/legal').json() == []


def test_event_trigger_reason_is_durable_and_escalates_once(client, setup):
    build(client)
    engine = setup[1].state.reminders.domains['admin']
    current = [date(2026, 9, 14)]
    engine.today = lambda: current[0]
    row = scan(client)[0]
    assert row['data']['trigger_reason'] == 'created'
    assert row['data']['trigger_count'] == 1
    assert row['data']['next_action'] == '打开办理记录并核对当前步骤。'
    assert any(item['action'] == 'triggered' and item['reason'] == 'created'
               for item in row['data']['history'])
    assert scan(client)[0] == row
    current[0] = date(2026, 9, 21)
    row = scan(client)[0]
    assert row['data']['trigger_reason'] == 'escalated'
    assert row['data']['trigger_count'] == 2
    assert row['data']['level'] == 'escalated'
    assert scan(client)[0] == row


def test_event_trigger_reason_covers_due_snooze_and_source_change(client, setup):
    build(client, days=5)
    engine = setup[1].state.reminders.domains['admin']
    current = [date(2026, 9, 14)]
    engine.today = lambda: current[0]
    scheduled = scan(client)[0]
    assert scheduled['data']['status'] == 'scheduled'
    assert scheduled['data']['trigger_count'] == 0
    current[0] = date(2026, 9, 19)
    row = scan(client)[0]
    assert row['data']['trigger_reason'] == 'due'
    row = reminder(client, row, 'snooze', note='等待本人核对', until='2026-09-20')
    current[0] = date(2026, 9, 20)
    row = scan(client)[0]
    assert row['data']['trigger_reason'] == 'snooze_elapsed'
    source = setup[1].state.workflows['admin'].case(row['data']['case_id'])
    source = complete(client, source, 'review')
    action(client, source, 'reopen_step', step='review')
    row = scan(client)[0]
    assert row['data']['trigger_reason'] == 'source_changed'
    assert row['data']['trigger_count'] == 3


def test_attention_feed_is_bounded_and_keeps_human_confirmation(client, setup):
    build(client)
    scan(client)
    result = client.get('/api/reminders/admin/attention?limit=1')
    assert result.status_code == 200
    body = result.json()
    assert body['channel'] == 'in-app'
    assert body['source'] == 'domain-local-rules'
    assert body['requires_human_confirmation'] is True
    assert len(body['items']) == 1
    item = body['items'][0]
    assert item['trigger_reason'] == 'created'
    assert item['next_action']
    assert item['requires_human_confirmation'] is True
    assert 'source_epoch' not in item and 'history' not in item and 'case_id' not in item
    assert client.get('/api/reminders/admin/attention?limit=201').status_code == 422


def test_read_and_followup_never_complete_business(client, setup):
    source = build(client)
    row = scan(client)[0]
    row = reminder(client, row, 'read')
    assert not row['data']['unread'] and row['data']['status'] == 'open'
    row = reminder(client, row, 'followup', note='已联系补件，等待原件')
    assert row['data']['history'][-1]['actor'] == 'admin'
    assert scan(client)[0] == row
    source = setup[1].state.workflows['admin'].case(source['id'])
    assert source['data']['steps']['review']['status'] == 'pending'
    complete(client, source, 'review')
    row = scan(client)[0]
    assert row['data']['status'] == 'closed' and row['data']['closed_reason'] == 'done'
    reminder(client, row, 'followup', note='已办结不应继续写入', status=409)


def test_stages_delivery_once_and_postponement(client, setup):
    build(client)
    engine = setup[1].state.reminders.domains['admin']
    current = [date(2026, 9, 14)]
    engine.today = lambda: current[0]
    row = scan(client)[0]
    row = reminder(client, row, 'snooze', note='等待供应商补件', until='2026-09-17')
    assert row['data']['due'] == '2026-09-14'
    current[0] += timedelta(days=1)
    row = scan(client)[0]
    assert row['data']['status'] == 'snoozed' and row['data']['notification_count'] == 1
    current[0] = date(2026, 9, 17)
    row = scan(client)[0]
    assert row['data']['status'] == 'open' and row['data']['notification_count'] == 2
    assert row['data']['level'] == 'overdue'
    row = reminder(client, row, 'read')
    assert scan(client)[0] == row
    current[0] = date(2026, 9, 21)
    row = scan(client)[0]
    assert row['data']['level'] == 'escalated' and row['data']['notification_count'] == 3
    current[0] += timedelta(days=1)
    assert scan(client)[0] == row


def test_scheduled_and_manual_resume(client, setup):
    build(client, days=5)
    row = scan(client)[0]
    assert row['data']['status'] == 'scheduled' and row['data']['notification_count'] == 0
    reminder(client, row, 'read', status=409)
    row = reminder(client, row, 'snooze', note='下周统一处理', until='2026-09-23')
    row = reminder(client, row, 'resume', note='取消稍后提醒')
    assert row['data']['status'] == 'scheduled'
    assert row['data']['snoozed_until'] is None
    setup[1].state.reminders.domains['admin'].today = lambda: date(2026, 9, 19)
    assert scan(client)[0]['data']['notification_count'] == 1


def test_pause_resume_cancel_reopen_and_deadline_changes(client, setup):
    source = build(client)
    row = scan(client)[0]
    source = action(client, source, 'pause')
    assert scan(client)[0]['data']['status'] == 'suspended'
    source = action(client, source, 'resume')
    row = scan(client)[0]
    assert row['data']['status'] == 'open' and row['data']['unread']
    source = action(client, source, 'cancel')
    assert scan(client)[0]['data']['closed_reason'] == 'cancelled'
    source = action(client, source, 'reopen')
    row = scan(client)[0]
    assert row['data']['status'] == 'open'
    row = reminder(client, row, 'snooze', note='等待材料到达', until='2026-09-20')
    post(client, BASE + '/cases/' + source['id'] + '/deadline', command(source, step='review', due='2026-09-15', reason='业务期限改为明天', confirmed=True))
    row = scan(client)[0]
    assert row['data']['status'] == 'scheduled' and row['data']['snoozed_until'] is None
    assert row['data']['due'] == '2026-09-15'


def test_reopen_between_scans_resets_reminder(client):
    source = build(client)
    row = reminder(client, scan(client)[0], 'snooze', note='材料待核对', until='2026-09-20')
    source = complete(client, source, 'review')
    action(client, source, 'reopen_step', step='review')
    refreshed = scan(client)[0]
    assert refreshed['id'] == row['id']
    assert refreshed['data']['status'] == 'open'
    assert refreshed['data']['generation'] == 2


def test_commands_replay_conflicts_auth_and_isolation(client, setup):
    source = build(client)
    row = scan(client)[0]
    body = command(row, action='followup', note='记录一次联系情况')
    result = post(client, API + '/' + row['id'] + '/action', body)
    assert post(client, API + '/' + row['id'] + '/action', body) == result
    post(client, API + '/' + row['id'] + '/action', {**body, 'note': '不能覆盖原跟进'}, 409)
    reminder(client, row, 'read', status=409)
    post(client, '/api/reminders/legal/' + row['id'] + '/action', command(row, action='read'), 404)
    post(client, API + '/' + source['id'] + '/action', command(source, action='read'), 404)
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    assert outsider.get(API).status_code == 401
    assert outsider.get('/api/reminders/status').status_code == 401
    post(outsider, API + '/refresh', {}, 401)
    client.headers.pop('x-csrf-token')
    post(client, API + '/refresh', {}, 403)


@pytest.mark.parametrize('fields', [
    {'action': 'close', 'note': '不能手工关闭未完成业务'},
    {'action': 'snooze', 'note': '日期过早', 'until': '2026-09-14'},
    {'action': 'snooze', 'note': '日期过远', 'until': '2028-09-14'},
    {'action': 'snooze', 'note': '没有提醒日期'},
    {'action': 'read', 'until': '2026-09-20'},
    {'action': 'followup', 'note': ' '},
    {'action': 'followup', 'note': '测试冒充身份', 'actor': 'someone'},
])
def test_action_validation(client, fields):
    build(client)
    row = scan(client)[0]
    post(client, API + '/' + row['id'] + '/action', command(row, **fields), 422)
    assert scan(client)[0] == row


def test_source_changes_before_user_action_are_rechecked(client):
    source = build(client)
    row = scan(client)[0]
    complete(client, source, 'review')
    reminder(client, row, 'snooze', note='不能延期已完成事项', until='2026-09-20', status=409)
    assert scan(client)[0]['data']['status'] == 'closed'


def test_restart_restore_export_preserves_history_and_dedupe(client, setup, tmp_path):
    source = build(client)
    row = reminder(client, scan(client)[0], 'followup', note='离线跟进记录应完整保留')
    root = setup[2]
    again = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    engine = again.state.reminders.domains['admin']
    assert engine.scan() == 0
    assert engine.list() == [row]
    bundle = engine.store.export()
    restored = Workflows(tmp_path / 'restored', 'admin', today=lambda: date(2026, 9, 14))
    restored.store.restore_empty(bundle)
    followup = Reminders(restored)
    assert followup.scan() == 0
    assert followup.list() == [row]
    exported = restored.export_case(source['id'])['payload']
    assert exported['reminders'] == [row]
    assert len(exported['reminder_events']) == row['version']


def test_two_scanners_and_same_command_concurrency(client, setup):
    build(client)
    engine = setup[1].state.reminders.domains['admin']
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: engine.scan(), range(2)))
    row = engine.list()[0]
    assert row['data']['notification_count'] == 1
    body = ReminderAction(**command(row, action='followup', note='并发重复请求仅记录一次'))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: engine.act(row['id'], body, 'admin'), range(2)))
    assert results[0] == results[1]
    assert sum(h['action'] == 'followup' for h in results[0]['data']['history']) == 1


def test_failed_domain_does_not_close_existing_or_stop_others(client, setup, monkeypatch):
    build(client)
    runner = setup[1].state.reminders
    row = scan(client)[0]
    def fail():
        raise OSError('PRIVATE_DATA_MUST_NOT_LEAK')
    monkeypatch.setattr(runner.domains['admin'], 'scan', fail)
    runner.tick()
    assert runner.status()['failed_domains'] == ['admin']
    assert 'PRIVATE' not in str(runner.status())
    assert runner.domains['admin'].list() == [row]


def test_missing_source_remains_attention_not_business_completion(client, setup):
    build(client)
    row = scan(client)[0]
    engine = setup[1].state.reminders.domains['admin']
    # Simulate an inconsistent restored source by changing only this synthetic reference.
    with engine.store.connect() as db:
        data = {**row['data'], 'case_id': 'missing-source-fixture'}
        engine.workflow._replace(db, row, data, 'test.source-mismatch')
    rows = scan(client)
    broken = next(r for r in rows if r['id'] == row['id'])
    assert broken['data']['status'] == 'source_missing' and broken['data']['unread']
    assert broken['data']['trigger_reason'] == 'source_missing'
    assert broken['data']['next_action'] == '核对原办理记录是否已恢复，不要把提醒当作办结。'
    assert broken['data']['trigger_count'] == 2
    assert scan(client) == rows
    reminder(client, broken, 'read', status=409)


def test_lifespan_background_scans_without_browser_and_stops(client, setup):
    source = build(client)
    app = setup[1]
    app.state.reminders.interval = 0.05
    # No refresh API: the app lifecycle must create the durable notification itself.
    with TestClient(app, base_url='http://127.0.0.1'):
        deadline = monotonic() + 5
        while not app.state.reminders.domains['admin'].list() and monotonic() < deadline:
            sleep(0.02)
        rows = app.state.reminders.domains['admin'].list()
        assert len(rows) == 1 and rows[0]['data']['notification_count'] == 1
        assert app.state.reminders.running
        complete(client, source, 'review')
        deadline = monotonic() + 5
        while app.state.reminders.domains['admin'].list()[0]['data']['status'] != 'closed' and monotonic() < deadline:
            sleep(0.02)
        assert app.state.reminders.domains['admin'].list()[0]['data']['status'] == 'closed'
    assert not app.state.reminders.running
    assert not app.state.reminders.failures


def test_production_domain_local_restore(tmp_path):
    from core.workflow_models import TemplateCreate, TemplateAction, CaseCreate
    from uuid import uuid4
    engine = Workflows(tmp_path / 'original', 'people', mode='production', today=lambda: date(2026, 9, 14))
    spec = definition()
    t = engine.create_template(TemplateCreate(key=str(uuid4()), definition=spec), 'admin')
    t = engine.act_template(t['id'], TemplateAction(key=str(uuid4()), version=t['version'], action='publish', confirmed=True, note='虚构业务演练'), 'admin')
    engine.create_case(CaseCreate(key=str(uuid4()), template_id=t['id'], title='虚构职能跟进', synthetic=False), 'admin')
    reminders = Reminders(engine)
    reminders.scan()
    target = Workflows(tmp_path / 'restored', 'people', mode='production', today=lambda: date(2026, 9, 14))
    target.store.restore_empty(engine.store.export())
    assert Reminders(target).list() == reminders.list()
    assert target.store.path.name == 'records.sqlite3'
