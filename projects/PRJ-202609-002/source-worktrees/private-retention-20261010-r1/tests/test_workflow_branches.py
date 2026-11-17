"""Data-only SOP branches: a choice selects applicable work, never performs it."""
from copy import deepcopy

import pytest

from core.workflow_models import Definition
from tests.test_workflows import action, case, command, complete, key, post, template

BASE = '/api/workflows/admin'


def b14(client):
    item = next(row for row in client.get('/api/workflows/catalog').json()
                if row['definition']['code'] == 'B-14')
    return template(client, BASE, item['definition'])


def update(client, row, **materials):
    return post(client, BASE + '/cases/' + row['id'] + '/materials',
                command(row, confirmed=True, reason='重新核对本次办理情况', materials=materials))


def reminders(client, row, setup):
    setup[1].state.reminders.tick()
    return {item['data']['step']: item['data'] for item in client.get('/api/reminders/admin').json()
            if item['data'].get('source_type') == 'workflow' and item['data']['case_id'] == row['id']}


@pytest.mark.parametrize('handling,required,not_needed', [
    ('无需用印', ['plain_review', 'archive'], ['review', 'approve', 'perform']),
    ('需要用印', ['review', 'approve', 'perform', 'archive'], ['plain_review']),
])
def test_b14_references_follow_only_selected_branch(client, setup, handling, required, not_needed):
    materials = {'document': '虚构文件第一版', 'handling': handling, 'archive_no': 'TEST-ARCHIVE-01'}
    if handling == '需要用印':
        materials.update(seal='虚构授权依据', copies='虚构两份')
    row = case(client, b14(client), materials=materials)
    assert row['progress']['total'] == len(required)
    assert all(row['applicability'][step] == 'inactive' for step in not_needed)
    assert all(row['applicability'][step] == 'active' for step in required)
    action(client, row, 'complete_step', step=not_needed[0],
           evidence=[{'description': '不适用的步骤不能执行'}], status=409)
    for step in required:
        row = complete(client, row, step)
    row = action(client, row, 'close')
    assert row['data']['status'] == 'completed'
    assert row['progress']['handled'] == len(required)
    assert client.get(BASE + '/tasks').json() == []
    notice = reminders(client, row, setup)
    assert not any(step in notice and notice[step]['status'] == 'open' for step in not_needed)
    exported = client.get(BASE + '/cases/' + row['id'] + '/export').json()['payload']['case']
    assert exported['data']['materials']['handling'] == handling
    assert exported['applicability'] == row['applicability']


def test_undecided_branch_stays_blocked_and_does_not_remind(client, setup):
    row = case(client, b14(client), materials={'document': '虚构文件', 'archive_no': 'TEST-ARCHIVE-02'})
    assert row['applicability']['review'] == 'undecided'
    assert row['applicability']['plain_review'] == 'undecided'
    assert row['ready_steps'] == []
    action(client, row, 'close', status=409)
    action(client, row, 'complete_step', step='plain_review',
           evidence=[{'description': '未选择办理情况'}], status=409)
    notice = reminders(client, row, setup)
    assert not any(step in notice for step in ('review', 'approve', 'perform', 'plain_review'))
    row = update(client, row, handling='无需用印')
    assert row['ready_steps'] == ['plain_review']
    assert row['applicability']['review'] == 'inactive'
    notice = reminders(client, row, setup)
    assert 'plain_review' in notice and 'review' not in notice


def test_change_of_choice_reopens_old_results_and_switches_reminders(client, setup):
    row = case(client, b14(client), materials={
        'document': '虚构文件', 'handling': '无需用印', 'archive_no': 'TEST-ARCHIVE-03'})
    assert 'plain_review' in reminders(client, row, setup)
    row = complete(client, row, 'plain_review')
    row = complete(client, row, 'archive')
    before = reminders(client, row, setup)
    assert before['plain_review']['status'] == 'closed'
    row = update(client, row, handling='需要用印', seal='虚构授权', copies='虚构两份')
    assert row['data']['steps']['plain_review']['status'] == 'pending'
    assert row['data']['steps']['plain_review']['history'][0]['result']['actor'] == 'admin'
    assert row['data']['steps']['archive']['status'] == 'pending'
    assert row['ready_steps'] == ['review']
    assert row['applicability']['plain_review'] == 'inactive'
    changed = reminders(client, row, setup)
    assert changed['plain_review']['status'] == 'closed'
    assert changed['review']['status'] in {'scheduled', 'open'}
    action(client, row, 'close', status=409)
    for step in ('review', 'approve', 'perform', 'archive'):
        row = complete(client, row, step)
    row = action(client, row, 'close')
    assert row['data']['status'] == 'completed'


@pytest.mark.parametrize('mutation', ['not_choice', 'optional_choice', 'wrong_option', 'missing_choice', 'duplicate_options'])
def test_invalid_branch_definitions_are_rejected(client, mutation):
    definition = next(row['definition'] for row in client.get('/api/workflows/catalog').json()
                      if row['definition']['code'] == 'B-14')
    spec = deepcopy(definition)
    field = next(item for item in spec['materials'] if item['key'] == 'handling')
    if mutation == 'not_choice': field['kind'] = 'text'; field['choices'] = []
    if mutation == 'optional_choice': field['required'] = False
    if mutation == 'wrong_option': spec['steps'][0]['when']['equals'] = '没有这个选项'
    if mutation == 'missing_choice': spec['steps'][0]['when']['material'] = 'missing'
    if mutation == 'duplicate_options': field['choices'] = ['需要用印', '需要用印']
    with pytest.raises(ValueError):
        Definition.model_validate(spec)


def test_choice_values_cannot_be_invented_or_replayed_with_new_payload(client):
    t = b14(client)
    post(client, BASE + '/cases', {'key': key(), 'template_id': t['id'],
        'title': '虚构流程', 'synthetic': True, 'materials': {'handling': '未知路径'}}, 422)
    row = case(client, t)
    payload = command(row, confirmed=True, reason='选择路径', materials={'handling': '无需用印'})
    path = BASE + '/cases/' + row['id'] + '/materials'
    saved = post(client, path, payload)
    assert post(client, path, payload) == saved
    post(client, path, {**payload, 'materials': {'handling': '需要用印'}}, 409)
