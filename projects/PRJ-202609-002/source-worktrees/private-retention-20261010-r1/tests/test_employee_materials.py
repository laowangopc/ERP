"""Employee-owned material plans, evidence and business completion gates."""
from tests.test_flows import post, key
from tests.test_flows import cmd, completion, tasks, material_plan, employee, active
from tests.test_employment import upload, assignment_body
from copy import deepcopy
from datetime import date
from concurrent.futures import ThreadPoolExecutor
import pytest
from core.store import Store, encoded
from people_domain.employee_materials import Catalog, MaterialDecision


BASE = '/api/people/employment/'


def raw_employee(client):
    return post(client, '/api/people/records', {'key': key(), 'code': 'TEST-'+key()[:8],
        'name': '测试材料同事', 'role': '测试运营', 'start': '2026-09-01',
        'probation_end': '2026-09-30', 'synthetic': True})


def test_legacy_or_new_employee_without_catalog_cannot_be_declared_ready(client):
    row = raw_employee(client)
    detail = client.get(BASE+row['id']+'/materials')
    assert detail.status_code == 200, detail.text
    assert detail.json()['assessment']['ready'] is False
    assert detail.json()['assessment']['status'] == 'unconfigured'


def requirement(key='offer', **fields):
    return {'key': key, 'label': '核准的入职安排', 'stages': ['onboarding'], 'required': True, 'when': {}, **fields}


def view(client, row, stage='onboarding'):
    result = client.get(BASE+row['id']+'/materials?stage='+stage)
    assert result.status_code == 200, result.text
    return result.json()['assessment']


def decide(client, row, action, material_key='offer', status=200, **fields):
    return post(client, BASE+row['id']+'/materials/'+material_key,
        cmd(row, action=action, note='已人工核对本次材料和办理依据', confirmed=True, **fields), status)


def supplied(client, row, spec=None):
    row = material_plan(client, row, [spec or requirement()])
    row = upload(client, row)
    return decide(client, row, 'accept', original_id=row['data']['originals'][-1])


def test_catalog_is_required_for_direct_task_and_completion(client):
    row = raw_employee(client)
    post(client, '/api/people/records/'+row['id']+'/task', cmd(row, task='核对入职资料', done=True), 409)
    post(client, '/api/people/records/'+row['id']+'/activate', completion(row), 409)
    row = material_plan(client, row, [requirement()])
    assert not view(client, row)['ready']
    post(client, '/api/people/records/'+row['id']+'/task', cmd(row, task='核对入职资料', done=True), 409)
    row = upload(client, row)
    row = decide(client, row, 'accept', original_id=row['data']['originals'][-1])
    row = tasks(client, row)
    row = post(client, '/api/people/records/'+row['id']+'/activate', completion(row))
    assert row['data']['status'] == 'active'


def test_empty_catalog_requires_explicit_basis_and_reason(client):
    row = raw_employee(client)
    body = cmd(row, requirements=[], approval_reference='人工核准依据', note='清单已经核对', confirmed=True)
    post(client, BASE+row['id']+'/materials/catalog', body, 422)
    post(client, BASE+row['id']+'/materials/catalog', {**body, 'empty_reason':'无'}, 422)
    row = material_plan(client, row)
    assert view(client, row)['ready']
    assert row['data']['material_catalog']['actor'] == 'admin'


def test_followup_reminder_closes_after_supply_and_reopens(client, setup):
    row = material_plan(client, raw_employee(client), [requirement()])
    row = decide(client, row, 'followup', responsible='测试经办人', due='2026-09-13')
    notices = post(client, '/api/reminders/people/refresh', {})
    reminder = next(n for n in notices if n['data'].get('step') == 'material_offer')
    assert reminder['data']['status'] == 'open'
    assert reminder['data']['level'] == 'overdue'
    row = upload(client, row)
    row = decide(client, row, 'accept', original_id=row['data']['originals'][-1])
    state = row['data']['material_catalog']['entries']['offer']
    assert state['followup']['status'] == 'closed'
    assert state['history'][-1]['previous']['followup']['responsible'] == '测试经办人'
    closed = next(n for n in post(client, '/api/reminders/people/refresh', {}) if n['id'] == reminder['id'])
    assert closed['data']['status'] == 'closed'
    row = decide(client, row, 'reopen')
    reopened = next(n for n in post(client, '/api/reminders/people/refresh', {}) if n['id'] == reminder['id'])
    assert reopened['data']['status'] == 'open'
    assert not view(client, row)['ready']
    assert row['data']['originals']


