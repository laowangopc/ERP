from copy import deepcopy
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED
from hashlib import sha256
import json

import pytest

from tests.test_legal_resolution import contract, create, upload, ROOT
from tests.test_legal_milestones import item, act
from tests.test_resolution_recheck_closure import recheck


def completed_contract(client, owner):
    response = client.post(f"{ROOT}/{owner['id']}/plan", json={
        "version": owner['version'], "key": str(uuid4()), "confirmed": True,
        "reason": "核对虚构合同单项交付，避免夹带财务操作。", "items": [item()],
    })
    assert response.status_code == 200, response.text
    owner = act(client, response.json(), evidence=owner['data']['originals'])
    response = client.post(f"{ROOT}/{owner['id']}/complete", json={
        "version": owner['version'], "key": str(uuid4()), "confirmed": True, "note": "虚构交付已经核对。",
    })
    assert response.status_code == 200, response.text
    return response.json()


def close(client, owner, row, evidence):
    response = client.post(f"{ROOT}/{owner['id']}/resolutions/{row['id']}/action", json={
        "version": row['version'], "key": str(uuid4()), "confirmed": True,
        "action": "close", "note": "本人完成虚构决定和原件核对。", "evidence": evidence,
    })
    return response


def finish_review(client, owner, row, evidence):
    response = client.post(f"{ROOT}/{owner['id']}/resolutions/{row['id']}/review", json={
        "version": row['version'], "key": str(uuid4()), "confirmed": True,
        "reviewer": "合成专业复核机构", "reference": "SYNTHETIC-RECHECK-001",
        "outcome": "仅测试事实留存，不作任何真实法律意见。", "reviewed_on": "2026-09-14", "evidence": evidence,
    })
    assert response.status_code == 200, response.text
    return response.json()


def archive(client, owner):
    return client.post(f"{ROOT}/{owner['id']}/archive", json={
        "version": owner['version'], "key": str(uuid4()), "confirmed": True, "note": "核对所有当前与历史法务决定。",
    })


def closed_package(client):
    owner = contract(client)
    previous = create(client, owner, requires_external_review=True,
                      responsible_due="2026-09-20", responsible_party="合成复核方")
    owner, original = upload(client, owner)
    owner = completed_contract(client, owner)
    response, _ = recheck(client, owner, previous, requires_external_review=False)
    assert response.status_code == 200, response.text
    fresh = response.json()
    assert fresh['data']['external_review']['required'] is True
    assert fresh['data']['external_review']['status'] == 'pending'
    assert close(client, owner, fresh, [original]).status_code == 409
    assert archive(client, owner).status_code == 409
    fresh = finish_review(client, owner, fresh, [original])
    assert close(client, owner, fresh, [original]).status_code == 200
    response = archive(client, owner)
    assert response.status_code == 200, response.text
    package = client.get(f"{ROOT}/{owner['id']}/archive-package")
    assert package.status_code == 200, package.text
    return package.content, previous, fresh


def test_recheck_external_review_cannot_be_silently_waived_and_archive_retains_lineage(client, tmp_path):
    raw, previous, fresh = closed_package(client)
    from core.archive_verify import verify
    with ZipFile(BytesIO(raw)) as zipped:
        ledger = json.loads(zipped.read('resolutions/ledger.json'))
        rows = {row['id']: row for row in ledger['records']}
        assert rows[previous['id']]['data']['status'] == 'superseded'
        assert rows[fresh['id']]['data']['status'] == 'closed'
        assert rows[fresh['id']]['data']['external_review']['status'] == 'completed'
        assert ledger['professional_approval_verified'] is False
        assert zipped.read(ledger['originals'][0]['path']) == b'synthetic termination evidence'
    path = tmp_path / 'closed.zip'
    path.write_bytes(raw)
    assert verify(path)['result'] == 'PASS'


@pytest.mark.parametrize('change', ['version', 'target', 'evidence', 'kind', 'confirmed'])
def test_recheck_refuses_stale_or_cross_contract_inputs_without_writes(client, setup, change):
    owner = contract(client)
    previous = create(client, owner)
    current, original = upload(client, owner)
    other = contract(client, title="不同业务合同不可误关联")
    other, other_original = upload(client, other)
    changes = {
        'version': {'contract_version': current['version'] - 1},
        'target': {'target_contract_id': other['id']},
        'evidence': {'evidence': [other_original]},
        'kind': {'kind': 'dispute'},
        'confirmed': {'confirmed': False},
    }[change]
    before = setup[1].state.domains['legal'].store.export()
    response, _ = recheck(client, current, previous, **changes)
    assert response.status_code in {409, 422}, response.text
    assert setup[1].state.domains['legal'].store.export() == before


