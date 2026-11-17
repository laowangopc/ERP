"""Self-contained financial SOP packages, using only fictional local evidence."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile
import pytest
from core.store import encoded
from tests import test_finance_workflows as wf
from tests import test_reimbursements as exp
from tests import test_obligations as ob
from tests import test_bank_import as bank
from tests.test_cashbook import confirmed
from tests.test_purchase_references import receipt_fixture, contract
from tests.test_real_mode import real


def closed_expense(c, **facts):
    return exp.close(c, exp.paid(c, exp.approve(c, exp.submitted(c, **facts))))


def closed_workflow(c, subject, kind='reimbursement'):
    row = wf.begin(c, subject, 'B-03-LINKED' if kind == 'reimbursement' else 'B-04-LINKED')
    for step in row['data']['definition']['steps']:
        row = wf.complete(c, row, step['key'])
    return wf.act(c, row, 'close')


def archive(c, row, status=200):
    response = c.get(wf.BASE + '/cases/' + row['id'] + '/archive')
    assert response.status_code == status, response.text if status != 200 or response.status_code != 200 else ''
    return response


def unpack(response):
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
    with ZipFile(BytesIO(response.content)) as package:
        assert package.testzip() is None
        manifest = json.loads(package.read('manifest.json'))
        files = {name: package.read(name) for name in package.namelist() if name != 'manifest.json'}
    assert set(files) == set(manifest['files'])
    for name, raw in files.items():
        assert manifest['files'][name]['sha256'] == sha256(raw).hexdigest()
        assert manifest['files'][name]['size'] == len(raw)
        assert not name.startswith('/') and '..' not in name.split('/') and '\\' not in name and ':' not in name
    return manifest, files


def test_package_contains_workflow_business_payments_originals_and_verifiable_index(client):
    subject = closed_expense(client); row = closed_workflow(client, subject)
    before = client.get('/api/finance-operations/export').json()
    manifest, files = unpack(archive(client, row))
    assert manifest['format'] == 'function-finance-workflow-archive/1'
    assert manifest['workflow']['id'] == row['id']
    assert manifest['business']['id'] == subject['id']
    assert b'Fictional expense statement and supporting evidence' in files.values()
    assert any(meta['role'] == 'cash_entry-original' for meta in manifest['files'].values())
    workflow = json.loads(files['workflow/record.json'])
    assert workflow['payload']['case']['data']['status'] == 'completed'
    assert workflow['sha256'] == sha256(encoded(workflow['payload']).encode('utf-8')).hexdigest()
    assert json.loads(files['finance/reimbursement/' + subject['id'] + '/record.json'])['data']['closing']
    assert client.get('/api/finance-operations/export').json() == before


def test_unfinished_stale_and_reopened_packages_are_refused_without_erasing_old_package(client):
    subject = closed_expense(client); row = wf.begin(client, subject)
    archive(client, row, 409)
    for step in row['data']['definition']['steps']: row = wf.complete(client, row, step['key'])
    row = wf.act(client, row, 'close'); old = archive(client, row); old_hash = sha256(old.content).hexdigest()
    subject = exp.act(client, subject, 'reopen'); archive(client, row, 409)
    row = wf.act(client, wf.fresh(client, row), 'reopen'); row = wf.act(client, row, 'reopen_step', 'archive')
    subject = exp.close(client, subject); row = wf.complete(client, wf.fresh(client, row), 'archive'); row = wf.act(client, row, 'close')
    manifest, files = unpack(archive(client, row))
    assert manifest['workflow']['version'] > unpack(old)[0]['workflow']['version']
    assert json.loads(files['workflow/record.json'])['payload']['case']['data']['steps']['archive']['history']
    assert sha256(old.content).hexdigest() == old_hash


@pytest.mark.parametrize('kind', ['missing', 'corrupt'])
def test_missing_or_corrupt_finance_original_blocks_complete_package(client, setup, kind):
    subject = closed_expense(client); row = closed_workflow(client, subject)
    store = setup[1].state.cashbook.store
    original_id = subject['data']['originals'][0]
    with store.connect() as db:
        if kind == 'missing': db.execute('DELETE FROM records WHERE id=?', (original_id,))
        else:
            original = store.get(original_id, db); original['data']['sha256'] = '0' * 64
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original_id))
    response = archive(client, row, 409)
    assert 'D:' not in response.text and 'content_base64' not in response.text


def test_native_invoice_bytes_review_versions_and_source_identity_are_in_package(client, setup):
    engine, identifier, fields, path = receipt_fixture(setup[2], party='测试交通公司', total=10000)
    facts = exp.facts(); facts['lines'][0].update(receipt_id=identifier, exception_reason='')
    subject = closed_expense(client, **facts); row = closed_workflow(client, subject)
    manifest, files = unpack(archive(client, row))
    assert path.read_bytes() in files.values()
    assert any(x['kind'] == 'receipt' and x['id'] == identifier for x in manifest['sources'])
    receipt = json.loads(files['receipts/' + identifier + '/record.json'])
    assert receipt['reviews'][-1]['decision'] == 'CONFIRMED'
    original = path.read_bytes(); path.write_bytes(b'changed fictional evidence')
    archive(client, row, 409); path.write_bytes(original); engine.dispose()


def test_contract_obligation_includes_contract_and_statement_match_evidence(client):
    legal = contract(client)
    subject = ob.active(client, basis_kind='contract', basis_id=legal['id'], basis_reference='')
    subject = ob.act(client, subject, 'followup', contact='测试联系人', outcome='已核对分期')
    cash = confirmed(client, reference='BANK-001')
    batch = bank.imported(client); bank.change(client, bank.row(client, batch), 'match', entry_id=cash['id'], entry_version=cash['version'])
    subject = ob.settle(client, subject, cash, '120'); subject = ob.settle(client, subject, cash, '80', 'last'); subject = ob.close(client, subject)
    row = closed_workflow(client, subject, 'obligation'); manifest, files = unpack(archive(client, row))
    assert legal['data']['source'].encode('utf-8') in files.values()
    assert bank.CSV.encode('utf-8') in files.values()
    assert any(x['role'] == 'bank_import-original' for x in manifest['files'].values())
    assert any(x['role'] == 'contract-pasted-text' for x in manifest['files'].values())


def test_rebound_workflow_keeps_previous_business_and_payment_evidence(client):
    prior = closed_expense(client); subject = closed_expense(client); row = wf.begin(client, prior)
    row = wf.complete(client, row, 'review')
    row = wf.post(client, wf.BASE + '/cases/' + row['id'] + '/binding', wf.command(row, subject_id=subject['id'], reason='测试改绑，保留旧依据', confirmed=True))
    for step in row['data']['definition']['steps']: row = wf.complete(client, row, step['key'])
    row = wf.act(client, row, 'close'); manifest, files = unpack(archive(client, row))
    assert 'finance/reimbursement/' + prior['id'] + '/record.json' in files
    assert manifest['business']['id'] == subject['id']
    assert any(s['id'] == prior['id'] and s['relation'] == 'previous-binding' for s in manifest['sources'])


def test_archive_requires_login_and_correct_domain(client):
    subject = closed_expense(client); row = closed_workflow(client, subject)
    assert client.get('/api/workflows/admin/cases/' + row['id'] + '/archive').status_code == 404
    client.cookies.clear(); archive(client, row, 401)


def test_replaced_workflow_originals_and_released_settlement_are_retained(client):
    from tests.test_workflow_evidence import upload
    subject = exp.paid(client, exp.approve(client, exp.submitted(client)))
    allocation = exp.detail(client, subject)['settlements'][0]
    subject = exp.act(client, subject, 'release', allocation_id=allocation['id'])
    subject = exp.close(client, exp.paid(client, subject))
    spec = wf.linked(client, 'B-03-LINKED'); spec['materials'] = [{'key': 'original', 'label': '交接说明原件', 'kind': 'file'}]
    spec['steps'][0]['materials'] = ['original']
    row = wf.case(client, wf.template(client, wf.BASE, spec), wf.BASE, subject_id=subject['id'])
    row = upload(client, row, b'first fictional handover', base=wf.BASE)
    row = upload(client, row, b'replaced fictional handover', base=wf.BASE)
    for step in spec['steps']: row = wf.complete(client, row, step['key'])
    row = wf.act(client, row, 'close'); manifest, files = unpack(archive(client, row))
    assert b'first fictional handover' in files.values() and b'replaced fictional handover' in files.values()
    stored = json.loads(files['finance/settlements/' + allocation['id'] + '/record.json'])
    assert stored['data']['status'] == 'released'
    assert 'finance/cash_entry/' + allocation['data']['entry_id'] + '/record.json' in files


def test_purchase_obligation_includes_purchase_invoice_contract_and_payment_allocation(client, setup):
    from tests.test_purchases import ordered
    from tests.test_purchase_references import options, link
    from tests.test_cashbook import allocate, CASH
    purchase = ordered(client); legal = contract(client)
    purchase = link(client, purchase, options(client, purchase, 'contract')['items'][0])
    engine, invoice_id, fields, path = receipt_fixture(setup[2])
    purchase = link(client, purchase, options(client, purchase, 'receipt')['items'][0])
    subject = ob.active(client, basis_kind='purchase', basis_id=purchase['id'], basis_reference='')
    subject = ob.act(client, subject, 'followup', contact='测试联系人', outcome='测试核对订单付款')
    cash = allocate(client, confirmed(client), purchase, '200')
    allocation = client.get(CASH + '/' + cash['id']).json()['allocations'][0]
    subject = ob.settle(client, subject, cash, '120', purchase_allocation_id=allocation['id'])
    subject = ob.settle(client, subject, cash, '80', 'last', purchase_allocation_id=allocation['id'])
    row = closed_workflow(client, ob.close(client, subject), 'obligation')
    manifest, files = unpack(archive(client, row))
    assert b'Fictional purchase evidence' in files.values() and path.read_bytes() in files.values()
    assert 'admin/purchase/' + purchase['id'] + '/record.json' in files
    assert 'legal/contract/' + legal['id'] + '/record.json' in files
    assert 'finance/purchase-allocations/' + allocation['id'] + '/record.json' in files
    engine.dispose()


def test_contract_uploaded_bytes_not_only_extracted_text_are_exported(client):
    import base64
    raw = '【测试资料】\r\n合同名称：测试原件合同\r\n对方：测试供应商甲\r\n金额：200.00\r\n履约日期：2026-09-20\r\n履约事项：测试设备交付'.encode('utf-8-sig')
    legal = wf.post(client, '/api/legal/documents/intake', dict(key=wf.key(), filename='测试合同.txt', content_base64=base64.b64encode(raw).decode(), synthetic=True))
    legal = wf.post(client, '/api/legal/records/' + legal['id'] + '/confirm', wf.command(legal, title='测试原件合同', party='测试供应商甲', amount='200', due='2026-09-20', obligation='测试设备交付', confirmed=True))
    subject = ob.active(client, basis_kind='contract', basis_id=legal['id'], basis_reference='')
    subject = ob.act(client, subject, 'followup', contact='测试联系人', outcome='测试核对原件')
    cash = confirmed(client); subject = ob.settle(client, subject, cash, '120'); subject = ob.settle(client, subject, cash, '80', 'last')
    manifest, files = unpack(archive(client, closed_workflow(client, ob.close(client, subject), 'obligation')))
    assert files['legal/contract/' + legal['id'] + '/original.txt'] == raw
    assert any(m['role'] == 'contract-original' for m in manifest['files'].values())


def test_source_changes_during_collection_refuse_mixed_package(client, setup, monkeypatch):
    from core.archive_bundle import ArchiveBundle
    subject = closed_expense(client); row = closed_workflow(client, subject)
    store = setup[1].state.cashbook.store; verify = ArchiveBundle.verify
    def change_then_verify(bundle):
        with store.connect() as db:
            source = store.get(subject['id'], db); source['data']['facts']['title'] = '测试归档中被修改'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(source['data']), subject['id']))
        verify(bundle)
    monkeypatch.setattr(ArchiveBundle, 'verify', change_then_verify)
    assert '变化' in archive(client, row, 409).text


def test_bank_original_corruption_and_unrelated_records_not_silently_ignored(client, setup):
    unrelated = closed_expense(client); subject = ob.active(client)
    subject = ob.act(client, subject, 'followup', contact='测试联系人', outcome='测试核对银行')
    batch = bank.imported(client); source = bank.row(client, batch)
    source = bank.change(client, source, 'create-entry', direction='payment', purpose='测试设备款')
    from tests.test_cashbook import CASH, action
    cash = client.get(CASH + '/' + source['data']['draft_entry_id']).json()['entry']; cash = action(client, cash, 'confirm')
    bank.change(client, source, 'match', entry_id=cash['id'], entry_version=cash['version'])
    subject = ob.settle(client, subject, cash, '120'); subject = ob.settle(client, subject, cash, '80', 'last')
    row = closed_workflow(client, ob.close(client, subject), 'obligation'); manifest, files = unpack(archive(client, row))
    assert unrelated['id'] not in str(manifest) and not any(unrelated['id'] in name for name in files)
    store = setup[1].state.cashbook.store
    with store.connect() as db:
        original = store.get(batch['data']['originals'][0], db); original['data']['sha256'] = 'f' * 64
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    archive(client, row, 409)


def test_archive_capacity_duplicate_and_filename_boundaries(monkeypatch):
    import core.archive_bundle as module
    from core.store import Conflict
    bundle = module.ArchiveBundle(); monkeypatch.setattr(module, 'MAX_ARCHIVE_BYTES', 8)
    bundle.add('ok.txt', b'12345678', 'test'); bundle.add('ok.txt', b'12345678', 'test')
    with pytest.raises(Conflict): bundle.add('more.txt', b'1', 'test')
    with pytest.raises(Conflict): bundle.add('ok.txt', b'changed', 'test')
    for name in ['../outside', 'C:/outside', '/outside', 'a\\b', 'a//b']:
        with pytest.raises(Conflict): bundle.add(name, b'', 'test')


@pytest.mark.parametrize('change', ['none', 'missing', 'extra', 'changed', 'duplicate', 'unsafe'])
def test_offline_archive_verifier_detects_changes(client, tmp_path, change):
    from core.archive_verify import verify
    response = archive(client, closed_workflow(client, closed_expense(client)))
    path = tmp_path / 'archive.zip'; path.write_bytes(response.content)
    if change != 'none':
        with ZipFile(BytesIO(response.content)) as original: files = {name: original.read(name) for name in original.namelist()}
        if change == 'missing': files.pop('README.md')
        elif change == 'extra': files['extra.txt'] = b'unexpected'
        elif change == 'changed': files['README.md'] = b'changed'
        elif change == 'unsafe': files['../outside'] = b'unsafe'
        with ZipFile(path, 'w') as package:
            for name, raw in files.items(): package.writestr(name, raw)
            if change == 'duplicate':
                with pytest.warns(UserWarning): package.writestr('README.md', files['README.md'])
        with pytest.raises(ValueError): verify(path)
    else:
        result = verify(path); assert result['result'] == 'PASS' and result['files'] > 8


def test_production_mode_archive_survives_cold_restore_without_changing_evidence(real, tmp_path):
    from tests.test_real_mode import connect
    from deploy.recovery import backup, restore
    c, app, root = real
    subject = wf.post(c, exp.BASE, dict(key=wf.key(), facts=exp.facts(), synthetic=False))
    subject = exp.proof(c, subject); subject = exp.act(c, subject, 'submit', check_fingerprint=exp.detail(c, subject)['fingerprint'])
    subject = exp.approve(c, subject); cash = confirmed(c, amount='100', party='测试本人', synthetic=False)
    subject = exp.close(c, exp.paid(c, subject, cash=cash))
    row = wf.case(c, wf.template(c, wf.BASE, wf.linked(c, 'B-03-LINKED')), wf.BASE, subject_id=subject['id'], synthetic=False)
    for step in row['data']['definition']['steps']: row = wf.complete(c, row, step['key'])
    row = wf.act(c, row, 'close'); before, files_before = unpack(archive(c, row))
    package = tmp_path / 'cold-backup.zip'; backup(root, package); target = tmp_path / 'restored'; restore(package, target)
    again, _ = connect(target); after, files_after = unpack(archive(again, row))
    assert before['mode'] == after['mode'] == 'production'
    assert before['workflow'] == after['workflow'] and before['business'] == after['business']
    assert {n: v for n, v in files_before.items() if n != 'workflow/record.json'} == {n: v for n, v in files_after.items() if n != 'workflow/record.json'}


def test_parallel_archives_and_reminder_scans_do_not_deadlock(client, setup):
    from concurrent.futures import ThreadPoolExecutor
    from core.reminders import Reminders
    row = closed_workflow(client, closed_expense(client))
    def collect(): return unpack(archive(client, row))[0]['workflow']['id']
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(collect), pool.submit(Reminders(setup[1].state.workflows['finance']).scan), pool.submit(collect)]
        results = [f.result(timeout=30) for f in futures]
    assert results[0] == results[2] == row['id']
