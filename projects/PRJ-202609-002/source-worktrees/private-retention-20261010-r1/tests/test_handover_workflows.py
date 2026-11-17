"""Real native month packages/signoffs must prove the unified workflow."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile
import pytest
from tests.test_finance_workflows import BASE, begin, fresh, complete, act, linked
from tests.test_workflows import key, post, command, template, case
from tests.test_purchase_references import receipt_fixture


def native(root):
    engine, identifier, fields, original = receipt_fixture(root)
    from finance_receipts.archive.package import PackageService
    from finance_receipts.archive.handover import HandoverService
    from finance_receipts.ingest.evidence_store import relative_evidence_path
    from finance_receipts.persistence.models import Receipt
    from sqlalchemy.orm import Session
    with Session(engine) as db:
        receipt = db.get(Receipt, identifier)
        canonical = root / 'finance' / relative_evidence_path(receipt.sha256)
        canonical.parent.mkdir(parents=True, exist_ok=True)
        canonical.write_bytes(original.read_bytes())
        receipt.evidence_path = canonical.relative_to(root / 'finance').as_posix()
        db.commit()
    original = canonical
    from finance_receipts.archive.ledger import LedgerService
    LedgerService(engine).assign(identifier, period='2026-09', document_kind=fields.document_kind,
                                 actor='testadmin', correlation_id=key())
    packages = PackageService(engine, root / 'finance')
    # Synthetic fixture publication only; the adapter never obtains this capability.
    package = packages._build_authorized('2026-09', actor='testadmin')
    service = HandoverService(packages)
    row = service.command(None, dict(key=key(), action='create', period='2026-09', recipient='测试代账 · 测试接收人'), 'testadmin')
    row = service.command(row['id'], dict(key=key(), action='upload', version=row['version'], round=0, note='虚构沟通回执'),
                          'testadmin', raw=b'FICTIONAL NAMED HANDOVER RECEIPT', filename='receipt.txt')
    return service, row, package, original


def change(service, row, action, **values):
    body = dict(key=key(), action=action, version=row['version'], round=len(row['rounds']),
                note='虚构实际沟通结果', person='测试接收人', occurred_on='2026-09-14',
                file_ids=[row['files'][0]['id']], **values)
    return service.command(row['id'], body, 'testadmin')


def sent(service, row, package):
    return change(service, row, 'submit', package_id=package.package_id, manifest_sha256=package.manifest_sha256, channel='测试线下交接')


def subject(row): return {'id': 'handover:' + row['id']}


def closed_native(root):
    service, row, package, original = native(root)
    row = sent(service, row, package)
    row = change(service, row, 'receive')
    row = change(service, row, 'accept')
    return service, row, package, original


def close_sop(c, row):
    for step in ('review', 'delivery', 'receive', 'supplements', 'accept'):
        row = complete(c, fresh(c, row), step)
    return act(c, row, 'close')


def test_handover_requires_actual_delivery_receive_and_accept(client, setup):
    service, native_row, package, _ = native(setup[2])
    row = begin(client, subject(native_row), 'B-02-LINKED')
    complete(client, row, 'review', 409)
    native_row = sent(service, native_row, package)
    row = complete(client, fresh(client, row), 'review')
    row = complete(client, row, 'delivery')
    complete(client, row, 'receive', 409)
    native_row = change(service, native_row, 'receive')
    row = complete(client, fresh(client, row), 'receive')
    row = complete(client, row, 'supplements')
    complete(client, row, 'accept', 409)
    native_row = change(service, native_row, 'accept')
    row = complete(client, fresh(client, row), 'accept')
    row = act(client, row, 'close')
    assert row['business_check']['closed_current']
    assert service.detail(native_row['id'])['version'] == native_row['version']
    assert all(s['result']['business']['observational'] for s in row['data']['steps'].values())


def test_handover_return_resubmit_rechecks_latest_round_and_keeps_history(client, setup):
    service, n, package, _ = native(setup[2]); n = sent(service, n, package)
    row = begin(client, subject(n), 'B-02-LINKED')
    row = complete(client, row, 'review'); row = complete(client, row, 'delivery')
    n = change(service, n, 'return'); row = fresh(client, row)
    assert 'delivery' in row['business_check']['stale_steps']
    complete(client, row, 'receive', 409)
    n = change(service, n, 'answer', issue_id=n['issues'][0]['id'])
    n = sent(service, n, package); n = change(service, n, 'receive'); n = change(service, n, 'accept')
    row = act(client, fresh(client, row), 'reopen_step', 'review')
    row = close_sop(client, row)
    assert row['business_check']['closed_current'] and row['data']['steps']['delivery']['history']
    assert len(service.detail(n['id'])['rounds']) == 2


@pytest.mark.parametrize('damage', ['new_receipt', 'original', 'support', 'package'])
def test_closed_handover_source_changes_block_archive_and_reopen_reminders(client, setup, damage):
    service, n, _, original = closed_native(setup[2]); row = close_sop(client, begin(client, subject(n), 'B-02-LINKED'))
    post(client, '/api/reminders/finance/refresh', {})
    if damage == 'new_receipt': receipt_fixture(setup[2])
    elif damage == 'original': original.write_bytes(b'FICTIONAL DAMAGED ORIGINAL')
    else:
        from sqlalchemy.orm import Session
        from finance_receipts.persistence.handover_models import HandoverFile
        fid = n['files'][0]['id'] if damage == 'support' else n['rounds'][-1]['package_file']['id']
        with Session(service.engine) as db:
            db.get(HandoverFile, fid).body = b'FICTIONAL DAMAGED EVIDENCE'; db.commit()
    current = fresh(client, row)
    assert not current['business_check']['closed_current'] and current['business_check']['stale_steps']
    assert client.get(BASE + '/cases/' + row['id'] + '/archive').status_code == 409
    reminders = post(client, '/api/reminders/finance/refresh', {})
    assert any(r['data']['source_type'] == 'workflow' and r['data']['case_id'] == row['id'] and r['data']['status'] == 'open' for r in reminders)
    assert any(r['data']['source_type'] == 'handover' and r['data']['status'] == 'open' for r in reminders)


def test_handover_archive_contains_exact_round_packages_and_signoff_files(client, setup):
    service, n, _, _ = closed_native(setup[2]); row = close_sop(client, begin(client, subject(n), 'B-02-LINKED'))
    response = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        for name, meta in manifest['files'].items():
            assert sha256(archive.read(name)).hexdigest() == meta['sha256']
        for meta in n['files'] + [r['package_file'] for r in n['rounds']]:
            expected = service.file(n['id'], meta['id'])[0]
            assert any(archive.read(name) == expected for name in manifest['files'])
        assert any(m['role'] == 'handover-record' for m in manifest['files'].values())


def test_native_handover_adapter_never_creates_or_writes_finance_database(client, setup):
    from finance_operations.handover_source import HandoverSource
    reader = HandoverSource(setup[2] / 'finance')
    assert reader.subjects() == []
    assert not (setup[2] / 'finance/finance_receipts.sqlite3').exists()
    service, n, _, _ = native(setup[2])
    with reader.open() as native_reader:
        with pytest.raises(Exception, match='readonly|read-only'):
            native_reader.engine.exec_driver_sql("DELETE FROM monthly_handovers")
    assert service.detail(n['id'])['version'] == n['version']


def test_handover_template_wrong_kind_optional_and_skip_are_rejected(client, setup):
    service, n, _, _ = native(setup[2]); spec = linked(client, 'B-02-LINKED')
    wrong = deepcopy(spec); wrong['steps'][0]['optional'] = True
    post(client, BASE + '/templates', dict(key=key(), definition=wrong), 422)
    from tests.test_reimbursements import submitted
    t = template(client, BASE, spec)
    post(client, BASE + '/cases', dict(key=key(), template_id=t['id'], title='虚构错误类型', synthetic=True, subject_id=submitted(client)['id']), 409)
    row = case(client, t, BASE, subject_id=subject(n)['id']); act(client, row, 'skip_step', 'review', 409)


def test_handover_native_followup_read_is_not_acceptance(client, setup):
    service, n, package, _ = native(setup[2]); n = sent(service, n, package)
    records = post(client, '/api/reminders/finance/refresh', {})
    reminder = next(r for r in records if r['data']['source_type'] == 'handover')
    assert reminder['data']['status'] == 'open'
    post(client, '/api/reminders/finance/' + reminder['id'] + '/action?source=handover', command(reminder, action='read'))
    assert service.detail(n['id'])['state'] == 'delivered'
    n = change(service, n, 'receive'); n = change(service, n, 'accept')
    records = post(client, '/api/reminders/finance/refresh', {})
    assert next(r for r in records if r['id'] == reminder['id'])['data']['status'] == 'closed'


def test_handover_changes_during_confirmation_roll_back_workflow(client, setup, monkeypatch):
    service, n, package, _ = closed_native(setup[2])
    row = begin(client, subject(n), 'B-02-LINKED')
    actions = setup[1].state.workflows['finance'].business
    original = actions.execute
    def race(*args):
        result = original(*args)
        change(service, n, 'reopen')
        return result
    with monkeypatch.context() as patch:
        patch.setattr(actions, 'execute', race)
        complete(client, row, 'review', 409)
    assert fresh(client, row)['version'] == row['version']
    assert fresh(client, row)['data']['steps']['review']['status'] == 'pending'


def test_handover_missing_source_does_not_remove_workflow_history(client, setup, monkeypatch):
    service, n, _, _ = closed_native(setup[2]); row = close_sop(client, begin(client, subject(n), 'B-02-LINKED'))
    # Simulate a missing lookup without defeating native foreign-key protection.
    reader = setup[1].state.cashbook.handovers.source
    absent = key()
    monkeypatch.setattr(reader, 'native_id', lambda identifier: absent)
    result = client.get(BASE + '/cases')
    assert result.status_code == 200
    current = next(r for r in result.json() if r['id'] == row['id'])
    assert current['data']['history'] == row['data']['history']
    assert current['business_check']['problems'] and not current['business_check']['closed_current']


def test_handover_restart_and_cold_restore_keep_original_bytes_and_current_signoff(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup, restore
    root = data_root(tmp_path/'source', 'production', initialize=True); c, app = connect(root)
    service, n, _, _ = closed_native(root)
    row = case(c, template(c, BASE, linked(c, 'B-02-LINKED')), BASE, subject_id=subject(n)['id'], synthetic=False)
    row = close_sop(c, row)
    before = c.get(BASE + '/cases/' + row['id'] + '/archive'); assert before.status_code == 200
    path = tmp_path / 'backup.zip'; backup(root, path)
    target = tmp_path / 'restored'; restore(path, target)
    again, _ = connect(target)
    current = fresh(again, row); assert current == row
    after = again.get(BASE + '/cases/' + row['id'] + '/archive'); assert after.status_code == 200
    with ZipFile(BytesIO(before.content)) as left, ZipFile(BytesIO(after.content)) as right:
        for name in left.namelist():
            if name.startswith('handovers/'): assert left.read(name) == right.read(name)


def test_handover_read_api_auth_and_no_write_actions(client, setup):
    _, n, _, _ = native(setup[2]); endpoint = '/api/finance-operations/handovers/' + subject(n)['id']
    assert client.get(endpoint).status_code == 200
    assert client.post(endpoint, json={'action': 'accept'}).status_code == 405
    client.cookies.clear()
    assert client.get(endpoint).status_code == 401


def test_candidate_package_includes_current_native_read_sources_without_frozen_server_rewrite():
    import runpy
    from pathlib import Path
    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/Build-Integration.py'))
    files = dict(module['native_read_sources']())
    prefix = 'projects/PRJ-202608-006/source/finance-receipts/app/src/finance_receipts/'
    for path in ('archive/handover.py', 'archive/package.py', 'ingest/evidence_store.py', 'persistence/handover_models.py', 'workbench/downloads.py'):
        assert prefix + path in files
    assert all(name.startswith(prefix) and name.endswith('.py') for name in files)
