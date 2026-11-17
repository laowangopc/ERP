"""Native snapshots, legacy schema and packaged imports stay read-only."""
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
from tests.test_handover_workflows import closed_native, change, subject


def test_handover_reader_keeps_one_snapshot_across_native_preview_rollback(setup):
    from finance_operations.handover_source import HandoverSource
    service, row, _, _ = closed_native(setup[2])
    reader = HandoverSource(setup[2] / 'finance')
    with reader.open() as snapshot:
        before = snapshot.detail(row['id'])
        changed = change(service, row, 'reopen')
        # detail() calls preview(), which explicitly rolls back its inner Session.
        assert snapshot.detail(row['id']) == before
    assert reader.source(subject(row)['id'])[0]['version'] == changed['version']
    assert not reader.source(subject(row)['id'])[1]['closed_current']


def test_older_native_schema_listing_does_not_migrate_or_break_finance_subjects(client, setup):
    from tests.test_reimbursements import submitted
    claim = submitted(client)
    path = setup[2] / 'finance/finance_receipts.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE alembic_version(version_num TEXT)')
        db.execute("INSERT INTO alembic_version VALUES('0003_checkpoint_invariants')")
    before = path.read_bytes()
    response = client.get('/api/workflows/finance/subjects')
    assert response.status_code == 200 and any(r['id'] == claim['id'] for r in response.json())
    assert client.get('/api/finance-operations/handovers').json() == []
    assert path.read_bytes() == before


def test_packaged_native_read_sources_import_in_isolated_process(tmp_path):
    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/Build-Integration.py'))
    # These are immutable candidate package inputs, not a second editable source tree.
    for name, raw in module['native_read_sources']():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    source = tmp_path / 'projects/PRJ-202608-006/source/finance-receipts/app/src'
    script = 'import sys;sys.path.insert(0,sys.argv[1]);import finance_receipts.archive.handover as m;from pathlib import Path;assert Path(m.__file__).is_relative_to(Path(sys.argv[1]));print("packaged-native-read-import-ok")'
    result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(source)],
                            capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert result.returncode == 0, result.stderr
    assert 'packaged-native-read-import-ok' in result.stdout


def test_candidate_runtime_source_allowlist_covers_usage_ledger():
    """The model gateway's fail-closed budget dependency must ship with it."""
    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/Build-Integration.py'))
    assert Path('production/model_gateway.py') not in module['CURRENT_TREE_RUNTIME_SOURCES']
    assert Path('production/usage_ledger.py') in module['CURRENT_TREE_RUNTIME_SOURCES']
