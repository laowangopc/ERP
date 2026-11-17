"""Queued synthetic component checks, not financial or real IdP acceptance.

Real Workflows/Reminders/conversation/ERP Stores are used with an explicitly
observational fixture adapter. Full real-native financial workflows and browser
downloads must be tested separately after the complete source freeze.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from core.erp_attribution import token
from core.erp_business_links import SOURCE_DOMAINS
from core.erp_office_conversations import OfficeConversations
from core.erp_office_workflow_reports import OfficeWorkflowReports
from core.erp_office_workflows import OfficeWorkflows, PREFIX, standard
from core.erp_office_work_items import OfficeWorkItems
from core.reminders import ReminderRunner
from core.store import Conflict, Missing, Store, encoded
from core.workflow_models import CaseCreate, TemplateCreate, Definition, BindingUpdate
from core.workflows import Workflows
from tests.test_erp_authority import guarded_erp, all_exports
from tests.test_erp_office_attribution import scoped_attribution, headers

PRIVATE = 'TEST-PRIVATE-BUSINESS-SNAPSHOT'


class ObservationFixture:
    """No actual approval/payment checker: only local adapter-scope fixtures."""
    def __init__(self, case, kind):
        self.case, self.kind, self.lock = case, kind, case.office.lock

    def source(self, binding):
        return self.case.base.attribution._source(self.kind, binding['id'])

    def validate_definition(self, definition):pass

    def binding(self, db, domain, identifier):
        row = self.source({'id': identifier}); summary = self.case.base.attribution._source_summary(row)
        return {'id': row['id'], 'kind': self.kind, 'domain': domain, 'version': row['version'],
                'label': summary['title'], 'code': summary['code']}

    def validate_binding(self, definition, binding):
        assert binding['kind'] == self.kind

    @staticmethod
    def stage(row, action):
        snapshot = {'private_snapshot': PRIVATE, 'source_id': row['id'], 'source_version': row['version'], 'action': action}
        return snapshot, sha256(encoded(snapshot).encode()).hexdigest()

    def inspect_case(self, data):
        row = self.source(data['binding']); stages, stale = {}, []
        for step in data['definition']['steps']:
            snapshot, fingerprint = self.stage(row, step['action'])
            stages[step['key']] = {'snapshot': snapshot, 'fingerprint': fingerprint, 'problems': []}
            previous = data['steps'][step['key']]
            if previous['status'] != 'pending' and (previous.get('result') or {}).get('business', {}).get('fingerprint') != fingerprint:
                stale.append(step['key'])
        return {'subject': {'id': row['id'], 'kind': self.kind}, 'stages': stages, 'stale_steps': stale,
            'fingerprint': sha256(encoded([row['id'], row['version'], stages]).encode()).hexdigest(),
            'problems': [], 'closed_current': data['status'] == 'completed' and not stale}

    def execute(self, db, domain, binding, step, materials, case_id, step_key, actor, note):
        row = self.source(binding); snapshot, fingerprint = self.stage(row, step['action'])
        return {'id': row['id'], 'domain': domain, 'version': row['version'], 'action': step['action'],
            'status': row['data']['status'], 'actor': actor, 'observational': True,
            'snapshot': snapshot, 'fingerprint': fingerprint}

    def verify(self, db, domain, binding):return self.source(binding)


@pytest.fixture
def workflow_scope(scoped_attribution, tmp_path):
    c = scoped_attribution; clock = [date(2026, 11, 2)]
    items = OfficeWorkItems(c.office, c.base.attribution, c.base.erp.business_links)
    engines = {SOURCE_DOMAINS[kind]: Workflows(tmp_path/kind, SOURCE_DOMAINS[kind],
        business=ObservationFixture(c, kind), today=lambda: clock[0]) for kind in ('reimbursement', 'purchase')}
    reminders = ReminderRunner(engines)
    flows = OfficeWorkflows(c.office, items); flows.bind(engines, reminders)
    conversations = OfficeConversations(flows, tmp_path/'guides')
    reports = OfficeWorkflowReports(flows)
    app = FastAPI()

    @app.middleware('http')
    async def identity_header(request, call_next):
        request.state.sid = request.headers.get('x-test-identity', 'staff')
        return await call_next(request)

    @app.exception_handler(Conflict)
    async def conflict(request, error):return JSONResponse({'detail': str(error)}, status_code=409)

    @app.exception_handler(Missing)
    async def missing(request, error):return JSONResponse({'detail': str(error)}, status_code=404)

    for service in (flows, conversations, reports, items):app.include_router(service.router)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        c.client = client; c.flows = flows; c.guides = conversations; c.flow_reports = reports
        c.engines = engines; c.runner = reminders; c.clock = clock; c.items = items
        yield c


def prepare(c, kind='reimbursement'):
    result = c.client.post(PREFIX+'/'+kind+'/templates', json={'key': str(uuid4()), 'note': '虚构管理员准备观察模板',
        'confirmed': True}, headers=headers('admin'))
    assert result.status_code == 200, result.text
    row = result.json()
    activated = c.client.post(PREFIX+'/'+kind+'/templates/'+row['id']+'/action', json={
        'version': row['version'], 'key': str(uuid4()), 'action': 'publish', 'confirmed': True,
        'note': '虚构管理员核对完整台账观察流程'}, headers=headers('admin'))
    assert activated.status_code == 200, activated.text
    return activated.json()


def source_ref(row):return {'kind': row['kind'], 'id': row['id'], 'version': row['version'], 'source_fingerprint': token(row)}


def create(c, kind='reimbursement', source=None):
    source = source or (c.own if kind == 'reimbursement' else c.purchase)
    template = prepare(c, kind)
    response = c.client.post(PREFIX+'/'+kind+'/cases', json={'key': str(uuid4()), 'template_id': template['id'],
        'title': '虚构原单核对流程', 'source': source_ref(source), 'synthetic': True, 'confirmed': True})
    assert response.status_code == 200, response.text
    return response.json()


def path(flow):return PREFIX+'/'+flow['kind']+'/cases/'+flow['id']


def action_body(flow, action='complete_step', step=None):
    return {'key': str(uuid4()), 'version': flow['version'], 'action': action, 'step': step,
        'source_fingerprint': flow['source_fingerprint'], 'note': '虚构按台账核对结果', 'confirmed': True,
        'evidence': [{'kind': 'manual', 'description': '虚构原单中的本阶段结果'}] if action=='complete_step' else []}


def complete(c, flow, key=None):
    key = key or flow['definition']['steps'][0]['key']
    response = c.client.post(path(flow)+'/action', json=action_body(flow, step=key))
    assert response.status_code == 200, response.text
    return response.json()


def report(c, flow):
    body = {'version': flow['version'], 'key': str(uuid4()), 'expected_fingerprint': flow['fingerprint'],
            'reason': '虚构保存核对与处理轨迹', 'synthetic': True}
    response = c.client.post(path(flow)+'/reports', json=body)
    assert response.status_code == 200, response.text
    return response.json(), body


def start(c, flow, person='staff'):
    response = c.client.post(path(flow)+'/conversations', json={'key': str(uuid4()), 'synthetic': True}, headers=headers(person))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('kind', ['reimbursement', 'purchase'])
def test_templates_cases_and_step_observation_reuse_native_store_without_changing_financial_facts(workflow_scope, kind):
    c = workflow_scope; native = (c.base.finance.store.export(), c.base.people.admin.export())
    flow = create(c, kind); flow = complete(c, flow)
    first = flow['definition']['steps'][0]['key']
    assert flow['steps'][first]['status'] == 'done'
    assert flow['steps'][first]['result']['actor_identity']['actor'] == 'platform:staff'
    assert (c.base.finance.store.export(), c.base.people.admin.export()) == native
    raw = c.flows.raw(kind, flow['id'])
    assert raw['data']['steps'][first]['result']['business']['snapshot']['private_snapshot'] == PRIVATE
    assert PRIVATE not in encoded(flow)


def test_native_attached_purchase_participant_does_not_deadlock_office_scope_check(workflow_scope,monkeypatch):
    import sqlite3
    from core.attached_store import AttachedStore
    c=workflow_scope;engine=c.engines['admin'];binding=engine.business.binding
    before=c.base.people.admin.export()
    # Fixture binding itself uses the legacy general attribution reader; run
    # that fixture lookup before attaching, just as native binding uses the
    # participant instead of a second writer.
    def native_shaped_binding(db,domain,identifier):
        value=binding(db,domain,identifier)
        participant=AttachedStore(db,c.base.people.admin)
        assert participant.get(identifier)['id']==identifier
        return value
    monkeypatch.setattr(engine.business,'binding',native_shaped_binding)
    flow=create(c,'purchase')
    assert flow['source']['id']==c.purchase['id'] and c.base.people.admin.export()==before
    with c.base.people.admin.readonly() as db:
        with pytest.raises(sqlite3.OperationalError):db.execute('DELETE FROM records')


def test_only_current_admin_prepares_or_activates_templates_and_extra_actions_are_not_accepted(workflow_scope):
    c = workflow_scope
    body = {'key': str(uuid4()), 'note': '虚构准备模板', 'confirmed': True}
    assert c.client.post(PREFIX+'/reimbursement/templates', json=body).status_code == 403
    body['definition'] = standard('reimbursement')
    assert c.client.post(PREFIX+'/reimbursement/templates', json=body, headers=headers('admin')).status_code == 422


def test_current_source_owner_or_admin_records_steps_reviewers_only_read(workflow_scope):
    c = workflow_scope; flow = create(c, source=c.own_submitted)
    assert c.client.get(path(flow), headers=headers('reviewer')).status_code == 200
    assert c.client.post(path(flow)+'/action', json=action_body(flow, step='review'), headers=headers('reviewer')).status_code == 403
    assert c.client.get(path(create(c, 'purchase')), headers=headers('reviewer')).status_code == 404


def test_legacy_unmarked_cases_are_retained_but_not_adopted_or_projected(workflow_scope, monkeypatch):
    c = workflow_scope; template = prepare(c)
    engine = c.flows.engine('reimbursement')
    row = engine.create_case(CaseCreate(key=str(uuid4()), template_id=template['id'], title='虚构旧流程',
        synthetic=True, subject_id=c.own['id']), 'legacy-admin')
    before = engine.store.export()

    def never_project(*args, **kwargs):raise AssertionError('Unmarked legacy case must not be projected')
    monkeypatch.setattr(engine, 'project', never_project)
    assert c.client.get(PREFIX+'/reimbursement/cases/'+row['id']).status_code == 404
    assert engine.store.export() == before


def test_current_and_old_step_results_do_not_export_internal_business_snapshots(workflow_scope):
    c = workflow_scope; flow = complete(c, create(c))
    reopened = c.client.post(path(flow)+'/action', json=action_body(flow, 'reopen_step', 'review'))
    assert reopened.status_code == 200
    assert PRIVATE not in reopened.text
    assert reopened.json()['steps']['review']['history'][0]['result']['business']['fingerprint']
    raw = c.flows.raw('reimbursement', flow['id'])
    assert raw['data']['steps']['review']['history'][0]['result']['business']['snapshot']['private_snapshot'] == PRIVATE


def test_recheck_updates_same_source_version_preserves_old_confirmation_and_forbids_source_change(workflow_scope):
    c = workflow_scope; flow = complete(c, create(c))
    c.base.finance.store.change(c.own['id'], 1, 'fixture-change', str(uuid4()), {},
        lambda row, db: row['data'] | {'facts': row['data']['facts'] | {'title': '虚构更正后原单'}})
    current = c.client.get(path(flow)).json(); source = c.base.attribution._source('reimbursement', c.own['id'])
    assert current['binding_needs_recheck']
    body = {'version': current['version'], 'key': str(uuid4()), 'source_version': source['version'],
        'source_fingerprint': token(source), 'reason': '虚构对同一原单的新版本重新核对', 'confirmed': True}
    result = c.client.post(path(flow)+'/recheck', json=body)
    assert result.status_code == 200, result.text
    assert result.json()['source']['id'] == c.own['id'] and not result.json()['binding_needs_recheck']
    assert result.json()['steps']['review']['status'] == 'pending'
    assert len(result.json()['steps']['review']['history']) == 1
    assert PRIVATE not in result.text
    body['subject_id'] = c.other['id']
    assert c.client.post(path(flow)+'/recheck', json=body).status_code == 422


def test_tampered_binding_does_not_transfer_permission_to_other_source(workflow_scope):
    c = workflow_scope; flow = create(c); engine = c.flows.engine('reimbursement')
    engine.rebind(flow['id'], BindingUpdate(version=flow['version'], key=str(uuid4()), subject_id=c.other['id'],
        reason='虚构模拟不一致旧数据', confirmed=True), 'legacy-admin')
    assert c.client.get(path(flow)).status_code == 404


def test_reminder_reads_do_not_scan_and_named_followup_preserves_case_scope(workflow_scope):
    c = workflow_scope; flow = create(c); engine = c.flows.engine('reimbursement')
    before = engine.store.export()
    assert c.client.get(path(flow)+'/reminders').json()['items'] == []
    assert engine.store.export() == before
    c.clock[0] = date(2026, 11, 10); c.runner.tick()
    row = next(item for item in c.client.get(path(flow)+'/reminders').json()['items'] if item['data']['status']=='open')
    response = c.client.post(path(flow)+'/reminders/'+row['id'], json={'version': row['version'], 'key': str(uuid4()),
        'action': 'followup', 'note': '虚构登记本人跟进结果'})
    assert response.status_code == 200, response.text
    assert response.json()['data']['history'][-1]['actor_identity']['actor'] == 'platform:staff'


def test_reminder_uuid_from_another_case_cannot_be_acted_on(workflow_scope):
    c = workflow_scope; first = create(c); engine = c.flows.engine('reimbursement')
    template = c.client.get(PREFIX+'/reimbursement/templates').json()['items'][0]
    second = c.client.post(PREFIX+'/reimbursement/cases', json={'key': str(uuid4()), 'template_id': template['id'],
        'title': '虚构另一核对流程', 'source': source_ref(c.own), 'synthetic': True, 'confirmed': True}).json()
    c.clock[0] = date(2026, 11, 10); c.runner.tick()
    other = c.client.get(path(second)+'/reminders').json()['items'][0]
    before = engine.store.export()
    assert c.client.post(path(first)+'/reminders/'+other['id'], json={'version': other['version'], 'key': str(uuid4()),
        'action': 'followup', 'note': '虚构错误提醒来源'}).status_code == 404
    assert engine.store.export() == before


def test_private_native_conversation_answers_and_exact_retry_do_not_execute_business(workflow_scope):
    c = workflow_scope; flow = create(c); chat = start(c, flow)
    native = (c.base.finance.store.export(), c.base.people.admin.export())
    body = {'version': chat['version'], 'key': str(uuid4()), 'question': '下一步该核对什么？', 'synthetic': True}
    response = c.client.post(path(flow)+'/conversations/'+chat['id']+'/turns', json=body)
    assert response.status_code == 200, response.text
    assert len(response.json()['data']['turns']) == 1 and PRIVATE not in response.text
    retry = c.client.post(path(flow)+'/conversations/'+chat['id']+'/turns', json=body)
    assert retry.status_code == 200 and len(retry.json()['data']['turns']) == 1
    assert (c.base.finance.store.export(), c.base.people.admin.export()) == native


def test_other_current_source_readers_cannot_read_or_append_private_conversation(workflow_scope):
    c = workflow_scope; flow = create(c, source=c.own_submitted); chat = start(c, flow)
    assert c.client.get(path(flow)+'/conversations', headers=headers('reviewer')).json()['items'] == []
    assert c.client.get(path(flow)+'/conversations/'+chat['id'], headers=headers('reviewer')).status_code == 404
    assert c.client.post(path(flow)+'/conversations/'+chat['id']+'/turns', json={'version': chat['version'],
        'key': str(uuid4()), 'question': '虚构代替本人提问', 'synthetic': True}, headers=headers('admin')).status_code == 403


def test_old_unmarked_conversation_is_not_adopted(workflow_scope):
    c = workflow_scope; flow = create(c); service = c.guides.service('reimbursement', create=True)
    old = service.start(flow['id'], str(uuid4()))
    assert c.client.get(path(flow)+'/conversations').json()['items'] == []
    assert c.client.get(path(flow)+'/conversations/'+old['id']).status_code == 404


def test_historical_reply_does_not_bypass_lost_current_source_access(workflow_scope):
    c = workflow_scope; flow = create(c); chat = start(c, flow)
    response = c.client.post(path(flow)+'/conversations/'+chat['id']+'/turns', json={'version': chat['version'],
        'key': str(uuid4()), 'question': '之前的历史依据是什么？', 'focus': 'history', 'synthetic': True})
    assert response.status_code == 200 and response.json()['data']['turns'][-1]['historical_only']
    service = c.guides.existing('reimbursement'); before = service.store.export()
    c.base.auth.staff['roles'] = ['REVIEWER']
    assert c.client.get(path(flow)+'/conversations/'+chat['id']).status_code in {403, 404}
    assert service.store.export() == before


def test_saved_reply_is_marked_stale_after_source_changes(workflow_scope):
    c = workflow_scope; flow = create(c); chat = start(c, flow)
    answer = c.client.post(path(flow)+'/conversations/'+chat['id']+'/turns', json={'version': chat['version'],
        'key': str(uuid4()), 'question': '下一步先核对什么？', 'synthetic': True})
    assert answer.status_code == 200
    c.base.finance.store.change(c.own['id'], 1, 'fixture-update', str(uuid4()), {},
        lambda row, db: row['data'] | {'facts': row['data']['facts'] | {'title': '虚构已更正事项'}})
    current = c.client.get(path(flow)+'/conversations/'+chat['id'])
    assert current.status_code == 200 and current.json()['data']['turns'][0]['needs_recheck']


def test_reports_freeze_scoped_bytes_keep_old_files_and_do_not_copy_internal_snapshots(workflow_scope):
    c = workflow_scope; flow = complete(c, create(c)); saved, body = report(c, flow)
    original = {fmt: c.client.get(file['url']).content for fmt, file in saved['files'].items()}
    assert PRIVATE not in original['json'].decode() and '核对' in original['html'].decode()
    reopened = c.client.post(path(flow)+'/action', json=action_body(flow, 'reopen_step', 'review'))
    assert reopened.status_code == 200
    replay = c.client.post(path(flow)+'/reports', json=body)
    assert replay.status_code == 200 and replay.json()['id'] == saved['id']
    for fmt, file in saved['files'].items():
        result = c.client.get(file['url'])
        assert result.status_code == 200 and result.content == original[fmt]
        assert sha256(result.content).hexdigest() == file['sha256']


def test_report_download_and_history_do_not_outlive_source_permission(workflow_scope):
    c = workflow_scope; flow = create(c); saved, _ = report(c, flow)
    before = c.base.erp.store.export()
    c.base.auth.staff['roles'] = ['REVIEWER']
    assert c.client.get(saved['files']['xlsx']['url']).status_code == 403
    assert c.client.get(path(flow)+'/reports').status_code in {403, 404}
    assert c.base.erp.store.export() == before


def test_report_cannot_be_downloaded_by_another_visible_source_reader(workflow_scope):
    c = workflow_scope; flow = create(c, source=c.own_submitted); saved, _ = report(c, flow)
    assert c.client.get(saved['files']['html']['url'], headers=headers('reviewer')).status_code == 403
    assert c.client.get(path(flow)+'/reports', headers=headers('reviewer')).json()['items'] == []


def test_workitem_link_uses_real_fixed_source_and_native_binding_version(workflow_scope):
    c = workflow_scope; flow = create(c)
    row = c.client.post('/api/erp/office/work-items', json={'title': '虚构集中跟进', 'domain': 'finance',
        'key': str(uuid4()), 'synthetic': True, 'business_source': source_ref(c.own), 'link_reason': '虚构跟进当前报销'}).json()
    linked = c.client.post('/api/erp/office/work-items/'+row['id']+'/links', json={'version': row['version'],
        'key': str(uuid4()), 'workflow': {'domain': 'finance', 'case_id': flow['id']}, 'reason': '虚构核对同一原单流程'})
    assert linked.status_code == 200, linked.text
    assert linked.json()['data']['links']['workflow']['available']


@pytest.mark.parametrize('target', ['case', 'conversation', 'report'])
def test_role_loss_before_native_or_artifact_commit_rolls_back_all_new_records(workflow_scope, monkeypatch, target):
    c = workflow_scope
    if target=='case':
        template = prepare(c); store = c.flows.engine('reimbursement').store
        url, body = PREFIX+'/reimbursement/cases', {'key': str(uuid4()), 'template_id': template['id'],
            'title': '虚构撤权队列', 'source': source_ref(c.own), 'synthetic': True, 'confirmed': True}
    else:
        flow = create(c)
        if target=='conversation':
            store = c.guides.service('reimbursement', create=True).store
            url, body = path(flow)+'/conversations', {'key': str(uuid4()), 'synthetic': True}
        else:
            store = c.base.erp.store
            url, body = path(flow)+'/reports', {'key': str(uuid4()), 'version': flow['version'],
                'expected_fingerprint': flow['fingerprint'], 'reason': '虚构撤权前保存', 'synthetic': True}
    before = store.export(); event = store.event; reached = []

    def revoked(db, identifier, action, version):
        event(db, identifier, action, version); assert db.in_transaction
        reached.append(identifier); c.base.auth.staff['roles'] = ['BUILDER']
    monkeypatch.setattr(store, 'event', revoked)
    assert c.client.post(url, json=body).status_code == 403 and reached
    assert store.export() == before


def test_step_cache_rechecks_current_authority_after_actual_native_begin(workflow_scope, monkeypatch):
    c = workflow_scope; flow = create(c); body = action_body(flow, step='review')
    assert c.client.post(path(flow)+'/action', json=body).status_code == 200
    store = c.flows.engine('reimbursement').store; before = store.export(); connect = store.connect; entered = []

    @contextmanager
    def revoked():
        with connect() as db:
            assert db.in_transaction; entered.append(True)
            if len(entered)==2:c.base.auth.staff['roles'] = ['BUILDER']
            yield db
    monkeypatch.setattr(store, 'connect', revoked)
    assert c.client.post(path(flow)+'/action', json=body).status_code == 403
    monkeypatch.setattr(store, 'connect', connect)
    assert len(entered)>=2 and store.export() == before


def test_download_final_refresh_rejects_replaced_identity_without_altering_saved_report(workflow_scope, monkeypatch):
    c = workflow_scope; flow = create(c); saved, _ = report(c, flow)
    before = c.base.erp.store.export(); decode = base64.b64decode

    def replaced(*args, **kwargs):
        result = decode(*args, **kwargs); c.base.auth.sessions['staff'] = deepcopy(c.base.auth.staff)
        return result
    monkeypatch.setattr(base64, 'b64decode', replaced)
    assert c.client.get(saved['files']['xlsx']['url']).status_code in {401, 403}
    assert c.base.erp.store.export() == before


@pytest.mark.parametrize('mutation',['valid','extra-key','missing-id','wrong-id','wrong-record-kind','wrong-schema','wrong-version'])
def test_restore_workflow_report_retains_native_id_only_command_and_rejects_malformed_exports(workflow_scope,tmp_path,mutation):
    import json
    c=workflow_scope;flow=create(c);saved,_=report(c,flow)
    original=c.base.erp.store.export();bundle=deepcopy(original);payload=bundle['payload']
    command=next(row for row in payload['commands'] if json.loads(row['result'])=={'id':saved['id']})
    record=next(row for row in payload['records'] if row['id']==saved['id'])
    if mutation=='extra-key':command['result']=encoded({'id':saved['id'],'extra':True})
    elif mutation=='missing-id':command['result']=encoded({})
    elif mutation=='wrong-id':command['result']=encoded({'id':str(uuid4())})
    elif mutation=='wrong-record-kind':record['kind']='erp_object'
    elif mutation=='wrong-schema':
        data=json.loads(record['data']);data['schema']='wrong';record['data']=encoded(data)
    elif mutation=='wrong-version':record['version']=2
    bundle['sha256']=sha256(encoded(payload).encode()).hexdigest()
    target=Store(tmp_path/'restored-ERP','erp')
    if mutation=='valid':
        target.restore_empty(bundle)
        assert target.export()==original
        assert target.get(saved['id'])['data']==c.base.erp.store.get(saved['id'])['data']
        with pytest.raises(ValueError,match='restore requires empty target'):target.restore_empty(bundle)
        assert target.export()==original
    else:
        with pytest.raises(ValueError):target.restore_empty(bundle)
        assert target.export()['payload']['records']==[]
