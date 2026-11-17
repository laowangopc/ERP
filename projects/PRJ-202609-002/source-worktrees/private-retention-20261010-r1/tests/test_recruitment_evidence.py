"""Recruitment originals, immutable decision evidence and atomic onboarding."""
import base64
from copy import deepcopy
from datetime import date
from hashlib import sha256
import io
import json
import subprocess
import sys
from urllib.parse import quote
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.store import Store, encoded
from tests.test_flows import cmd, key, post
from tests.test_recruitment import BASE, candidate, scheduled


def strict_candidate(client):
    return candidate(client, evidence_mode='originals_required')


def upload(client, row, purpose, raw=None, command_key=None, status=200, **headers):
    raw = raw if raw is not None else ('Fictional ' + purpose).encode()
    result = client.post(BASE + '/' + row['id'] + '/originals', content=raw, headers={
        'content-type': 'application/octet-stream', 'x-command-key': command_key or key(),
        'x-record-version': str(row['version']), 'x-file-name': quote('核准依据.txt'),
        'x-change-reason': quote('已人工核对的虚构普通招聘办理依据'),
        'x-evidence-purpose': purpose, 'x-confirm-ordinary-evidence': 'true', **headers})
    assert result.status_code == status, result.text
    return result.json()


def passed(client, row):
    row = scheduled(client, row)
    row = upload(client, row, 'interview_result')
    return post(client, BASE + '/' + row['id'] + '/interview-result', cmd(row,
        result='passed', decided_on='2026-09-10', offer_due='2026-09-14',
        note='已对照虚构原件核对面试结果', evidence_ids=row['data']['originals'][-1:]))


def accepted(client, row):
    row = passed(client, row)
    row = upload(client, row, 'offer_approval')
    approval_id = row['data']['originals'][-1]
    row = upload(client, row, 'offer_response')
    return post(client, BASE + '/' + row['id'] + '/offer-result', cmd(row,
        result='accepted', decided_on='2026-09-11', handoff_due='2026-09-15',
        note='已核对虚构录用批准与接受答复', approval_reference='TEST-APPROVAL',
        acceptance_reference='TEST-ACCEPTANCE', approval_evidence_ids=[approval_id],
        acceptance_evidence_ids=row['data']['originals'][-1:]))


def handoff(client, row, status=200):
    return post(client, BASE + '/' + row['id'] + '/handoff', cmd(row,
        employee_code='TEST-P-' + key()[:8], start='2026-09-15', probation_end='2026-10-15',
        note='已核对招聘原件和入职交接', confirmed=True), status)