def test_accept_replace_keeps_originals_and_full_history(client):
    row = supplied(client, raw_employee(client))
    old = row['data']['originals'][0]
    row = upload(client, row, raw=b'Corrected fictional original', name='修订材料.txt')
    new = row['data']['originals'][-1]
    row = decide(client, row, 'accept', original_id=new)
    entry = row['data']['material_catalog']['entries']['offer']
    assert entry['original_id'] == new
    assert entry['history'][-1]['previous']['original_id'] == old
    assert client.get(BASE+row['id']+'/originals/'+old).content == b'Fictional approved decision'
    assert view(client, row)['ready']


@pytest.mark.parametrize('condition,expected', [({},'missing'), ({'role':'其他岗位'},'not_applicable'),
    ({'department':'测试部门'},'applicability_unknown'), ({'role':'测试运营'},'missing')])
def test_applicability_uses_bounded_current_employee_facts(client, condition, expected):
    row = material_plan(client, raw_employee(client), [requirement(when=condition)])
    assessment = view(client, row)
    assert assessment['items'][0]['status'] == expected
    assert assessment['ready'] is (expected == 'not_applicable')


def test_approved_exception_needs_basis_and_preserves_followup(client):
    row = material_plan(client, raw_employee(client), [requirement(when={'department':'测试部门'})])
    row = decide(client, row, 'followup', responsible='经办人', due='2026-09-14')
    decide(client, row, 'waive', status=422)
    row = decide(client, row, 'waive', approval_reference='经核准本阶段不需提供此件')
    assert view(client, row)['ready']
    assert row['data']['material_catalog']['entries']['offer']['followup']['result'] == 'waive'


def test_role_change_invalidates_conditional_attestation(client, setup):
    row = supplied(client, employee(client), requirement(stages=['record'], when={'department':'测试部门'}))
    # Material acceptance cannot invent the missing department's applicability.
    assert not view(client, row, 'record')['ready']
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        data = deepcopy(row['data']); data['department'] = '测试部门'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    row = store.get(row['id'])
    assert view(client, row, 'record')['items'][0]['status'] == 'facts_changed'
    row = decide(client, row, 'accept', original_id=row['data']['originals'][-1])
    assert view(client, row, 'record')['ready']


def test_catalog_revision_preserves_unchanged_receipts_and_archives_removed_items(client):
    row = supplied(client, raw_employee(client))
    prior = deepcopy(row['data']['material_catalog'])
    row = material_plan(client, row, [requirement(), requirement('extra', label='补充材料')])
    assert row['data']['material_catalog_history'] == [prior]
    assert row['data']['material_catalog']['entries']['offer'] == prior['entries']['offer']
    assert view(client, row)['items'][0]['ready']
    assert not view(client, row)['ready']
    row = material_plan(client, row, [requirement('extra', label='补充材料')])
    assert row['data']['material_catalog_history'][-1]['entries']['offer']['original_id']
    assert row['data']['originals']


@pytest.mark.parametrize('damage', ['foreign','bytes','owner','version','receipt'])
def test_original_and_receipt_validation_cannot_be_bypassed(client, setup, damage):
    row = supplied(client, raw_employee(client))
    store = setup[1].state.domains['people_admin'].people
    if damage == 'foreign':
        other = upload(client, employee(client))
        decide(client, row, 'accept', status=404, original_id=other['data']['originals'][-1])
        return
    with store.connect() as db:
        if damage == 'receipt':
            data = deepcopy(row['data']); data['material_catalog']['entries']['offer']['decision'] = 'waived'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
        else:
            original = store.get(row['data']['originals'][-1], db)
            data = original['data']
            if damage == 'bytes': data['content_base64'] = 'AAAA'
            elif damage == 'owner': data['employee_id'] = key()
            else: original['version'] = 2
            db.execute('UPDATE records SET data=?,version=? WHERE id=?', (encoded(data),original['version'],original['id']))
    assert not view(client, row)['ready']
    post(client, '/api/people/records/'+row['id']+'/task', cmd(row, task='核对入职资料', done=True), 409)


