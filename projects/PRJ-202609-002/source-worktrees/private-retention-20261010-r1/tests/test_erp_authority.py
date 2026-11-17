"""Queued synthetic component checks; execute only after overall source freeze.

The injected identity tests request/transaction boundaries, not real IdP, Core
application permissions, production authorization or browser/CSRF acceptance.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import sqlite3
from threading import Event, RLock, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from core.erp_attribution import ErpAttribution
from core.erp_attribution_reports import ErpAttributionReports
from core.erp_business_links import ErpBusinessLinks
from core.erp_foundation import ErpFoundation
from core.store import Store, Conflict, Missing


@pytest.mark.parametrize('domain,namespace', [('erp','records'),('admin','workflow'),
    ('finance','cashbook'),('legal','agent_conversation')])
def test_store_initialization_fault_rolls_back_complete_schema(tmp_path,monkeypatch,domain,namespace):
    root=tmp_path/'interrupted-store';connect=sqlite3.connect
    def interrupted(*args,**kwargs):
        db=connect(*args,**kwargs)
        db.set_authorizer(lambda action,arg1,arg2,database,trigger:
            sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_CREATE_TABLE and arg1=='commands' else sqlite3.SQLITE_OK)
        return db
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3,'connect',interrupted)
        with pytest.raises(sqlite3.DatabaseError):Store(root,domain,namespace=namespace)
    with connect(root/'test.sqlite3') as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()==[]
    # No repair/delete/reset is needed after the failed attempt.
    saved=Store(root,domain,namespace=namespace)
    with saved.readonly() as db:
        assert len(db.execute('SELECT * FROM identity').fetchall())==1
        assert len(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())==4


@pytest.mark.parametrize('domain,namespace', [('erp','records'),('admin','workflow'),
    ('finance','cashbook'),('legal','agent_conversation')])
def test_store_initialization_keeps_schema_and_identity_in_one_transaction(tmp_path,monkeypatch,domain,namespace):
    connect=sqlite3.connect;statements=[]
    def observed(*args,**kwargs):
        db=connect(*args,**kwargs)
        db.set_trace_callback(lambda statement:statements.append((statement.strip(),db.in_transaction)))
        return db
    root=tmp_path/'atomic-store'
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3,'connect',observed)
        saved=Store(root,domain,namespace=namespace)
    ddl=[inside for statement,inside in statements if statement.startswith('CREATE TABLE')]
    identity_writes=[inside for statement,inside in statements if statement.startswith('INSERT INTO identity')]
    assert len(ddl)==4 and all(ddl) and identity_writes==[True]
    assert sum(statement=='COMMIT' for statement,inside in statements)==1
    with saved.readonly() as db:
        expected=domain+(':'+namespace if namespace!='records' else '')
        assert [row[0] for row in db.execute('SELECT domain FROM identity')]==[expected]


class TestIdentity:
    __test__ = False
    identity_mode = 'platform'

    def __init__(self):
        self.lock = RLock()
        self.provider = SimpleNamespace(tenant_id='synthetic')
        self.admin = {'username': 'platform:admin', 'display_name': '虚构管理员',
                      'tenant_id': 'synthetic', '_sid': 'admin', 'roles': ['ADMIN']}
        self.staff = {'username': 'platform:staff', 'display_name': '虚构员工',
                      'tenant_id': 'synthetic', '_sid': 'staff', 'roles': ['BUSINESS_USER']}
        self.sessions = {'admin': self.admin, 'staff': self.staff}

    def read(self, request: Request):
        with self.lock:
            person = self.sessions.get(request.state.sid)
            if not person:
                raise HTTPException(401, '虚构登录已失效')
            return person

    def write(self, request: Request):
        return self.read(request)


@pytest.fixture
def guarded_erp(tmp_path):
    auth = TestIdentity()
    erp = ErpFoundation(tmp_path / 'erp', auth)
    lock = RLock()
    erp.lock = lock
    finance = SimpleNamespace(store=Store(tmp_path / 'finance', 'finance', namespace='cashbook'))
    people = SimpleNamespace(admin=Store(tmp_path / 'people', 'admin'), lock=lock)
    source = finance.store.create('reimbursement', {
        'status': 'draft', 'facts': {'code': 'TEST-RB-001', 'title': '虚构办公报销',
            'currency': 'CNY', 'submitted_on': '2026-11-02', 'lines': [{'amount': '100.00'}]}}, str(uuid4()))
    attribution = ErpAttribution(erp, auth, finance=finance, people=people)
    business = ErpBusinessLinks(erp, attribution, auth)
    erp.business_links = business
    reports = ErpAttributionReports(erp, attribution, auth)
    app = FastAPI()

    @app.middleware('http')
    async def identity_header(request, call_next):
        request.state.sid = request.headers.get('x-test-identity', 'admin')
        return await call_next(request)

    @app.exception_handler(Conflict)
    async def conflict(request, error):
        return JSONResponse({'detail': str(error)}, status_code=409)

    @app.exception_handler(Missing)
    async def missing(request, error):
        return JSONResponse({'detail': str(error)}, status_code=404)

    for component in (erp, attribution, business, reports):
        app.include_router(component.router)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        yield SimpleNamespace(auth=auth, erp=erp, finance=finance, people=people,
                              attribution=attribution, reports=reports, source=source, client=client)


WRITES = ('work-create', 'work-status', 'work-links', 'master-create', 'master-update',
          'master-delete', 'attribution', 'report')


def operation(case, name):
    key = str(uuid4())
    if name == 'work-create':
        return '/api/erp/work-items', {'title': '测试跨域待办', 'domain': 'shared', 'synthetic': True, 'key': key}
    if name.startswith('work-'):
        item = case.erp.store.list('erp_work_item')[0]
        suffix = 'status' if name == 'work-status' else 'links'
        body = {'version': item['version'], 'key': key}
        body.update({'status': 'in_progress', 'note': '测试办理'} if suffix == 'status' else
                    {'business_source': None, 'reason': '测试解除历史原单关联'})
        return '/api/erp/work-items/' + item['id'] + '/' + suffix, body
    master = {'code': 'TEST-SUP-' + key[:8], 'name': '虚构供应商', 'synthetic': True, 'key': key}
    if name == 'master-create':
        return '/api/erp/objects/supplier', master
    if name in {'master-update', 'master-delete'}:
        created = case.client.post('/api/erp/objects/supplier', json=master)
        assert created.status_code == 200
        row = created.json()
        url = '/api/erp/objects/supplier/' + row['id']
        if name == 'master-update':
            return url, master | {'version': row['version'], 'key': str(uuid4()), 'name': '修改后虚构供应商'}
        return url + '/delete', {'version': row['version'], 'key': str(uuid4()), 'synthetic': True,
                                  'reason': '测试移除并保留历史'}
    if name == 'attribution':
        return '/api/erp/business/reimbursement/' + case.source['id'] + '/attribution', {
            'version': 0, 'source_version': 1, 'references': {}, 'reason': '测试核对当前归属',
            'synthetic': True, 'key': key}
    result = case.client.get('/api/erp/business/summary')
    assert result.status_code == 200
    return '/api/erp/business/reports', {'query': {}, 'expected_fingerprint': result.json()['fingerprint'],
                                         'synthetic': True, 'key': key}


def all_exports(case):
    return tuple(store.export() for store in (case.erp.store, case.finance.store, case.people.admin))


@pytest.mark.parametrize('name', WRITES)
def test_direct_public_commands_require_current_admin_even_when_auth_dependency_is_permissive(guarded_erp, name):
    c = guarded_erp
    url, body = operation(c, name)
    before = all_exports(c)
    result = c.client.post(url, json=body, headers={'x-test-identity': 'staff'})
    assert result.status_code == 403
    assert all_exports(c) == before


@pytest.mark.parametrize('name', WRITES)
def test_demotion_after_actual_begin_prevents_command_and_audit_write(guarded_erp, monkeypatch, name):
    c = guarded_erp
    url, body = operation(c, name)
    before = all_exports(c)
    connect = c.erp.store.connect
    entered = []

    @contextmanager
    def revoked():
        with connect() as db:
            assert db.in_transaction
            if not entered:
                entered.append(True)
                c.auth.admin['roles'] = ['BUSINESS_USER']
            yield db
    monkeypatch.setattr(c.erp.store, 'connect', revoked)
    result = c.client.post(url, json=body)
    monkeypatch.setattr(c.erp.store, 'connect', connect)
    assert result.status_code == 403 and entered
    assert all_exports(c) == before


@pytest.mark.parametrize('name', WRITES)
def test_final_transaction_guard_rolls_back_row_event_and_command_on_demotion(guarded_erp, monkeypatch, name):
    c = guarded_erp
    url, body = operation(c, name)
    before = all_exports(c)
    event = c.erp.store.event
    written = []

    def revoke(db, identifier, action, version):
        event(db, identifier, action, version)
        assert db.in_transaction
        written.append(identifier)
        c.auth.admin['roles'] = ['BUSINESS_USER']
    monkeypatch.setattr(c.erp.store, 'event', revoke)
    result = c.client.post(url, json=body)
    assert result.status_code == 403 and written
    assert all_exports(c) == before


@pytest.mark.parametrize('name', WRITES)
def test_replay_rechecks_authority_and_retains_committed_original(guarded_erp, name):
    c = guarded_erp
    url, body = operation(c, name)
    saved = c.client.post(url, json=body)
    assert saved.status_code == 200, saved.text
    before = all_exports(c)
    c.auth.admin['roles'] = ['BUSINESS_USER']
    assert c.client.post(url, json=body).status_code == 403
    assert all_exports(c) == before
    c.auth.admin['roles'] = ['ADMIN']
    replay = c.client.post(url, json=body)
    assert replay.status_code == 200
    assert replay.json() == saved.json()
    assert all_exports(c) == before


@pytest.mark.parametrize('name', ('master-create', 'attribution', 'report'))
def test_cached_retry_rechecks_after_actual_begin_without_returning_old_result(guarded_erp, monkeypatch, name):
    c = guarded_erp
    url, body = operation(c, name)
    assert c.client.post(url, json=body).status_code == 200
    before = all_exports(c)
    connect = c.erp.store.connect
    entered = []

    @contextmanager
    def revoked():
        with connect() as db:
            assert db.in_transaction
            if not entered:
                entered.append(True)
                c.auth.admin['roles'] = ['BUSINESS_USER']
            yield db
    monkeypatch.setattr(c.erp.store, 'connect', revoked)
    result = c.client.post(url, json=body)
    monkeypatch.setattr(c.erp.store, 'connect', connect)
    assert result.status_code == 403 and entered
    assert all_exports(c) == before


@pytest.mark.parametrize('name', ('master-create', 'attribution', 'report'))
def test_queued_real_sqlite_writer_allows_logout_and_rejects_after_queue(guarded_erp, monkeypatch, name):
    c = guarded_erp
    url, body = operation(c, name)
    before = all_exports(c)
    native_connect = sqlite3.connect
    blocker = native_connect(c.erp.store.path)
    blocker.execute('BEGIN IMMEDIATE')
    queued = Event()
    results, errors = [], []

    class Observed(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == 'BEGIN IMMEDIATE':
                queued.set()
            return super().execute(sql, *args, **kwargs)

    def connecting(path, *args, **kwargs):
        if Path(path) == c.erp.store.path:
            kwargs['factory'] = Observed
        return native_connect(path, *args, **kwargs)

    def writer():
        try:
            results.append(c.client.post(url, json=body))
        except BaseException as error:
            errors.append(type(error).__name__)

    monkeypatch.setattr(sqlite3, 'connect', connecting)
    thread = Thread(target=writer)
    thread.start()
    reached = queued.wait(5)
    available = False
    try:
        if reached:
            available = c.auth.lock.acquire(timeout=2)
            if available:
                try:
                    c.auth.sessions.pop('admin')
                finally:
                    c.auth.lock.release()
    finally:
        blocker.rollback()
        blocker.close()
    thread.join(10)
    monkeypatch.setattr(sqlite3, 'connect', native_connect)
    assert reached and available and not thread.is_alive() and not errors
    assert [response.status_code for response in results] == [401]
    assert all_exports(c) == before


@pytest.mark.parametrize('path', ('/api/erp/overview', '/api/erp/catalog', '/api/erp/work-items',
    '/api/erp/objects/supplier', '/api/erp/business/summary', '/api/erp/business/source-options?kind=reimbursement',
    '/api/erp/business/reports'))
def test_global_reads_require_admin_independently_of_route_auth(guarded_erp, path):
    assert guarded_erp.client.get(path, headers={'x-test-identity': 'staff'}).status_code == 403


def test_list_scope_change_during_native_projection_does_not_return_workitems(guarded_erp, monkeypatch):
    c = guarded_erp
    present = c.erp._present

    def revoked(row):
        result = present(row)
        c.auth.admin['roles'] = ['BUSINESS_USER']
        return result
    monkeypatch.setattr(c.erp, '_present', revoked)
    result = c.client.get('/api/erp/work-items')
    assert result.status_code == 403 and '虚构演示资料' not in result.text


def test_attribution_query_scope_change_during_calculation_returns_no_totals(guarded_erp, monkeypatch):
    c = guarded_erp
    summary = c.attribution.summary

    def revoked(*args, **kwargs):
        result = summary(*args, **kwargs)
        c.auth.admin['roles'] = ['BUSINESS_USER']
        return result
    monkeypatch.setattr(c.attribution, 'summary', revoked)
    result = c.client.get('/api/erp/business/summary')
    assert result.status_code == 403 and 'TEST-RB-001' not in result.text


def test_source_options_preserve_permission_denial_instead_of_converting_to_outage(guarded_erp, monkeypatch):
    c = guarded_erp
    option = c.erp.business_links.option

    def revoked(row):
        result = option(row)
        c.auth.admin['roles'] = ['BUSINESS_USER']
        return result
    monkeypatch.setattr(c.erp.business_links, 'option', revoked)
    assert c.client.get('/api/erp/business/source-options?kind=reimbursement').status_code == 403


def test_report_history_rechecks_after_loading_saved_metadata(guarded_erp, monkeypatch):
    c = guarded_erp
    url, body = operation(c, 'report')
    assert c.client.post(url, json=body).status_code == 200
    present = c.reports._metadata

    def revoked(row):
        result = present(row)
        c.auth.admin['roles'] = ['BUSINESS_USER']
        return result
    monkeypatch.setattr(c.reports, '_metadata', revoked)
    assert c.client.get(url).status_code == 403


def test_download_rechecks_after_decoding_and_preserves_stored_bytes(guarded_erp, monkeypatch):
    c = guarded_erp
    url, body = operation(c, 'report')
    report = c.client.post(url, json=body)
    assert report.status_code == 200
    before = all_exports(c)
    decode = base64.b64decode

    def revoked(*args, **kwargs):
        raw = decode(*args, **kwargs)
        c.auth.admin['roles'] = ['BUSINESS_USER']
        return raw
    monkeypatch.setattr(base64, 'b64decode', revoked)
    result = c.client.get(report.json()['files']['xlsx']['url'])
    assert result.status_code == 403
    assert all_exports(c) == before


def test_report_replay_preserves_original_snapshot_after_native_edit(guarded_erp, monkeypatch):
    c = guarded_erp
    url, body = operation(c, 'report')
    saved = c.client.post(url, json=body)
    assert saved.status_code == 200
    files = {ext: c.client.get(meta['url']).content for ext, meta in saved.json()['files'].items()}
    c.finance.store.change(c.source['id'], 1, 'changed', str(uuid4()), {},
        lambda row, db: row['data'] | {'status': 'cancelled'})
    before = all_exports(c)

    def never_render(*args, **kwargs):
        raise AssertionError('Cached report must not regenerate from current facts')
    monkeypatch.setattr(c.attribution, 'summary', never_render)
    replay = c.client.post(url, json=body)
    assert replay.status_code == 200 and replay.json() == saved.json()
    for ext, meta in saved.json()['files'].items():
        assert c.client.get(meta['url']).content == files[ext]
    assert all_exports(c) == before


def test_stale_attribution_native_version_does_not_append_history_or_command(guarded_erp):
    c = guarded_erp
    url, body = operation(c, 'attribution')
    body['source_version'] = 9
    before = all_exports(c)
    assert c.client.post(url, json=body).status_code == 409
    assert all_exports(c) == before


def test_wrong_tenant_and_replaced_session_cannot_read_existing_admin_history(guarded_erp):
    c = guarded_erp
    c.auth.admin['tenant_id'] = 'another-synthetic'
    assert c.client.get('/api/erp/work-items').status_code == 401
    c.auth.admin['tenant_id'] = 'synthetic'
    c.auth.admin['_sid'] = 'replaced'
    assert c.client.get('/api/erp/work-items').status_code == 401


def test_owner_mode_retains_master_and_history_semantics(guarded_erp):
    c = guarded_erp
    c.auth.identity_mode = 'owner'
    c.auth.admin.pop('_sid')
    c.auth.admin.pop('roles')
    url, body = operation(c, 'master-create')
    saved = c.client.post(url, json=body)
    assert saved.status_code == 200
    row = saved.json()
    assert row['data']['created_by'] == 'platform:admin'
    changed = c.client.post(url + '/' + row['id'], json=body | {
        'version': row['version'], 'key': str(uuid4()), 'name': '虚构更名供应商'})
    assert changed.status_code == 200
    history = changed.json()['data']['history']
    assert len(history) == 1 and history[0]['before']['name'] == '虚构供应商'


def test_all_public_writes_leave_native_finance_and_procurement_facts_untouched(guarded_erp):
    c = guarded_erp
    before = deepcopy((c.finance.store.export(), c.people.admin.export()))
    for name in WRITES:
        url, body = operation(c, name)
        assert c.client.post(url, json=body).status_code == 200
    assert (c.finance.store.export(), c.people.admin.export()) == before


def test_report_snapshot_and_publication_use_same_native_writer_lock(guarded_erp, monkeypatch):
    c = guarded_erp
    url, body = operation(c, 'report')
    summary = c.attribution.summary
    entered = []

    def observed(*args, **kwargs):
        other_entered = []

        def competing():
            acquired = c.people.lock.acquire(blocking=False)
            other_entered.append(acquired)
            if acquired:
                c.people.lock.release()
        thread = Thread(target=competing)
        thread.start()
        thread.join(2)
        assert not thread.is_alive() and other_entered == [False]
        entered.append(True)
        return summary(*args, **kwargs)
    monkeypatch.setattr(c.attribution, 'summary', observed)
    assert c.client.post(url, json=body).status_code == 200 and entered
