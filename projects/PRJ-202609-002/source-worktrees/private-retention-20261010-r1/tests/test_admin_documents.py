"""Administrative document original, versions, borrowing and retention."""
from io import BytesIO
from urllib.parse import quote
from uuid import uuid4
from zipfile import ZipFile

from core.archive_verify import verify
from tests.test_flows import cmd, post


def create(client, *, series=None, version='一版', previous=None, category='administrative'):
    return post(client, '/api/admin/documents', {
        'key': str(uuid4()), 'series': series or 'TEST-' + uuid4().hex[:8],
        'title': '测试内部行政文件', 'category': category,
        'version_label': version, 'previous_id': previous['id'] if previous else None,
        'due': '2026-09-14', 'note': '虚构档案核对', 'synthetic': True})


def upload(client, row, name, content='【测试资料】原件内容'):
    response = client.post('/api/admin/documents/' + row['id'] + '/originals',
        content=content.encode('utf-8'), headers={'content-type': 'application/octet-stream',
            'x-command-key': str(uuid4()), 'x-record-version': str(row['version']),
            'x-file-name': quote(name), 'x-change-reason': quote('虚构档案依据')})
    assert response.status_code == 200, response.text
    saved = response.json()
    return saved, saved['data']['originals'][-1]


def archive(client, row, original, *, number=None):
    return post(client, '/api/admin/documents/' + row['id'] + '/archive', cmd(row,
        number=number or 'TEST-ARC-' + row['id'][:8], location='测试档案柜一号位',
        original_id=original, retention_until='2027-09-14', note='已对照原件编号归档', confirmed=True))


def test_document_archive_borrow_return_package_and_recovery(client, setup, tmp_path):
    row = create(client)
    path = '/api/admin/documents/' + row['id']
    assert any(x['id'] == row['id'] for x in client.get('/api/admin/checks').json())
    post(client, path + '/archive', cmd(row, number='TEST-ARC-001', location='测试档案柜',
        original_id=str(uuid4()), retention_until='2027-09-14', note='无原件', confirmed=True), 404)
    row, source = upload(client, row, '行政制度.txt')
    row = archive(client, row, source)
    assert row['data']['archive']['original_id'] == source
    assert not any(x['id'] == row['id'] for x in client.get('/api/admin/checks').json())
    assert client.get(path + '/originals/' + source).content == '【测试资料】原件内容'.encode()
    package = client.get(path + '/archive-package')
    assert package.status_code == 200
    saved = tmp_path / 'document.zip'; saved.write_bytes(package.content)
    assert verify(saved)['result'] == 'PASS'
    with ZipFile(BytesIO(package.content)) as bundle:
        assert any(source in name for name in bundle.namelist())
        assert b'"retention_until":"2027-09-14"' in bundle.read('document/' + row['id'] + '/record.json')
    post(client, path + '/borrow', cmd(row, borrower='测试经办人', due='2026-09-14',
        evidence=[source], note='归档原件不能当借阅依据', confirmed=True), 422)
    row, borrow_proof = upload(client, row, '借阅单.txt')
    row = post(client, path + '/borrow', cmd(row, borrower='测试经办人', due='2026-09-14',
        evidence=[borrow_proof], note='借出原件供内部核对', confirmed=True))
    assert client.get(path + '/archive-package').status_code == 409
    assert any(x['id'] == row['id'] for x in client.get('/api/admin/checks').json())
    post(client, path + '/return', cmd(row, returned_on='2026-09-14',
        evidence=[borrow_proof], note='借阅单不能当归还依据', confirmed=True), 422)
    row, return_proof = upload(client, row, '归还记录.txt')
    row = post(client, path + '/return', cmd(row, returned_on='2026-09-14',
        evidence=[return_proof], note='原件已实际归还', confirmed=True))
    assert row['data']['borrow'] is None
    assert client.get(path + '/archive-package').status_code == 200
    from app import create_app
    from fastapi.testclient import TestClient
    app = create_app(setup[2], password='Synthetic-Test-2026!', today=lambda: __import__('datetime').date(2026, 9, 14))
    again = TestClient(app, base_url='http://127.0.0.1')
    session = again.post('/api/login', json={'username': 'admin', 'password': 'Synthetic-Test-2026!'})
    again.headers['x-csrf-token'] = session.json()['csrf']
    assert again.get(path).json()['record']['data']['borrow'] is None
    assert again.get(path + '/archive-package').status_code == 200


