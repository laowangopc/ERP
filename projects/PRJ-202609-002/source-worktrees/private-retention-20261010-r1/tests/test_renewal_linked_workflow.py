"""Each B-12 case observes one explicitly selected native renewal cycle."""
from copy import deepcopy

import pytest

from tests.conftest import client, setup
from tests.test_flows import cmd, post
from tests.test_renewals import create, ready, original, command
from tests.test_meeting_evidence import mutate
from tests.test_workflows import key

BASE = '/api/workflows/admin'
STEPS = ['record', 'start', 'materials', 'decision', 'result', 'closure']


def specification(client):
    matches = [item for item in client.get(BASE + '/linked-templates').json()
               if item['definition']['code'] == 'B-12-LINKED']
    assert len(matches) == 1, 'Native cycle-bound renewal SOP reference missing.'
    assert matches[0]['subject_kind'] == 'renewal'
    return matches[0]['definition']


def template(client):
    row = post(client, BASE + '/templates', {'key': key(), 'definition': specification(client)})
    return post(client, BASE + '/templates/' + row['id'] + '/action', cmd(row,
        action='publish', confirmed=True, note='虚构资料，本人明确启用周期核对参考'))


def cycle(native):
    return (native['data']['pending'] or native['data']['periods'][-1]['renewal'])['id']


def selection(native, cycle_id=None):
    return 'renew:' + native['id'] + ':' + (cycle_id or cycle(native))


def case(client, native, tpl=None, selected=None):
    tpl = tpl or template(client)
    return post(client, BASE + '/cases', {'key': key(), 'template_id': tpl['id'],
        'title': '虚构续期具体周期全过程核对', 'subject_id': selected or selection(native),
        'materials': {}, 'synthetic': True})


def reload(client, row):
    return client.get(BASE + '/cases/' + row['id']).json()


def observe(client, row, step, expected=200, **changes):
    body = cmd(row, action='complete_step', step=step, confirmed=True,
        note='本人核对指定周期原生资料', evidence=[{'description': '已对照本轮原件和实际记录'}],
        source_fingerprint=row['business_check']['fingerprint'])
    body.update(changes)
    return post(client, BASE + '/cases/' + row['id'] + '/action', body, expected)


def finish(client, row, expected=200):
    return post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='close', confirmed=True, note='指定周期六阶段核对完成',
        source_fingerprint=row['business_check']['fingerprint']), expected)


def close_native(client, native=None, branch='renew', *, later=False):
    native, _ = ready(client, native or create(client))
    base = '/api/admin/renewals/' + native['id']
    native = post(client, base + '/decision', command(native, decision=branch,
        reason='虚构本人决定，不委托模型批准', confirmed=True))
    native, ref = original(client, native, '本轮独立结果-' + str(native['data']['period_no']) + '.txt')
    values = dict(evidence_ids=[ref], result_reference='TEST-CYCLE-RESULT',
                  note='虚构实际结果登记', confirmed=True)
    if branch == 'renew':
        values.update(new_from='2027-10-01' if later else '2026-10-01',
                      new_until='2028-09-30' if later else '2027-09-30', fee='1300.00')
    else:
        values.update(stopped_on='2026-09-14')
    return post(client, base + ('/renewed' if branch == 'renew' else '/stopped'), command(native, **values))


def completed(client, native=None, branch='renew'):
    native = native or close_native(client, branch=branch)
    row = case(client, native)
    for step in STEPS:
        row = observe(client, row, step)
    return native, finish(client, row)


def test_reference_has_six_fixed_required_cycle_observations(client):
    spec = specification(client)
    assert spec['materials'] == []
    assert [item['key'] for item in spec['steps']] == STEPS
    for index, step in enumerate(spec['steps']):
        assert step['action'] == 'admin.renewal_' + step['key']
        assert step['optional'] is False and step['when'] is None
        assert step['depends_on'] == ([STEPS[index - 1]] if index else [])


