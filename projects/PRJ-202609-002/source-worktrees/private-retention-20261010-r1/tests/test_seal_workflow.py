"""Dedicated seal authorization, offline result and file custody integration."""
from io import BytesIO
from urllib.parse import quote
from uuid import uuid4
from zipfile import ZipFile

from core.archive_verify import verify
from tests.test_flows import cmd, completion, confirm, intake, post, request
from tests.test_legal_milestones import item, upload as legal_upload


def apply(client, contract=None, **changes):
    return post(client, '/api/admin/seals', {
        'key': str(uuid4()), 'code': 'TEST-' + uuid4().hex[:8],
        'title': '测试合同线下用印', 'due': '2026-09-14', 'seal_name': '测试公章',
        'purpose': '测试合同签署', 'copies': 2, 'document_version': '测试定稿一版',
        'contract_id': contract['id'] if contract else None, 'synthetic': True, **changes})


def original(client, row, name, content):
    response = client.post('/api/admin/seals/' + row['id'] + '/originals', content=content.encode('utf-8'),
        headers={'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
            'x-record-version': str(row['version']), 'x-file-name': quote(name),
            'x-change-reason': quote('虚构用印依据')})
    assert response.status_code == 200, response.text
    result = response.json()
    return result, result['data']['originals'][-1]


def approved(client, row, **changes):
    row, document = original(client, row, '待用印文件.txt', '【测试资料】待用印合同定稿')
    row, basis = original(client, row, '授权依据.txt', '【测试资料】人工授权记录')
    body = cmd(row, action='approve', document_original_id=document,
        authorization_evidence=[basis], authorization_reference='TEST-AUTH-001',
        note='已核对定稿和授权记录', confirmed=True, **changes)
    return post(client, '/api/admin/seals/' + row['id'] + '/decision', body), document, basis


def used(client, row):
    row, proof = original(client, row, '实际用印件.txt', '【测试资料】实际用印后的文件')
    result = post(client, '/api/admin/seals/' + row['id'] + '/result', cmd(row,
        used_on='2026-09-14', used_copies=1, result_evidence=[proof],
        note='线下已核对一份实际用印结果', confirmed=True))
    return result, proof


def archive(client, row):
    return post(client, '/api/admin/seals/' + row['id'] + '/archive', cmd(row,
        number='TEST-FILE-' + row['id'][:8], location='测试档案柜一号位',
        note='已按编号放入档案柜', confirmed=True))


def seal_status(client, row):
    response = client.get('/api/admin/seals/' + row['id'])
    assert response.status_code == 200, response.text
    return response.json()['check']


def test_seal_needs_file_and_authorization_then_records_offline_result(client, tmp_path):
    contract = confirm(client, intake(client))
    row = apply(client, contract)
    post(client, '/api/admin/seals/' + row['id'] + '/decision', cmd(row,
        action='approve', note='直接批准', confirmed=True), 422)
    post(client, '/api/admin/seals/' + row['id'] + '/result', cmd(row,
        used_on='2026-09-14', used_copies=1, result_evidence=[str(uuid4())],
        note='未批准即用印', confirmed=True), 409)
    row, document, basis = approved(client, row)
    post(client, '/api/admin/seals/' + row['id'] + '/result', cmd(row,
        used_on='2026-09-14', used_copies=3, result_evidence=[basis],
        note='份数超过申请', confirmed=True), 422)
    row, stamped = used(client, row)
    assert seal_status(client, row)['current']
    row = archive(client, row)
    response = client.get('/api/admin/seals/' + row['id'] + '/archive-package')
    assert response.status_code == 200, response.text
    saved = tmp_path / 'seal.zip'
    saved.write_bytes(response.content)
    assert verify(saved)['result'] == 'PASS'
    with ZipFile(BytesIO(response.content)) as package:
        names = package.namelist()
        assert any(stamped in name for name in names)
        assert any(document in name for name in names)
        assert any(basis in name for name in names)
        assert any(name.endswith('/contract/source.txt') for name in names)
        assert b'"authorization_reference"' in package.read('seal/' + row['id'] + '/record.json')
    row, borrow_proof = original(client, row, '借阅记录.txt', '【测试资料】借阅记录')
    row = post(client, '/api/admin/seals/' + row['id'] + '/borrow', cmd(row,
        borrower='测试经办人', due='2026-09-14', evidence=[borrow_proof],
        note='借出档案用于核对', confirmed=True))
    assert client.get('/api/admin/seals/' + row['id'] + '/archive-package').status_code == 409
    row, return_proof = original(client, row, '归还记录.txt', '【测试资料】归还登记')
    row = post(client, '/api/admin/seals/' + row['id'] + '/return', cmd(row,
        returned_on='2026-09-14', evidence=[return_proof], note='已核对归还实物', confirmed=True))
    assert row['data']['borrow'] is None
    assert client.get('/api/admin/seals/' + row['id'] + '/archive-package').status_code == 200


