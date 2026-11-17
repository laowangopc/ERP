"""Human recorded signing proof is distinct from a confirmed text contract."""
from copy import deepcopy
from datetime import date
from io import BytesIO
from zipfile import ZipFile

from fastapi.testclient import TestClient
from tests.test_flows import intake, confirm, post, cmd, completion
from tests.test_legal_milestones import upload, item
from tests.conftest import PASSWORD


def status(client, row):
    response = client.get(f"/api/legal/records/{row['id']}/execution")
    assert response.status_code == 200, response.text
    return response.json()


def sign(client, row, refs, expected=200, **changes):
    body = cmd(row, confirmed=True, signed_on='2026-09-14', method='paper',
        our_signer='测试我方签署人', counterparty_signer='测试对方签署人',
        evidence=refs, note='线下签署原件已由本人逐项核对', **changes)
    return post(client, f"/api/legal/records/{row['id']}/execution/sign", body, expected)


def test_signing_requires_owned_original_and_preserves_idempotent_proof(client):
    row = confirm(client, intake(client))
    assert not status(client, row)['current']
    sign(client, row, [], 422)
    other = confirm(client, intake(client, text='【测试资料】\n合同名称：另一份测试合同\n对方：测试公司乙\n金额：300\n履约日期：2026-09-14\n履约事项：交付材料'))
    other, foreign = upload(client, other)
    sign(client, row, [foreign], 404)
    row, ref = upload(client, row)
    body = cmd(row, confirmed=True, signed_on='2026-09-14', method='paper',
        our_signer='测试我方签署人', counterparty_signer='测试对方签署人',
        evidence=[ref], note='线下签署原件已由本人逐项核对')
    endpoint = f"/api/legal/records/{row['id']}/execution/sign"
    signed = post(client, endpoint, body)
    assert post(client, endpoint, body) == signed
    assert status(client, signed)['current']
    assert status(client, signed)['record']['evidence'] == [ref]
    sign(client, signed, [ref], 409)
    assert len(signed['data']['execution_history']) == 1


def test_revoke_keeps_old_proof_and_corruption_is_fail_closed(client, setup):
    from core.store import encoded
    row = confirm(client, intake(client))
    row, ref = upload(client, row)
    row, healthy = upload(client, row, body='【测试资料】另存签署核对记录')
    signed = sign(client, row, [ref])
    store = setup[1].state.domains['legal'].store
    with store.connect() as db:
        proof = store.get(ref, db)
        proof['data']['content_base64'] = 'YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(proof['data']), ref))
    assert not status(client, signed)['current']
    assert status(client, signed)['problems']
    revoked = post(client, f"/api/legal/records/{row['id']}/execution/revoke",
        cmd(signed, confirmed=True, note='签署原件损坏，撤回旧核对结果', evidence=[healthy]))
    assert not status(client, revoked)['current']
    assert revoked['data']['execution_history'][-1]['action'] == 'revoke'
    assert revoked['data']['execution_history'][-1]['previous']['evidence'] == [ref]
    resigned = sign(client, revoked, [healthy])
    assert status(client, resigned)['current']


def test_new_revision_needs_own_signing_record(client):
    old = confirm(client, intake(client))
    old, ref = upload(client, old)
    old = sign(client, old, [ref])
    revised = intake(client, old['data']['source'] + '\n修订：重新签署', previous_id=old['id'])
    revised = confirm(client, revised)
    previous = client.get(f"/api/legal/records/{old['id']}").json()
    assert previous['data']['status'] == 'superseded'
    assert previous['data']['execution_history'] == old['data']['execution_history']
    assert not status(client, previous)['current']
    assert not status(client, revised)['current']


