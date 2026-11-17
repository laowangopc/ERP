"""B06 consumes real synthetic decisions; historical facts are not new approval."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from tests.test_legal_resolution import contract, create, upload, ROOT
from tests.test_legal_workflows import begin, fresh, check, act, closed, BASE
from tests.test_workflows import command, post
from tests.test_resolution_recheck_edges import completed_contract, closed_package


def native_and_sop(client):
    raw, previous, current = closed_package(client)
    owner = client.get(f"{ROOT}/{current['data']['contract_id']}").json()
    case = closed(client, owner)
    response = client.get(f"{BASE}/cases/{case['id']}/archive")
    assert response.status_code == 200, response.text
    return owner, case, previous, current, response.content


def test_sop_package_retains_real_rechecked_decision_and_professional_history(client, tmp_path):
    owner, case, previous, current, raw = native_and_sop(client)
    with ZipFile(BytesIO(raw)) as package:
        path = f"contracts/{owner['id']}/resolutions/ledger.json"
        assert path in package.namelist(), 'B06 must retain the actual native decision ledger'
        ledger = json.loads(package.read(path))
        rows = {row['id']: row for row in ledger['records']}
        assert rows[previous['id']]['data']['status'] == 'superseded'
        assert rows[current['id']]['data']['status'] == 'closed'
        assert rows[current['id']]['data']['external_review']['required'] is True
        assert rows[current['id']]['data']['external_review']['status'] == 'completed'
        assert rows[previous['id']]['data']['history'][-1]['replacement_id'] == current['id']
        assert ledger['professional_approval_verified'] is False
        assert all(package.read(original['path']) == b'synthetic termination evidence' for original in ledger['originals'])
    target = tmp_path / 'real-sop.zip'
    target.write_bytes(raw)
    from core.archive_verify import verify
    assert verify(target)['result'] == 'PASS'


def test_new_native_decision_changes_sop_source_without_rewriting_contract(client):
    owner, original = upload(client, contract(client))
    owner = completed_contract(client, owner)
    case = check(client, begin(client, owner), 'review')
    previous_version = owner['version']
    create(client, owner, evidence=[original], kind='dispute', decision='hold')
    current = fresh(client, case)
    assert client.get(f"{ROOT}/{owner['id']}").json()['version'] == previous_version
    assert current['business_check']['fingerprint'] != case['business_check']['fingerprint'], 'Decision changes must invalidate an old source confirmation'
    check(client, case, 'plan', 409)


@pytest.mark.parametrize('damage', ['pending-review', 'stale-context', 'open-decision'])
def test_sop_rejects_damaged_current_decision_not_just_contract_performance(client, setup, damage):
    owner, case, previous, current, raw = native_and_sop(client)
    legal = setup[1].state.domains['legal']
    with legal.store.connect() as db:
        row = legal.store.get(current['id'], db)
        data = deepcopy(row['data'])
        if damage == 'pending-review':
            data['external_review']['status'] = 'pending'
        elif damage == 'stale-context':
            data['contract_version'] -= 1
        else:
            data['status'] = 'open'
            data['closed'] = None
        db.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(data), row['id']))
    before = legal.store.export()
    current_case = fresh(client, case)
    assert current_case['business_check']['closed_current'] is False, 'Read-side damage must never remain approved in B06'
    assert client.get(f"{BASE}/cases/{case['id']}/archive").status_code == 409
    assert legal.store.export() == before


def test_previous_binding_keeps_open_decision_as_history_not_current_approval(client, setup, tmp_path):
    old, old_original = upload(client, contract(client, title='历史误绑合同'), b'historical original')
    old_decision = create(client, old, evidence=[old_original], kind='dispute', decision='hold')
    case = check(client, begin(client, old), 'review')
    raw, previous, current = closed_package(client)
    owner = client.get(f"{ROOT}/{current['data']['contract_id']}").json()
    case = post(client, f"{BASE}/cases/{case['id']}/binding", command(case, subject_id=owner['id'], confirmed=True, reason='更正原误选合同，保留旧办理历史'))
    for step in ('review', 'plan', 'perform', 'archive'):
        case = check(client, case, step)
    case = act(client, case, 'close')
    response = client.get(f"{BASE}/cases/{case['id']}/archive")
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as package:
        path = f"contracts/{old['id']}/resolutions/ledger.json"
        assert path in package.namelist(), 'Previous binding decision facts must not be silently discarded'
        ledger = json.loads(package.read(path))
        assert ledger['scope'] == 'historical-only'
        assert ledger['records'][0]['id'] == old_decision['id']
        assert ledger['records'][0]['data']['status'] == 'open'
        assert package.read(ledger['originals'][0]['path']) == b'historical original'
    path = tmp_path / 'historical-sop.zip'
    path.write_bytes(response.content)
    from core.archive_verify import verify
    assert verify(path)['result'] == 'PASS'
    assert client.get(f"{ROOT}/{old['id']}").json() == old


def rehash(contents, target):
    manifest = json.loads(contents['manifest.json'])
    manifest['files'] = {name: row for name, row in manifest['files'].items() if name in contents}
    for name, body in contents.items():
        if name != 'manifest.json':
            manifest['files'][name].update(size=len(body), sha256=sha256(body).hexdigest())
    contents['manifest.json'] = json.dumps(manifest, ensure_ascii=False).encode('utf-8')
    with ZipFile(target, 'x', ZIP_DEFLATED) as package:
        for name, body in contents.items():
            package.writestr(name, body)


@pytest.mark.parametrize('damage', ['drop-all-ledgers', 'waive-review', 'break-history', 'drop-original'])
def test_trusted_outer_verifier_rejects_rehashed_sop_semantic_damage(client, tmp_path, damage):
    owner, case, previous, current, raw = native_and_sop(client)
    prefix = f"contracts/{owner['id']}/resolutions/"
    with ZipFile(BytesIO(raw)) as package:
        contents = {name: package.read(name) for name in package.namelist()}
    assert prefix + 'ledger.json' in contents, 'The producer must first deliver a genuine ledger'
    ledger = json.loads(contents[prefix + 'ledger.json'])
    if damage == 'drop-all-ledgers':
        contents = {name: body for name, body in contents.items() if '/resolutions/' not in name and name != 'legal-resolutions/index.json'}
    elif damage == 'drop-original':
        contents.pop(ledger['originals'][0]['path'])
    else:
        rows = {row['id']: row for row in ledger['records']}
        if damage == 'waive-review':
            rows[current['id']]['data']['external_review'] = dict(required=False, status='not_required', evidence=[])
        else:
            rows[current['id']]['data']['supersedes']['resolution_version'] += 1
        contents[prefix + 'ledger.json'] = json.dumps(ledger, ensure_ascii=False).encode('utf-8')
    target = tmp_path / 'tampered-sop.zip'
    rehash(contents, target)
    from core.archive_verify import verify
    with pytest.raises(ValueError):
        verify(target)