def test_exception_seal_needs_escalation_reference_and_distinct_files(client):
    row = apply(client, exceptional=True, exception_reason='超出原申请范围，先行升级核准')
    row, document = original(client, row, '文件.txt', '【测试资料】待用印')
    post(client, '/api/admin/seals/' + row['id'] + '/decision', cmd(row,
        action='approve', document_original_id=document,
        authorization_evidence=[document], authorization_reference='TEST-AUTH-002',
        note='拟批准例外申请', confirmed=True), 422)
    row, basis = original(client, row, '例外授权.txt', '【测试资料】核准依据')
    post(client, '/api/admin/seals/' + row['id'] + '/decision', cmd(row,
        action='approve', document_original_id=document,
        authorization_evidence=[basis], authorization_reference='TEST-AUTH-002',
        note='拟批准例外申请', confirmed=True), 422)
    row = post(client, '/api/admin/seals/' + row['id'] + '/decision', cmd(row,
        action='approve', document_original_id=document,
        authorization_evidence=[basis], authorization_reference='TEST-AUTH-002',
        escalation_reference='TEST-CEO-002', note='已核对升级核准', confirmed=True))
    assert row['data']['approval']['escalation_reference'] == 'TEST-CEO-002'


def test_signing_can_bind_only_current_seal_and_archive_contains_it(client, tmp_path):
    contract = confirm(client, intake(client))
    contract = post(client, '/api/legal/records/' + contract['id'] + '/plan', cmd(contract,
        items=[item()], reason='逐项核对履约安排', confirmed=True))
    contract, signed_original = legal_upload(client, contract)
    seal = apply(client, contract)
    post(client, '/api/legal/records/' + contract['id'] + '/execution/sign', cmd(contract,
        signed_on='2026-09-14', method='paper', our_signer='测试我方签署人',
        counterparty_signer='测试对方签署人', evidence=[signed_original], seal_id=seal['id'],
        note='用印尚未完成', confirmed=True), 409)
    seal, _, _ = approved(client, seal)
    seal, stamped = used(client, seal)
    contract = post(client, '/api/legal/records/' + contract['id'] + '/execution/sign', cmd(contract,
        signed_on='2026-09-14', method='paper', our_signer='测试我方签署人',
        counterparty_signer='测试对方签署人', evidence=[signed_original], seal_id=seal['id'],
        note='已核对签署原件及关联用印记录', confirmed=True))
    assert client.get('/api/legal/records/' + contract['id'] + '/execution').json()['current']
    part = contract['data']['obligations'][0]['id']
    contract = post(client, '/api/legal/records/' + contract['id'] + '/obligations/' + part + '/action',
        cmd(contract, action='complete', occurred_on='2026-09-14', evidence=[signed_original],
            note='实际交付已核对', confirmed=True))
    contract = post(client, '/api/legal/records/' + contract['id'] + '/complete', completion(contract))
    contract = post(client, '/api/legal/records/' + contract['id'] + '/archive', completion(contract))
    response = client.get('/api/legal/records/' + contract['id'] + '/archive-package')
    assert response.status_code == 200, response.text
    saved = tmp_path / 'contract-seal.zip'
    saved.write_bytes(response.content)
    assert verify(saved)['result'] == 'PASS'
    with ZipFile(BytesIO(response.content)) as package:
        assert any(stamped in name and name.startswith('seal/') for name in package.namelist())


def test_revoked_or_superseded_seal_reopens_signed_contract_checks(client):
    contract = confirm(client, intake(client))
    contract, signed_original = legal_upload(client, contract)
    seal = apply(client, contract)
    seal, _, _ = approved(client, seal)
    seal, _ = used(client, seal)
    contract = post(client, '/api/legal/records/' + contract['id'] + '/execution/sign', cmd(contract,
        signed_on='2026-09-14', method='paper', our_signer='测试我方签署人',
        counterparty_signer='测试对方签署人', evidence=[signed_original], seal_id=seal['id'],
        note='已核对签署与用印', confirmed=True))
    seal = post(client, '/api/admin/seals/' + seal['id'] + '/cancel', cmd(seal,
        note='核对发现用印依据应撤回', confirmed=True))
    assert not client.get('/api/legal/records/' + contract['id'] + '/execution').json()['current']
    assert any(check['id'] == contract['id'] for check in client.get('/api/legal/checks').json())
    assert any(check['id'] == seal['id'] for check in client.get('/api/admin/checks').json())