def test_candidate_originals_results_handoff_and_archive(client, setup, tmp_path):
    row = accepted(client, strict_candidate(client))
    detail = client.get(BASE + '/' + row['id'] + '/evidence')
    assert detail.status_code == 200, detail.text
    assert detail.json()['basis']['ready']
    assert len(detail.json()['originals']) == 3
    row = handoff(client, row)
    staff = client.get('/api/people/records').json()
    assert len(staff) == 1 and staff[0]['data']['status'] == 'onboarding'
    frozen = staff[0]['data']['recruitment_handoff_basis']
    assert frozen['candidate_id'] == row['id']
    assert frozen['evidence_mode'] == 'originals_required'
    assert set(frozen['proofs']) == {'interview_result', 'offer_approval', 'offer_response'}
    assert not staff[0]['data'].get('originals'), 'Candidate files are not employee-owned originals'
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    archive_response = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert archive_response.status_code == 200, archive_response.text
    assert store.export() == before, 'Archive reads must not mutate records or events'
    with ZipFile(io.BytesIO(archive_response.content)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['format'] == 'function-recruitment-archive/1'
        assert manifest['candidate_id'] == row['id']
        assert len(manifest['originals']) == 3
        for item in manifest['originals']:
            assert sha256(archive.read(item['path'])).hexdigest() == item['sha256']
        verify = archive.read('Verify-Recruitment-Archive.py')
    verifier = tmp_path / 'verify.py'
    verifier.write_bytes(verify)
    package = tmp_path / 'package.zip'
    package.write_bytes(archive_response.content)
    checked = subprocess.run([sys.executable, '-I', '-B', str(verifier), str(package)], capture_output=True)
    assert checked.returncode == 0, checked.stderr.decode(errors='replace')
    restarted = create_app(setup[2], password='not-used-persisted-account', today=lambda: date(2026, 9, 14))
    assert restarted.state.domains['people_admin'].recruitment.get(row['id']) == row
    recovered = Store(tmp_path / 'recovered', 'people')
    recovered.restore_empty(before)
    assert recovered.export() == before


def test_original_mode_blocks_missing_and_wrong_purpose(client):
    row = scheduled(client, strict_candidate(client))
    body = cmd(row, result='passed', decided_on='2026-09-10', offer_due='2026-09-14', note='尚未上传面试依据')
    post(client, BASE + '/' + row['id'] + '/interview-result', body, 409)
    row = upload(client, row, 'offer_approval')
    post(client, BASE + '/' + row['id'] + '/interview-result',
         {**body, **cmd(row), 'evidence_ids': row['data']['originals'][-1:]}, 409)
    assert client.get(BASE + '/' + row['id']).json() == row
    assert client.get('/api/people/records').json() == []


@pytest.mark.parametrize('purpose', ['resume', 'identity', 'salary', 'health', 'unknown'])
def test_unsupported_upload_purposes_do_not_write(client, setup, purpose):
    row = candidate(client)
    before = setup[1].state.domains['people_admin'].people.export()
    upload(client, row, purpose, status=422)
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_upload_confirmation_ownership_idempotence_and_stale_version(client, setup):
    row = strict_candidate(client)
    upload(client, row, 'interview_result', status=422, **{'x-confirm-ordinary-evidence': 'false'})
    command_key = key()
    saved = upload(client, row, 'interview_result', command_key=command_key)
    assert upload(client, row, 'interview_result', command_key=command_key) == saved
    upload(client, row, 'interview_result', b'Different contents', command_key=command_key, status=409)
    upload(client, row, 'interview_result', status=409)
    other = strict_candidate(client)
    original_id = saved['data']['originals'][0]
    assert client.get(BASE + '/' + other['id'] + '/originals/' + original_id).status_code == 404
    other = scheduled(client, other)
    post(client, BASE + '/' + other['id'] + '/interview-result', cmd(other,
         result='passed', decided_on='2026-09-10', offer_due='2026-09-14',
         note='不可借用另一候选人原件', evidence_ids=[original_id]), 404)
    stranger = TestClient(setup[1], base_url='http://127.0.0.1')
    assert stranger.get(BASE + '/' + row['id'] + '/originals/' + original_id).status_code == 401
    assert stranger.get(BASE + '/' + row['id'] + '/archive-package').status_code == 401
    client.headers.pop('x-csrf-token')
    upload(client, saved, 'offer_response', status=403)


def test_corrupt_binding_blocks_handoff_and_explicit_recheck_keeps_history(client, setup):
    row = accepted(client, strict_candidate(client))
    store = setup[1].state.domains['people_admin'].people
    old_history = deepcopy(row['data']['history'])
    original_id = row['data']['originals'][-1]
    with store.connect() as db:
        original = store.get(original_id, db)
        original['data']['content_base64'] = base64.b64encode(b'Damaged original').decode()
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original_id))
    handoff(client, row, 409)
    assert client.get('/api/people/records').json() == []
    assert client.get(BASE + '/' + row['id'] + '/archive-package').status_code == 409
    detail = client.get(BASE + '/' + row['id'] + '/evidence').json()
    assert not detail['basis']['ready']
    assert detail['basis']['source_event_sha256'] == sha256(encoded(old_history[-1]).encode()).hexdigest()
    source_event_hash = sha256(encoded(old_history[-1]).encode()).hexdigest()
    row = upload(client, row, 'offer_response', b'Corrected fictional acceptance evidence')
    row = post(client, BASE + '/' + row['id'] + '/evidence/reconfirm', cmd(row,
        expected_basis_sha256=source_event_hash, interview_evidence_ids=row['data']['originals'][0:1],
        approval_evidence_ids=row['data']['originals'][1:2],
        acceptance_evidence_ids=row['data']['originals'][-1:],
        note='已重新核对原件并保留原决定与损坏现场', confirmed=True))
    assert row['data']['history'][:-1] == old_history
    assert row['data']['history'][-1]['action'] == 'evidence_reconfirmed'
    row = handoff(client, row)
    assert row['data']['status'] == 'handed_off'
    upload(client, row, 'offer_response', status=409)


