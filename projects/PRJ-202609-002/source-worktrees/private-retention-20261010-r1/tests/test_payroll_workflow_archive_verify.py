"""Trusted standalone H10 verification and re-signed hostile archive controls."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

from fastapi.testclient import TestClient
import pytest

from app import create_app
from core.payroll_workflow_archive import standalone_verifier
from core.payroll_workflow_archive_verify import _wf_canonical, _wf_digest, verify
from tests.conftest import PASSWORD
from tests.test_flows import cmd, post
from tests.test_payroll_archive_verify import rewrite as native_rewrite, change as native_change
from tests.test_payroll_preparation import BASE as PAY
from tests.test_payroll_workflow import BASE, ready, definition, do, comparison
from tests.test_workflows import case, template


@pytest.fixture(scope='module')
def workflow_raw(tmp_path_factory):
    root = tmp_path_factory.mktemp('h10-offline-synthetic') / 'run'
    root.mkdir()
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    with TestClient(app, base_url='http://127.0.0.1') as client:
        login = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
        assert login.status_code == 200
        client.headers['x-csrf-token'] = login.json()['csrf']
        row, person = ready(client)
        tpl = template(client, BASE, definition(client))
        for number in (1, 2):
            flow = case(client, tpl, BASE, subject_id='payroll:' + row['id'])
            flow = do(client, flow, 'prepare')
            row = comparison(client, row, person)
            flow = do(client, flow, 'reconcile')
            flow = do(client, flow, 'archive')
            flow = do(client, flow, action='close')
            if number == 1:
                row = client.get(PAY + '/' + row['id']).json()
                row = post(client, PAY + '/' + row['id'] + '/reopen',
                    cmd(row, confirmed=True, note='测试保留旧轮次后另开纠正办理'))
        result = client.get(BASE + '/cases/' + flow['id'] + '/archive')
        assert result.status_code == 200, result.text
        return result.content


def rewrite(raw, change):
    with ZipFile(BytesIO(raw)) as package:
        files = {n: package.read(n) for n in package.namelist()}
    manifest = json.loads(files.pop('manifest.json'))
    envelope = json.loads(files['workflow/record.json'])
    change(manifest, files, envelope)
    envelope['sha256'] = _wf_digest(envelope['payload'])
    files['workflow/record.json'] = _wf_canonical(envelope)
    for name in list(manifest['files']):
        if name not in files:
            del manifest['files'][name]
    for name, content in files.items():
        manifest['files'].setdefault(name, {'role': 'injected'})
        manifest['files'][name].update(size=len(content), sha256=sha256(content).hexdigest())
    stream = BytesIO()
    with ZipFile(stream, 'w', compression=ZIP_DEFLATED) as package:
        for name, content in files.items():
            package.writestr(name, content)
        package.writestr('manifest.json', _wf_canonical(manifest))
    return stream.getvalue()


def cli(tmp_path, raw):
    script, path = tmp_path / 'Trusted-Verify.py', tmp_path / 'materials.zip'
    script.write_bytes(standalone_verifier())
    path.write_bytes(raw)
    before = {p.name: sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    result = subprocess.run([sys.executable, '-I', str(script), str(path)],
        capture_output=True, text=True, timeout=25, check=False, cwd=tmp_path)
    assert {p.name: sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()} == before
    return result


def test_trusted_composed_cli_checks_two_native_cycles_without_dependencies_or_writes(tmp_path, workflow_raw):
    result = cli(tmp_path, workflow_raw)
    assert result.returncode == 0, result.stderr + result.stdout
    checked = json.loads(result.stdout)
    assert checked['result'] == 'PASS' and checked['cycle'] == 2
    assert checked['payment_verified'] is False and checked['professional_approval_verified'] is False


def test_input_archive_verification_program_is_data_never_executed(tmp_path, workflow_raw):
    marker = tmp_path / 'UNAUTHORIZED-CODE-RAN'
    program = ('from pathlib import Path\nPath(' + repr(str(marker)) + ').write_text("BAD")\nraise SystemExit(73)\n').encode()
    changed = rewrite(workflow_raw, lambda _m, files, _e: files.update({'Verify-Archive.py': program}))
    # A self-rewritten hash is not authority. The trusted verifier does not run
    # the input script, and PASS only covers the bounded evidence checks.
    result = cli(tmp_path, changed)
    assert result.returncode == 0, result.stderr + result.stdout
    assert not marker.exists()


@pytest.mark.parametrize('case', ['old-cycle-total', 'missing-original', 'dangerous-name', 'audit-owner'])
def test_nested_native_semantics_are_checked_after_both_manifests_are_rewritten(workflow_raw, case):
    def mutate(_manifest, files, _envelope):
        files['payroll/materials.zip'] = native_rewrite(files['payroll/materials.zip'],
            lambda *args: native_change(case, *args))
    with pytest.raises(ValueError):
        verify(BytesIO(rewrite(workflow_raw, mutate)))


@pytest.mark.parametrize('case', ['payment', 'professional', 'closed-claim', 'duplicate-step',
    'wrong-action', 'wrong-dependency', 'optional', 'missing-owner', 'wrong-actor',
    'wrong-native-version', 'cycle-bool', 'workflow-version-bool', 'source-fingerprint'])
def test_re_signed_outer_claims_and_native_execution_links_cannot_be_forged(workflow_raw, case):
    def mutate(manifest, _files, envelope):
        row = envelope['payload']['case']; data = row['data']
        step = data['definition']['steps'][0]
        state = data['steps']['prepare']
        if case == 'payment': manifest['payment_verified'] = True
        elif case == 'professional': manifest['professional_approval_verified'] = True
        elif case == 'closed-claim': manifest['closed_at_export'] = False
        elif case == 'duplicate-step': data['definition']['steps'].insert(0, deepcopy(step))
        elif case == 'wrong-action': step['action'] = 'record'
        elif case == 'wrong-dependency': data['definition']['steps'][1]['depends_on'] = []
        elif case == 'optional': step['optional'] = True
        elif case == 'missing-owner': state['evidence'] = []
        elif case == 'wrong-actor': state['result']['business']['actor'] = 'unapproved'
        elif case == 'wrong-native-version': state['result']['business']['version'] = True
        elif case == 'cycle-bool': data['binding']['expected_cycle'] = True
        elif case == 'workflow-version-bool':
            row['version'] = manifest['workflow']['version'] = True
        else: state['result']['business']['after_source'] = 'not-a-hash'
    with pytest.raises(ValueError):
        verify(BytesIO(rewrite(workflow_raw, mutate)))


@pytest.mark.parametrize('name', ['../outside.txt', 'C:/outside.txt', '/absolute.txt',
    'nested/../outside.txt', 'unsafe\\name.txt', 'readme.md'])
def test_unsafe_or_casefold_duplicate_outer_names_are_rejected(workflow_raw, name):
    changed = rewrite(workflow_raw, lambda _m, files, _e: files.update({name: b'fictional'}))
    with pytest.raises(ValueError):
        verify(BytesIO(changed))


def test_duplicate_manifest_JSON_fields_are_rejected(workflow_raw):
    stream = BytesIO()
    with ZipFile(BytesIO(workflow_raw)) as original, ZipFile(stream, 'w') as package:
        for name in original.namelist():
            raw = original.read(name)
            if name == 'manifest.json':
                raw = b'{"format":"untrusted",' + raw.lstrip()[1:]
            package.writestr(name, raw)
    with pytest.raises(ValueError):
        verify(BytesIO(stream.getvalue()))


def test_symlink_archive_member_is_rejected_without_extraction(workflow_raw):
    stream = BytesIO()
    with ZipFile(BytesIO(workflow_raw)) as original, ZipFile(stream, 'w') as package:
        for name in original.namelist():
            item = ZipInfo(name)
            item.create_system = 3
            item.external_attr = (0o120777 if name == 'README.md' else 0o100644) << 16
            package.writestr(item, original.read(name))
    with pytest.raises(ValueError):
        verify(BytesIO(stream.getvalue()))
