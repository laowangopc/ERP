"""Bounded procurement SOP evidence, not an unrestricted company export."""
from hashlib import sha256
from datetime import date
from io import BytesIO
import json
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from tests.test_purchase_linked_workflow import BASE, completed


def archive(client, row, expected=200):
    response = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert response.status_code == expected, response.text if response.status_code != 200 else 'Unexpected archive'
    return response


def test_purchase_flow_export_retains_native_purchase(client):
    native, row = completed(client)
    response = client.get(BASE + '/cases/' + row['id'] + '/export')
    assert response.status_code == 200
    snapshot = response.json()['payload']['business_snapshot']
    assert snapshot and snapshot['kind'] == 'purchase'
    assert snapshot['snapshot']['purchase'] == native


def test_closed_purchase_flow_has_bounded_material_package(client, tmp_path):
    native, row = completed(client)
    response = archive(client, row)
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
    assert int(response.headers['content-length']) == len(response.content)
    from core.purchase_archive_verify import verify
    path = tmp_path / 'fictional-purchase.zip'
    path.write_bytes(response.content)
    proof = verify(path)
    from core.archive_verify import verify as verify_dispatch
    assert verify_dispatch(path) == proof
    assert proof['result'] == 'PASS'
    assert proof['purchase_id'] == native['id'] and proof['workflow_id'] == row['id']
    assert proof['professional_approval_verified'] is False


@pytest.fixture(scope='module')
def archive_fixture(tmp_path_factory):
    """One immutable fictional bundle for offline mutation checks, no live writes."""
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    root = tmp_path_factory.mktemp('purchase-offline-fixture')
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    with TestClient(app, base_url='http://127.0.0.1') as c:
        c.headers['x-csrf-token'] = c.post('/api/login', json={'username': 'admin', 'password': PASSWORD}).json()['csrf']
        native, row = completed(c)
        raw = archive(c, row).content
    with ZipFile(BytesIO(raw)) as z:
        return {name: z.read(name) for name in z.namelist()}


def changed_bundle(source, tmp_path, change):
    """Rehash every changed file: semantic failures must survive a valid manifest."""
    files = source.copy()
    manifest = json.loads(files.pop('manifest.json'))
    change(files, manifest)
    manifest['files'] = {name: {**manifest['files'].get(name, {'role': 'unexpected'}),
        'size': len(raw), 'sha256': sha256(raw).hexdigest()} for name, raw in files.items()}
    path = tmp_path / 'changed-fictional-purchase.zip'
    with ZipFile(path, 'w', compression=ZIP_DEFLATED) as z:
        for name, raw in files.items():
            z.writestr(name, raw)
        z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False).encode('utf-8'))
    return path


def edit_json(files, path, mutate):
    value = json.loads(files[path])
    mutate(value)
    files[path] = json.dumps(value, ensure_ascii=False).encode('utf-8')


@pytest.mark.parametrize('fault', ['cash-missing', 'cash-original-missing', 'purchase-events-missing',
    'cash-amount', 'cash-original-owner', 'unrelated-file', 'extra-intake-source', 'asset-custody',
    'workflow-digest', 'manifest-source-owner', 'professional-claim', 'reconciliation-missing'])
def test_offline_verifier_rejects_rehashed_missing_forged_or_unrelated_materials(archive_fixture, tmp_path, fault):
    def change(files, manifest):
        cash = next(name for name in files if name.startswith('finance/cash_entry/') and name.endswith('/record.json') and '/originals/' not in name)
        purchase = 'admin/purchase/' + manifest['business']['id']
        intake = next(name for name in files if name.startswith(purchase + '/intake/assets/'))
        if fault == 'cash-missing':
            prefix = cash.removesuffix('/record.json') + '/'
            for name in list(files):
                if name.startswith(prefix):
                    del files[name]
        elif fault == 'cash-original-missing':
            del files[next(name for name in files if name.startswith(cash.removesuffix('record.json') + 'originals/') and name.endswith('.txt'))]
        elif fault == 'purchase-events-missing':
            del files[purchase + '/events.json']
        elif fault == 'cash-amount':
            edit_json(files, cash, lambda row: row['data']['facts'].update(amount='250.00'))
        elif fault == 'cash-original-owner':
            name = next(name for name in files if name.startswith('finance/cash_entry/') and '/originals/' in name and name.endswith('/record.json'))
            edit_json(files, name, lambda row: row['data'].update(owner_id=manifest['business']['id']))
        elif fault == 'unrelated-file':
            files['employees/unrelated-private-record.json'] = b'{"fictional":true}'
        elif fault == 'extra-intake-source':
            edit_json(files, intake, lambda row: row['sources'].append({'purchase_id': '00000000-0000-4000-8000-000000000001', 'receipt_id': 'unrelated', 'line_id': 'unrelated'}))
        elif fault == 'asset-custody':
            edit_json(files, intake, lambda row: row.update(custodian='fictional unrelated employee'))
        elif fault == 'workflow-digest':
            edit_json(files, 'workflow/record.json', lambda row: row.update(sha256='0' * 64))
        elif fault == 'manifest-source-owner':
            manifest['sources'].append({'kind': 'purchase', 'domain': 'admin', 'id': '00000000-0000-4000-8000-000000000001', 'version': 1, 'relationship': 'current-binding'})
        elif fault == 'professional-claim':
            manifest['professional_approval_verified'] = True
        else:
            prefix = 'finance/purchase_reconciliation/'
            for name in list(files):
                if name.startswith(prefix):
                    del files[name]
    from core.purchase_archive_verify import verify
    with pytest.raises(ValueError):
        verify(changed_bundle(archive_fixture, tmp_path, change))


