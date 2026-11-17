"""B-13 observes meeting facts; checking a SOP never performs native actions."""
from copy import deepcopy
from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import create_app
from tests.conftest import PASSWORD
from tests.test_flows import cmd, post
from tests.test_meetings import meeting, command
from tests.test_meeting_evidence import confirmed, put_file, mutate
from tests.test_meeting_material_archive import closed, closed_revised
from tests.test_meeting_minutes_revision import revise
from tests.test_workflows import key

BASE = '/api/workflows/admin'
STEPS = ['record', 'minutes', 'decisions', 'progress', 'acceptance', 'archive']


def specification(client):
    rows = client.get(BASE + '/linked-templates').json()
    match = [row for row in rows if row['definition']['code'] == 'B-13-LINKED']
    assert len(match) == 1, 'Missing the native meeting SOP reference template.'
    assert match[0]['subject_kind'] == 'meeting'
    return match[0]['definition']


def template(client):
    row = post(client, BASE + '/templates', {'key': key(), 'definition': specification(client)})
    return post(client, BASE + '/templates/' + row['id'] + '/action', cmd(row,
        action='publish', confirmed=True, note='仅虚构测试，核对六阶段会议事实'))


def case(client, native, tpl=None, expected=200):
    tpl = tpl or template(client)
    return post(client, BASE + '/cases', {'key': key(), 'template_id': tpl['id'],
        'title': '虚构会议全过程核对', 'subject_id': native['id'], 'materials': {},
        'synthetic': True}, expected)


def reload(client, row):
    return client.get(BASE + '/cases/' + row['id']).json()


def observe(client, row, step, expected=200, **changes):
    body = cmd(row, action='complete_step', step=step, confirmed=True,
        note='本人逐项对照虚构会议台账', evidence=[{'description': '已核对实际记录及原件'}],
        source_fingerprint=row['business_check']['fingerprint'])
    body.update(changes)
    return post(client, BASE + '/cases/' + row['id'] + '/action', body, expected)


def finish(client, row, expected=200):
    return post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='close', confirmed=True, note='六阶段已逐项对照原会议',
        source_fingerprint=row['business_check']['fingerprint']), expected)


def completed(client, native=None):
    native = native or closed(client)[0]
    row = case(client, native)
    for step in STEPS:
        row = observe(client, row, step)
    return native, finish(client, row)


def native_add(client, row, label='第一项'):
    return post(client, '/api/admin/meetings/' + row['id'] + '/decisions', command(row,
        title='虚构决议' + label, owner='虚构负责人', due='2026-09-14',
        acceptance_criteria='核对实际结果凭据', note='本人核对后拆分', confirmed=True))


def native_progress(client, row, identifier):
    return post(client, '/api/admin/meetings/' + row['id'] + '/decisions/' + identifier + '/progress',
        command(row, update='本轮已取得材料，待本人验收', confirmed=True))


def native_accept(client, row, identifier):
    row = put_file(client, row, b'fictional current outcome ' + uuid4().hex.encode())
    return post(client, '/api/admin/meetings/' + row['id'] + '/decisions/' + identifier + '/accept',
        command(row, result='本人核对本轮结果符合标准', evidence_reference='本轮实际结果原件',
                originals=[row['data']['originals'][-1]], confirmed=True))


def test_reference_has_six_required_ordered_observations(client):
    spec = specification(client)
    assert not spec['materials']
    assert [item['key'] for item in spec['steps']] == STEPS
    for index, step in enumerate(spec['steps']):
        assert step['action'].startswith('admin.meeting_')
        assert step['depends_on'] == ([STEPS[index - 1]] if index else [])
        assert step['optional'] is False and step['when'] is None


