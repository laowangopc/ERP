"""A response receipt is a read, precisely bound to the original conversation command."""
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.test_agent_conversations import start, turn
from tests.test_agent_workflow_history import snapshots
from tests.test_workflows import case, template, definition


DOMAINS = ['finance', 'legal', 'people', 'admin']


def fixture(client, domain):
    base = '/api/workflows/' + domain
    spec = definition(); spec['code'] = 'RECEIPT-' + uuid4().hex[:12].upper()
    flow = case(client, template(client, base, spec), base)
    session = start(client, flow['id'], domain=domain)
    payload = dict(version=session['version'], key=str(uuid4()), question='下一步做什么？',
        focus='next', synthetic=True)
    return flow, session, payload


def lookup(client, domain, session, payload, status=200):
    response = client.post(f"/api/agents/{domain}/conversations/{session['id']}/turn-result", json=payload)
    assert response.status_code == status, response.text
    return response.json()


@pytest.mark.parametrize('domain', DOMAINS)
def test_saved_command_receipt_returns_exact_turn_without_reposting_or_store_changes(client, setup, domain):
    flow, session, payload = fixture(client, domain)
    answered = turn(client, session, domain=domain, key=payload['key'], focus='next')
    service = setup[1].state.agent_hub._conversations[domain]
    before = service.store.export(); business = snapshots(setup[1])
    receipt = lookup(client, domain, session, payload)
    assert receipt['state'] == 'saved' and receipt['mutated'] is False
    assert receipt['turn_id'] == answered['data']['turns'][0]['id']
    assert receipt['conversation']['id'] == session['id']
    assert receipt['conversation']['data']['case_id'] == flow['id']
    assert len(receipt['conversation']['data']['turns']) == 1
    assert 'source_token' not in receipt['conversation']['data']['turns'][0]
    assert service.store.export() == before and snapshots(setup[1]) == business


@pytest.mark.parametrize('domain', DOMAINS)
def test_unobserved_command_is_not_proof_of_failure_and_lookup_does_not_save_question(client, setup, domain):
    _, session, payload = fixture(client, domain)
    service = setup[1].state.agent_hub._conversations[domain]; before = service.store.export()
    receipt = lookup(client, domain, session, payload)
    assert receipt['state'] == 'not_observed' and receipt['turn_id'] is None and receipt['mutated'] is False
    assert receipt['conversation']['data']['turns'] == []
    assert service.store.export() == before


@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('changed', ['question', 'focus', 'version', 'case'])
def test_key_cannot_lookup_changed_payload_or_another_case(client, domain, changed):
    _, session, payload = fixture(client, domain)
    turn(client, session, domain=domain, key=payload['key'], focus='next')
    queried = deepcopy(payload)
    if changed == 'case':
        _, session, _ = fixture(client, domain)
    elif changed == 'version': queried['version'] += 1
    elif changed == 'focus': queried['focus'] = 'progress'
    else: queried['question'] = '不同的问题'
    response = lookup(client, domain, session, queried, status=409)
    assert response['detail']


@pytest.mark.parametrize('domain', DOMAINS)
def test_earlier_receipt_identifies_original_turn_but_rereads_current_conversation(client, domain):
    _, session, payload = fixture(client, domain)
    first = turn(client, session, domain=domain, key=payload['key'], focus='next')
    second = turn(client, first, domain=domain, question='现在进度如何？', focus='progress')
    receipt = lookup(client, domain, session, payload)
    assert receipt['turn_id'] == first['data']['turns'][0]['id']
    assert receipt['conversation']['version'] == second['version']
    assert len(receipt['conversation']['data']['turns']) == 2


def test_receipt_requires_same_origin_csrf_and_login(client):
    _, session, payload = fixture(client, 'admin')
    client.headers['x-csrf-token'] = 'wrong-token'
    lookup(client, 'admin', session, payload, status=403)
    client.headers.pop('x-csrf-token')
    lookup(client, 'admin', session, payload, status=403)


def test_revoked_during_receipt_read_returns_no_answer_and_does_not_mutate(client, setup, monkeypatch):
    _, session, payload = fixture(client, 'admin')
    turn(client, session, key=payload['key'], focus='next')
    service = setup[1].state.agent_hub._conversations['admin']; before = service.store.export()
    method = getattr(service, 'turn_result', None)
    assert callable(method), 'A command receipt reader is required.'
    def revoke(*args, **kwargs):
        result = method(*args, **kwargs); setup[1].state.auth.sessions.clear(); return result
    monkeypatch.setattr(service, 'turn_result', revoke)
    response = lookup(client, 'admin', session, payload, status=401)
    assert 'conversation' not in response and service.store.export() == before


def test_conversation_identity_change_is_rejected_without_reading_cached_result(client, setup):
    _, session, payload = fixture(client, 'admin')
    turn(client, session, key=payload['key'], focus='next')
    service = setup[1].state.agent_hub._conversations['admin']
    with service.store.connect() as db: db.execute("UPDATE identity SET domain='wrong:agent_conversation'")
    before = service.store.export()
    lookup(client, 'admin', session, payload, status=409)
    assert service.store.export() == before