@pytest.mark.parametrize('change', ['drop', 'skip', 'action', 'condition', 'dependency', 'material', 'code'])
def test_template_cannot_weaken_renewal_cycle_fact_controls(client, change):
    spec = deepcopy(specification(client))
    if change == 'drop':
        spec['steps'].pop()
    elif change == 'skip':
        spec['steps'][-1]['optional'] = True
    elif change == 'action':
        spec['steps'][-1]['action'] = 'record'
    elif change == 'condition':
        spec['materials'] = [{'key': 'choice', 'label': '办理情况', 'kind': 'choice', 'choices': ['办理', '不办']}]
        spec['steps'][-1]['when'] = {'material': 'choice', 'equals': '不办'}
    elif change == 'dependency':
        spec['steps'][-1]['depends_on'] = []
    elif change == 'material':
        spec['materials'] = [{'key': 'proof', 'label': '手写凭证', 'kind': 'text'}]
    else:
        spec['code'] = 'OTHER-RENEWAL'
    post(client, BASE + '/templates', {'key': key(), 'definition': spec}, 422)


def test_template_can_adjust_text_and_deadline_not_technical_stages(client):
    spec = specification(client)
    spec['name'] = '虚构续期工程核对'
    spec['steps'][0].update(title='本人核对本期台账', instructions='对照原生周期登记。', due_days=2)
    row = post(client, BASE + '/templates', {'key': key(), 'definition': spec})
    assert row['data']['definition']['steps'][0]['due_days'] == 2


def test_subject_is_explicit_native_cycle_and_record_id_alone_is_insufficient(client):
    native = create(client)
    tpl = template(client)
    response = client.post(BASE + '/cases', json={'key': key(), 'template_id': tpl['id'],
        'title': '未选周期不能核对', 'subject_id': native['id'], 'materials': {}, 'synthetic': True})
    assert response.status_code == 409
    native = post(client, '/api/admin/renewals/' + native['id'] + '/start',
                  command(native, note='明确开始本轮', confirmed=True))
    choices = [item for item in client.get(BASE + '/subjects').json() if item.get('record_id') == native['id']]
    assert len(choices) == 1 and choices[0]['id'] == selection(native)
    row = case(client, native, tpl)
    binding = row['data']['binding']
    assert binding['id'] == native['id'] and binding['cycle_id'] == cycle(native)
    assert binding['kind'] == 'renewal' and binding['period_no'] == 1


def test_wrong_owner_cycle_pair_cannot_bind(client):
    first = close_native(client)
    second = close_native(client, create(client, code='TEST-OTHER-CYCLE'))
    tpl = template(client)
    response = client.post(BASE + '/cases', json={'key': key(), 'template_id': tpl['id'],
        'title': '不能引用其他台账周期', 'subject_id': selection(first, cycle(second)),
        'materials': {}, 'synthetic': True})
    assert response.status_code in {404, 409}


def test_record_and_start_observations_never_complete_material_or_decision(setup, client):
    native = create(client)
    native = post(client, '/api/admin/renewals/' + native['id'] + '/start',
                  command(native, note='只开始，并无材料或决定', confirmed=True))
    row = case(client, native)
    store = setup[1].state.domains['people_admin'].admin
    before = store.export()
    row = observe(client, row, 'record')
    row = observe(client, row, 'start')
    assert store.export() == before
    observe(client, row, 'materials', 409)
    finish(client, row, 409)
    assert store.export() == before
    assert row['data']['external_action_performed'] is False


@pytest.mark.parametrize('branch', ['renew', 'stop'])
def test_closed_native_cycle_observations_are_readonly_and_branch_specific(setup, client, branch):
    native = close_native(client, branch=branch)
    row = case(client, native)
    before = setup[1].state.domains['people_admin'].admin.export()
    for step in STEPS:
        row = observe(client, row, step)
        receipt = row['data']['steps'][step]['result']['business']
        assert receipt['observational'] is True
        assert receipt['snapshot']['cycle_id'] == cycle(native)
        assert receipt['snapshot']['period_no'] == 1
    row = finish(client, row)
    assert row['business_check']['closed_current'] is True
    assert row['business_check']['subject']['decision'] == branch
    assert setup[1].state.domains['people_admin'].admin.export() == before


