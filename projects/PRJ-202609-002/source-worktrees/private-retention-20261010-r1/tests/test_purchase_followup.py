"""Formal native-purchase follow-up; fictional data, no external execution."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.reminders import Reminders, ReminderAction
from core.store import Conflict, encoded
from tests.conftest import PASSWORD
from tests.test_flows import request, cmd, post, completion
from tests.test_purchases import plan, quoted, approved, ordered, receive, operation, upload, BASE
from tests.test_cashbook import received, confirmed, allocate, settle, proof, check, RECON
from tests.test_purchase_amendments import archived, refresh, reopen, reverse
from tests.test_purchase_references import contract, options, link, receipt_fixture


def purchase_engine(app):
    native = [engine for domain, engine in app.state.reminders.additional
              if domain == 'admin' and engine.source_type == 'purchase']
    assert len(native) == 1, 'Exactly one native purchase follow-up must be registered.'
    return native[0]


@pytest.fixture
def followup(setup):
    return purchase_engine(setup[1])


def rows(engine, *, open_only=False):
    assert engine is not None, 'Native purchase follow-up is not registered.'
    engine.scan()
    values = engine.list()
    return [row for row in values if row['data']['status'] in {'open', 'scheduled', 'snoozed'}] if open_only else values


def pending(engine, purchase, stage):
    values = [row for row in rows(engine, open_only=True) if row['data']['case_id'] == purchase['id']]
    assert len(values) == 1, values
    assert values[0]['data']['step'] == stage
    return values[0]


def act(engine, row, action, **values):
    return engine.act(row['id'], ReminderAction(**cmd(row, action=action, **values)), 'admin')


def business(app):
    service = app.state.domains['people_admin']
    values = []
    for store in [service.admin, service.people, app.state.cashbook.store,
                  app.state.domains['legal'].store, *[w.store for w in app.state.workflows.values()]]:
        with store.connect() as db:
            records = [dict(row) for row in db.execute("SELECT * FROM records WHERE kind != 'purchase_reminder' ORDER BY id")]
            identifiers = {row['id'] for row in records}
            events = [dict(row) for row in db.execute('SELECT * FROM events ORDER BY seq') if row['object_id'] in identifiers]
            values.append([records, events])
    return encoded(values)


def test_native_purchase_adapter_registered(followup):
    assert followup is not None, 'Native procurement has only transient checks, not durable follow-up.'


def test_one_next_stage_without_sop_and_read_is_not_approval(client, setup, followup):
    p = plan(client)
    before = business(setup[1])
    row = pending(followup, p, 'selection')
    assert row['data']['source_type'] == 'purchase'
    # Fictional plan's intended deadline is the request fixture deadline.
    setup[1].state.domains['people_admin'].today = lambda: date.fromisoformat(row['data']['due'])
    row = pending(followup, p, 'selection')
    assert row['data']['status'] == 'open'
    row = act(followup, row, 'read')
    assert not row['data']['unread'] and row['data']['status'] == 'open'
    assert business(setup[1]) == before
    assert refresh(client, p)['data']['procurement']['approval'] is None


def test_legacy_generic_records_are_not_procurement(client, followup):
    request(client, 'purchase')
    request(client, 'asset')
    assert rows(followup) == []


def test_progress_closes_prior_reminder_without_marking_later_complete(client, setup, followup):
    p = plan(client)
    first = pending(followup, p, 'selection')
    p = operation(client, p, 'quotes', supplier='测试供应商甲', reference='TEST-REM-QUOTE', valid_until='2026-09-30',
                  prices=[{'line_id': 'computer', 'unit_price': '100'}])
    p = operation(client, p, 'select', quote_id=p['data']['procurement']['quotes'][0]['id'], selection_reason='虚构选用依据')
    approval = pending(followup, p, 'approval')
    assert followup.store.get(first['id'])['data']['closed_reason'] == 'done'
    p = operation(client, p, 'approve', approval_reference='TEST-REM-APPROVAL')
    pending(followup, p, 'order')
    p = operation(client, p, 'order', reference='TEST-REM-ORDER', due='2026-09-20')
    delivery = pending(followup, p, 'delivery')
    assert delivery['data']['status'] == 'scheduled'
    assert not any(row['data']['step'] in {'posting', 'financial', 'archive'} for row in rows(followup))
    assert followup.store.get(approval['id'])['data']['closed_reason'] == 'done'
    assert setup[1].state.workflows['admin'].store.list('workflow_case') == []


@pytest.mark.parametrize('day,status,level,count', [
    ('2026-09-16', 'scheduled', 'upcoming', 0),
    ('2026-09-17', 'open', 'upcoming', 1),
    ('2026-09-20', 'open', 'due', 1),
    ('2026-09-21', 'open', 'overdue', 1),
    ('2026-09-27', 'open', 'escalated', 1),
])
def test_delivery_three_day_notice_and_late_levels(client, setup, followup, day, status, level, count):
    p = ordered(client)
    setup[1].state.domains['people_admin'].today = lambda: date.fromisoformat(day)
    row = pending(followup, p, 'delivery')
    assert (row['data']['status'], row['data']['level'], row['data']['notification_count']) == (status, level, count)
    assert rows(followup) == rows(followup)


def test_snooze_and_resume_never_change_supplier_deadline(client, setup, followup):
    p = ordered(client)
    setup[1].state.domains['people_admin'].today = lambda: date(2026, 9, 20)
    row = pending(followup, p, 'delivery')
    row = act(followup, row, 'snooze', note='虚构已电话跟进，明天再核对', until='2026-09-22')
    assert row['data']['due'] == '2026-09-20' and row['data']['status'] == 'snoozed'
    row = act(followup, row, 'resume', note='虚构提前继续跟进')
    assert row['data']['status'] == 'open' and row['data']['unread']
    assert refresh(client, p) == p


def test_expired_quote_reopens_selection_before_order(client, setup, followup):
    p = approved(client)
    pending(followup, p, 'order')
    setup[1].state.domains['people_admin'].today = lambda: date(2026, 10, 1)
    row = pending(followup, p, 'selection')
    old = next(r for r in rows(followup) if r['data']['step'] == 'order')
    assert old['data']['status'] == 'closed' and old['data']['closed_reason'] == 'blocked'
    assert refresh(client, p) == p  # No automatic revocation or changed approval.
    act(followup, row, 'followup', note='虚构报价需在原台账重新办理')


def test_post_order_expiry_does_not_reopen_quote(client, setup, followup):
    p = ordered(client)
    setup[1].state.domains['people_admin'].today = lambda: date(2026, 10, 1)
    assert pending(followup, p, 'delivery')['data']['level'] == 'escalated'


def test_new_receipt_resets_snooze_but_unrelated_original_does_not(client, setup, followup):
    p = ordered(client)
    setup[1].state.domains['people_admin'].today = lambda: date(2026, 9, 20)
    row = pending(followup, p, 'delivery')
    row = act(followup, row, 'snooze', note='虚构稍后跟进到货', until='2026-09-22')
    generation = row['data']['generation']
    p = upload(client, p, raw=b'Unrelated fictional supplementary original')
    assert pending(followup, p, 'delivery') == row
    p = receive(client, p, '1')
    updated = pending(followup, p, 'delivery')
    assert updated['data']['generation'] > generation and updated['data']['status'] == 'open'
    assert updated['data']['snoozed_until'] is None


def test_finance_then_archive_and_completed_is_only_native_fact(client, setup, followup):
    p = received(client)
    before = business(setup[1])
    pending(followup, p, 'financial')
    assert business(setup[1]) == before
    cash = confirmed(client)
    allocate(client, cash, p)
    settle(client, p, invoice_exception='虚构无票核准', contract_exception='虚构小额无需合同')
    p = refresh(client, p)
    pending(followup, p, 'archive')
    p = operation(client, p, 'archive')
    assert rows(followup, open_only=True) == []
    assert all(row['data']['status'] == 'closed' for row in rows(followup))


def test_archived_financial_reopen_is_new_attention_not_overwritten_history(client, followup):
    p, _cash = archived(client)
    assert rows(followup) == []
    post(client, RECON + p['id'] + '/reopen', cmd(p, occurred_on='2026-09-14',
         note='虚构重新核对付款依据', evidence_ids=p['data']['originals'], confirmed=True))
    p = refresh(client, p)
    pending(followup, p, 'financial')


def test_receipt_correction_reopens_delivery_and_keeps_finance_blocked(client, followup):
    p = received(client)
    financial = pending(followup, p, 'financial')
    reopen(client, p)
    p = reverse(client, refresh(client, p), 'correct-receipt')
    pending(followup, p, 'delivery')
    old = followup.store.get(financial['id'])
    assert old['data']['status'] == 'closed' and old['data']['closed_reason'] == 'blocked'


def test_changed_cash_requires_financial_review_and_no_business_writes(client, setup, followup):
    p, cash = archived(client)
    assert rows(followup) == []
    proof(client, cash)  # Source version changed; original allocation is now stale.
    before = business(setup[1])
    pending(followup, p, 'financial')
    assert business(setup[1]) == before
    assert refresh(client, p)['data']['status'] == 'archived'
    assert not check(client, p)['settled_current']


def test_cancelled_purchase_closes_reminders_not_legacy_status(client, followup):
    p = plan(client)
    first = pending(followup, p, 'selection')
    p = operation(client, p, 'cancel')
    assert rows(followup, open_only=True) == []
    assert followup.store.get(first['id'])['data']['closed_reason'] == 'cancelled'


def test_stale_action_is_rechecked_and_rolled_back(client, followup):
    p = approved(client)
    row = pending(followup, p, 'order')
    p = operation(client, p, 'order', reference='TEST-REM-STALE', due='2026-09-20')
    with pytest.raises(Conflict):
        act(followup, row, 'snooze', note='虚构旧步骤不能延期', until='2026-09-22')
    assert pending(followup, p, 'delivery')['data']['status'] == 'scheduled'


def test_domain_failure_keeps_existing_and_does_not_stop_other_scans(client, setup, followup, monkeypatch):
    p = plan(client)
    before = rows(followup)
    def fail(*args):
        raise OSError('PRIVATE_PATH_NOT_EXPOSED')
    monkeypatch.setattr(followup.workflow.observer, 'stage', fail)
    setup[1].state.reminders.tick()
    assert setup[1].state.reminders.failures == ['admin']
    assert followup.list() == before
    assert 'PRIVATE' not in str(setup[1].state.reminders.status())


def test_two_scanners_and_same_key_no_duplicate_followup(client, followup):
    p = plan(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: followup.scan(), range(2)))
    row = pending(followup, p, 'selection')
    body = ReminderAction(**cmd(row, action='followup', note='虚构重复请求只记一次'))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: followup.act(row['id'], body, 'admin'), range(2)))
    assert results[0] == results[1]
    assert sum(h['action'] == 'followup' for h in results[0]['data']['history']) == 1


def test_app_lifecycle_without_browser_persists_and_stops(client, setup, followup):
    p = received(client)
    app = setup[1]
    app.state.reminders.interval = 0.05
    with TestClient(app, base_url='http://127.0.0.1'):
        deadline = monotonic() + 6
        while not followup.list() and monotonic() < deadline:
            sleep(0.02)
        row = pending(followup, p, 'financial')
        assert row['data']['status'] == 'open'
        assert app.state.reminders.running
    assert not app.state.reminders.running


def test_isolated_restart_and_empty_admin_restore_preserve_reminders(client, setup, tmp_path, followup):
    p = plan(client)
    first = pending(followup, p, 'selection')
    first = act(followup, first, 'followup', note='虚构采购跟进已留存')
    again = create_app(setup[2], password=PASSWORD, today=lambda: date(2026, 9, 14))
    restarted = purchase_engine(again)
    assert restarted.scan() == 0 and restarted.list() == followup.list()
    fresh = tmp_path / 'fresh-isolated'
    fresh.mkdir()
    (fresh / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    restored_app = create_app(fresh, password=PASSWORD, today=lambda: date(2026, 9, 14))
    restored_app.state.domains['people_admin'].admin.restore_empty(followup.store.export())
    restored = purchase_engine(restored_app)
    assert restored.scan() == 0 and restored.list() == restarted.list()
    assert restored.list()[0]['data']['history'][-1]['note'] == '虚构采购跟进已留存'


def test_dates_not_parseable_fail_without_closing_other_sources(client, setup, followup):
    p = plan(client)
    before = rows(followup)
    with followup.store.connect() as db:
        d = deepcopy(p['data'])
        d['due'] = 'bad-restore-fixture'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(d), p['id']))
    with pytest.raises(ValueError):
        followup.scan()
    assert followup.list() == before


@pytest.mark.parametrize('damage', ['owner', 'bytes'])
def test_invalid_purchase_original_reopens_record_review_not_completion(client, setup, followup, damage):
    import base64
    p = ordered(client)
    delivery = pending(followup, p, 'delivery')
    identifier = p['data']['procurement']['plans'][-1]['evidence_ids'][0]
    different_owner = request(client, 'asset')['id'] if damage == 'owner' else None
    with followup.store.connect() as db:
        row = followup.store.get(identifier, db)
        d = deepcopy(row['data'])
        if damage == 'owner':
            d['owner_id'] = different_owner
        else:
            d['content_base64'] = base64.b64encode(b'Corrupted fictional source').decode('ascii')
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(d), identifier))
    pending(followup, p, 'record')
    old = followup.store.get(delivery['id'])['data']
    assert old['status'] == 'closed' and old['closed_reason'] == 'blocked'


def test_missing_original_is_record_attention_and_keeps_old_followup_history(client, setup, followup):
    p = ordered(client)
    old = pending(followup, p, 'delivery')
    original_id = p['data']['originals'][0]
    with followup.store.connect() as db:
        db.execute('UPDATE records SET id=? WHERE id=?', ('inconsistent-restore-fixture', original_id))
    pending(followup, p, 'record')
    retained = followup.store.get(old['id'])['data']
    assert retained['status'] == 'closed' and retained['closed_reason'] == 'blocked'
    assert retained['history'][:len(old['data']['history'])] == old['data']['history']


def test_missing_typed_purchase_is_attention_not_closed_business(client, followup):
    p = plan(client)
    row = pending(followup, p, 'selection')
    # Inconsistent isolated restore: source no longer has its typed owner.
    with followup.store.connect() as db:
        db.execute("UPDATE records SET kind='fixture_unavailable' WHERE id=?", (p['id'],))
    rows(followup)
    missing = followup.store.get(row['id'])['data']
    assert missing['status'] == 'source_missing' and missing['unread']
    with pytest.raises(Conflict):
        act(followup, followup.store.get(row['id']), 'read')


def test_new_payment_changes_financial_attention_and_preserves_business(client, setup, followup):
    p = received(client)
    row = pending(followup, p, 'financial')
    row = act(followup, row, 'snooze', note='虚构等待付款依据', until='2026-09-16')
    cash = confirmed(client)
    allocate(client, cash, p)
    before = business(setup[1])
    updated = pending(followup, p, 'financial')
    assert updated['data']['status'] == 'open' and updated['data']['unread']
    assert updated['data']['generation'] == row['data']['generation'] + 1
    assert updated['data']['snoozed_until'] is None
    assert business(setup[1]) == before


def test_approved_plan_revision_restarts_selection_and_preserves_old_followup(client, followup):
    p = approved(client)
    old = pending(followup, p, 'order')
    old = act(followup, old, 'followup', note='虚构旧批准后的订单跟进')
    p = operation(client, p, 'plan', purpose='虚构经本人重新核对的需求', budget='250', lines=[{
        'line_id': 'computer', 'description': '测试电脑', 'specification': '修改后的测试配置',
        'category': 'asset', 'quantity': '2', 'unit': '台', 'estimated_unit_price': '100'}])
    pending(followup, p, 'selection')
    retained = followup.store.get(old['id'])['data']
    assert retained['status'] == 'closed' and retained['closed_reason'] == 'blocked'
    assert any(h.get('note') == '虚构旧批准后的订单跟进' for h in retained['history'])


@pytest.mark.parametrize('damaged', [False, True])
def test_receipt_original_drift_requires_financial_review_but_clean_contract_archive_does_not(
        client, setup, followup, damaged):
    receipt_engine, _identifier, _fields, path = receipt_fixture(setup[2])
    try:
        p = received(client)
        source = contract(client)
        p = link(client, p, options(client, p, 'contract')['items'][0])
        p = link(client, p, options(client, p, 'receipt')['items'][0])
        allocate(client, confirmed(client), p)
        settle(client, p)
        p = operation(client, refresh(client, p), 'archive')
        assert rows(followup) == []
        source = post(client, '/api/legal/records/' + source['id'] + '/complete', completion(source))
        post(client, '/api/legal/records/' + source['id'] + '/archive', completion(source))
        assert rows(followup) == []
        if damaged:
            path.write_bytes(b'Changed fictional receipt original')
            pending(followup, p, 'financial')
            assert not check(client, p)['settled_current']
    finally:
        receipt_engine.dispose()


def test_snooze_elapsed_and_repeated_scan_not_duplicate_notifications(client, setup, followup):
    p = received(client)
    row = pending(followup, p, 'financial')
    count = row['data']['notification_count']
    row = act(followup, row, 'snooze', note='虚构两天后继续核对', until='2026-09-16')
    assert pending(followup, p, 'financial') == row
    setup[1].state.domains['people_admin'].today = lambda: date(2026, 9, 16)
    updated = pending(followup, p, 'financial')
    assert updated['data']['status'] == 'open' and updated['data']['notification_count'] == count + 1
    assert pending(followup, p, 'financial') == updated


def test_restore_keeps_cash_native_allocations_not_false_financial_approval(client, setup, tmp_path, followup):
    p = received(client)
    pending(followup, p, 'financial')
    cash = confirmed(client)
    allocate(client, cash, p)
    pending(followup, p, 'financial')
    root = tmp_path / 'complete-owned-restore'
    root.mkdir()
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    restored_app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    source = setup[1].state.domains['people_admin']
    restored = restored_app.state.domains['people_admin']
    restored.admin.restore_empty(source.admin.export())
    restored.people.restore_empty(source.people.export())
    restored_app.state.cashbook.store.restore_empty(setup[1].state.cashbook.store.export())
    engine = purchase_engine(restored_app)
    assert engine.scan() == 0 and engine.list() == followup.list()
    with restored.admin.connect() as db:
        summary = restored_app.state.cashbook.summary(restored.admin.get(p['id'], db), db)
        assert summary['net_paid'] == '200.00' and summary['settled_current'] is False


def test_missing_linked_cash_is_financial_attention_not_still_completed(client, setup, followup):
    p, cash = archived(client)
    assert rows(followup) == []
    with setup[1].state.cashbook.store.connect() as db:
        db.execute("UPDATE records SET kind='fixture_cash_unavailable' WHERE id=?", (cash['id'],))
    pending(followup, p, 'financial')
    # The existing detail route refuses a missing typed cash source (404).
    # Assert the untouched procurement directly instead of assuming GET succeeds.
    assert client.get(BASE + p['id']).status_code == 404
    assert setup[1].state.domains['people_admin'].admin.get(p['id']) == p
