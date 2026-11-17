"""B-14 workflow observes real native document/seal evidence, never performs stamping."""
from copy import deepcopy
from io import BytesIO
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from app import create_app
from core.archive_verify import verify
from tests.test_admin_documents import create as document_create, upload as document_upload
from tests.test_admin_documents import archive as document_archive
from tests.test_flows import cmd, post
from tests.test_seal_workflow import apply as seal_apply, original as seal_original
from tests.test_seal_workflow import used as seal_used, archive as seal_archive
from tests.test_workflows import key

BASE = '/api/workflows/admin'


def linked_template(client):
    choices = client.get(BASE + '/linked-templates').json()
    spec = next(x['definition'] for x in choices if x['definition']['code'] == 'B-14-LINKED')
    row = post(client, BASE + '/templates', {'key': key(), 'definition': spec})
    return post(client, BASE + '/templates/' + row['id'] + '/action', cmd(row,
        action='publish', confirmed=True, note='已核对虚构用印与档案分支'))


def linked_case(client, template, document, *, handling, seal=None):
    return post(client, BASE + '/cases', {'key': key(), 'template_id': template['id'],
        'title': '虚构文件档案办理', 'subject_id': document['id'],
        'materials': {'handling': handling, 'seal_id': seal['id'] if seal else ''}, 'synthetic': True})


def observe(client, row, step, *, status=200, fingerprint=None):
    return post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='complete_step', step=step, confirmed=True, note='已对照虚构台账与原件',
        evidence=[{'description': '已核对虚构原件和编号'}],
        source_fingerprint=fingerprint or row['business_check']['fingerprint']), status)


def close(client, row, *, status=200):
    return post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='close', confirmed=True, note='已核对全部适用步骤和原台账',
        source_fingerprint=row['business_check']['fingerprint']), status)


def test_plain_document_path_and_cold_recovery(client, setup, tmp_path):
    template = linked_template(client)
    document = document_create(client)
    row = linked_case(client, template, document, handling='无需用印')
    assert row['applicability']['review'] == 'inactive'
    assert row['applicability']['plain_review'] == 'active'
    assert 'plain_review' not in row['ready_steps']
    document, original = document_upload(client, document, '虚构行政文件.txt')
    row = client.get(BASE + '/cases/' + row['id']).json()
    assert 'plain_review' in row['ready_steps']
    row = observe(client, row, 'plain_review')
    observe(client, row, 'archive', status=409)
    document = document_archive(client, document, original)
    row = client.get(BASE + '/cases/' + row['id']).json()
    assert 'archive' in row['ready_steps']
    row = observe(client, row, 'archive')
    row = close(client, row)
    assert row['business_check']['closed_current']
    exported = client.get(BASE + '/cases/' + row['id'] + '/export').json()
    assert exported['payload']['business_snapshot']['snapshot']['document']['id'] == document['id']
    package = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert package.status_code == 200, package.text
    with ZipFile(BytesIO(package.content)) as bundle:
        names = bundle.namelist()
        assert any(original in name and name.startswith('document/') for name in names)
        assert 'workflow/record.json' in names
    saved = tmp_path / 'plain-document.zip'; saved.write_bytes(package.content)
    assert verify(saved)['result'] == 'PASS'
    again = TestClient(create_app(setup[2], password='Synthetic-Test-2026!'), base_url='http://127.0.0.1')
    again.headers['x-csrf-token'] = again.post('/api/login',
        json={'username': 'admin', 'password': 'Synthetic-Test-2026!'}).json()['csrf']
    assert again.get(BASE + '/cases/' + row['id']).json()['business_check']['closed_current']


def test_seal_path_requires_same_original_and_actual_native_results(client, tmp_path):
    template = linked_template(client)
    document = document_create(client, version='测试定稿一版')
    document, original = document_upload(client, document, '虚构待用印文件.txt',
        '【测试资料】待用印合同定稿')
    seal = seal_apply(client)
    row = linked_case(client, template, document, handling='需要用印', seal=seal)
    assert row['applicability']['plain_review'] == 'inactive'
    assert row['applicability']['review'] == 'active'
    observe(client, row, 'review', status=409)
    seal, seal_doc = seal_original(client, seal, '待用印文件.txt', '【测试资料】待用印合同定稿')
    seal, basis = seal_original(client, seal, '授权依据.txt', '【测试资料】人工授权记录')
    row = client.get(BASE + '/cases/' + row['id']).json()
    row = observe(client, row, 'review')
    observe(client, row, 'approve', status=409)
    seal = post(client, '/api/admin/seals/' + seal['id'] + '/decision', cmd(seal,
        action='approve', document_original_id=seal_doc, authorization_evidence=[basis],
        authorization_reference='TEST-AUTH-B14', note='已核对虚构独立授权', confirmed=True))
    row = client.get(BASE + '/cases/' + row['id']).json()
    row = observe(client, row, 'approve')
    observe(client, row, 'perform', status=409)
    seal, _ = seal_used(client, seal)
    row = client.get(BASE + '/cases/' + row['id']).json()
    assert not row['business_check']['stale_steps']
    row = observe(client, row, 'perform')
    document = document_archive(client, document, original)
    row = client.get(BASE + '/cases/' + row['id']).json()
    observe(client, row, 'archive', status=409)
    seal = seal_archive(client, seal)
    row = client.get(BASE + '/cases/' + row['id']).json()
    row = observe(client, row, 'archive')
    row = close(client, row)
    assert row['business_check']['closed_current']
    assert row['data']['external_action_performed'] is False
    package = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert package.status_code == 200, package.text
    with ZipFile(BytesIO(package.content)) as bundle:
        names = bundle.namelist()
        assert any(seal_doc in name and name.startswith('seal/') for name in names)
        assert any(original in name and name.startswith('document/') for name in names)
        assert any(basis in name and name.startswith('seal/') for name in names)
    saved = tmp_path / 'sealed-document.zip'; saved.write_bytes(package.content)
    assert verify(saved)['result'] == 'PASS'