@pytest.mark.parametrize('change', ['drop', 'skip', 'action', 'condition', 'dependency', 'material', 'code'])
def test_template_cannot_weaken_meeting_fact_controls(client, change):
    spec = deepcopy(specification(client))
    if change == 'drop':
        spec['steps'].pop()
    elif change == 'skip':
        spec['steps'][-1]['optional'] = True
    elif change == 'action':
        spec['steps'][-1]['action'] = 'record'
    elif change == 'condition':
        spec['materials'] = [{'key': 'choice', 'label': '办理情况', 'kind': 'choice',
                              'choices': ['继续', '不办']}]
        spec['steps'][-1]['when'] = {'material': 'choice', 'equals': '不办'}
    elif change == 'dependency':
        spec['steps'][-1]['depends_on'] = []
    elif change == 'material':
        spec['materials'] = [{'key': 'proof', 'label': '自由文本凭据', 'kind': 'text'}]
    else:
        spec['code'] = 'OTHER-MEETING'
    post(client, BASE + '/templates', {'key': key(), 'definition': spec}, 422)


def test_template_allows_own_instructions_titles_and_deadlines(client):
    spec = specification(client)
    spec['name'] = '虚构会议核对参考流程'
    spec['steps'][0].update(title='核对本次会议安排', instructions='对照本次会议原台账。', due_days=2)
    row = post(client, BASE + '/templates', {'key': key(), 'definition': spec})
    assert row['data']['definition']['steps'][0]['due_days'] == 2


def test_draft_record_observation_does_not_confirm_minutes_or_archive(setup, client):
    native = meeting(client)
    row = case(client, native)
    assert row['ready_steps'] == ['record']
    store = setup[1].state.domains['people_admin'].admin
    before = store.export()
    row = observe(client, row, 'record')
    assert store.export() == before
    for step in STEPS[1:]:
        observe(client, row, step, 409)
    assert store.export() == before
    receipt = row['data']['steps']['record']['result']['business']
    assert receipt['observational'] and receipt['id'] == native['id']
    assert row['data']['external_action_performed'] is False
    assert not row['business_check']['closed_current']
    finish(client, row, 409)


def test_each_stage_requires_all_current_native_facts_without_false_invalidation(client):
    native = confirmed(client)
    row = case(client, native)
    row = observe(client, row, 'record')
    row = observe(client, row, 'minutes')
    observe(client, row, 'decisions', 409)
    native = native_add(client, native)
    first = native['data']['decisions'][-1]['id']
    native = native_add(client, native, '第二项')
    second = native['data']['decisions'][-1]['id']
    row = reload(client, row)
    assert not row['business_check']['stale_steps']
    row = observe(client, row, 'decisions')
    native = native_progress(client, native, first)
    row = reload(client, row)
    observe(client, row, 'progress', 409)
    native = native_progress(client, native, second)
    row = reload(client, row)
    assert not row['business_check']['stale_steps']
    row = observe(client, row, 'progress')
    native = native_accept(client, native, first)
    row = reload(client, row)
    observe(client, row, 'acceptance', 409)
    native = native_accept(client, native, second)
    row = reload(client, row)
    assert not row['business_check']['stale_steps']
    row = observe(client, row, 'acceptance')
    observe(client, row, 'archive', 409)
    native = post(client, '/api/admin/meetings/' + native['id'] + '/archive',
        command(native, note='逐项结果与实际原件已核对', confirmed=True))
    row = reload(client, row)
    assert not row['business_check']['stale_steps']
    row = observe(client, row, 'archive')
    row = finish(client, row)
    assert row['business_check']['closed_current']


