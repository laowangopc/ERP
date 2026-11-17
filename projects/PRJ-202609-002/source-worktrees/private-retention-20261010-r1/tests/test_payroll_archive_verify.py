"""Standalone payroll archive verifier with regenerated malicious manifests."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from people_domain.payroll_archive import pack_payload
from people_domain.payroll_archive_verify import canonical, verify
from people_domain import payroll_archive_verify as verifier_module


from datetime import date
from fastapi.testclient import TestClient
from app import create_app
from tests.conftest import PASSWORD
from tests.test_flows import completion, post
from tests.test_payroll_archive import archive
from tests.test_payroll_preparation import BASE, prepared, source_cmd


def closed(client, cycles):
    row, person, _ = prepared(client)
    row = archive(client, row, person)
    if cycles == 2:
        row = post(client, BASE + '/' + row['id'] + '/reopen', completion(row))
        row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
        row = archive(client, row, person)
    response = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert response.status_code == 200, response.text
    return response.content


@pytest.fixture(scope='module')
def valid_raw(tmp_path_factory):
    root = tmp_path_factory.mktemp('verifier-synthetic') / 'run'
    root.mkdir()
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    with TestClient(app, base_url='http://127.0.0.1') as client:
        login = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
        assert login.status_code == 200
        client.headers['x-csrf-token'] = login.json()['csrf']
        return closed(client, 2)


def save(tmp_path, raw, name='prototype.zip'):
    path = tmp_path / name
    path.write_bytes(raw)
    return path


def rewrite(raw, change):
    with ZipFile(BytesIO(raw)) as package:
        files = {entry.filename: package.read(entry.filename) for entry in package.infolist()}
    manifest = json.loads(files.pop('manifest.json'))
    batch_id = manifest['batch_id']
    paths = {key: 'payroll/' + batch_id + '/' + key + '.json' for key in ('record', 'current-check', 'events')}
    values = {key: json.loads(files[path]) for key, path in paths.items()}
    change(manifest, files, values)
    for key, value in values.items():
        files[paths[key]] = canonical(value)
    for name in list(manifest['files']):
        if name not in files:
            del manifest['files'][name]
    for name, raw_file in files.items():
        manifest['files'].setdefault(name, {'role': 'injected'})
        manifest['files'][name].update(size=len(raw_file), sha256=sha256(raw_file).hexdigest())
    output = BytesIO()
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as package:
        for name, content in files.items():
            package.writestr(name, content)
        package.writestr('manifest.json', canonical(manifest))
    return output.getvalue()


@pytest.mark.parametrize('cycles', [1, 2])
def test_generated_native_cycles_are_valid(client, tmp_path, cycles):
    result = verify(save(tmp_path, closed(client, cycles)))
    assert result['result'] == 'PASS' and result['cycles'] == cycles
    assert not result['payment_verified'] and not result['professional_approval_verified']


def test_offline_cli_is_standard_library_only_read_only(tmp_path, valid_raw):
    path = save(tmp_path, valid_raw)
    original_digest = sha256(path.read_bytes()).hexdigest()
    before = set(tmp_path.iterdir())
    command = [sys.executable, '-I', str(Path(verifier_module.__file__)), str(path)]
    response = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
    assert response.returncode == 0, response.stderr + response.stdout
    assert json.loads(response.stdout)['result'] == 'PASS'
    assert set(tmp_path.iterdir()) == before and sha256(path.read_bytes()).hexdigest() == original_digest


def change(case, manifest, files, values):
    row, check = values['record'], values['current-check']
    data = row['data']
    latest = data['cycles'][-1]
    person = next(iter(latest['employees']))
    if case == 'closed-claim':
        manifest['closed_at_export'] = False
    elif case == 'payment-claim':
        manifest['payment_verified'] = True
    elif case == 'professional-claim':
        manifest['professional_approval_verified'] = True
    elif case == 'wrong-format':
        manifest['format'] = 'people-time-request/1'
    elif case == 'wrong-version':
        manifest['version'] += 1
    elif case == 'wrong-period':
        manifest['period'] = '2026-08'
    elif case == 'draft':
        data['status'] = 'draft'
    elif case == 'currency':
        data['currency'] = 'USD'
    elif case == 'current-input-rewritten':
        data['employees'][person]['lines'][0]['amount'] = '200.00'
    elif case == 'old-cycle-total':
        data['cycles'][0]['totals']['gross'] = '200.00'
    elif case == 'negative-old-line':
        data['cycles'][0]['employees'][person]['lines'][0]['amount'] = '-100.00'
    elif case == 'noncanonical-old-line':
        data['cycles'][0]['employees'][person]['lines'][0]['amount'] = '1e2'
    elif case == 'floating-old-line':
        data['cycles'][0]['employees'][person]['lines'][0]['amount'] = 100.00
    elif case == 'old-reconciled-statement-difference':
        data['cycles'][0]['statements'][person]['net'] = '88.00'
    elif case == 'old-reconciled-statement-missing':
        data['cycles'][0]['statements'] = {}
    elif case == 'old-independent-statement-replaced':
        old = data['cycles'][0]
        line = old['employees'][person]['lines'][0]
        old['statements'][person]['original_id'] = line['original_id']
        old['statements'][person]['original'] = deepcopy(line['original'])
    elif case == 'old-pinned-original':
        data['cycles'][0]['employees'][person]['lines'][0]['original']['sha256'] = '0' * 64
    elif case == 'duplicate-original-id':
        data['originals'].append(data['originals'][0])
    elif case == 'original-owner':
        original = next(meta for meta in manifest['files'].values() if meta['role'] == 'source-original')
        original['owner_id'] = '00000000-0000-4000-8000-000000000001'
    elif case == 'original-kind':
        original = next(meta for meta in manifest['files'].values() if meta['role'] == 'source-original')
        original['kind'] = 'time_request_original'
    elif case == 'missing-original':
        original = next(name for name, meta in manifest['files'].items() if meta['role'] == 'source-original')
        del files[original]
    elif case == 'missing-source':
        source = next(name for name, meta in manifest['files'].items() if meta['role'] == 'retained-payroll-source')
        del files[source]
    elif case == 'source-drift-check':
        check['source_stale'] = True
    elif case == 'recheck-check':
        check['needs_recheck'] = True
    elif case == 'difference-check':
        check['differences'] = [{'message': 'unresolved'}]
    elif case == 'check-total':
        check['totals']['net'] = '88.00'
    elif case == 'latest-reopened':
        latest['reopened'] = {'action': 'reopened'}
    elif case == 'latest-not-archived':
        latest['archived'] = None
    elif case == 'audit-owner':
        values['events'][-1]['object_id'] = '00000000-0000-4000-8000-000000000001'
    elif case == 'dangerous-name':
        files['../unexpected.txt'] = b'test'
    elif case == 'unrelated-safe-name':
        files['unrelated-company-file.txt'] = b'test'
    elif case == 'source-version':
        manifest['sources'][0]['version'] += 1
    elif case == 'check-prepared-total':
        check['prepared_totals']['gross'] = '200.00'
    else:
        raise AssertionError(case)


@pytest.mark.parametrize('case', ['closed-claim', 'payment-claim', 'professional-claim', 'wrong-format',
    'wrong-version', 'wrong-period', 'draft', 'currency', 'current-input-rewritten', 'old-cycle-total',
    'negative-old-line', 'noncanonical-old-line', 'floating-old-line', 'old-reconciled-statement-difference',
    'old-reconciled-statement-missing', 'old-independent-statement-replaced', 'old-pinned-original',
    'duplicate-original-id', 'original-owner', 'original-kind', 'missing-original', 'missing-source',
    'source-drift-check', 'recheck-check', 'difference-check', 'check-total', 'latest-reopened',
    'latest-not-archived', 'audit-owner', 'dangerous-name', 'unrelated-safe-name', 'source-version', 'check-prepared-total'])
def test_semantic_corruption_is_rejected_even_with_rewritten_hash_manifest(tmp_path, valid_raw, case):
    changed = rewrite(valid_raw, lambda *args: change(case, *args))
    with pytest.raises(ValueError):
        verify(save(tmp_path, changed))


def test_content_corruption_without_new_hash_is_rejected(tmp_path, valid_raw):
    with ZipFile(BytesIO(valid_raw)) as package:
        files = {entry.filename: package.read(entry.filename) for entry in package.infolist()}
    original = next(name for name in files if '/originals/' in name)
    files[original] = b'bad fictional bytes'
    output = BytesIO()
    with ZipFile(output, 'w') as package:
        for name, content in files.items():
            package.writestr(name, content)
    with pytest.raises(ValueError):
        verify(save(tmp_path, output.getvalue()))



def test_legacy_check_without_derived_total_still_checks_original_cycle_inputs(tmp_path, valid_raw):
    old = rewrite(valid_raw, lambda _manifest, _files, values: values['current-check'].pop('prepared_totals'))
    assert verify(save(tmp_path, old))['result'] == 'PASS'


@pytest.mark.parametrize('name', ['C:/outside.txt', 'unsafe\\\\name.txt', '/absolute.txt', 'nested/../outside.txt'])
def test_unsafe_archive_paths_are_rejected_without_extraction(tmp_path, valid_raw, name):
    changed = rewrite(valid_raw, lambda _manifest, files, _values: files.update({name: b'bad path'}))
    before = set(tmp_path.iterdir())
    path = save(tmp_path, changed)
    with pytest.raises(ValueError):
        verify(path)
    assert set(tmp_path.iterdir()) == before | {path}


def test_duplicate_casefolded_names_are_rejected(tmp_path, valid_raw):
    changed = rewrite(valid_raw, lambda _manifest, files, _values: files.update({'readme.md': b'duplicate name'}))
    with pytest.raises(ValueError):
        verify(save(tmp_path, changed))