def test_recheck_after_actual_contract_replacement_uses_only_successor_evidence(client):
    owner = contract(client)
    owner, original = upload(client, owner, b'old synthetic original')
    previous = create(client, owner)
    response = client.post('/api/legal/intake', json={
        'key': str(uuid4()), 'synthetic': True, 'previous_id': owner['id'],
        'text': '【测试资料】\n合同名称：新版解除争议合同\n对方：测试公司甲\n金额：200.00\n履约日期：2026-09-30\n履约事项：新版测试履约',
    })
    assert response.status_code == 200, response.text
    successor = response.json()
    response = client.post(f"{ROOT}/{successor['id']}/confirm", json={
        'version': successor['version'], 'key': str(uuid4()), 'confirmed': True,
        'title': '新版解除争议合同', 'party': '测试公司甲', 'amount': '200.00',
        'due': '2026-09-30', 'obligation': '新版测试履约',
    })
    assert response.status_code == 200, response.text
    successor, new_original = upload(client, response.json(), b'new synthetic original')
    invalid, _ = recheck(client, successor, previous, evidence=[original])
    assert invalid.status_code == 409
    response, _ = recheck(client, successor, previous, evidence=[new_original])
    assert response.status_code == 200, response.text
    assert response.json()['data']['contract_id'] == successor['id']
    context = client.get(f"{ROOT}/{owner['id']}/resolutions/{previous['id']}").json()['recheck_contract']
    assert context['id'] == successor['id'] and context['version'] == successor['version']
    assert close(client, successor, response.json(), [new_original]).status_code == 200


def test_recheck_rolls_back_all_records_events_and_idempotency_when_session_revoked_before_commit(client, setup, monkeypatch):
    owner = contract(client)
    previous = create(client, owner)
    current, _ = upload(client, owner)
    app = setup[1]
    before = app.state.domains['legal'].store.export()
    original_event = app.state.domains['legal'].store.event
    def revoke(db, object_id, action, version):
        original_event(db, object_id, action, version)
        if action == 'resolution.superseded':
            app.state.auth.sessions.clear()
    monkeypatch.setattr(app.state.domains['legal'].store, 'event', revoke)
    response, _ = recheck(client, current, previous)
    assert response.status_code == 401, response.text
    assert app.state.domains['legal'].store.export() == before


@pytest.mark.parametrize('change', ['open', 'missing', 'cycle', 'original', 'review', 'drop-marker'])
def test_rehashed_archive_cannot_hide_open_or_broken_resolution_graph(client, tmp_path, change):
    raw, previous, fresh = closed_package(client)
    with ZipFile(BytesIO(raw)) as zipped:
        contents = {name: zipped.read(name) for name in zipped.namelist()}
    ledger = json.loads(contents['resolutions/ledger.json'])
    by_id = {row['id']: row for row in ledger['records']}
    if change == 'open':
        by_id[fresh['id']]['data']['status'] = 'open'
    elif change == 'missing':
        ledger['records'] = [row for row in ledger['records'] if row['id'] != fresh['id']]
    elif change == 'cycle':
        by_id[previous['id']]['data']['replaced_by']['resolution_id'] = previous['id']
    elif change == 'original':
        contents[ledger['originals'][0]['path']] = b'corrupted original bytes, all outer digests will be recomputed'
    elif change == 'review':
        by_id[fresh['id']]['data']['external_review']['status'] = 'pending'
    elif change == 'drop-marker':
        row = json.loads(contents['contract/record.json'])
        row.pop('resolution_ledger')
        contents['contract/record.json'] = json.dumps(row, ensure_ascii=False).encode('utf-8')
    contents['resolutions/ledger.json'] = json.dumps(ledger, ensure_ascii=False).encode('utf-8')
    manifest = json.loads(contents['manifest.json'])
    for name, body in contents.items():
        if name != 'manifest.json':
            manifest['files'][name].update(size=len(body), sha256=sha256(body).hexdigest())
    contents['manifest.json'] = json.dumps(manifest).encode('utf-8')
    target = tmp_path / 'changed.zip'
    with ZipFile(target, 'w', ZIP_DEFLATED) as zipped:
        for name, body in contents.items():
            zipped.writestr(name, body)
    from core.archive_verify import verify
    with pytest.raises(ValueError):
        verify(target)
