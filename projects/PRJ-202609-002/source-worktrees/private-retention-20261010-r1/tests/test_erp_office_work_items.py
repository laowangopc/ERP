"""Fictional checks queued until the complete phase-1 source freeze.

The injected local identity is not real OIDC/Core application authorization,
browser acceptance, CSRF acceptance or production evidence.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from pathlib import Path
import sqlite3
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from core.erp_attribution import token
from core.erp_office_work_items import OfficeWorkItems, PREFIX
from core.store import Conflict, Missing
from tests.test_erp_authority import guarded_erp, all_exports
from tests.test_erp_office_attribution import scoped_attribution, headers


@pytest.fixture
def private_work(scoped_attribution):
    c = scoped_attribution
    c.work = OfficeWorkItems(c.office, c.base.attribution, c.base.erp.business_links)
    app = FastAPI()

    @app.middleware('http')
    async def identity_header(request, call_next):
        request.state.sid = request.headers.get('x-test-identity', 'staff')
        return await call_next(request)

    @app.exception_handler(Conflict)
    async def conflict(request, error):
        return JSONResponse({'detail': str(error)}, status_code=409)

    @app.exception_handler(Missing)
    async def missing(request, error):
        return JSONResponse({'detail': str(error)}, status_code=404)

    app.include_router(c.work.router)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        c.client = client
        yield c


def reference(row):
    return {'kind': row['kind'], 'id': row['id'], 'version': row['version'], 'source_fingerprint': token(row)}


def create_body(source=None, **values):
    body = {'title': '虚构个人跟进工作项', 'domain': 'shared', 'priority': 'normal',
            'synthetic': True, 'key': str(uuid4())}
    if source:
        body.update(business_source=reference(source), link_reason='虚构对照原单建立跟进关系')
    return body | values


def create(case, source=None, *, person='staff', **values):
    result = case.client.post(PREFIX, json=create_body(source, **values), headers=headers(person))
    assert result.status_code == 200, result.text
    return result.json()


def status_body(row, **values):
    return {'version': row['version'], 'key': str(uuid4()), 'status': 'in_progress', 'note': '虚构核对当前进度'} | values


def test_creation_pins_server_identity_and_new_owned_records_do_not_adopt_old_seed_tasks(private_work):
    c = private_work
    row = create(c)
    assert row['data']['created_by'] == c.base.auth.staff['username']
    assert row['data']['office_owner']['actor'] == c.base.auth.staff['username']
    result = c.client.get(PREFIX)
    assert result.status_code == 200 and [r['id'] for r in result.json()['items']] == [row['id']]
    for old in c.base.erp.store.list('erp_work_item'):
        if old['id'] != row['id']:
            assert c.client.get(PREFIX + '/' + old['id']).status_code == 404


def test_own_workitem_does_not_grant_other_employees_or_reviewers_access(private_work):
    c = private_work
    row = create(c, c.own_submitted)
    for person in ('other', 'reviewer', 'operator'):
        assert c.client.get(PREFIX, headers=headers(person)).json()['items'] == []
        assert c.client.get(PREFIX + '/' + row['id'], headers=headers(person)).status_code == 404
        assert c.client.post(PREFIX + '/' + row['id'] + '/status', json=status_body(row), headers=headers(person)).status_code == 404
    assert c.client.get(PREFIX + '/' + row['id'], headers=headers('admin')).status_code == 200


@pytest.mark.parametrize('extra', [{'office_owner': {'actor': 'platform:other'}}, {'created_by': 'platform:other'},
    {'tenant_id': 'different'}, {'business_source': {'kind': 'reimbursement', 'id': str(uuid4()), 'version': 1,
        'source_fingerprint': 'a'*64, 'source_snapshot': {'amount': '0.01'}}}])
def test_browser_cannot_supply_owner_tenant_or_native_source_snapshot(private_work, extra):
    c = private_work
    before = all_exports(c.base)
    assert c.client.post(PREFIX, json=create_body() | extra).status_code == 422
    assert all_exports(c.base) == before


@pytest.mark.parametrize('name', ('other', 'foreign'))
def test_atomic_create_with_inaccessible_source_writes_no_item_receipt_or_audit(private_work, name):
    c = private_work
    before = all_exports(c.base)
    assert c.client.post(PREFIX, json=create_body(getattr(c, name))).status_code == 404
    assert all_exports(c.base) == before


def test_wrong_source_version_or_domain_rolls_back_create(private_work):
    c = private_work
    body = create_body(c.own)
    body['business_source']['version'] = 99
    before = all_exports(c.base)
    assert c.client.post(PREFIX, json=body).status_code == 409
    body = create_body(c.own, domain='admin')
    assert c.client.post(PREFIX, json=body).status_code == 409
    assert all_exports(c.base) == before


def test_metadata_and_followup_keep_before_snapshots_and_do_not_alter_native_sources(private_work):
    c = private_work
    native = (c.base.finance.store.export(), c.base.people.admin.export())
    row = create(c, c.own)
    changed = c.client.post(PREFIX + '/' + row['id'] + '/edit', json={
        'version': row['version'], 'key': str(uuid4()), 'title': '更正后虚构工作项',
        'priority': 'high', 'due_date': '2026-11-08', 'source': '本人日常事项',
        'reason': '虚构调整跟进期限和优先级', 'synthetic': True})
    assert changed.status_code == 200
    done = c.client.post(PREFIX + '/' + row['id'] + '/status', json=status_body(changed.json(), status='completed'))
    assert done.status_code == 200
    history = done.json()['data']['history']
    assert len(history) == 2
    assert history[0]['before']['title'] == row['data']['title']
    assert history[1]['before']['status'] == 'pending'
    assert history[-1]['actor_identity']['actor'] == c.base.auth.staff['username']
    assert (c.base.finance.store.export(), c.base.people.admin.export()) == native


def test_invalid_deadline_or_stale_work_version_cannot_append_history(private_work):
    c = private_work
    row = create(c)
    before = all_exports(c.base)
    invalid = {'version': row['version'], 'key': str(uuid4()), 'title': row['data']['title'],
        'due_date': '2026-02-30', 'reason': '虚构更正期限', 'synthetic': True}
    assert c.client.post(PREFIX + '/' + row['id'] + '/edit', json=invalid).status_code == 422
    assert c.client.post(PREFIX + '/' + row['id'] + '/status', json=status_body(row, version=99)).status_code == 409
    assert all_exports(c.base) == before


def test_work_list_pagination_search_and_cursor_are_bound_to_own_scope(private_work):
    c = private_work
    own = [create(c, title='虚构分页事项' + str(i)) for i in range(4)]
    other = create(c, person='other')
    first = c.client.get(PREFIX, params={'limit': 2, 'q': '分页'}).json()
    second = c.client.get(PREFIX, params={'limit': 2, 'q': '分页', 'before': first['next']}).json()
    assert {r['id'] for r in first['items']}.isdisjoint(r['id'] for r in second['items'])
    assert len(first['items']) + len(second['items']) == len(own)
    assert c.client.get(PREFIX, params={'before': other['id']}).status_code == 404


def test_source_choices_use_native_current_scope_and_reject_private_cursor(private_work):
    c = private_work
    row = create(c)
    url = PREFIX + '/' + row['id'] + '/source-options'
    result = c.client.get(url, params={'kind': 'reimbursement', 'limit': 1})
    assert result.status_code == 200 and result.json()['next']
    assert 'TEST-PRIVATE-DRAFT' not in result.text and 'TEST-OTHER-SUBMITTED' not in result.text
    assert c.client.get(url, params={'kind': 'reimbursement', 'before': c.other['id']}).status_code == 404
    values = c.client.get(url, params={'kind': 'reimbursement', 'q': 'OWN-DRAFT'}).json()['items']
    assert len(values) == 1 and values[0]['source_fingerprint'] == token(c.own)


def test_source_reassociation_reuses_native_link_validation_and_preserves_old_relation(private_work):
    c = private_work
    row = create(c, c.own)
    result = c.client.post(PREFIX + '/' + row['id'] + '/links', json={
        'version': row['version'], 'key': str(uuid4()), 'business_source': reference(c.own_submitted),
        'reason': '虚构改为跟进另一张本人申请'})
    assert result.status_code == 200
    data = result.json()['data']
    assert data['links']['business_source']['id'] == c.own_submitted['id']
    assert data['history'][-1]['before']['links']['business_source']['id'] == c.own['id']
    assert data['history'][-1]['actor_identity']['actor'] == c.base.auth.staff['username']


def test_native_source_drift_is_flagged_without_rewriting_work_history(private_work):
    c = private_work
    row = create(c, c.own)
    before = c.base.erp.store.export()
    c.base.finance.store.change(c.own['id'], 1, 'fixture-change', str(uuid4()), {},
        lambda row, db: row['data'] | {'facts': row['data']['facts'] | {'title': '虚构已更正原单'}})
    result = c.client.get(PREFIX + '/' + row['id'])
    assert result.status_code == 200
    source = result.json()['data']['links']['business_source']
    assert source['needs_recheck'] and source['source_snapshot']['title'] != source['current']['title']
    assert c.base.erp.store.export() == before


def test_demotion_masks_current_and_historical_source_snapshots_but_keeps_stored_originals(private_work):
    c = private_work
    row = create(c, c.other_submitted, person='reviewer')
    updated = c.client.post(PREFIX + '/' + row['id'] + '/status', json=status_body(row), headers=headers('reviewer'))
    assert updated.status_code == 200
    raw = c.base.erp.store.get(row['id'])
    c.base.auth.sessions['reviewer']['roles'] = ['BUSINESS_USER']
    result = c.client.get(PREFIX + '/' + row['id'], headers=headers('reviewer'))
    assert result.status_code == 200
    assert 'TEST-OTHER-SUBMITTED' not in result.text and '900.00' not in result.text
    assert result.json()['data']['links']['business_source']['available'] is False
    assert result.json()['data']['history'][0]['before']['links']['business_source']['available'] is False
    assert c.base.erp.store.get(row['id']) == raw


def test_unlinking_an_inaccessible_source_keeps_redacted_history_and_raw_audit(private_work):
    c = private_work
    row = create(c, c.other_submitted, person='reviewer')
    c.base.auth.sessions['reviewer']['roles'] = ['BUSINESS_USER']
    result = c.client.post(PREFIX + '/' + row['id'] + '/links', json={
        'version': row['version'], 'key': str(uuid4()), 'business_source': None, 'workflow': None,
        'reason': '虚构权限变化后解除当前原单关系'}, headers=headers('reviewer'))
    assert result.status_code == 200 and result.json()['data']['links'] == {}
    assert 'TEST-OTHER-SUBMITTED' not in result.text
    stored = c.base.erp.store.get(row['id'])
    assert stored['data']['history'][-1]['before']['links']['business_source']['source_snapshot']['amount'] == '900.00'


def test_workflow_reference_never_calls_unscoped_legacy_projection(private_work, monkeypatch):
    c = private_work
    row = create(c, c.own)

    def forbidden(*args, **kwargs):
        raise AssertionError('Scoped BFF must not call legacy global workflow projection')
    monkeypatch.setattr(c.base.erp, '_case', forbidden)
    before = all_exports(c.base)
    result = c.client.post(PREFIX + '/' + row['id'] + '/links', json={
        'version': row['version'], 'key': str(uuid4()), 'workflow': {'domain': 'finance', 'case_id': str(uuid4())},
        'reason': '虚构尝试关联未验证的旧流程'})
    assert result.status_code == 409
    assert all_exports(c.base) == before
    assert c.client.get(PREFIX + '/' + row['id']).json()['workflow_available'] is False


def test_native_same_source_and_version_guard_still_rejects_mismatched_workflow(private_work):
    c = private_work
    row = create(c, c.own)
    case_id = str(uuid4())
    c.work.workflow_service = SimpleNamespace(read_reference=lambda *args: {
        'id': case_id, 'version': 1, 'data': {'title': '虚构不同原单流程', 'status': 'active',
            'binding': {'domain': 'finance', 'kind': 'reimbursement', 'id': c.own_submitted['id'], 'version': 1}}})
    before = all_exports(c.base)
    result = c.client.post(PREFIX + '/' + row['id'] + '/links', json={
        'version': row['version'], 'key': str(uuid4()), 'workflow': {'domain': 'finance', 'case_id': case_id},
        'reason': '虚构核对原单与流程的一致性'})
    assert result.status_code == 409
    assert all_exports(c.base) == before


@pytest.mark.parametrize('action', ('create', 'status', 'links'))
def test_permission_loss_before_commit_rolls_back_workitem_event_and_command(private_work, monkeypatch, action):
    c = private_work
    row = create(c, c.own)
    if action == 'create':
        url, body = PREFIX, create_body()
    elif action == 'status':
        url, body = PREFIX + '/' + row['id'] + '/status', status_body(row)
    else:
        url, body = PREFIX + '/' + row['id'] + '/links', {'version': row['version'], 'key': str(uuid4()),
            'business_source': None, 'reason': '虚构解除原单关联'}
    before = all_exports(c.base)
    event = c.base.erp.store.event
    entered = []

    def revoked(db, identifier, label, version):
        event(db, identifier, label, version)
        assert db.in_transaction
        entered.append(identifier)
        c.base.auth.staff['roles'] = ['BUILDER']
    monkeypatch.setattr(c.base.erp.store, 'event', revoked)
    assert c.client.post(url, json=body).status_code == 403 and entered
    assert all_exports(c.base) == before


def test_creation_replay_returns_same_record_with_current_redaction_after_role_change(private_work):
    c = private_work
    body = create_body(c.other_submitted)
    first = c.client.post(PREFIX, json=body, headers=headers('reviewer'))
    assert first.status_code == 200
    before = all_exports(c.base)
    c.base.auth.sessions['reviewer']['roles'] = ['BUSINESS_USER']
    result = c.client.post(PREFIX, json=body, headers=headers('reviewer'))
    assert result.status_code == 200 and result.json()['id'] == first.json()['id']
    assert 'TEST-OTHER-SUBMITTED' not in result.text
    assert all_exports(c.base) == before


def test_cached_status_checks_current_authority_inside_actual_begin(private_work, monkeypatch):
    c = private_work
    row = create(c)
    url, body = PREFIX + '/' + row['id'] + '/status', status_body(row)
    assert c.client.post(url, json=body).status_code == 200
    before = all_exports(c.base)
    connect = c.base.erp.store.connect
    entered = []

    @contextmanager
    def revoked():
        with connect() as db:
            assert db.in_transaction
            entered.append(True)
            if len(entered) == 2:
                c.base.auth.staff['roles'] = ['BUILDER']
            yield db
    monkeypatch.setattr(c.base.erp.store, 'connect', revoked)
    assert c.client.post(url, json=body).status_code == 403
    monkeypatch.setattr(c.base.erp.store, 'connect', connect)
    assert len(entered) >= 2 and all_exports(c.base) == before


def test_list_role_change_while_projecting_returns_no_workitem_contents(private_work, monkeypatch):
    c = private_work
    create(c)
    present = c.work.present

    def revoked(*args, **kwargs):
        result = present(*args, **kwargs)
        c.base.auth.staff['roles'] = []
        return result
    monkeypatch.setattr(c.work, 'present', revoked)
    result = c.client.get(PREFIX)
    assert result.status_code == 403 and '虚构个人跟进工作项' not in result.text


def test_foreign_tenant_marker_and_builder_do_not_grant_private_work_access(private_work):
    c = private_work
    row = create(c)
    assert c.client.get(PREFIX, headers=headers('builder')).status_code == 403
    c.base.auth.staff['tenant_id'] = 'foreign'
    assert c.client.get(PREFIX).status_code == 403
    c.base.auth.staff['tenant_id'] = 'synthetic'
    assert c.client.get(PREFIX + '/' + row['id']).status_code == 200


def test_history_capacity_preserves_old_record_and_rejects_entire_followup(private_work):
    c = private_work
    row = create(c)
    c.base.erp.store.change(row['id'], row['version'], 'fixture-history', str(uuid4()), {},
        lambda row, db: row['data'] | {'history': [{'version': i, 'action': '虚构既有历史',
            'actor': 'platform:staff', 'at': '2026-11-02', 'before': {'title': '虚构旧事项'}} for i in range(200)]})
    current = c.base.erp.store.get(row['id'])
    before = all_exports(c.base)
    assert c.client.post(PREFIX + '/' + row['id'] + '/status', json=status_body(current)).status_code == 409
    assert all_exports(c.base) == before


def test_sqlite_queue_does_not_hold_auth_mutex_or_allow_logged_out_task_creation(private_work, monkeypatch):
    c = private_work
    before = all_exports(c.base)
    connect = sqlite3.connect
    blocker = connect(c.base.erp.store.path); blocker.execute('BEGIN IMMEDIATE')
    queued, results, errors = Event(), [], []

    class Observed(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == 'BEGIN IMMEDIATE':
                queued.set()
            return super().execute(sql, *args, **kwargs)

    def connecting(path, *args, **kwargs):
        if Path(path) == c.base.erp.store.path:
            kwargs['factory'] = Observed
        return connect(path, *args, **kwargs)

    def writer():
        try:
            results.append(c.client.post(PREFIX, json=create_body()))
        except BaseException as error:
            errors.append(type(error).__name__)
    monkeypatch.setattr(sqlite3, 'connect', connecting)
    thread = Thread(target=writer); thread.start()
    reached = queued.wait(5); available = False
    try:
        if reached:
            available = c.base.auth.lock.acquire(timeout=2)
            if available:
                try:
                    c.base.auth.sessions.pop('staff')
                finally:
                    c.base.auth.lock.release()
    finally:
        blocker.rollback(); blocker.close()
    thread.join(10)
    monkeypatch.setattr(sqlite3, 'connect', connect)
    assert reached and available and not thread.is_alive() and not errors
    assert [response.status_code for response in results] == [401]
    assert all_exports(c.base) == before
