"""B-05 ends at owner finalization, not signature or contract fulfillment."""
from copy import deepcopy

import pytest

from tests.test_flows import TEXT, cmd, completion, confirm, intake
from tests.test_workflows import case, key, post, template
from tests import test_legal_document_versions as docs
from tests import test_legal_document_workflows as documents
from tests.test_legal_clause_review import pair

BASE = '/api/workflows/legal'
CODE = 'B-05-LINKED'
STEPS = ('intake', 'opinions', 'revisions', 'final')
ACTIONS = tuple('legal.review_' + value for value in STEPS)


def spec(client):
    response = client.get(BASE + '/linked-templates')
    assert response.status_code == 200
    matches = [item for item in response.json() if item['definition']['code'] == CODE]
    assert len(matches) == 1, 'B-05 requires its own native review-to-finalization connector.'
    assert matches[0]['subject_kind'] == 'contract_review'
    return matches[0]['definition']


def begin(client, native):
    return case(client, template(client, BASE, spec(client)), BASE,
                subject_id='review:' + native['id'])


def fresh(client, row):
    response = client.get(BASE + '/cases/' + row['id'])
    assert response.status_code == 200, response.text
    return response.json()


def act(client, row, name='complete_step', step=None, expected=200, request=None):
    body = request or documents.action_body(row, name, step)
    return post(client, BASE + '/cases/' + row['id'] + '/action', body, expected)


def test_review_sop_has_four_independent_native_checks(client):
    definition = spec(client)
    assert tuple(item['key'] for item in definition['steps']) == STEPS
    assert tuple(item['action'] for item in definition['steps']) == ACTIONS
    assert not any(item['optional'] or item['when'] for item in definition['steps'])


def test_old_signed_document_sop_remains_five_required_stages(client):
    definition = documents.spec(client)
    assert tuple(item['key'] for item in definition['steps']) == documents.STEPS
    assert len(definition['steps']) == 5


def test_unsigned_finalization_can_finish_review_without_signing(client, setup):
    native = confirm(client, intake(client))
    row = begin(client, native)
    before = setup[1].state.domains['legal'].store.export()
    for step in STEPS[:-1]:
        row = act(client, row, step=step)
    assert setup[1].state.domains['legal'].store.export() == before
    snapshot = documents.snapshot(setup)
    act(client, row, step='final', expected=409)
    assert documents.snapshot(setup) == snapshot
    native = docs.finalize(client, native)
    before = setup[1].state.domains['legal'].store.export()
    row = act(client, fresh(client, row), step='final')
    row = act(client, row, 'close')
    assert row['data']['status'] == 'completed' and row['business_check']['closed_current']
    assert all(value['result']['business']['observational'] is True for value in row['data']['steps'].values())
    assert setup[1].state.domains['legal'].store.export() == before
    state = docs.view(client, native)
    assert state['finalization']['current'] and not state['execution']['current']
    assert not state['signed']['current'] and native['data']['status'] == 'active'
    exported = client.get(BASE + '/cases/' + row['id'] + '/export')
    assert exported.status_code == 200
    assert exported.json()['payload']['business_snapshot']['kind'] == 'contract_review'


def test_pending_risk_allows_intake_but_not_opinion_completion(client, setup):
    native = confirm(client, intake(client, TEXT + '\n付款：验收后支付。'))
    row = begin(client, native)
    row = act(client, row, step='intake')
    before = documents.snapshot(setup)
    act(client, row, step='opinions', expected=409)
    assert documents.snapshot(setup) == before
    review = client.get('/api/legal/records/' + native['id'] + '/risk-review').json()
    native = post(client, '/api/legal/records/' + native['id'] + '/risk-review', cmd(native,
        confirmed=True, note='仅合成测试：逐项核对线索，不作真实法律判断。',
        decisions=[{'check_id': item['id'], 'disposition': 'rejected', 'note': '合成测试本人逐项核对。'}
                   for item in review['checks'] if item['status'] == 'candidate']))
    row = act(client, fresh(client, row), step='opinions')
    assert row['data']['steps']['opinions']['status'] == 'done'


def test_unaccepted_revision_cannot_be_marked_reviewed(client, setup):
    _, native = pair(client)
    row = begin(client, native)
    row = act(client, row, step='intake')
    row = act(client, row, step='opinions')
    before = documents.snapshot(setup)
    act(client, row, step='revisions', expected=409)
    assert documents.snapshot(setup) == before
    native = docs.accept_revision(client, native)
    row = act(client, fresh(client, row), step='revisions')
    assert row['data']['steps']['revisions']['status'] == 'done'


@pytest.mark.parametrize('change', ['omit', 'repeat', 'optional', 'order', 'mix', 'code-only'])
def test_review_template_cannot_drop_or_bypass_required_checks(client, setup, change):
    definition = deepcopy(spec(client))
    if change == 'omit':
        definition['steps'].pop()
    elif change == 'repeat':
        definition['steps'][-1]['action'] = definition['steps'][0]['action']
    elif change == 'optional':
        definition['steps'][1]['optional'] = True
    elif change == 'order':
        definition['steps'][-1]['depends_on'] = []
    elif change == 'mix':
        definition['steps'][-1]['action'] = 'legal.document_sign'
    else:
        for item in definition['steps']:
            item['action'] = 'record'
    before = documents.snapshot(setup)
    post(client, BASE + '/templates', {'key': key(), 'definition': definition}, 422)
    assert documents.snapshot(setup) == before


@pytest.mark.parametrize('selected', ['plain', 'documents', 'foreign'])
def test_review_binding_cannot_borrow_another_business_kind(client, setup, selected):
    native = confirm(client, intake(client))
    chosen = native['id'] if selected == 'plain' else ('document:' if selected == 'documents' else 'people:') + native['id']
    item = template(client, BASE, spec(client))
    before = documents.snapshot(setup)
    response = client.post(BASE + '/cases', json={'key': key(), 'template_id': item['id'],
        'title': '测试错误审查对象', 'synthetic': True, 'subject_id': chosen})
    assert response.status_code in (404, 409), response.text
    assert documents.snapshot(setup) == before


def test_withdrawn_finalization_invalidates_closed_review(client, setup):
    native = docs.finalize(client, confirm(client, intake(client)))
    row = begin(client, native)
    for step in STEPS:
        row = act(client, row, step=step)
    row = act(client, row, 'close')
    old = deepcopy(row['data']['steps']['final']['result'])
    post(client, docs.path(native, '/withdraw-final'), completion(native))
    current = fresh(client, row)
    assert not current['business_check']['closed_current']
    assert 'final' in current['business_check']['stale_steps']
    assert current['data']['steps']['final']['result'] == old
    before = documents.snapshot(setup)
    response = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert response.status_code == 409
    assert documents.snapshot(setup) == before
