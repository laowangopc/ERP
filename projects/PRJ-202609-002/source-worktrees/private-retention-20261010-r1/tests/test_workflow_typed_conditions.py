"""Data-only money/date branches, with old choice branches kept intact."""
from copy import deepcopy

import pytest

from core.workflow_models import Definition
from core.workflows import Workflows
from tests.test_workflows import action, case, complete, template
from tests.test_workflow_branches import reminders, update

BASE = '/api/workflows/admin'


def typed_definition():
    return {'code': 'TYPED-TEST', 'name': '虚构金额与日期办理', 'purpose': '仅核对虚构的材料比较条件。',
            'materials': [
                {'key': 'amount', 'label': '虚构金额', 'kind': 'money', 'required': True},
                {'key': 'due', 'label': '虚构到期日', 'kind': 'date', 'required': True},
                {'key': 'kind', 'label': '办理类别', 'kind': 'choice', 'required': True,
                 'choices': ['普通', '特殊']}],
            'steps': [
                {'key': 'large', 'title': '大额核对', 'instructions': '达到金额门槛时人工核对。',
                 'when': {'material': 'amount', 'compare': 'gte', 'value': '100.00'}},
                {'key': 'early', 'title': '提前核对', 'instructions': '到期日前人工核对。',
                 'when': {'material': 'due', 'compare': 'lt', 'value': '2026-10-01'}},
                {'key': 'combined', 'title': '组合核对', 'instructions': '日期和类别均符合时核对。',
                 'when': {'operator': 'all', 'conditions': [
                     {'material': 'due', 'compare': 'lte', 'value': '2026-10-01'},
                     {'material': 'kind', 'equals': '特殊'}]}},
                {'key': 'archive', 'title': '合流记录', 'instructions': '只等待适用的前置核对。',
                 'depends_on': ['large', 'early', 'combined']}],
            }


@pytest.mark.parametrize('amount,due,kind,expected', [
    ('', '', '', ('undecided', 'undecided', 'undecided')),
    ('99.99', '2026-10-01', '普通', ('inactive', 'inactive', 'inactive')),
    ('100.00', '2026-09-30', '特殊', ('active', 'active', 'active')),
    ('100.01', '2026-10-02', '特殊', ('active', 'inactive', 'inactive')),
    ('0.00', '', '普通', ('inactive', 'undecided', 'inactive')),
])
def test_money_date_boundaries_and_mixed_group(amount, due, kind, expected):
    definition = Definition.model_validate(typed_definition()).model_dump(mode='json')
    data = {'definition': definition, 'materials': {'amount': amount, 'due': due, 'kind': kind}}
    assert tuple(Workflows.applicability(data, step) for step in definition['steps'][:3]) == expected


@pytest.mark.parametrize('compare,amount,expected', [
    ('eq', '100.00', 'active'), ('eq', '100.01', 'inactive'),
    ('ne', '100.00', 'inactive'), ('ne', '99.99', 'active'),
    ('gt', '100.00', 'inactive'), ('gt', '100.01', 'active'),
    ('gte', '100.00', 'active'), ('lt', '100.00', 'inactive'),
    ('lt', '99.99', 'active'), ('lte', '100.00', 'active'),
])
def test_comparison_operators_use_decimal_not_float(compare, amount, expected):
    spec = typed_definition()
    spec['steps'][0]['when']['compare'] = compare
    definition = Definition.model_validate(spec).model_dump(mode='json')
    data = {'definition': definition, 'materials': {'amount': amount}}
    assert Workflows.applicability(data, definition['steps'][0]) == expected


@pytest.mark.parametrize('change', [
    'wrong_kind', 'optional', 'bad_money', 'bad_date', 'bad_operator',
    'duplicate_normalized', 'unknown_field', 'extra_expression',
])
def test_malformed_or_unsafe_typed_conditions_are_rejected(change):
    spec = deepcopy(typed_definition())
    condition = spec['steps'][0]['when']
    if change == 'wrong_kind':
        condition['material'] = 'kind'
    elif change == 'optional':
        spec['materials'][0]['required'] = False
    elif change == 'bad_money':
        condition['value'] = '-10'
    elif change == 'bad_date':
        spec['steps'][1]['when']['value'] = '2026-02-30'
    elif change == 'bad_operator':
        condition['compare'] = 'eval'
    elif change == 'duplicate_normalized':
        spec['steps'][0]['when'] = {'operator': 'any', 'conditions': [
            {'material': 'amount', 'compare': 'gte', 'value': '100'},
            {'material': 'amount', 'compare': 'gte', 'value': '100.00'}]}
    elif change == 'unknown_field':
        condition['material'] = 'missing'
    elif change == 'extra_expression':
        condition['expression'] = '__import__("os")'
    with pytest.raises(ValueError):
        Definition.model_validate(spec)


def test_branch_changes_reopen_results_and_preserve_history(client, setup):
    row = case(client, template(client, BASE, typed_definition()),
               materials={'amount': '100', 'due': '2026-10-01', 'kind': '普通'})
    assert row['data']['materials']['amount'] == '100.00'
    assert row['applicability']['large'] == 'active'
    assert row['ready_steps'] == ['large']
    assert 'large' in reminders(client, row, setup)
    row = complete(client, row, 'large')
    row = update(client, row, amount='99.99')
    assert row['applicability']['large'] == 'inactive'
    assert row['data']['steps']['large']['status'] == 'pending'
    assert row['data']['steps']['large']['history'][0]['result']['actor'] == 'admin'
    assert row['ready_steps'] == ['archive']
    assert reminders(client, row, setup)['large']['status'] == 'closed'
    action(client, row, 'complete_step', step='large', evidence=[{'description': '条件已不满足'}], status=409)
    row = complete(client, row, 'archive')
    assert action(client, row, 'close')['data']['status'] == 'completed'
    assert client.get(BASE + '/cases/' + row['id'] + '/export').json()['payload']['case']['applicability'] == row['applicability']


def test_missing_date_stays_undecided_and_blocks_close(client, setup):
    row = case(client, template(client, BASE, typed_definition()), materials={'amount': '0', 'kind': '普通'})
    assert row['applicability']['early'] == 'undecided'
    assert '请先填写：虚构到期日' in row['step_checks']['early']
    assert 'early' not in reminders(client, row, setup)
    action(client, row, 'close', status=409)
    row = update(client, row, due='2026-10-01')
    assert row['applicability']['early'] == 'inactive'
    assert row['ready_steps'] == ['archive']