def test_version_replacement_requires_unborrowed_current_and_preserves_old(client, tmp_path):
    old = create(client, series='TEST-ADMIN01')
    old, original = upload(client, old, '旧版本.txt')
    old = archive(client, old, original, number='TEST-ARCHIVE-OLD')
    next_row = create(client, series='TEST-ADMIN01', version='二版', previous=old)
    next_row, replacement = upload(client, next_row, '新版本.txt')
    old, proof = upload(client, old, '借阅凭据.txt')
    old = post(client, '/api/admin/documents/' + old['id'] + '/borrow', cmd(old,
        borrower='测试经办人', due='2026-09-14', evidence=[proof], note='内部复核借阅', confirmed=True))
    post(client, '/api/admin/documents/' + next_row['id'] + '/archive', cmd(next_row,
        number='TEST-ARCHIVE-NEW', location='测试二号柜', original_id=replacement,
        retention_until='2027-09-14', note='旧版尚未归还', confirmed=True), 409)
    old, proof = upload(client, old, '归还凭据.txt')
    old = post(client, '/api/admin/documents/' + old['id'] + '/return', cmd(old,
        returned_on='2026-09-14', evidence=[proof], note='实际原件归还', confirmed=True))
    next_row = archive(client, next_row, replacement, number='TEST-ARCHIVE-NEW')
    old = client.get('/api/admin/documents/' + old['id']).json()['record']
    assert old['data']['status'] == 'superseded'
    assert old['data']['superseded_by'] == next_row['id']
    assert client.get('/api/admin/documents/' + old['id'] + '/archive-package').status_code == 200
    post(client, '/api/admin/documents/' + old['id'] + '/borrow', cmd(old,
        borrower='测试经办人', due='2026-09-14', evidence=[proof], note='旧版不可再借', confirmed=True), 409)
    assert client.get('/api/admin/documents/' + next_row['id'] + '/originals/' + replacement).status_code == 200
    assert client.get('/api/admin/documents/' + old['id'] + '/originals/' + replacement).status_code == 404
    assert create(client, series='TEST-ADMIN01', version='二版', previous=old)['id'] == next_row['id']


def test_retention_only_extends_with_recorded_evidence(client):
    row = create(client)
    row, original = upload(client, row, '资料.txt')
    row = archive(client, row, original)
    path = '/api/admin/documents/' + row['id'] + '/retention'
    post(client, path, cmd(row, retention_until='2026-09-14', evidence=[original],
        note='不允许缩短', confirmed=True), 422)
    post(client, path, cmd(row, retention_until='2028-09-14', evidence=[original],
        note='归档原件不能当期限依据', confirmed=True), 422)
    row, basis = upload(client, row, '期限调整依据.txt')
    row = post(client, path, cmd(row, retention_until='2028-09-14', evidence=[basis],
        note='人工决定延长保留', confirmed=True))
    assert row['data']['retention_until'] == '2028-09-14'
    assert row['data']['archive']['retention_until'] == '2027-09-14'
    assert row['data']['history'][-1]['previous_until'] == '2027-09-14'


def test_duplicate_number_and_legacy_generic_request_not_counted_as_archive(client):
    first = create(client, series='TEST-FAMILY-1')
    first, original = upload(client, first, '测试文件.txt')
    archive(client, first, original, number='TEST-DOC-NO1')
    other = create(client, series='TEST-FAMILY-2')
    other, original = upload(client, other, '测试文件.txt')
    post(client, '/api/admin/documents/' + other['id'] + '/archive', cmd(other,
        number='test-doc-no1', location='测试档案柜', original_id=original,
        retention_until='2027-09-14', note='重复归档号', confirmed=True), 409)
    assert create(client, series='TEST-FAMILY-1')['id'] == first['id']
    legacy = post(client, '/api/admin/records', {'key': str(uuid4()), 'code': 'TEST-LEGACY-01',
        'title': '测试旧申请', 'category': 'document', 'due': '2026-09-14', 'synthetic': True})
    assert legacy['kind'] == 'document' and 'document_schema' not in legacy['data']
    assert client.get('/api/admin/documents/' + legacy['id']).status_code == 404


def test_archive_numbers_do_not_collide_with_seal_files(client):
    from tests.test_seal_workflow import apply, approved, used
    document = create(client)
    document, original = upload(client, document, '行政文件.txt')
    archive(client, document, original, number='TEST-CROSS-001')
    seal, _, _ = approved(client, apply(client))
    seal, _ = used(client, seal)
    post(client, '/api/admin/seals/' + seal['id'] + '/archive', cmd(seal,
        number='test-cross-001', location='测试用印文件柜',
        note='归档编号不得冲突', confirmed=True), 409)
    seal = post(client, '/api/admin/seals/' + seal['id'] + '/archive', cmd(seal,
        number='TEST-CROSS-002', location='测试用印文件柜',
        note='另用唯一归档编号', confirmed=True))
    next_document = create(client)
    next_document, source = upload(client, next_document, '另一份行政文件.txt')
    post(client, '/api/admin/documents/' + next_document['id'] + '/archive', cmd(next_document,
        number='test-cross-002', location='测试档案柜', original_id=source,
        retention_until='2027-09-14', note='归档编号不得冲突', confirmed=True), 409)


