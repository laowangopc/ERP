from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from tests.test_legal_resolution import contract, ROOT
from tests.test_resolution_recheck_edges import closed_package


def rehash_package(contents, target):
    manifest = json.loads(contents['manifest.json'])
    manifest['files'] = {name: value for name, value in manifest['files'].items() if name in contents}
    for name, body in contents.items():
        if name != 'manifest.json':
            manifest['files'][name].update(size=len(body), sha256=sha256(body).hexdigest())
    contents['manifest.json'] = json.dumps(manifest).encode('utf-8')
    with ZipFile(target, 'x', ZIP_DEFLATED) as package:
        for name, body in contents.items():
            package.writestr(name, body)


@pytest.mark.parametrize('change', ['waive-inherited-review', 'drop-entire-ledger'])
def test_current_archive_scope_cannot_discard_inherited_review_or_all_ledger(client, tmp_path, change):
    raw, previous, fresh = closed_package(client)
    with ZipFile(BytesIO(raw)) as package:
        contents = {name: package.read(name) for name in package.namelist()}
    if change == 'waive-inherited-review':
        ledger = json.loads(contents['resolutions/ledger.json'])
        rows = {row['id']: row for row in ledger['records']}
        assert rows[previous['id']]['data']['external_review']['required'] is True
        rows[fresh['id']]['data']['external_review'] = dict(required=False, status='not_required', evidence=[])
        contents['resolutions/ledger.json'] = json.dumps(ledger, ensure_ascii=False).encode('utf-8')
    else:
        contract_row = json.loads(contents['contract/record.json'])
        contract_row.pop('resolution_ledger')
        contents['contract/record.json'] = json.dumps(contract_row, ensure_ascii=False).encode('utf-8')
        contents = {name: body for name, body in contents.items() if not name.startswith('resolutions/')}
    target = tmp_path / 'changed-scope.zip'
    rehash_package(contents, target)
    from core.archive_verify import verify
    with pytest.raises(ValueError):
        verify(target)


def test_native_archive_download_refuses_corrupt_inherited_review_without_writes(client, setup):
    _, _, fresh = closed_package(client)
    legal = setup[1].state.domains['legal']
    with legal.store.connect() as db:
        row = legal.store.get(fresh['id'], db)
        data = deepcopy(row['data'])
        data['external_review'] = dict(required=False, status='not_required', evidence=[])
        db.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(data), fresh['id']))
    before = legal.store.export()
    response = client.get(f"{ROOT}/{fresh['data']['contract_id']}/archive-package")
    assert response.status_code == 409, response.text
    assert legal.store.export() == before


def test_closed_resolution_must_match_the_current_non_archive_context(client, setup):
    _, _, fresh = closed_package(client)
    from core.legal_resolution_recheck import resolution_ledger
    from core.store import Conflict
    legal = setup[1].state.domains['legal']
    with legal.store.connect() as db:
        owner = legal.store.get(fresh['data']['contract_id'], db)
        # Archiving changes only the version/status; that real download is valid.
        assert resolution_ledger(legal, owner, db)[1]
        changed = deepcopy(owner)
        changed['version'] += 1
        changed['data']['status'] = 'completed'
        with pytest.raises(Conflict):
            resolution_ledger(legal, changed, db)


def test_resolution_budget_filters_owners_in_sql_before_materializing(client, setup):
    owner = contract(client)
    legal = setup[1].state.domains['legal']
    from core.legal_resolution_recheck import resolution_ledger
    with legal.store.connect() as db:
        class BoundedRead:
            def execute(self, sql, parameters=()):
                if sql.lstrip().startswith('SELECT * FROM records WHERE kind='):
                    assert 'json_extract' in sql and 'LIMIT' in sql, 'Filter and budget must run in SQLite, before JSON materialization'
                    assert owner['id'] in parameters, 'The actual owner lineage must constrain the read'
                return db.execute(sql, parameters)
        contracts, rows = resolution_ledger(legal, owner, BoundedRead())
        assert [row['id'] for row in contracts] == [owner['id']]
        assert rows == []


def test_new_resolution_package_uses_trusted_standalone_scope_verifier(client, tmp_path):
    raw, _, _ = closed_package(client)
    target = tmp_path / 'original.zip'
    target.write_bytes(raw)
    from core import archive_verify
    with ZipFile(BytesIO(raw)) as package:
        assert json.loads(package.read('manifest.json'))['format'] == 'contract-obligations/2'
        assert package.read('verify.py') == Path(archive_verify.__file__).read_bytes()
    result = subprocess.run([sys.executable, '-I', '-B', str(Path(archive_verify.__file__)), str(target)], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['result'] == 'PASS'


def test_legacy_format_without_ledger_is_supported_only_as_historical_scope(client, tmp_path):
    raw, _, _ = closed_package(client)
    with ZipFile(BytesIO(raw)) as package:
        contents = {name: package.read(name) for name in package.namelist() if not name.startswith('resolutions/')}
    row = json.loads(contents['contract/record.json'])
    row.pop('resolution_ledger')
    contents['contract/record.json'] = json.dumps(row, ensure_ascii=False).encode('utf-8')
    manifest = json.loads(contents['manifest.json'])
    manifest['format'] = 'contract-obligations/1'
    contents['manifest.json'] = json.dumps(manifest).encode('utf-8')
    target = tmp_path / 'historical-scope.zip'
    rehash_package(contents, target)
    from core.archive_verify import verify
    result = verify(target)
    assert result['result'] == 'PASS'
    assert 'not a signature, legal opinion, or payment verification' in result['warning']