def test_signed_proof_is_in_archive_and_survives_cold_restore(client, setup, tmp_path):
    from app import create_app
    from deploy.recovery import backup, restore
    from core.archive_verify import verify
    row = confirm(client, intake(client))
    row = post(client, f"/api/legal/records/{row['id']}/plan", cmd(row, confirmed=True,
        reason='逐项安排已核对', items=[item()]))
    row, ref = upload(client, row)
    row = sign(client, row, [ref])
    action = cmd(row, confirmed=True, action='complete', note='已按约定交付',
        occurred_on='2026-09-14', evidence=[ref])
    row = post(client, f"/api/legal/records/{row['id']}/obligations/{row['data']['obligations'][0]['id']}/action", action)
    row = post(client, f"/api/legal/records/{row['id']}/complete", completion(row))
    row = post(client, f"/api/legal/records/{row['id']}/archive", completion(row))
    packet = client.get(f"/api/legal/records/{row['id']}/archive-package")
    assert packet.status_code == 200, packet.text
    saved = tmp_path / 'signed-contract.zip'
    saved.write_bytes(packet.content)
    assert verify(saved)['result'] == 'PASS'
    with ZipFile(BytesIO(packet.content)) as archive:
        assert any(name.startswith('originals/' + ref) for name in archive.namelist())
        assert b'"execution"' in archive.read('contract/record.json')
    package = tmp_path / 'backup.zip'
    backup(setup[2], package)
    restored = tmp_path / 'restored'
    restore(package, restored)
    again = TestClient(create_app(restored, password=PASSWORD, today=lambda: date(2026, 9, 14)),
        base_url='http://127.0.0.1')
    login = again.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert login.status_code == 200
    again.headers['x-csrf-token'] = login.json()['csrf']
    assert status(again, row) == status(client, row)


def test_signing_route_requires_login_and_csrf(client, setup):
    row = confirm(client, intake(client))
    anonymous = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anonymous.get(f"/api/legal/records/{row['id']}/execution").status_code == 401
    row, ref = upload(client, row)
    client.headers.pop('x-csrf-token')
    sign(client, row, [ref], 403)


def test_malformed_contract_original_fails_closed_in_signing_status(client, setup):
    from core.store import encoded
    row = confirm(client, intake(client))
    row, ref = upload(client, row)
    row = sign(client, row, [ref])
    store = setup[1].state.domains['legal'].store
    with store.connect() as db:
        current = store.get(row['id'], db)
        current['data']['source_document'] = {'filename': 'broken.pdf', 'content_base64': '!!!',
            'size': 1, 'sha256': '0' * 64, 'text_sha256': current['data']['source_sha256']}
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(current['data']), row['id']))
    assert not status(client, row)['current']


def test_revoked_signature_blocks_new_completion_after_signing_was_recorded(client):
    row = confirm(client, intake(client))
    row, proof = upload(client, row)
    row = sign(client, row, [proof])
    row = post(client, f"/api/legal/records/{row['id']}/execution/revoke", cmd(row,
        confirmed=True, note='人工撤回旧签署核对', evidence=[proof]))
    post(client, f"/api/legal/records/{row['id']}/complete", completion(row), 409)
    assert client.get(f"/api/legal/records/{row['id']}/milestones").json()['problems']
    assert any(check['id'] == row['id'] and check['kind'] == 'review'
        for check in client.get('/api/legal/checks').json())
    row = sign(client, row, [proof])
    assert not any(check['id'] == row['id'] and check['kind'] == 'review'
        for check in client.get('/api/legal/checks').json())
    row = post(client, f"/api/legal/records/{row['id']}/complete", completion(row))
    assert row['data']['status'] == 'completed'


def test_revoked_signature_blocks_new_obligation_result_until_rechecked(client):
    row = confirm(client, intake(client))
    row = post(client, f"/api/legal/records/{row['id']}/plan", cmd(row, confirmed=True,
        reason='已核对交付安排', items=[item()]))
    row, proof = upload(client, row)
    row = sign(client, row, [proof])
    row = post(client, f"/api/legal/records/{row['id']}/execution/revoke", cmd(row,
        confirmed=True, note='撤回需重新核对的签署', evidence=[proof]))
    item_id = row['data']['obligations'][0]['id']
    endpoint = f"/api/legal/records/{row['id']}/obligations/{item_id}/action"
    body = cmd(row, confirmed=True, action='complete', note='交付材料已核对',
        occurred_on='2026-09-14', evidence=[proof])
    post(client, endpoint, body, 409)
    row = sign(client, row, [proof])
    row = post(client, endpoint, cmd(row, confirmed=True, action='complete',
        note='重新核对签署后交付', occurred_on='2026-09-14', evidence=[proof]))
    assert row['data']['obligations'][0]['result']['execution_check']['event']