@pytest.mark.parametrize('variant', ['supplier-return', 'receipt-reentry', 'consumable', 'stock-return', 'stock-correction', 'service', 'native-references'])
def test_purchase_package_keeps_direct_histories_and_category_sources(client, setup, tmp_path, variant):
    from tests.test_purchase_workflow_history import returned, reentered, referenced
    from tests.test_purchase_linked_workflow import consumable
    from tests.test_purchases import ordered, receive, operation
    from tests.test_cashbook import confirmed, allocate, settle
    from tests.test_purchase_amendments import refresh
    if variant == 'supplier-return':
        native = returned(client)
    elif variant == 'receipt-reentry':
        native = reentered(client)[0]
    elif variant == 'consumable':
        native = consumable(client)[0]
    elif variant == 'native-references':
        native = referenced(client, setup[2])[0]
    elif variant in {'stock-return', 'stock-correction'}:
        from tests.test_stock import item, proof
        from tests.test_purchase_amendments import reverse
        stock = proof(client, item(client))
        native = receive(client, ordered(client, category='consumable'), '2', assets=[], stock_id=stock['id'], stock_version=stock['version'])
        native = reverse(client, native, 'return' if variant == 'stock-return' else 'correct-receipt')
        native = operation(client, native, 'waive', approval_reference='TEST-BOUNDED-STOCK-CANCEL', lines=[{'line_id': 'computer', 'quantity': '1'}])
        native = operation(client, native, 'finish')
        allocate(client, confirmed(client, amount='100'), native, '100')
        settle(client, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
        native = operation(client, refresh(client, native), 'archive')
    else:
        native = operation(client, receive(client, ordered(client, category='service'), '2', assets=[]), 'finish')
        allocate(client, confirmed(client), native)
        settle(client, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
        native = operation(client, refresh(client, native), 'archive')
    _, row = completed(client, native)
    response = archive(client, row)
    path = tmp_path / 'history-fictional-purchase.zip'
    path.write_bytes(response.content)
    from core.purchase_archive_verify import verify
    assert verify(path)['result'] == 'PASS'
    with ZipFile(path) as z:
        manifest = json.loads(z.read('manifest.json'))
        assert manifest['scope'] == 'linked-procurement-and-direct-source-evidence'
        assert not manifest['professional_approval_verified']
        if variant == 'native-references':
            assert any(name.startswith('receipts/') for name in z.namelist())
            assert any(name.startswith('legal/contract/') for name in z.namelist())
        if variant == 'receipt-reentry':
            assert any('/purchase_amendment/' in name for name in z.namelist())
            assert len(manifest['files']) > 20


def test_download_is_readonly_and_never_includes_unrelated_company_records(client, setup, tmp_path):
    from tests.test_cashbook import confirmed, allocate
    from tests.test_purchase_linked_workflow import business_exports, consumable
    from tests.test_stock import act, lot
    from tests.test_purchase_amendments import archived
    unrelated, cash = archived(client)
    native, stock = consumable(client)
    act(client, stock, 'issue', lot_id=lot(stock), quantity='1', reference='TEST-AFTER-INTAKE', recipient='虚构办公室人员')
    _, row = completed(client, native)
    before = business_exports(setup[1])
    raw = archive(client, row).content
    assert business_exports(setup[1]) == before
    path = tmp_path / 'bounded-only.zip'; path.write_bytes(raw)
    from core.purchase_archive_verify import verify
    assert verify(path)['result'] == 'PASS'
    with ZipFile(path) as z:
        assert not any(unrelated['id'] in name or cash['id'] in name for name in z.namelist())
        assert not any(name.startswith('employees/') for name in z.namelist())
        projection = json.loads(z.read(next(name for name in z.namelist() if '/intake/stock/' in name)))
        assert all(event['action'] != 'issue' for event in projection['history'])
        assert all('remaining' not in value for value in projection['lots'])


def test_rebinding_retains_previous_procurement_without_reusing_its_approval(client, tmp_path):
    from tests.test_purchase_linked_workflow import case_action, STEPS, observe
    from tests.test_purchase_amendments import archived
    from tests.test_flows import post, cmd
    previous, row = completed(client)
    current, _ = archived(client)
    row = case_action(client, row, 'reopen')
    row = post(client, BASE + '/cases/' + row['id'] + '/binding', cmd(row,
        subject_id=current['id'], reason='虚构改选采购，旧办理历史须保留', confirmed=True))
    assert all(step['status'] == 'pending' for step in row['data']['steps'].values())
    archive(client, row, 409)
    for step in STEPS:
        row = observe(client, row, step)
    row = case_action(client, row, 'close')
    raw = archive(client, row).content
    with ZipFile(BytesIO(raw)) as z:
        source = {name: z.read(name) for name in z.namelist()}
        manifest = json.loads(source['manifest.json'])
        assert {s['id'] for s in manifest['sources'] if s['kind'] == 'purchase'} == {previous['id'], current['id']}
        assert next(s for s in manifest['sources'] if s['id'] == previous['id'])['relationship'] == 'previous-binding-currently-retained-not-approval'
    from core.purchase_archive_verify import verify
    path = tmp_path / 'rebound.zip'; path.write_bytes(raw)
    assert verify(path)['result'] == 'PASS'
    def delete_previous(files, manifest):
        prefix = 'admin/purchase/' + previous['id'] + '/'
        for name in list(files):
            if name.startswith(prefix):
                del files[name]
    with pytest.raises(ValueError):
        verify(changed_bundle(source, tmp_path, delete_previous))


def test_active_cancelled_or_stale_closed_workflow_cannot_download(client):
    from tests.test_purchase_linked_workflow import case, case_action, reload, observe, STEPS
    from tests.test_purchase_amendments import archived, reopen
    native, _ = archived(client)
    row = case(client, native)
    archive(client, row, 409)
    row = case_action(client, row, 'cancel')
    archive(client, row, 409)
    row = case(client, native, tpl=client.get(BASE + '/templates').json()[0])
    for step in STEPS:
        row = observe(client, row, step)
    row = case_action(client, row, 'close')
    reopen(client, native)
    assert not reload(client, row)['business_check']['closed_current']
    archive(client, row, 409)


def test_archive_auth_and_final_source_guard(client, setup, monkeypatch):
    from core.archive_bundle import ArchiveBundle
    from tests.test_meeting_evidence import mutate
    from fastapi.testclient import TestClient
    native, row = completed(client)
    with TestClient(setup[1], base_url='http://127.0.0.1') as stranger:
        assert stranger.get(BASE + '/cases/' + row['id'] + '/archive').status_code == 401
    original = ArchiveBundle.finish
    def changed_during_collection(self, **meta):
        mutate(setup[1].state.domains['people_admin'].admin, native['data']['originals'][0],
            lambda data: data.update(sha256='0' * 64))
        return original(self, **meta)
    monkeypatch.setattr(ArchiveBundle, 'finish', changed_during_collection)
    archive(client, row, 409)


def test_cold_restore_keeps_workflow_money_and_direct_originals(client, setup, tmp_path):
    from app import create_app
    from deploy.recovery import backup, restore
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    from tests.test_purchase_workflow_history import reentered
    from tests.test_purchase_linked_workflow import reload, case_action
    native, asset = reentered(client)
    _, row = completed(client, native)
    before = archive(client, row)
    target = tmp_path / 'new-empty-restored'; bundle = tmp_path / 'whole-backup.zip'
    backup(setup[2], bundle); restore(bundle, target)
    app = create_app(target, password=PASSWORD, today=lambda: date(2026, 9, 14))
    with TestClient(app, base_url='http://127.0.0.1') as c:
        c.headers['x-csrf-token'] = c.post('/api/login', json={'username': 'admin', 'password': PASSWORD}).json()['csrf']
        restored = reload(c, row)
        assert restored['data'] == row['data'] and restored['business_check']['closed_current']
        raw = archive(c, restored).content
        path = tmp_path / 'restored-purchase.zip'; path.write_bytes(raw)
        from core.purchase_archive_verify import verify
        assert verify(path)['result'] == 'PASS'
        with ZipFile(BytesIO(before.content)) as a, ZipFile(BytesIO(raw)) as b:
            names = [name for name in a.namelist() if '/originals/' in name or '/intake/' in name]
            assert names and all(a.read(name) == b.read(name) for name in names)
        case_action(c, restored, 'reopen')


def test_bank_direct_origin_keeps_raw_csv_without_unrelated_cash(client, tmp_path):
    from tests.test_bank_import import imported, row as bank_row, change, CSV
    from tests.test_cashbook import CASH, action, allocate, settle, received
    from tests.test_purchase_amendments import refresh
    from tests.test_purchases import operation
    native = received(client)
    batch = imported(client, CSV + '2026-09-14,BANK-OTHER,测试无关公司,支出,12.00,虚构其他采购\n')
    source = change(client, bank_row(client, batch), 'create-entry', direction='payment', purpose='虚构采购付款')
    cash = client.get(CASH + '/' + source['data']['draft_entry_id']).json()['entry']
    cash = action(client, cash, 'confirm'); allocate(client, cash, native)
    settle(client, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
    native = operation(client, refresh(client, native), 'archive')
    _, row = completed(client, native)
    raw = archive(client, row).content
    path = tmp_path / 'bank-source.zip'; path.write_bytes(raw)
    from core.purchase_archive_verify import verify
    assert verify(path)['result'] == 'PASS'
    with ZipFile(path) as z:
        bank_sources = [name for name in z.namelist() if name.startswith('finance/bank_import/') and name.endswith('.csv')]
        assert len(bank_sources) == 1 and b'BANK-OTHER' in z.read(bank_sources[0])
        assert len([name for name in z.namelist() if name.startswith('finance/bank_row/') and name.endswith('/record.json')]) == 1


def test_trusted_source_checker_runs_without_framework_or_extraction(archive_fixture, tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    path = changed_bundle(archive_fixture, tmp_path, lambda files, manifest: None)
    source = Path(__file__).resolve().parents[1] / 'core' / 'purchase_archive_verify.py'
    before = set(tmp_path.iterdir())
    result = subprocess.run([sys.executable, '-B', '-I', str(source), str(path)],
        cwd=tmp_path, capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['result'] == 'PASS' and set(tmp_path.iterdir()) == before
    changed_bundle(archive_fixture, tmp_path, lambda files, manifest: manifest.update(professional_approval_verified=True))
    result = subprocess.run([sys.executable, '-B', '-I', str(source), str(path)],
        cwd=tmp_path, capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 2 and json.loads(result.stdout)['result'] == 'FAIL'


def test_agreement_change_originals_are_retained_but_unrelated_contract_uploads_are_not(client, setup, tmp_path):
    from tests.test_purchase_references import receipt_fixture, contract, link, options
    from tests.test_legal_milestones import item, upload
    from tests.test_flows import post, cmd
    from tests.test_cashbook import received, confirmed, allocate, settle
    from tests.test_purchase_amendments import refresh
    from tests.test_purchases import operation
    engine, identifier, fields, invoice = receipt_fixture(setup[2])
    agreement = contract(client)
    agreement = post(client, '/api/legal/records/' + agreement['id'] + '/plan', cmd(agreement,
        confirmed=True, reason='虚构合同约定核对', items=[item()]))
    agreement, original_id = upload(client, agreement)
    agreement = post(client, '/api/legal/records/' + agreement['id'] + '/obligations/' + agreement['data']['obligations'][0]['id'] + '/amend',
        cmd(agreement, item=item(due='2026-10-01'), reason='虚构有原件支持的约定变更', confirmed=True, evidence=[original_id]))
    agreement, unrelated_id = upload(client, agreement)
    native = received(client)
    native = link(client, native, options(client, native, 'contract')['items'][0])
    native = link(client, native, options(client, native, 'receipt')['items'][0])
    allocate(client, confirmed(client), native); settle(client, native)
    native = operation(client, refresh(client, native), 'archive')
    _, row = completed(client, native)
    raw = archive(client, row).content
    path = tmp_path / 'agreement-proof.zip'; path.write_bytes(raw)
    from core.purchase_archive_verify import verify
    assert verify(path)['result'] == 'PASS'
    with ZipFile(path) as z:
        files = {name: z.read(name) for name in z.namelist()}
        assert any(original_id in name for name in files) and not any(unrelated_id in name for name in files)
    def drop_change_proof(files, manifest):
        for name in list(files):
            if original_id in name:
                del files[name]
    with pytest.raises(ValueError):
        verify(changed_bundle(files, tmp_path, drop_change_proof))
    engine.dispose()
