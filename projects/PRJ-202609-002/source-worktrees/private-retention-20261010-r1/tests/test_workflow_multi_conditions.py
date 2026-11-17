"""Bounded all/any SOP conditions retain old one-choice behavior."""
from copy import deepcopy

import pytest

from core.workflow_models import Definition
from core.workflows import Workflows
from tests.test_workflows import action, case, complete, template
from tests.test_workflow_branches import b14, update, reminders

BASE = '/api/workflows/admin'


def multi_definition():
    return {'code': 'MULTI-TEST', 'name': '虚构组合条件办理', 'purpose': '仅用虚构选择验证组合条件与合流。',
            'materials': [
                {'key': 'lane', 'label': '办理类别', 'kind': 'choice', 'required': True,
                 'choices': ['类别甲', '类别乙']},
                {'key': 'priority', 'label': '办理级别', 'kind': 'choice', 'required': True,
                 'choices': ['普通', '加急']}],
            'steps': [
                {'key': 'both', 'title': '双条件核对', 'instructions': '仅在类别甲且加急时办理。',
                 'when': {'operator': 'all', 'conditions': [
                     {'material': 'lane', 'equals': '类别甲'}, {'material': 'priority', 'equals': '加急'}]}},
                {'key': 'either', 'title': '任一条件核对', 'instructions': '类别甲或加急时办理。',
                 'when': {'operator': 'any', 'conditions': [
                     {'material': 'lane', 'equals': '类别甲'}, {'material': 'priority', 'equals': '加急'}]}},
                {'key': 'archive', 'title': '合流记录', 'instructions': '只等待实际适用的前置步骤。',
                 'depends_on': ['both', 'either']}],
            }


@pytest.mark.parametrize('lane,priority,both,either', [
    ('', '', 'undecided', 'undecided'),
    ('类别甲', '', 'undecided', 'active'),
    ('类别乙', '', 'inactive', 'undecided'),
    ('类别乙', '普通', 'inactive', 'inactive'),
    ('类别甲', '加急', 'active', 'active'),
    ('类别乙', '加急', 'inactive', 'active'),
])
def test_all_any_three_valued_truth_table(lane, priority, both, either):
    definition = Definition.model_validate(multi_definition()).model_dump(mode='json')
    data = {'materials': {'lane': lane, 'priority': priority}}
    assert Workflows.applicability(data, definition['steps'][0]) == both
    assert Workflows.applicability(data, definition['steps'][1]) == either


def test_group_undecided_active_and_branch_change_keep_history(client, setup):
    spec = multi_definition()
    row = case(client, template(client, BASE, spec), materials={'lane': '类别甲'})
    assert row['applicability'] == {'both': 'undecided', 'either': 'active', 'archive': 'active'}
    assert row['ready_steps'] == ['either']
    assert any('办理级别' in problem for problem in row['step_checks']['both'])
    assert 'both' not in reminders(client, row, setup)
    row = complete(client, row, 'either')
    action(client, row, 'close', status=409)
    row = update(client, row, priority='加急')
    assert row['applicability']['both'] == 'active'
    assert row['data']['steps']['either']['status'] == 'pending'
    assert row['data']['steps']['either']['history'][0]['result']['actor'] == 'admin'
    assert set(row['ready_steps']) == {'both', 'either'}
    for step in ('both', 'either', 'archive'):
        row = complete(client, row, step)
    row = action(client, row, 'close')
    assert row['progress'] == {'total': 3, 'handled': 3}
    assert client.get(BASE + '/cases/' + row['id'] + '/export').json()['payload']['case']['applicability'] == row['applicability']


def test_any_short_circuit_and_non_applicable_parents_do_not_block(client, setup):
    row = case(client, template(client, BASE, multi_definition()),
               materials={'lane': '类别乙', 'priority': '加急'})
    assert row['applicability'] == {'both': 'inactive', 'either': 'active', 'archive': 'active'}
    assert row['ready_steps'] == ['either']
    assert 'both' not in reminders(client, row, setup)
    row = complete(client, row, 'either')
    assert row['ready_steps'] == ['archive']
    row = complete(client, row, 'archive')
    assert action(client, row, 'close')['data']['status'] == 'completed'


def test_reminder_epoch_preserves_old_single_choice_shape(client, setup):
    old = case(client, b14(client), materials={'handling': '无需用印'})
    first = reminders(client, old, setup)['plain_review']
    assert first['source_epoch'][-1] == [None, '无需用印']
    again = reminders(client, old, setup)['plain_review']
    assert (again['generation'], again['notification_count']) == (first['generation'], first['notification_count'])

    combined = case(client, template(client, BASE, multi_definition()),
                    materials={'lane': '类别甲', 'priority': '加急'})
    notice = reminders(client, combined, setup)
    assert notice['both']['source_epoch'][-1] == [None, ['类别甲', '加急']]


@pytest.mark.parametrize('change', [
    'one_term', 'too_many', 'duplicate', 'all_conflict', 'unknown_option', 'optional_choice', 'bad_operator',
])
def test_invalid_groups_are_rejected(change):
    spec = deepcopy(multi_definition())
    group = spec['steps'][0]['when']
    if change == 'one_term':
        group['conditions'].pop()
    elif change == 'too_many':
        group['conditions'] *= 3
    elif change == 'duplicate':
        group['conditions'][1] = deepcopy(group['conditions'][0])
    elif change == 'all_conflict':
        group['conditions'][1] = {'material': 'lane', 'equals': '类别乙'}
    elif change == 'unknown_option':
        group['conditions'][1]['equals'] = '不存在'
    elif change == 'optional_choice':
        spec['materials'][1]['required'] = False
    elif change == 'bad_operator':
        group['operator'] = 'eval'
    with pytest.raises(ValueError):
        Definition.model_validate(spec)