def test_revoked_signature_reopens_completed_obligation_reminder(client):
    from tests.test_legal_milestones import item, remind
    row = confirm(client, intake(client))
    row = post(client, f"/api/legal/records/{row['id']}/plan", cmd(row, confirmed=True,
        reason='已核对逐项交付安排', items=[item()]))
    row, proof = upload(client, row)
    row = sign(client, row, [proof])
    first_signature = status(client, row)['fingerprint']
    row = post(client, f"/api/legal/records/{row['id']}/obligations/{row['data']['obligations'][0]['id']}/action",
        cmd(row, confirmed=True, action='complete', note='交付已核对',
            occurred_on='2026-09-14', evidence=[proof]))
    row = post(client, f"/api/legal/records/{row['id']}/complete", completion(row))
    row = post(client, f"/api/legal/records/{row['id']}/reopen", completion(row))
    row = post(client, f"/api/legal/records/{row['id']}/execution/revoke", cmd(row,
        confirmed=True, note='交付后撤回签署核对', evidence=[proof]))
    assert client.get(f"/api/legal/records/{row['id']}/milestones").json()['problems']
    post(client, f"/api/legal/records/{row['id']}/complete", completion(row), 409)
    assert any(r['data']['status'] == 'open' for r in remind(client) if r['data']['case_id'] == row['id'])
    row = sign(client, row, [proof])
    assert status(client, row)['fingerprint'] == first_signature
    assert client.get(f"/api/legal/records/{row['id']}/milestones").json()['problems']
    post(client, f"/api/legal/records/{row['id']}/complete", completion(row), 409)
    assert any(r['data']['status'] == 'open' for r in remind(client) if r['data']['case_id'] == row['id'])
    item_id = row['data']['obligations'][0]['id']
    row = post(client, f"/api/legal/records/{row['id']}/obligations/{item_id}/action",
        cmd(row, confirmed=True, action='reopen', note='新签署结果后重新核对履约'))
    row = post(client, f"/api/legal/records/{row['id']}/obligations/{item_id}/action",
        cmd(row, confirmed=True, action='complete', note='重新核对后确认交付',
            occurred_on='2026-09-14', evidence=[proof]))
    row = post(client, f"/api/legal/records/{row['id']}/complete", completion(row))
    assert row['data']['status'] == 'completed'


def test_archived_signed_result_without_event_binding_is_visible_for_recheck(client, setup):
    from core.store import encoded

    row = confirm(client, intake(client))
    row = post(client, f"/api/legal/records/{row['id']}/plan", cmd(row, confirmed=True,
        reason='已核对归档前交付安排', items=[item()]))
    row, proof = upload(client, row)
    row = sign(client, row, [proof])
    item_id = row['data']['obligations'][0]['id']
    row = post(client, f"/api/legal/records/{row['id']}/obligations/{item_id}/action",
        cmd(row, confirmed=True, action='complete', note='交付已核对',
            occurred_on='2026-09-14', evidence=[proof]))
    row = post(client, f"/api/legal/records/{row['id']}/complete", completion(row))
    row = post(client, f"/api/legal/records/{row['id']}/archive", completion(row))
    store = setup[1].state.domains['legal'].store
    with store.connect() as db:
        saved = store.get(row['id'], db)
        saved['data']['obligations'][0]['result'].pop('execution_check')
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(saved['data']), row['id']))
    assert client.get(f"/api/legal/records/{row['id']}/archive-package").status_code == 409
    assert any(check['id'] == row['id'] and check['kind'] == 'review'
        for check in client.get('/api/legal/checks').json())


def test_far_due_completed_result_appears_immediately_after_resigning(client):
    row = confirm(client, intake(client))
    row = post(client, f"/api/legal/records/{row['id']}/plan", cmd(row, confirmed=True,
        reason='已核对远期交付安排', items=[item(due='2027-09-14')]))
    row, proof = upload(client, row)
    row = sign(client, row, [proof])
    item_id = row['data']['obligations'][0]['id']
    row = post(client, f"/api/legal/records/{row['id']}/obligations/{item_id}/action",
        cmd(row, confirmed=True, action='complete', note='交付已核对',
            occurred_on='2026-09-14', evidence=[proof]))
    row = post(client, f"/api/legal/records/{row['id']}/execution/revoke", cmd(row,
        confirmed=True, note='撤回需更正的签署结果', evidence=[proof]))
    row = sign(client, row, [proof])
    assert any(check['id'] == row['id'] and check.get('item_id') == item_id and check['kind'] == 'review'
        for check in client.get('/api/legal/checks').json())


def test_closed_signed_contract_without_obligation_plan_surfaces_broken_original(client, setup):
    from core.store import encoded

    row = confirm(client, intake(client))
    row, proof = upload(client, row)
    row = sign(client, row, [proof])
    row = post(client, f"/api/legal/records/{row['id']}/complete", completion(row))
    store = setup[1].state.domains['legal'].store
    with store.connect() as db:
        original = store.get(proof, db)
        original['data']['content_base64'] = 'YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), proof))
    assert not status(client, row)['current']
    assert any(check['id'] == row['id'] and check['kind'] == 'review'
        for check in client.get('/api/legal/checks').json())
