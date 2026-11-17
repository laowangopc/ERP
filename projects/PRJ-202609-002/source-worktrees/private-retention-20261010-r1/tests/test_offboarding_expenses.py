"""Real local API integration, synthetic employees and employee-linked finance."""
from copy import deepcopy
from urllib.parse import quote
import pytest

from tests.conftest import setup, client
from tests.test_flows import active, key, cmd, post, tasks, completion
from tests import test_reimbursements as exp
from tests.test_cashbook import confirmed
from core.store import encoded


def departure(c, person=None):
    person = person or active(c)
    person = post(c, '/api/people/records/' + person['id'] + '/depart',
                  cmd(person, end='2026-09-14', confirmed=True))
    return tasks(c, person)


def claim(c, person, state='draft'):
    row = exp.draft(c, claimant_kind='employee', employee_id=person['id'],
                    claimant=person['data']['name'])
    if state == 'draft':
        return row
    row = exp.proof(c, row)
    row = exp.act(c, row, 'submit', check_fingerprint=exp.detail(c, row)['fingerprint'])
    if state == 'submitted':
        return row
    row = exp.approve(c, row)
    if state == 'approved':
        return row
    cash = confirmed(c, amount='50' if state == 'partial' else '100',
                     party=person['data']['name'])
    row = exp.paid(c, row, '50' if state == 'partial' else '100', cash)
    return exp.close(c, row) if state == 'closed' else row


def checks(c, person):
    result = c.get('/api/people/employment/' + person['id'] + '/expense-check')
    assert result.status_code == 200, result.text
    return result.json()


def finish(c, person, status=200, body=None):
    return post(c, '/api/people/records/' + person['id'] + '/finish',
                body or completion(person), status)


def unchanged(app):
    people = app.state.domains['people_admin']
    return [people.people.export(), people.purchases.finance.store.export(),
            app.state.workflows['people'].store.export()]


def explicit_settlement_for_expense_case(c, person):
    """Only these expense cases explicitly establish their independent zero scope."""
    # Keep departure() unchanged: missing-ledger tests require the real guard.
    from tests.test_offboarding_settlement import reviewed, check
    reviewed(c, person)
    assessment = check(c, person)
    assert assessment['ready'] and assessment['review_current']
    assert assessment['totals'] == {'salary': '0.00', 'compensation': '0.00', 'loan': '0.00'}
    assert len(assessment['items']) == 3
    return assessment


@pytest.mark.parametrize('state', ['draft', 'submitted', 'approved', 'partial', 'paid'])
def test_unsettled_employee_claim_cannot_finish_and_failure_is_atomic(client, setup, state):
    person = departure(client)
    explicit_settlement_for_expense_case(client, person)
    claim(client, person, state)
    before = unchanged(setup[1])
    finish(client, person, 409)
    assert unchanged(setup[1]) == before


def test_current_closed_claim_finishes_and_freezes_scope_not_professional_clearance(client):
    person = departure(client)
    explicit_settlement_for_expense_case(client, person)
    expense = claim(client, person, 'closed')
    result = checks(client, person)
    assert result['ready'] and result['scope'] == 'employee-linked-reimbursements-only'
    assert result['professional_approval_verified'] is False
    assert result['items'][0]['id'] == expense['id']
    body = completion(person)
    row = finish(client, person, body=body)
    assert row['data']['status'] == 'departed'
    saved = row['data']['offboarding_expense_review']
    assert saved['assessment']['fingerprint'] == result['fingerprint']
    assert saved['assessment']['employee_id'] == person['id']
    assert row['data']['offboarding_settlement_review']['assessment']['ready']
    assert finish(client, person, body=body) == row


def test_exact_employee_id_not_name_or_self_claim_and_checks_are_read_only(client, setup):
    first = departure(client)
    explicit_settlement_for_expense_case(client, first)
    second = active(client)  # Same synthetic name, independent identity.
    claim(client, second)
    exp.draft(client)
    before = unchanged(setup[1])
    result = checks(client, first)
    assert result['items'] == [] and result['ready']
    assert '工资' in result['notice']
    assert unchanged(setup[1]) == before
    finish(client, first)


