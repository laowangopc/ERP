"""Synthetic read-tool checks only; model receives no business/tool results."""
from copy import deepcopy
from datetime import date

import pytest

from agents.read_tools import ReadTools
from core.store import Missing
from tests.test_purchases import plan, ordered, operation
from tests.test_cashbook import received, confirmed, allocate, settle, proof
from tests.test_purchase_amendments import archived, refresh
from tests.test_flows import request
from tests.test_purchase_followup import business
from tests.test_reminders import build as build_reminder, scan as scan_reminders


@pytest.fixture
def tools(setup):
    app = setup[1]
    return app.state.agent_hub.read_tools


@pytest.mark.parametrize('domain', ['admin', 'finance'])
def test_changed_archived_cash_is_not_false_no_current_tasks(client, setup, tools, domain):
    p, cash = archived(client)
    proof(client, cash)
    before = business(setup[1])
    result = tools.checks(domain)
    matches = [row for row in result['items'] if row['id'] == p['id']]
    assert len(matches) == 1 and matches[0]['kind'] == 'purchase' and matches[0]['step'] == 'financial'
    assert result['mutated'] is False and result['mode'] == 'deterministic-read-only'
    assert business(setup[1]) == before


def test_native_plan_next_stage_and_legacy_generic_check_not_duplicates(client, setup, tools):
    p = plan(client)
    legacy = request(client, 'purchase')
    result = tools.checks('admin')
    matches = [row for row in result['items'] if row['id'] == p['id']]
    assert len(matches) == 1 and matches[0]['step'] == 'selection'
    assert any(row['id'] == legacy['id'] for row in result['items'])
    assert not any(row['id'] == p['id'] for row in tools.checks('finance')['items'])
    assert setup[1].state.domains['people_admin'].admin.list('purchase_reminder') == []


def test_received_financial_then_settled_archive_not_reminded_as_unpaid(client, tools):
    p = received(client)
    assert [row['step'] for row in tools.checks('finance')['items'] if row['id'] == p['id']] == ['financial']
    allocate(client, confirmed(client), p)
    settle(client, p, invoice_exception='虚构无票核准', contract_exception='虚构小额无需合同')
    p = refresh(client, p)
    assert [row['step'] for row in tools.checks('admin')['items'] if row['id'] == p['id']] == ['archive']
    assert not any(row['id'] == p['id'] for row in tools.checks('finance')['items'])
    operation(client, p, 'archive')
    assert not any(row['id'] == p['id'] for row in tools.checks('admin')['items'])


@pytest.mark.parametrize('domain', ['people', 'legal'])
def test_other_roles_keep_their_original_coverage(client, tools, domain):
    plan(client)
    expected = ReadTools(tools.legal, tools.people, tools.cashbook, tools.workflows).checks(domain)
    assert tools.checks(domain) == expected


def test_read_tool_not_schedule_notifications_or_approve_order(client, setup, tools):
    p = plan(client)
    before = business(setup[1])
    first = tools.checks('admin')
    assert tools.checks('admin') == first
    assert business(setup[1]) == before
    assert refresh(client, p)['data']['procurement']['approval'] is None
    assert setup[1].state.domains['people_admin'].admin.list('purchase_reminder') == []


def test_attention_tool_reads_durable_queue_without_scanning(client, setup, tools):
    build_reminder(client)
    before = tools.attention('admin')
    assert before['tool'] == 'admin.attention'
    assert before['items'] == []
    scan_reminders(client)
    after = tools.attention('admin')
    assert after['mutated'] is False
    assert after['requires_human_confirmation'] is True
    assert len(after['items']) == 1
    item = after['items'][0]
    assert item['trigger_reason'] == 'created'
    assert item['next_action']
    assert 'source_epoch' not in item and 'history' not in item and 'case_id' not in item
    snapshot = client.get('/api/reminders/admin').json()
    assert tools.attention('admin') == after
    assert client.get('/api/reminders/admin').json() == snapshot


@pytest.mark.parametrize('domain', ['admin', 'finance'])
def test_disconnected_cash_appears_without_full_business_payload(client, setup, tools, domain):
    p, cash = archived(client)
    with setup[1].state.cashbook.store.connect() as db:
        db.execute("UPDATE records SET kind='fixture_disconnected_cash' WHERE id=?", (cash['id'],))
    result = tools.checks(domain)
    matches = [row for row in result['items'] if row['id'] == p['id']]
    assert len(matches) == 1 and matches[0]['step'] == 'financial'
    assert set(matches[0]) == {'id', 'kind', 'step', 'due', 'message'}
    assert 'content_base64' not in str(result) and cash['id'] not in str(result)


def test_cancelled_purchase_does_not_leave_generic_due_hint(client, tools):
    p = operation(client, plan(client), 'cancel')
    assert not any(row['id'] == p['id'] for row in tools.checks('admin')['items'])


def test_unknown_role_cannot_bypass_existing_tool_guard(client, tools):
    plan(client)
    with pytest.raises(Missing):
        tools.checks('CEO-admin')


def test_scoped_attention_tool_keeps_same_read_only_boundary(client):
    token = client.post('/api/tools/token/admin').json()['token']
    response = client.post('/api/admin/tools/run',
                           headers={'Authorization': 'Bearer ' + token},
                           json={'name': 'admin.attention'})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['tool'] == 'admin.attention'
    assert body['mutated'] is False
    assert body['requires_human_confirmation'] is True