def test_live_source_progress_does_not_falsely_invalidate_completed_earlier_stages(client):
    native = create(client)
    base = '/api/admin/renewals/' + native['id']
    native = post(client, base + '/start', command(native, note='明确开始', confirmed=True))
    selected = cycle(native)
    row = case(client, native)
    row = observe(client, row, 'record')
    row = observe(client, row, 'start')
    native, material = original(client, native, '本轮开始后准备材料.txt')
    native = post(client, base + '/materials', command(native, evidence_ids=[material],
                  note='本人实际核对准备资料', confirmed=True))
    row = reload(client, row)
    assert row['business_check']['stale_steps'] == []
    row = observe(client, row, 'materials')
    native = post(client, base + '/decision', command(native, decision='renew', reason='明确续办', confirmed=True))
    row = reload(client, row)
    assert row['business_check']['stale_steps'] == []
    row = observe(client, row, 'decision')
    observe(client, row, 'result', 409)
    native, ref = original(client, native, '本人决定后独立结果.txt')
    native = post(client, base + '/renewed', command(native, new_from='2026-10-01',
        new_until='2027-09-30', fee='1300.00', evidence_ids=[ref], result_reference='TEST-LIVE-RESULT',
        note='新期限及费用实际登记', confirmed=True))
    row = reload(client, row)
    assert row['data']['binding']['cycle_id'] == selected
    assert row['business_check']['stale_steps'] == []
    row = observe(client, row, 'result')
    row = observe(client, row, 'closure')
    assert finish(client, row)['business_check']['closed_current']


def test_next_cycle_does_not_replace_or_invalidate_the_previous_closed_case(client):
    native, first = completed(client)
    first_cycle = cycle(native)
    old_receipts = deepcopy(first['data']['steps'])
    native = close_native(client, native, later=True)
    second_cycle = cycle(native)
    refreshed = reload(client, first)
    assert refreshed['data']['steps'] == old_receipts
    assert refreshed['business_check']['closed_current'] is True
    assert refreshed['business_check']['stale_steps'] == []
    assert refreshed['data']['binding']['cycle_id'] == first_cycle != second_cycle
    choices = [item for item in client.get(BASE + '/subjects').json() if item.get('record_id') == native['id']]
    assert {item['id'] for item in choices} == {selection(native, first_cycle), selection(native, second_cycle)}
    existing_template = next(item for item in client.get(BASE + '/templates').json()
                             if item['data']['status'] == 'active'
                             and item['data']['definition']['code'] == 'B-12-LINKED')
    second = case(client, native, existing_template)
    assert second['data']['binding']['cycle_id'] == second_cycle
    assert second['data']['steps']['record']['status'] == 'pending'


@pytest.mark.parametrize('damage', ['materials', 'result', 'period', 'branch'])
def test_missing_or_changed_cycle_facts_make_closure_noncurrent_without_rewriting_receipts(setup, client, damage):
    native, row = completed(client)
    before = deepcopy(row['data'])
    store = setup[1].state.domains['people_admin'].admin
    renewal = native['data']['periods'][0]['renewal']
    if damage in {'materials', 'result'}:
        identifier = renewal['materials'][0] if damage == 'materials' else renewal['result']['evidence_ids'][0]
        with store.connect() as db:
            db.execute('DELETE FROM records WHERE id=?', (identifier,))
    elif damage == 'period':
        mutate(store, native['id'], lambda data: data['periods'][0].update(valid_until='2026-08-31'))
    else:
        mutate(store, native['id'], lambda data: data['periods'][0]['renewal']['decision'].update(value='stop'))
    changed = reload(client, row)
    assert changed['data'] == before
    assert not changed['business_check']['closed_current']
    assert changed['business_check']['stale_steps']


def test_old_source_fingerprint_cannot_record_a_new_observation(client):
    native, _ = ready(client, create(client))
    row = case(client, native)
    old_fp = row['business_check']['fingerprint']
    native = post(client, '/api/admin/renewals/' + native['id'] + '/decision',
                  command(native, decision='renew', reason='本人明确决定后来源变化', confirmed=True))
    observe(client, row, 'record', 409, source_fingerprint=old_fp)
    row = reload(client, row)
    row = observe(client, row, 'record')
    assert row['data']['steps']['record']['result']['business']['observational']