def test_optional_item_only_blocks_when_an_explicit_followup_is_open(client):
    row = material_plan(client, raw_employee(client), [requirement(required=False)])
    assert view(client, row)['ready']
    row = decide(client, row, 'followup', responsible='经办人', due='2026-09-14')
    assert not view(client, row)['ready']
    row = decide(client, row, 'waive', approval_reference='批准不补收')
    assert view(client, row)['ready']


def test_future_assignment_rechecks_changed_material_plan(client, setup):
    row = upload(client, active(client))
    row = post(client, BASE+row['id']+'/assignment', assignment_body(row, effective_on='2026-10-01'))
    row = material_plan(client, row, [requirement(stages=['assignment'])])
    service = setup[1].state.domains['people_admin']
    service.employment.today = lambda: date(2026,10,1)
    service.employment.advance()
    latest = service.people.get(row['id'])
    assert latest['data']['employment_history'][0]['status'] == 'blocked'
    assert latest['data']['role'] == '测试运营'


def test_reading_materials_never_changes_records_or_notifications(client, setup):
    row = material_plan(client, raw_employee(client), [requirement()])
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    notices = client.get('/api/reminders/people').json()
    for _ in range(2):
        view(client, row)
        client.get('/api/people/checks')
    assert store.export() == before
    assert client.get('/api/reminders/people').json() == notices


def test_command_replay_stale_page_payload_collision_and_actor(client):
    row = material_plan(client, raw_employee(client), [requirement()])
    body = cmd(row, action='followup', responsible='经办人', due='2026-09-14', note='约定补收', confirmed=True)
    path = BASE+row['id']+'/materials/offer'
    first = post(client, path, body)
    assert post(client, path, body) == first
    post(client, path, {**body, 'note':'改变说明'}, 409)
    post(client, path, {**body, 'key':key()}, 409)
    post(client, path, {**body, 'key':key(), 'actor':'fake'}, 422)
    assert first['data']['material_catalog']['entries']['offer']['history'][0]['actor'] == 'admin'


def test_only_one_concurrent_catalog_can_replace_the_same_version(client, setup):
    row = employee(client)
    service = setup[1].state.domains['people_admin'].materials
    def attempt():
        try:
            return service.catalog(row['id'], Catalog(**cmd(row, requirements=[requirement()],
                approval_reference='虚构核准', note='更正材料清单', confirmed=True)), 'admin')['version']
        except ValueError:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: attempt(), range(2)))
    assert outcomes.count('conflict') == 1


def test_whole_export_restores_catalog_originals_followup_and_replacement(client, setup, tmp_path):
    row = supplied(client, raw_employee(client))
    row = decide(client, row, 'reopen')
    row = decide(client, row, 'followup', responsible='经办人', due='2026-09-20')
    exported = setup[1].state.domains['people_admin'].people.export()
    restored = Store(tmp_path/'restored-materials', 'people')
    restored.restore_empty(exported)
    assert restored.export() == exported
    assert restored.get(row['id']) == row


