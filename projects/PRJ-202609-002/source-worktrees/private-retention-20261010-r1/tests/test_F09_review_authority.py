"""New F09 action and actual authority transaction must work together."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
from threading import Event, Thread

import pytest
from tests.test_reimbursements import BASE, draft, detail
from tests.test_reimbursement_duplicate_evidence import original
from tests.test_expense_source_contract import body
from tests.test_finance_account_agent import snapshot
from tests.conftest import BUSINESS_DATABASE_PATHS


def review_request(client):
    first = original(client, draft(client))
    second = original(client, draft(client))
    current = detail(client, second)
    assert current['duplicate_check']['candidates']
    assert current['duplicate_check']['current_review'] is None
    payload = body(client, second)
    assert payload['decisions'] and payload['evidence_ids']
    return second, BASE + '/' + second['id'] + '/review-duplicates', payload


def eight(app):
    value = snapshot(app)
    assert len(value) == len(BUSINESS_DATABASE_PATHS)
    return value


def observed(name, value):
    target = os.environ.get('REVIEW_AUTHORITY_OUTPUT')
    if target is None:
        return
    directory = Path(target)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (name + '.json')).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


@pytest.mark.parametrize('point,status', [('real-BEGIN',401),('cached-result',401),('written-before-commit',403)])
def test_new_review_route_revocation_does_not_write_or_return_receipt(client, setup, monkeypatch, point, status):
    app = setup[1]
    auth, store = app.state.auth, app.state.cashbook.store
    row, endpoint, payload = review_request(client)
    committed = None
    if point == 'cached-result':
        response = client.post(endpoint, json=payload)
        assert response.status_code == 200, response.text
        from core.store import encoded
        committed = encoded(response.json())
    before = eight(app)
    touched = []
    def revoke(marker):
        if touched:
            return
        touched.append(marker)
        with auth.lock:
            if status == 403:
                for session in auth.sessions.values():
                    session['csrf'] = 'synthetic-only withdrawn F09 page token'
            else:
                auth.sessions.clear()
    if point == 'real-BEGIN':
        connect = store.connect
        @contextmanager
        def acquired():
            with connect() as db:
                assert db.in_transaction
                revoke('real BEGIN acquired after initial write dependency accepted')
                yield db
        monkeypatch.setattr(store, 'connect', acquired)
    elif point == 'cached-result':
        import core.store as module
        loads = module.json.loads
        def decoded(value, *args, **kwargs):
            result = loads(value, *args, **kwargs)
            if value == committed:
                revoke('real saved review receipt decoded before return')
            return result
        monkeypatch.setattr(module.json, 'loads', decoded)
    else:
        event = store.event
        def written(db, identifier, action, version):
            event(db, identifier, action, version)
            if identifier == row['id'] and action == 'reimbursement.review-duplicates':
                actual = store.get(identifier, db)
                assert actual['data']['duplicate_review']['decisions'] == payload['decisions']
                assert db.execute('SELECT 1 FROM events WHERE object_id=?', (identifier,)).fetchone()
                revoke('review row and audit actually written before commit')
        monkeypatch.setattr(store, 'event', written)
    response = client.post(endpoint, json=payload)
    after = eight(app)
    observed(point, dict(status=response.status_code, expected=status, actual_boundaries=touched,
        database_count=len(before),all_business_exports_unchanged=before == after, action='review-duplicates', synthetic_only=True))
    assert touched, 'Must reach the real review transaction/cache/written boundary'
    assert response.status_code == status, response.text
    assert before == after


def test_new_review_route_domain_queue_rechecks_identity(client, setup, monkeypatch):
    app = setup[1]
    row, endpoint, payload = review_request(client)
    before = eight(app)
    accepted, results, errors = Event(), [], []
    origin = app.state.auth.origin
    def entered(request):
        origin(request)
        if request.method == 'POST' and request.url.path == endpoint:
            accepted.set()
    monkeypatch.setattr(app.state.auth, 'origin', entered)
    def posted():
        try:
            results.append(client.post(endpoint, json=payload))
        except BaseException as error:
            errors.append(type(error).__name__)
    worker = Thread(target=posted)
    app.state.cashbook.lock.acquire()
    try:
        worker.start()
        assert accepted.wait(5)
        with app.state.auth.lock:
            app.state.auth.sessions.clear()
    finally:
        app.state.cashbook.lock.release()
    worker.join(10)
    assert not worker.is_alive() and not errors and len(results) == 1
    after = eight(app)
    observed('domain-queue', dict(status=results[0].status_code, worker_joined=True,
        database_count=len(before),all_business_exports_unchanged=before == after, initial_dependency_accepted=True))
    assert results[0].status_code == 401, results[0].text
    assert before == after


def test_new_review_route_success_replay_and_changed_payload_keep_original_rules(client, setup):
    row, endpoint, payload = review_request(client)
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    current = detail(client, response.json())
    assert current['duplicate_check']['current_review']['decisions'] == payload['decisions']
    assert current['reimbursement']['version'] == row['version'] + 1
    before = eight(setup[1])
    same = client.post(endpoint, json=payload)
    assert same.status_code == 200 and same.json() == response.json()
    assert before == eight(setup[1])
    changed = deepcopy(payload)
    changed['note'] = '虚构更改同一请求的费用核对说明'
    rejected = client.post(endpoint, json=changed)
    assert rejected.status_code == 409 and before == eight(setup[1])