def test_mismatch_and_changed_business_result_are_not_silently_accepted(client):
    template = linked_template(client)
    document = document_create(client, version='测试定稿一版')
    document, original = document_upload(client, document, '虚构待用印文件.txt',
        '【测试资料】档案原件 A')
    seal = seal_apply(client)
    seal, _ = seal_original(client, seal, '另一份待用印文件.txt', '【测试资料】文件 B')
    seal, _ = seal_original(client, seal, '授权依据.txt', '【测试资料】授权 C')
    row = linked_case(client, template, document, handling='需要用印', seal=seal)
    assert 'review' not in row['ready_steps']
    assert '一致' in row['business_check']['stages']['review']['problems'][0]
    observe(client, row, 'review', status=409)
    row = linked_case(client, template, document, handling='无需用印')
    row = observe(client, row, 'plain_review')
    document = document_archive(client, document, original)
    row = client.get(BASE + '/cases/' + row['id']).json()
    row = observe(client, row, 'archive')
    row = close(client, row)
    document, proof = document_upload(client, document, '借阅依据.txt', '【测试资料】独立借阅记录')
    document = post(client, '/api/admin/documents/' + document['id'] + '/borrow', cmd(document,
        borrower='测试经办人', due='2026-09-14', evidence=[proof], note='已借出供复核', confirmed=True))
    changed = client.get(BASE + '/cases/' + row['id']).json()
    assert not changed['business_check']['closed_current']
    assert 'archive' in changed['business_check']['stale_steps']
    assert client.get(BASE + '/cases/' + row['id'] + '/archive').status_code == 409


def test_linked_template_cannot_drop_required_controls(client):
    spec = next(x['definition'] for x in client.get(BASE + '/linked-templates').json()
                if x['definition']['code'] == 'B-14-LINKED')
    weakened = deepcopy(spec)
    weakened['steps'] = [s for s in weakened['steps'] if s['key'] != 'archive']
    post(client, BASE + '/templates', {'key': key(), 'definition': weakened}, 422)
    weakened = deepcopy(spec)
    weakened['steps'][0]['optional'] = True
    post(client, BASE + '/templates', {'key': key(), 'definition': weakened}, 422)


def test_subject_list_includes_native_documents_without_server_error(client):
    document = document_create(client)
    rows = client.get(BASE + '/subjects')
    assert rows.status_code == 200, rows.text
    assert any(row['id'] == document['id'] and row['kind'] == 'document_archive'
               and row['status_label'] == '待归档' for row in rows.json())


def test_no_seal_branch_rejects_conflicting_seal_selection(client):
    template = linked_template(client)
    document = document_create(client)
    document, _ = document_upload(client, document, '虚构原件.txt')
    seal = seal_apply(client)
    row = linked_case(client, template, document, handling='无需用印', seal=seal)
    assert '清空关联用印申请' in row['business_check']['problems'][0]
    observe(client, row, 'plain_review', status=409)


def test_changed_seal_selection_remains_historical_in_archive(client, tmp_path):
    template = linked_template(client)
    document = document_create(client, version='测试定稿一版')
    document, original = document_upload(client, document, '虚构原件.txt')
    seal = seal_apply(client)
    row = linked_case(client, template, document, handling='需要用印', seal=seal)
    row = post(client, BASE + '/cases/' + row['id'] + '/materials', cmd(row,
        materials={'handling': '无需用印', 'seal_id': ''}, reason='此虚构文件确认无需用印', confirmed=True))
    row = observe(client, row, 'plain_review')
    document = document_archive(client, document, original)
    row = client.get(BASE + '/cases/' + row['id']).json()
    row = observe(client, row, 'archive')
    row = close(client, row)
    package = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert package.status_code == 200, package.text
    with ZipFile(BytesIO(package.content)) as bundle:
        assert 'seal/' + seal['id'] + '/record.json' in bundle.namelist()
    saved = tmp_path / 'changed-selection.zip'; saved.write_bytes(package.content)
    assert verify(saved)['result'] == 'PASS'
    with ZipFile(BytesIO(package.content)) as bundle:
        files = {name: bundle.read(name) for name in bundle.namelist()}
    missing = 'seal/' + seal['id'] + '/record.json'
    files.pop(missing)
    manifest = json.loads(files['manifest.json'])
    manifest['files'].pop(missing)
    files['manifest.json'] = json.dumps(manifest, ensure_ascii=False).encode('utf-8')
    damaged = tmp_path / 'missing-prior-seal.zip'
    with ZipFile(damaged, 'w') as bundle:
        for name, raw in files.items():
            bundle.writestr(name, raw)
    with pytest.raises(ValueError, match='incomplete|missing'):
        verify(damaged)