def test_native_reopen_keeps_old_receipts_and_invalidates_only_later_observations(setup, client):
    native, row = completed(client)
    old = deepcopy(row['data'])
    decision_id = native['data']['decisions'][0]['id']
    native = post(client, '/api/admin/meetings/' + native['id'] + '/decisions/' + decision_id + '/reopen',
        command(native, reason='本人发现结果需重新核对', confirmed=True))
    store = setup[1].state.workflows['admin'].store
    before = store.export()
    changed = reload(client, row)
    assert store.export() == before
    assert changed['data'] == old
    assert set(changed['business_check']['stale_steps']) == {'progress', 'acceptance', 'archive'}
    assert not changed['business_check']['closed_current']
    assert any(task['case_id'] == row['id'] and task['needs_review']
               for task in client.get(BASE + '/tasks').json())
    post(client, '/api/reminders/admin/refresh', {})
    assert store.get(row['id'])['data'] == old
    changed = post(client, BASE + '/cases/' + row['id'] + '/action', cmd(changed,
        action='reopen', confirmed=True, note='按新的实际结果重新核对'))
    changed = post(client, BASE + '/cases/' + row['id'] + '/action', cmd(changed,
        action='reopen_step', step='progress', confirmed=True, note='保留旧结果并重新核对'))
    assert not changed['business_check']['stale_steps']
    history = changed['data']['steps']['progress']['history']
    assert any(event.get('result') == old['steps']['progress']['result'] for event in history)
    observe(client, changed, 'progress', 409)
    native = native_progress(client, native, decision_id)
    changed = observe(client, reload(client, changed), 'progress')
    native = native_accept(client, native, decision_id)
    changed = observe(client, reload(client, changed), 'acceptance')
    native = post(client, '/api/admin/meetings/' + native['id'] + '/archive',
        command(native, note='重新核对本轮实际结果归档', confirmed=True))
    changed = observe(client, reload(client, changed), 'archive')
    assert finish(client, changed)['business_check']['closed_current']


def test_revision_invalidates_minutes_and_descendants_not_meeting_identity(client):
    native = confirmed(client)
    native = native_add(client, native)
    row = case(client, native)
    for step in STEPS[:3]:
        row = observe(client, row, step)
    native = put_file(client, native, b'fictional revised minute source')
    native = revise(client, native)
    changed = reload(client, row)
    assert set(changed['business_check']['stale_steps']) == set(STEPS[1:])
    assert changed['data']['steps']['minutes']['result'] == row['data']['steps']['minutes']['result']
    observe(client, changed, 'progress', 409)
    changed = post(client, BASE + '/cases/' + row['id'] + '/action', cmd(changed,
        action='reopen_step', step='minutes', confirmed=True, note='依据新纪要重新逐项核对'))
    changed = observe(client, changed, 'minutes')
    assert changed['data']['steps']['minutes']['result']['business']['snapshot']['minutes']['revision'] == 2
    observe(client, changed, 'progress', 409)


def test_unselected_raw_upload_does_not_expire_valid_earlier_observations(client):
    native = confirmed(client)
    row = case(client, native)
    row = observe(client, observe(client, row, 'record'), 'minutes')
    native = put_file(client, native, b'fictional additional not yet selected file')
    changed = reload(client, row)
    assert not changed['business_check']['stale_steps']
    assert changed['business_check']['fingerprint'] != row['business_check']['fingerprint']


@pytest.mark.parametrize('target', ['minutes', 'result', 'historic_minutes', 'historic_result'])
def test_missing_current_or_historic_raw_invalidates_closed_case_without_read_mutations(setup, client, target):
    native, _ = closed_revised(client)
    native, row = completed(client, native)
    data = native['data']
    selected = data['minutes_history'][0 if target.startswith('historic') else -1]['evidence']['originals'][0]['id']
    if 'result' in target:
        receipts = [event for event in data['decisions'][0]['history'] if event['action'] == 'decision-accepted']
        selected = receipts[0 if target.startswith('historic') else -1]['evidence']['originals'][0]['id']
    store = setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        db.execute('DELETE FROM records WHERE id=?', (selected,))
    own = setup[1].state.workflows['admin'].store
    before = own.export()
    changed = reload(client, row)
    assert not changed['business_check']['closed_current']
    assert changed['business_check']['stale_steps']
    assert own.export() == before
    assert client.get(BASE + '/cases/' + row['id'] + '/archive').status_code == 409