@pytest.mark.parametrize('action', ['documents','activate'])
def test_linked_sop_cannot_bypass_materials_and_pins_the_catalog(client, setup, action):
    from tests.test_workflow_evidence import business_spec
    from tests.test_workflows import template, case, complete, command, action as flow_action
    flow = '/api/workflows/people'
    row = tasks(client, employee(client))
    row = material_plan(client, row, [requirement()])
    current = case(client, template(client, flow, business_spec('people.'+action)), flow, subject_id=row['id'])
    complete(client, current, 'execute', flow, status=409)
    store = setup[1].state.domains['people_admin'].people
    assert store.get(row['id']) == row
    row = upload(client, row)
    row = decide(client, row, 'accept', original_id=row['data']['originals'][-1])
    # No silent rebinding after external material completion.
    complete(client, current, 'execute', flow, status=409)
    current = post(client, flow+'/cases/'+current['id']+'/binding', command(current,
        subject_id=row['id'], reason='重新核对已补齐的员工材料', confirmed=True))
    current = complete(client, current, 'execute', flow)
    reference = current['data']['steps']['execute']['result']['business']['employee_snapshot']
    frozen = store.get(reference['id'])
    assert frozen['data']['before']['data']['material_catalog'] == row['data']['material_catalog']
    assert frozen['data']['originals'][0]['id'] == row['data']['originals'][0]
    row = store.get(row['id'])
    row = decide(client, row, 'reopen')
    assert store.get(reference['id']) == frozen


def test_offboarding_materials_block_archive_checkbox_and_finish(client):
    from tests.test_offboarding_settlement import reviewed, check
    from tests.test_offboarding_expenses import unchanged
    row = material_plan(client, active(client), [requirement(stages=['offboarding'])])
    row = post(client, '/api/people/records/'+row['id']+'/depart', cmd(row, end='2026-09-14', confirmed=True))
    reviewed(client, row)
    assert check(client, row)['ready']
    post(client, '/api/people/records/'+row['id']+'/task', cmd(row, task='确认资料归档', done=True), 409)
    post(client, '/api/people/records/'+row['id']+'/finish', completion(row), 409)
    row = upload(client, row)
    row = decide(client, row, 'accept', original_id=row['data']['originals'][-1])
    row = tasks(client, row)
    # Material/task changes invalidate the earlier settlement's employee version.
    assert not check(client, row)['ready']
    before = unchanged(client.app)
    post(client, '/api/people/records/'+row['id']+'/finish', completion(row), 409)
    assert unchanged(client.app) == before
    reviewed(client, row)
    assert check(client, row)['ready']
    row = post(client, '/api/people/records/'+row['id']+'/finish', completion(row))
    assert row['data']['status'] == 'departed'


def test_material_mutations_require_login_csrf_and_confirmed_human(client, setup):
    from fastapi.testclient import TestClient
    row = employee(client)
    path = BASE+row['id']+'/materials/catalog'
    body = cmd(row, requirements=[requirement()], approval_reference='核准清单',note='重新核对',confirmed=True)
    guest = TestClient(setup[1], base_url='http://127.0.0.1')
    assert guest.get(BASE+row['id']+'/materials').status_code == 401
    assert guest.post(path,json=body).status_code == 401
    csrf = client.headers.pop('x-csrf-token')
    try: assert client.post(path,json=body).status_code == 403
    finally: client.headers['x-csrf-token'] = csrf
    post(client,path,{**body,'confirmed':False},422)


def test_production_mode_fictional_materials_cold_restore_and_continue(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup, restore
    root = data_root(tmp_path/'production', 'production', initialize=True)
    client, app = connect(root)
    row = post(client, '/api/people/records', {'key':key(),'code':'MATERIALS-FICTIONAL-01',
        'name':'虚构材料同事','role':'虚构岗位','start':'2026-09-01','probation_end':'2026-09-30','synthetic':False})
    post(client, '/api/people/records/'+row['id']+'/task',cmd(row,task='核对入职资料',done=True),409)
    row = supplied(client,row)
    row = decide(client,row,'reopen')
    row = decide(client,row,'followup',responsible='虚构材料经办人',due='2026-09-20')
    archive = tmp_path/'private-synthetic-materials-backup.zip'
    backup(root,archive)
    target = tmp_path/'restored'
    restore(archive,target)
    recovered, restored = connect(target)
    assert restored.state.domains['people_admin'].people.get(row['id']) == row
    assert not view(recovered,row)['ready']
    row = decide(recovered,row,'accept',original_id=row['data']['originals'][-1])
    assert view(recovered,row)['ready']
    assert app.state.domains['people_admin'].people.get(row['id'])['data']['material_catalog']['entries']['offer']['decision']=='pending'
