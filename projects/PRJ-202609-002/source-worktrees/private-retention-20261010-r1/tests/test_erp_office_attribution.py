"""Queued fictional component checks; no execution before overall source freeze.

Injected identities exercise local scope/transaction guards only. They are not
real OIDC/Core app authorization, browser downloads or production acceptance.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from core.erp_office import ErpOffice
from core.erp_office_attribution import OfficeAttribution, PREFIX
from core.erp_office_policy import OfficePolicy, actor_snapshot
from core.store import Conflict, Missing, encoded
from tests.test_erp_authority import guarded_erp, all_exports


@pytest.fixture
def scoped_attribution(guarded_erp):
    c = guarded_erp
    for name, roles in [('other', ['BUSINESS_USER']), ('reviewer', ['REVIEWER']),
                        ('operator', ['OPERATOR']), ('builder', ['BUILDER'])]:
        c.auth.sessions[name] = {'username': 'platform:' + name, 'display_name': '虚构' + name,
                                '_sid': name, 'tenant_id': 'synthetic', 'roles': roles}
    policy = OfficePolicy(c.auth)
    office = SimpleNamespace(erp=c.erp, auth=c.auth, policy=policy, lock=c.people.lock)
    office.require = ErpOffice.require.__get__(office)
    office.read_guard = ErpOffice.read_guard.__get__(office)
    service = OfficeAttribution(office, c.attribution, c.reports)

    def reimbursement(actor, code, amount, *, submitted=False, tenant=None, day='2026-11-02'):
        person = c.auth.sessions[actor]
        data = {'status': 'submitted' if submitted else 'draft', 'office_schema': 1,
            'office_owner': actor_snapshot(person), 'created_by': person['username'],
            'facts': {'code': code, 'title': code + '虚构申请', 'currency': 'CNY', 'submitted_on': day,
                      'lines': [{'amount': amount}]}}
        if submitted:
            data['submission'] = {'actor': person['username']}
        if tenant:
            data['office_owner']['tenant_id'] = tenant
        return c.finance.store.create('reimbursement', data, str(uuid4()))
    own = reimbursement('staff', 'TEST-OWN-DRAFT', '100.00')
    own_submitted = reimbursement('staff', 'TEST-OWN-SUBMITTED', '150.00', submitted=True, day='2026-10-31')
    other = reimbursement('other', 'TEST-PRIVATE-DRAFT', '700.00')
    other_submitted = reimbursement('other', 'TEST-OTHER-SUBMITTED', '900.00', submitted=True, day='2026-10-31')
    foreign = reimbursement('staff', 'TEST-FOREIGN-TENANT', '1200.00', tenant='different')
    p = {'code': 'TEST-OWN-PO', 'title': '虚构采购', 'status': 'requested', 'amount': '50.00', 'office_schema': 1,
         'office_owner': actor_snapshot(c.auth.staff), 'procurement': {'plans': [{'revision': 1,
             'actor': c.auth.staff['username'], 'evidence_ids': []}], 'history': [{'action': 'plan',
             'actor': c.auth.staff['username'], 'evidence_ids': [], 'occurred_on': '2026-11-02'}]}}
    purchase = c.people.admin.create('purchase', p, str(uuid4()))
    master = c.erp.store.create('erp_object', {'object_type': 'supplier', 'code': 'TEST-SUP-1',
        'name': '虚构办公商店', 'status': 'active', 'deleted': False, 'contact': 'PRIVATE-CONTACT',
        'history': [{'private': 'PRIVATE-HISTORY'}]}, str(uuid4()))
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

    for component in (service, c.erp, c.attribution, c.erp.business_links, c.reports):
        app.include_router(component.router)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        yield SimpleNamespace(base=c, client=client, service=service, office=office, own=own,
            own_submitted=own_submitted, other=other, other_submitted=other_submitted,
            foreign=foreign, purchase=purchase, master=master)


def headers(name):
    return {'x-test-identity': name}


def detail_url(row):
    return PREFIX + '/' + row['kind'] + '/' + row['id']


def edit_body(case, row=None):
    row = row or case.own
    response = case.client.get(detail_url(row))
    assert response.status_code == 200
    current = response.json()
    return {'version': current['version'], 'source_version': current['source']['version'],
        'references': {'supplier': case.master['id']}, 'reason': '虚构经办人对照原单核对供应商归属',
        'synthetic': True, 'key': str(uuid4())}


def save_report(case, name='staff', query=None):
    query = query or {}
    result = case.client.get(PREFIX + '/summary', params=query, headers=headers(name))
    assert result.status_code == 200, result.text
    body = {'query': result.json()['query'], 'expected_fingerprint': result.json()['fingerprint'],
            'synthetic': True, 'key': str(uuid4())}
    saved = case.client.post(PREFIX + '/reports', json=body, headers=headers(name))
    assert saved.status_code == 200, saved.text
    return saved.json(), body


def test_employee_scope_filters_before_amounts_dates_exclusions_and_fingerprints(scoped_attribution):
    c = scoped_attribution
    result = c.client.get(PREFIX + '/summary?view_mode=month_attribution&month_from=2026-10&month_to=2026-11')
    assert result.status_code == 200
    value = result.json()
    assert value['totals']['reimbursement'] == {'count': 2, 'amount': '250.00'}
    assert value['totals']['purchase'] == {'count': 1, 'amount': '50.00'}
    assert 'TEST-PRIVATE-DRAFT' not in result.text and 'TEST-OTHER-SUBMITTED' not in result.text
    assert 'TEST-FOREIGN-TENANT' not in result.text and 'TEST-RB-001' not in result.text
    months = {row['month']: row for row in value['monthly_comparison']['month_totals']}
    assert months['2026-10']['reimbursement']['amount'] == '150.00'
    assert months['2026-11']['reimbursement']['amount'] == '100.00'


@pytest.mark.parametrize('person', ['reviewer', 'operator'])
def test_review_and_finance_scope_contains_submitted_once_cases_but_no_other_drafts(scoped_attribution, person):
    c = scoped_attribution
    result = c.client.get(PREFIX + '/summary', headers=headers(person))
    assert result.status_code == 200
    assert result.json()['totals']['reimbursement'] == {'count': 2, 'amount': '1050.00'}
    assert result.json()['totals']['purchase']['count'] == 0
    assert 'TEST-PRIVATE-DRAFT' not in result.text and 'TEST-OWN-DRAFT' not in result.text


def test_admin_scoped_summary_excludes_unassigned_legacy_and_foreign_tenant_records(scoped_attribution):
    c = scoped_attribution
    result = c.client.get(PREFIX + '/summary', headers=headers('admin'))
    assert result.status_code == 200
    assert result.json()['totals']['reimbursement'] == {'count': 4, 'amount': '1850.00'}
    assert 'TEST-RB-001' not in result.text and 'TEST-FOREIGN-TENANT' not in result.text


def test_guessing_native_id_or_calling_old_global_routes_does_not_expand_scope(scoped_attribution):
    c = scoped_attribution
    for row in (c.other, c.foreign, c.base.source):
        assert c.client.get(detail_url(row)).status_code == 404
    assert c.client.get(detail_url(c.other), headers=headers('reviewer')).status_code == 404
    for url in ('/api/erp/business/summary', '/api/erp/business/source-options?kind=reimbursement',
                '/api/erp/business/reports', '/api/erp/work-items'):
        assert c.client.get(url).status_code == 403


def test_owner_saves_same_sidecar_history_and_does_not_change_native_business_facts(scoped_attribution):
    c = scoped_attribution
    native = (c.base.finance.store.export(), c.base.people.admin.export())
    first = c.client.post(detail_url(c.own), json=edit_body(c))
    assert first.status_code == 200 and first.json()['references']['supplier']['id'] == c.master['id']
    body = edit_body(c); body['references'] = {}; body['reason'] = '虚构更正，解除当前供应商并保留旧归属'
    second = c.client.post(detail_url(c.own), json=body)
    assert second.status_code == 200 and second.json()['references']['supplier'] is None
    assert len(second.json()['history']) == 1
    assert second.json()['history'][0]['before']['references']['supplier']['id'] == c.master['id']
    assert (c.base.finance.store.export(), c.base.people.admin.export()) == native


@pytest.mark.parametrize('person', ['reviewer', 'operator', 'other'])
def test_only_owner_with_employee_role_or_admin_can_edit_classification(scoped_attribution, person):
    c = scoped_attribution
    row = c.own_submitted
    body = edit_body(c, row)
    before = all_exports(c.base)
    assert c.client.post(detail_url(row), json=body, headers=headers(person)).status_code in {403, 404}
    assert all_exports(c.base) == before
    assert c.client.post(detail_url(row), json=body, headers=headers('admin')).status_code == 200


def test_master_options_only_disclose_active_code_name_id_version_and_paginate(scoped_attribution):
    c = scoped_attribution
    for i in range(3):
        c.base.erp.store.create('erp_object', {'object_type': 'supplier', 'code': 'TEST-MORE-' + str(i),
            'name': '虚构供应商' + str(i), 'status': 'active', 'deleted': False}, str(uuid4()))
    first = c.client.get(PREFIX + '/master-options?object_type=supplier&limit=2')
    assert first.status_code == 200 and first.json()['next']
    assert all(set(row) == {'id', 'version', 'code', 'name'} for row in first.json()['items'])
    second = c.client.get(PREFIX + '/master-options', params={'object_type': 'supplier', 'limit': 2,
        'before': first.json()['next']})
    assert second.status_code == 200
    assert set(r['id'] for r in first.json()['items']).isdisjoint(r['id'] for r in second.json()['items'])
    assert 'PRIVATE-CONTACT' not in second.text and 'PRIVATE-HISTORY' not in second.text
    assert c.client.get(PREFIX + '/master-options', params={'object_type': 'project', 'before': c.master['id']}).status_code == 404


def test_inactive_master_can_only_retain_previous_reference(scoped_attribution):
    c = scoped_attribution
    assert c.client.post(detail_url(c.own), json=edit_body(c)).status_code == 200
    c.base.erp.store.change(c.master['id'], 1, 'inactive', str(uuid4()), {},
        lambda row, db: row['data'] | {'status': 'inactive'})
    choices = c.client.get(PREFIX + '/master-options?object_type=supplier').json()
    assert choices['items'] == []
    assert c.client.post(detail_url(c.own), json=edit_body(c)).status_code == 200
    assert c.client.post(detail_url(c.own_submitted), json=edit_body(c, c.own_submitted)).status_code == 409


def test_stale_versions_and_invalid_date_intersections_reject_without_history_changes(scoped_attribution):
    c = scoped_attribution
    body = edit_body(c); body['source_version'] = 99
    before = all_exports(c.base)
    assert c.client.post(detail_url(c.own), json=body).status_code == 409
    for query in ('date_from=2026-11-02&date_to=2026-10-31', 'month_from=2026-11&month_to=2026-10',
                  'date_from=2026-11-01&month_to=2026-10', 'date_from=2026-02-30'):
        assert c.client.get(PREFIX + '/summary?' + query).status_code == 422
    assert all_exports(c.base) == before


def test_month_and_supplier_combination_and_new_report_match_scoped_query(scoped_attribution):
    c = scoped_attribution
    assert c.client.post(detail_url(c.own), json=edit_body(c)).status_code == 200
    report, body = save_report(c, query={'view_mode': 'month_attribution', 'month_from': '2026-11',
        'month_to': '2026-11', 'supplier': c.master['id'], 'group_by': 'supplier'})
    assert report['totals']['reimbursement']['amount'] == '100.00'
    assert report['monthly_summary']['month_count'] == 1
    raw = c.client.get(report['files']['json']['url'])
    assert raw.status_code == 200
    assert c.master['id'] in raw.text and 'TEST-OWN-DRAFT' in raw.text
    assert 'TEST-PRIVATE-DRAFT' not in raw.text and 'TEST-OTHER-SUBMITTED' not in raw.text


def test_private_malformed_foreign_records_are_filtered_before_projection(scoped_attribution):
    c = scoped_attribution
    c.base.finance.store.change(c.other['id'], 1, 'fixture-corrupt', str(uuid4()), {},
        lambda row, db: row['data'] | {'facts': row['data']['facts'] | {'lines': [{'amount': 'invalid'}]}})
    assert c.client.get(PREFIX + '/summary').status_code == 200


def test_report_bytes_remain_immutable_after_classification_change_and_retry(scoped_attribution):
    c = scoped_attribution
    report, body = save_report(c)
    saved = {ext: c.client.get(file['url']).content for ext, file in report['files'].items()}
    assert c.client.post(detail_url(c.own), json=edit_body(c)).status_code == 200
    replay = c.client.post(PREFIX + '/reports', json=body)
    assert replay.status_code == 200 and replay.json() == report
    for ext, file in report['files'].items():
        result = c.client.get(file['url'])
        assert result.status_code == 200 and result.content == saved[ext]
        assert sha256(result.content).hexdigest() == file['sha256']
    html = saved['html'].decode('utf-8')
    assert 'office_kind=' in html and 'office_id=' in html


def test_role_demotion_locks_wider_old_report_and_history_hides_old_amounts(scoped_attribution):
    c = scoped_attribution
    report, _ = save_report(c, 'reviewer')
    before = all_exports(c.base)
    c.base.auth.sessions['reviewer']['roles'] = ['BUSINESS_USER']
    result = c.client.get(report['files']['xlsx']['url'], headers=headers('reviewer'))
    assert result.status_code == 403
    history = c.client.get(PREFIX + '/reports', headers=headers('reviewer'))
    assert history.status_code == 200
    assert history.json()['items'][0]['can_download'] is False
    assert '1050.00' not in history.text and 'TEST-OTHER-SUBMITTED' not in history.text
    assert all_exports(c.base) == before
    c.base.auth.sessions['reviewer']['roles'] = ['REVIEWER']
    assert c.client.get(report['files']['xlsx']['url'], headers=headers('reviewer')).status_code == 200


def test_report_creator_tenant_and_current_roles_are_not_browser_selectable(scoped_attribution):
    c = scoped_attribution
    report, body = save_report(c)
    assert c.client.get(report['files']['json']['url'], headers=headers('other')).status_code == 403
    assert c.client.get(PREFIX + '/reports', headers=headers('other')).json()['items'] == []
    assert c.client.get(report['files']['json']['url'], headers=headers('admin')).status_code == 200
    assert c.client.get(PREFIX + '/summary', headers=headers('builder')).status_code == 403
    body['office_scope'] = {'actor': 'platform:other'}
    assert c.client.post(PREFIX + '/reports', json=body).status_code == 422


def test_saved_scope_mismatch_keeps_old_file_but_forbids_download(scoped_attribution):
    c = scoped_attribution
    report, _ = save_report(c)
    store = c.base.erp.store
    with store.connect() as db:
        row = store.get(report['id'], db)
        row['data']['meta']['office_source_refs'] = []
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(row['data']), row['id']))
    before = all_exports(c.base)
    assert c.client.get(report['files']['xlsx']['url']).status_code == 403
    assert all_exports(c.base) == before


def test_missing_current_source_does_not_turn_old_report_into_authority(scoped_attribution, monkeypatch):
    c = scoped_attribution
    report, _ = save_report(c)
    source = c.base.attribution._source

    def unavailable(kind, identifier):
        if identifier == c.own['id']:
            raise Missing('虚构恢复期间原单不可读取')
        return source(kind, identifier)
    monkeypatch.setattr(c.base.attribution, '_source', unavailable)
    assert c.client.get(report['files']['html']['url']).status_code == 403


def test_read_scope_change_during_projection_returns_no_calculated_totals(scoped_attribution, monkeypatch):
    c = scoped_attribution
    present = c.base.attribution._present

    def demoted(*args, **kwargs):
        result = present(*args, **kwargs)
        c.base.auth.staff['roles'] = []
        return result
    monkeypatch.setattr(c.base.attribution, '_present', demoted)
    result = c.client.get(PREFIX + '/summary')
    assert result.status_code == 403 and '250.00' not in result.text


@pytest.mark.parametrize('target', ['classification', 'report'])
def test_demotion_before_commit_rolls_back_report_or_sidecar_and_audit(scoped_attribution, monkeypatch, target):
    c = scoped_attribution
    if target == 'classification':
        url, body = detail_url(c.own), edit_body(c)
    else:
        summary = c.client.get(PREFIX + '/summary').json()
        url, body = PREFIX + '/reports', {'query': summary['query'], 'expected_fingerprint': summary['fingerprint'],
                                        'synthetic': True, 'key': str(uuid4())}
    before = all_exports(c.base)
    event = c.base.erp.store.event
    written = []

    def demote(db, identifier, action, version):
        event(db, identifier, action, version)
        assert db.in_transaction
        written.append(identifier)
        c.base.auth.staff['roles'] = ['REVIEWER']
    monkeypatch.setattr(c.base.erp.store, 'event', demote)
    assert c.client.post(url, json=body).status_code == 403 and written
    assert all_exports(c.base) == before


def test_report_cached_retry_rechecks_scope_after_actual_sqlite_begin(scoped_attribution, monkeypatch):
    c = scoped_attribution
    report, body = save_report(c)
    before = all_exports(c.base)
    connect = c.base.erp.store.connect

    @contextmanager
    def demoted():
        with connect() as db:
            assert db.in_transaction
            c.base.auth.staff['roles'] = ['REVIEWER']
            yield db
    monkeypatch.setattr(c.base.erp.store, 'connect', demoted)
    assert c.client.post(PREFIX + '/reports', json=body).status_code == 403
    monkeypatch.setattr(c.base.erp.store, 'connect', connect)
    assert all_exports(c.base) == before


def test_download_refresh_rejects_replaced_identity_after_decoding(scoped_attribution, monkeypatch):
    c = scoped_attribution
    report, _ = save_report(c)
    decode = base64.b64decode

    def replaced(*args, **kwargs):
        result = decode(*args, **kwargs)
        c.base.auth.sessions['staff'] = deepcopy(c.base.auth.staff)
        return result
    monkeypatch.setattr(base64, 'b64decode', replaced)
    assert c.client.get(report['files']['xlsx']['url']).status_code in {401, 403}


def test_query_fingerprint_is_bound_to_account_scope(scoped_attribution):
    c = scoped_attribution
    global_query = c.client.get('/api/erp/business/summary', headers=headers('admin')).json()
    result = c.client.post(PREFIX + '/reports', json={'query': {},
        'expected_fingerprint': global_query['fingerprint'], 'synthetic': True, 'key': str(uuid4())})
    assert result.status_code == 409


def test_capacity_rejects_whole_summary_without_partial_totals(scoped_attribution):
    c = scoped_attribution
    store = c.base.finance.store
    data = encoded(c.own['data'])
    with store.connect() as db:
        db.executemany('INSERT INTO records VALUES(?,?,?,?,NULL)',
            [(str(uuid4()), 'reimbursement', 1, data) for _ in range(5000)])
    result = c.client.get(PREFIX + '/summary')
    assert result.status_code == 409 and 'totals' not in result.json()
