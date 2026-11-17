"""Native employee follow-up reflects current settlement facts, not read/approval state."""
from fastapi.testclient import TestClient
from app import create_app
from core.store import encoded
from tests.conftest import PASSWORD
from tests.test_flows import completion, cmd, post
from tests.test_offboarding_expenses import departure, unchanged
from tests.test_offboarding_settlement import reviewed, check, finish, paid_obligation
from tests import test_obligations as obligations

STEP = 'offboarding_settlement'
BASE = '/api/reminders/people'


def scan(c):
    return post(c, BASE + '/refresh', {})


def notice(c, p):
    rows = [r for r in scan(c) if r['data'].get('step') == STEP and r['data']['case_id'] == p['id']]
    assert len(rows) == 1, 'Missing employee-owned persistent settlement reminder'
    return rows[0]


def test_missing_ledger_notifies_without_sop_and_reading_is_pure(client, setup):
    p = departure(client)
    assert not check(client, p)['ready']
    first = notice(client, p)
    assert first['data']['source_type'] == 'employee'
    assert first['data']['status'] == 'open' and first['data']['unread']
    assert first['data']['due'] == p['data']['end']
    assert '结算' in first['data']['title']
    assert notice(client, p) == first
    before = unchanged(setup[1])
    feed = client.get(BASE + '/attention').json()['items']
    assert any('结算' in r['title'] for r in feed)
    assert client.get(BASE).status_code == 200
    assert unchanged(setup[1]) == before


def test_marking_read_does_not_close_or_clear_the_business_guard(client):
    p = departure(client); first = notice(client, p)
    read = post(client, BASE + '/' + first['id'] + '/action?source=employee', cmd(first, action='read'))
    assert read['data']['status'] == 'open' and not read['data']['unread']
    assert notice(client, p) == read
    assert not check(client, p)['ready']
    finish(client, p, 409)


def test_current_zero_review_closes_and_new_owned_debt_reopens_same_record(client):
    p = departure(client); first = notice(client, p)
    reviewed(client, p)
    closed = notice(client, p)
    assert closed['id'] == first['id'] and closed['data']['status'] == 'closed'
    assert check(client, p)['ready']
    obligations.active(client, employee_id=p['id'], employee_category='compensation', party=p['data']['name'])
    reopened = notice(client, p)
    assert reopened['id'] == first['id'] and reopened['data']['status'] == 'open'
    assert reopened['data']['generation'] > closed['data']['generation']
    assert reopened['data']['trigger_reason'] == 'source_changed'
    assert not check(client, p)['ready']
    assert notice(client, p) == reopened
    finish(client, p, 409)


def test_paid_financial_sources_close_only_after_explicit_review_and_departure_stays_closed(client):
    p = departure(client); first = notice(client, p)
    paid_obligation(client, p)
    assert notice(client, p)['data']['status'] == 'open'
    reviewed(client, p, {'compensation': '200'})
    assert notice(client, p)['data']['status'] == 'closed'
    done = finish(client, p)
    final = notice(client, done)
    assert final['id'] == first['id'] and final['data']['status'] == 'closed'
    assert notice(client, done) == final


def test_same_name_employee_ownership_and_corrupt_original_never_close_pending(client, setup):
    first = departure(client); second = departure(client)
    assert first['data']['name'] == second['data']['name']
    a = notice(client, first); b = notice(client, second)
    assert a['id'] != b['id']
    plan = reviewed(client, first)
    assert notice(client, first)['data']['status'] == 'closed'
    assert notice(client, second)['data']['status'] == 'open'
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        original = store.get(plan['data']['originals'][0], db)
        original['data']['content_base64'] = 'YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    reopened = notice(client, first)
    assert reopened['id'] == a['id'] and reopened['data']['status'] == 'open'
    assert '核对' in reopened['data']['title']
    finish(client, first, 409)


def test_source_projection_reads_do_not_write_or_copy_originals(client, setup):
    p = departure(client); reviewed(client, p)
    service = setup[1].state.domains['people_admin'].offboarding_settlement
    before = unchanged(setup[1])
    with service.store.connect() as db:
        definitions, steps = service.reminder_steps(service.store.get(p['id'], db), db)
    assert definitions == [{'key': STEP, 'title': '核对工资、补偿和借款结算'}]
    assert steps[STEP]['status'] == 'done'
    assert not any(key in steps[STEP] for key in ('content_base64', 'items', 'amount', 'payroll', 'financial', 'originals'))
    assert unchanged(setup[1]) == before


def test_missing_wiring_is_visible_pending_not_silently_done(client, setup):
    p = departure(client)
    setup[1].state.domains['people_admin'].offboarding_settlement = None
    row = notice(client, p)
    assert row['data']['status'] == 'open'
    assert '结算' in row['data']['title']


def test_restart_keeps_pending_reminder_identity_history_and_deduplication(client, setup):
    p = departure(client); first = notice(client, p)
    read = post(client, BASE + '/' + first['id'] + '/action?source=employee', cmd(first, action='read'))
    app = create_app(setup[2], password=PASSWORD, today=setup[1].state.domains['people_admin'].today)
    restored = TestClient(app, base_url='http://127.0.0.1')
    try:
        login = restored.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
        assert login.status_code == 200
        restored.headers['x-csrf-token'] = login.json()['csrf']
        row = notice(restored, p)
        assert row == read and row['data']['status'] == 'open'
        assert not check(restored, p)['ready']
        finish(restored, p, 409)
    finally:
        restored.close()