def test_legacy_text_meetings_and_unrelated_records_cannot_be_bound(setup, client):
    tpl = template(client)
    native = meeting(client)
    mutate(setup[1].state.domains['people_admin'].admin, native['id'],
           lambda data: data.pop('meeting_evidence_schema'))
    case(client, native, tpl, 409)
    from tests.test_admin_documents import create as document_create
    case(client, document_create(client), tpl, 409)


def test_new_native_meeting_cannot_use_generic_admin_workflow(client):
    spec = {'code': 'TEST-GENERIC', 'name': '虚构普通流程', 'purpose': '不能冒充会议办理',
            'steps': [{'key': 'check', 'title': '文本确认', 'instructions': '填写结果说明。'}]}
    tpl = post(client, BASE + '/templates', {'key': key(), 'definition': spec})
    tpl = post(client, BASE + '/templates/' + tpl['id'] + '/action', cmd(tpl,
        action='publish', confirmed=True, note='仅虚构普通流程'))
    case(client, meeting(client), tpl, 409)


def test_stale_screen_and_same_command_retry_do_not_modify_native_records(setup, client):
    native = meeting(client)
    row = case(client, native)
    native = put_file(client, native)
    workflows = setup[1].state.workflows['admin'].store
    before = workflows.export()
    observe(client, row, 'record', 409)
    assert workflows.export() == before
    changed = reload(client, row)
    command_key = key()
    native_before = setup[1].state.domains['people_admin'].admin.export()
    saved = observe(client, changed, 'record', key=command_key)
    retried = observe(client, changed, 'record', key=command_key)
    assert saved == retried
    assert len(saved['data']['history']) == 1
    assert setup[1].state.domains['people_admin'].admin.export() == native_before


def test_rebind_keeps_old_evidence_and_requires_rechecking_every_stage(client):
    native, row = completed(client)
    other = confirmed(client, meeting(client, code='TEST-OTHER-SOP'))
    row = post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='reopen', confirmed=True, note='本人改选另一次实际会议'))
    row = post(client, BASE + '/cases/' + row['id'] + '/binding', cmd(row,
        subject_id=other['id'], reason='保留历史后改选另一次会议', confirmed=True))
    assert row['data']['binding']['id'] == other['id']
    assert all(item['status'] == 'pending' for item in row['data']['steps'].values())
    assert row['data']['history'][-1]['previous']['id'] == native['id']
    assert not row['business_check']['closed_current']


def test_json_snapshot_keeps_actual_minutes_and_current_round_with_restart(setup, client):
    native, row = completed(client)
    exported = client.get(BASE + '/cases/' + row['id'] + '/export').json()
    snapshot = exported['payload']['business_snapshot']['snapshot']
    assert snapshot['meeting']['id'] == native['id']
    assert snapshot['meeting']['data']['minutes_history'] == native['data']['minutes_history']
    assert len(snapshot['originals']) == 2
    assert exported['payload']['case']['business_check']['closed_current']
    again = TestClient(create_app(setup[2], password=PASSWORD, today=lambda: date(2026, 9, 14)),
                       base_url='http://127.0.0.1')
    again.headers['x-csrf-token'] = again.post('/api/login',
        json={'username': 'admin', 'password': PASSWORD}).json()['csrf']
    assert again.get(BASE + '/cases/' + row['id']).json()['business_check']['closed_current']


def test_observations_require_authentication_and_csrf(setup, client):
    native = meeting(client)
    row = case(client, native)
    anon = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anon.get(BASE + '/cases/' + row['id']).status_code == 401
    headers = deepcopy(dict(client.headers))
    client.headers.pop('x-csrf-token')
    body = cmd(row, action='complete_step', step='record', confirmed=True,
               note='测试未带授权校验', evidence=[{'description': '测试依据'}],
               source_fingerprint=row['business_check']['fingerprint'])
    response = client.post(BASE + '/cases/' + row['id'] + '/action', json=body)
    assert response.status_code == 403
    client.headers.update(headers)