def test_archive_retains_handoff_receipt_not_current_employee(client, setup):
    row = handoff(client, accepted(client, strict_candidate(client)))
    store = setup[1].state.domains['people_admin'].people
    staff = store.get(row['data']['employee_id'])
    frozen = deepcopy(staff['data']['recruitment_handoff_basis'])
    with store.connect() as db:
        staff['data']['role'] = '测试后续岗位'
        staff['data']['recruitment_handoff_basis'] = {'not': 'historical source'}
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(staff['data']), staff['id']))
    result = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert result.status_code == 200, result.text
    with ZipFile(io.BytesIO(result.content)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
    assert manifest['handoff_receipt']['basis'] == frozen
    assert manifest['handoff_receipt'] == row['data']['history'][-1]
    assert manifest['handoff_basis'] == frozen
    assert frozen['candidate_version'] == row['version'] - 1


@pytest.mark.parametrize('damage', ['proof_group', 'mode'])
def test_malformed_basis_blocks_atomic_handoff_and_export(client, setup, damage):
    row = accepted(client, strict_candidate(client))
    service = setup[1].state.domains['people_admin'].recruitment
    with service.store.connect() as db:
        basis = service.evidence.basis(row, db)
        data = deepcopy(row['data'])
        if damage == 'mode':
            data['evidence_mode'] = 'unknown'
        else:
            del basis['proofs']['offer_approval']
            data['history'].append({'action': 'evidence_reconfirmed', 'actor': 'admin',
                'on': '2026-09-14', 'note': '损坏结构不得冒充完整核对', 'proofs': basis['proofs']})
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    handoff(client, row, 409)
    assert client.get('/api/people/records').json() == []
    assert client.get(BASE + '/' + row['id'] + '/archive-package').status_code == 409


@pytest.mark.parametrize('damage', ['missing_group', 'substitute_proof', 'duplicate_original'])
def test_standalone_verifier_rejects_rebound_or_incomplete_archive(client, tmp_path, damage):
    row = accepted(client, strict_candidate(client))
    row = upload(client, row, 'offer_approval', b'Different fictional approval not used in decision')
    row = handoff(client, row)
    result = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert result.status_code == 200, result.text
    with ZipFile(io.BytesIO(result.content)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(files['manifest.json'])
    if damage == 'missing_group':
        del manifest['handoff_basis']['proofs']['offer_approval']
    elif damage == 'substitute_proof':
        unused = json.loads(files['originals.json'])[-1]
        manifest['handoff_basis']['proofs']['offer_approval'] = [unused]
    else:
        manifest['originals'][-1] = manifest['originals'][0]
    files['manifest.json'] = encoded(manifest).encode('utf-8')
    verifier = tmp_path / 'verify.py'
    verifier.write_bytes(files['Verify-Recruitment-Archive.py'])
    package = tmp_path / 'tampered.zip'
    with ZipFile(package, 'w') as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    checked = subprocess.run([sys.executable, '-I', '-B', str(verifier), str(package)], capture_output=True)
    assert checked.returncode != 0, 'Matching file hashes cannot replace decision and handoff relationship checks'


@pytest.mark.parametrize('headers', [
    {'content-length': str(8 * 1024 * 1024 + 1)},
    {'content-length': 'invalid'},
])
def test_oversized_or_invalid_upload_length_never_writes(client, setup, headers):
    row = strict_candidate(client)
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    upload(client, row, 'interview_result', status=413, **headers)
    assert store.export() == before


def test_legacy_handoff_export_does_not_invent_historical_snapshot(client, setup, tmp_path):
    from tests.test_recruitment import accepted as reference_accepted, passed as reference_passed
    row = reference_accepted(client, reference_passed(client, scheduled(client, candidate(client))))
    row = handoff(client, row)
    data = deepcopy(row['data'])
    del data['evidence_mode']
    del data['history'][-1]['basis']
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    result = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert result.status_code == 200, result.text
    with ZipFile(io.BytesIO(result.content)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['handoff_snapshot_status'] == 'not_recorded_legacy'
        assert manifest['handoff_receipt'] is None
        verifier = tmp_path / 'legacy-verify.py'
        verifier.write_bytes(archive.read('Verify-Recruitment-Archive.py'))
    package = tmp_path / 'legacy.zip'
    package.write_bytes(result.content)
    checked = subprocess.run([sys.executable, '-I', '-B', str(verifier), str(package)], capture_output=True)
    assert checked.returncode == 0, checked.stderr.decode(errors='replace')


@pytest.mark.parametrize('damage', ['original', 'handoff_receipt'])
def test_detail_explains_unavailable_archive_before_user_download(client, setup, damage):
    row = accepted(client, strict_candidate(client))
    if damage == 'handoff_receipt':
        row = handoff(client, row)
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        if damage == 'original':
            original_id = row['data']['originals'][-1]
            record = store.get(original_id, db)
            record['data']['content_base64'] = base64.b64encode(b'Broken synthetic evidence').decode()
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(record['data']), original_id))
        else:
            data = deepcopy(row['data'])
            data['history'][-1]['basis']['candidate_version'] = -1
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    before = store.export()
    detail = client.get(BASE + '/' + row['id'] + '/evidence')
    assert detail.status_code == 200, detail.text
    assert detail.json().get('archive', {}).get('ready') is False
    assert detail.json()['archive']['message']
    assert client.get(BASE + '/' + row['id'] + '/archive-package').status_code == 409
    assert store.export() == before, 'Readiness checks must not alter original records or history'


@pytest.mark.parametrize('invalid_ids', [None, 'not-a-list', ['duplicate', 'duplicate']])
def test_malformed_original_inventory_is_rejected_before_read_or_upload(client, setup, invalid_ids):
    row = strict_candidate(client)
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        data = deepcopy(row['data'])
        data['originals'] = invalid_ids
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    before = store.export()
    for path in ('/evidence', '/archive-package'):
        response = client.get(BASE + '/' + row['id'] + path)
        assert response.status_code == 409, response.text
    upload(client, row, 'interview_result', status=409)
    assert store.export() == before