def test_archive_original_corruption_blocks_package_and_followup(client, setup):
    row = create(client)
    row, original = upload(client, row, '测试原件.txt')
    row = archive(client, row, original)
    from core.store import Store, encoded
    admin = Store(setup[2] / 'admin', 'admin')
    with admin.connect() as db:
        value = admin.get(original, db)
        data = value['data']; data['content_base64'] = '!!!'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), original))
    path = '/api/admin/documents/' + row['id']
    assert client.get(path).json()['check']['problems']
    assert client.get(path + '/archive-package').status_code == 409
    post(client, path + '/borrow', cmd(row, borrower='测试经办人', due='2026-09-14',
        evidence=[original], note='坏件不可借阅', confirmed=True), 409)


def test_document_reminders_follow_archive_borrow_and_retention(client, setup):
    row = create(client)
    runner = setup[1].state.reminders
    runner.tick()
    endpoint = '/api/reminders/admin'
    pending = [r for r in client.get(endpoint).json() if r['data'].get('source_type') == 'document']
    assert len(pending) == 1 and pending[0]['data']['step'] == 'archive'
    assert pending[0]['data']['status'] == 'open'
    row, original = upload(client, row, '行政原件.txt')
    row = archive(client, row, original)
    runner.tick()
    pending = [r for r in client.get(endpoint).json() if r['data'].get('source_type') == 'document']
    assert next(r for r in pending if r['data']['step'] == 'archive')['data']['status'] == 'closed'
    assert next(r for r in pending if r['data']['step'] == 'retention')['data']['status'] == 'scheduled'
    row, proof = upload(client, row, '借阅凭据.txt')
    row = post(client, '/api/admin/documents/' + row['id'] + '/borrow', cmd(row,
        borrower='测试经办人', due='2026-09-14', evidence=[proof], note='借阅内部档案', confirmed=True))
    runner.tick()
    pending = [r for r in client.get(endpoint).json() if r['data'].get('source_type') == 'document']
    assert next(r for r in pending if r['data']['step'] == 'return')['data']['status'] == 'open'
    row, proof = upload(client, row, '归还凭据.txt')
    post(client, '/api/admin/documents/' + row['id'] + '/return', cmd(row,
        returned_on='2026-09-14', evidence=[proof], note='原件已归还', confirmed=True))
    runner.tick()
    pending = [r for r in client.get(endpoint).json() if r['data'].get('source_type') == 'document']
    assert next(r for r in pending if r['data']['step'] == 'return')['data']['status'] == 'closed'


def test_production_document_stays_local_and_requires_real_flag(tmp_path):
    from datetime import date
    from fastapi.testclient import TestClient
    from app import create_app
    from core.mode import data_root
    root = data_root(tmp_path / 'production', 'production', initialize=True)
    app = create_app(root, password='Real-Fixture-Password-2026!', mode='production',
                     today=lambda: date(2026, 9, 15))
    client = TestClient(app, base_url='http://127.0.0.1')
    session = client.post('/api/login', json={
        'username': 'admin', 'password': 'Real-Fixture-Password-2026!'})
    assert session.status_code == 200
    client.headers['x-csrf-token'] = session.json()['csrf']
    body = {'key': str(uuid4()), 'series': 'ADM001', 'title': '示例行政制度',
            'category': 'policy', 'version_label': '第一版', 'due': '2026-09-15',
            'note': '示例资料核对', 'synthetic': True}
    post(client, '/api/admin/documents', body, 422)
    row = post(client, '/api/admin/documents', {**body, 'synthetic': False})
    row, original = upload(client, row, '示例制度.txt', '示例资料原件')
    row = archive(client, row, original, number='ADM-ARCH-001')
    assert (root / 'admin/records.sqlite3').is_file()
    assert not (root / 'admin/test.sqlite3').exists()
    again = create_app(root, password='Real-Fixture-Password-2026!', mode='production',
                       today=lambda: date(2026, 9, 15))
    second = TestClient(again, base_url='http://127.0.0.1')
    login = second.post('/api/login', json={
        'username': 'admin', 'password': 'Real-Fixture-Password-2026!'})
    second.headers['x-csrf-token'] = login.json()['csrf']
    assert second.get('/api/admin/documents/' + row['id']).json()['record'] == row
    from deploy.recovery import backup, restore
    archive_path = tmp_path / 'document-cold-backup.zip'
    backup(root, archive_path)
    recovered_root = tmp_path / 'production-restored'
    restore(archive_path, recovered_root)
    recovered = TestClient(create_app(recovered_root, password='Real-Fixture-Password-2026!',
        mode='production', today=lambda: date(2026, 9, 15)), base_url='http://127.0.0.1')
    assert recovered.post('/api/login', json={
        'username': 'admin', 'password': 'Real-Fixture-Password-2026!'}).status_code == 200
    assert recovered.get('/api/admin/documents/' + row['id']).json()['record'] == row
    assert recovered.get('/api/admin/documents/' + row['id'] + '/originals/' + original).content == '示例资料原件'.encode('utf-8')
    archive_package = recovered.get('/api/admin/documents/' + row['id'] + '/archive-package')
    assert archive_package.status_code == 200
    verified = tmp_path / 'document-after-recovery.zip'
    verified.write_bytes(archive_package.content)
    assert verify(verified)['result'] == 'PASS'