def test_cancelled_unpaid_claim_is_retained_not_outstanding(client):
    person = departure(client)
    explicit_settlement_for_expense_case(client, person)
    row = exp.proof(client, claim(client, person))
    exp.act(client, row, 'cancel')
    result = checks(client, person)
    assert result['ready'] and result['items'][0]['cancelled']
    finish(client, person)


def test_no_prior_empty_check_can_hide_later_claim(client, setup):
    person = departure(client)
    explicit_settlement_for_expense_case(client, person)
    old = checks(client, person)
    assert old['ready']
    claim(client, person)
    assert checks(client, person)['fingerprint'] != old['fingerprint']
    before = unchanged(setup[1])
    finish(client, person, 409)
    assert unchanged(setup[1]) == before


def test_corrupted_payment_original_invalidates_old_closed_claim(client, setup):
    person = departure(client)
    explicit_settlement_for_expense_case(client, person)
    expense = claim(client, person, 'closed')
    finance = setup[1].state.domains['people_admin'].purchases.finance
    allocation = exp.detail(client, expense)['settlements'][0]
    with finance.store.connect() as db:
        cash = finance.store.get(allocation['data']['entry_id'], db)
        original = finance.store.get(cash['data']['originals'][0], db)
        original['data']['content_base64'] = 'YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?',
                   (encoded(original['data']), original['id']))
    result = checks(client, person)
    assert not result['ready'] and result['items'][0]['problems']
    before = unchanged(setup[1])
    finish(client, person, 409)
    assert unchanged(setup[1]) == before


def test_unallocated_refund_is_not_zero_balance_clearance(client, setup):
    person = departure(client)
    explicit_settlement_for_expense_case(client, person)
    expense = claim(client, person, 'closed')
    cash_id = exp.detail(client, expense)['settlements'][0]['data']['entry_id']
    confirmed(client, amount='10', direction='refund_in', parent_id=cash_id,
              party=person['data']['name'])
    assert not checks(client, person)['ready']
    before = unchanged(setup[1])
    finish(client, person, 409)
    assert unchanged(setup[1]) == before


def test_expense_endpoint_requires_login_and_employee_identity(setup, client):
    person = active(client)
    client.post('/api/logout', json={})
    assert client.get('/api/people/employment/' + person['id'] + '/expense-check').status_code == 401


def test_expense_database_identity_mismatch_blocks_not_silent_empty(client, setup):
    person = departure(client)
    explicit_settlement_for_expense_case(client, person)
    finance = setup[1].state.domains['people_admin'].purchases.finance
    with finance.store.connect() as db:
        db.execute("UPDATE identity SET domain='people'")
    assert client.get('/api/people/employment/' + person['id'] + '/expense-check').status_code == 409
    finish(client, person, 409)


def test_people_checks_pending_expense_does_not_offer_finish(client):
    person=departure(client)
    explicit_settlement_for_expense_case(client, person)
    claim(client,person,'approved')
    message=next(row['message'] for row in client.get('/api/people/checks').json()
                 if row['id']==person['id'] and row['kind']=='review')
    assert '还有 1 笔报销' in message and '可确认办理结果' not in message


def test_people_checks_unreadable_expenses_are_not_reported_clear(client,setup):
    person=departure(client)
    explicit_settlement_for_expense_case(client, person)
    finance=setup[1].state.domains['people_admin'].purchases.finance
    with finance.store.connect() as db:db.execute("UPDATE identity SET domain='people'")
    response=client.get('/api/people/checks')
    assert response.status_code==200
    message=next(row['message'] for row in response.json()
                 if row['id']==person['id'] and row['kind']=='review')
    assert '报销资料暂不可核对' in message and '可确认办理结果' not in message