def test_contract_new_version_invalidates_old_seal_without_erasing_history(client):
    contract = confirm(client, intake(client))
    seal = apply(client, contract)
    seal, _, _ = approved(client, seal)
    seal, _ = used(client, seal)
    revised = intake(client, contract['data']['source'] + '\n修订：新的签署范围', previous_id=contract['id'])
    confirm(client, revised)
    assert not seal_status(client, seal)['current']
    assert '替代' in seal_status(client, seal)['problems'][0]
    assert any(check['id'] == seal['id'] for check in client.get('/api/admin/checks').json())
    assert client.get('/api/admin/seals/' + seal['id'] + '/archive-package').status_code == 409


def test_legacy_generic_seal_cannot_become_authorization_evidence(client):
    post(client, '/api/admin/records', {'key': str(uuid4()), 'code': 'TEST-OLD-SEAL',
        'category': 'seal', 'title': '测试旧申请', 'due': '2026-09-14',
        'amount': '0', 'note': '旧表单', 'synthetic': True}, 409)
    other = request(client, 'document')
    assert other['kind'] == 'document'


def test_seal_durable_reminders_follow_each_step_and_custody(client):
    row = apply(client)
    endpoint = '/api/reminders/admin'

    def current(step):
        response = client.post(endpoint + '/refresh', json={})
        assert response.status_code == 200, response.text
        return next(item for item in response.json() if item['data']['case_id'] == row['id']
                    and item['data']['step'] == step)

    pending = current('approval')
    assert pending['data']['status'] == 'open'
    assert pending['data']['source_type'] == 'seal'
    followup = post(client, endpoint + '/' + pending['id'] + '/action?source=seal', cmd(pending,
        action='followup', note='正在核对用印授权'))
    assert followup['data']['status'] == 'open'
    assert seal_status(client, row)['current'] is False

    row, _, _ = approved(client, row)
    assert current('approval')['data']['status'] == 'closed'
    assert current('use')['data']['status'] == 'open'
    row, _ = used(client, row)
    assert current('use')['data']['status'] == 'closed'
    assert current('archive')['data']['status'] == 'open'
    row = archive(client, row)
    assert current('archive')['data']['status'] == 'closed'

    row, proof = original(client, row, '借阅记录.txt', '【测试资料】用印文件借阅登记')
    row = post(client, '/api/admin/seals/' + row['id'] + '/borrow', cmd(row,
        borrower='测试档案员', due='2026-09-14', evidence=[proof],
        note='档案核对借出', confirmed=True))
    assert current('return')['data']['status'] == 'open'
    row, proof = original(client, row, '归还记录.txt', '【测试资料】用印文件归还登记')
    row = post(client, '/api/admin/seals/' + row['id'] + '/return', cmd(row,
        returned_on='2026-09-14', evidence=[proof], note='核对实物已归还', confirmed=True))
    assert current('return')['data']['status'] == 'closed'
    assert not any(item['data']['case_id'] == row['id'] and item['data']['status'] == 'open'
                   for item in client.get(endpoint).json())


def test_contract_change_opens_seal_recheck_reminder(client):
    contract = confirm(client, intake(client))
    row = apply(client, contract)
    row, _, _ = approved(client, row)
    row, _ = used(client, row)
    row = archive(client, row)
    revised = intake(client, contract['data']['source'] + '\n修订：扩大签署范围', previous_id=contract['id'])
    confirm(client, revised)
    response = client.post('/api/reminders/admin/refresh', json={})
    assert response.status_code == 200, response.text
    alerts = [item for item in response.json() if item['data']['case_id'] == row['id']
              and item['data']['step'] == 'recheck']
    assert len(alerts) == 1 and alerts[0]['data']['status'] == 'open'
    assert client.get('/api/admin/seals/' + row['id'] + '/archive-package').status_code == 409


def test_result_requires_distinct_original_and_archive_number_is_unique(client):
    first = apply(client)
    first, document, basis = approved(client, first)
    post(client, '/api/admin/seals/' + first['id'] + '/result', cmd(first,
        used_on='2026-09-14', used_copies=1, result_evidence=[document],
        note='不能把待用印文件当结果', confirmed=True), 422)
    post(client, '/api/admin/seals/' + first['id'] + '/result', cmd(first,
        used_on='2026-09-14', used_copies=1, result_evidence=[basis],
        note='不能把授权记录当结果', confirmed=True), 422)
    first, _ = used(client, first)
    first = archive(client, first)

    second = apply(client)
    second, _, _ = approved(client, second)
    second, _ = used(client, second)
    post(client, '/api/admin/seals/' + second['id'] + '/archive', cmd(second,
        number=first['data']['archive']['number'].lower(), location='测试档案柜二号位',
        note='重复归档编号应拒绝', confirmed=True), 409)
