from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
from zipfile import ZipFile

import pytest

from tests.test_legal_resolution import contract, create, upload, ROOT
from tests.test_legal_workflows import begin, fresh, check, act, closed, BASE
from tests.test_workflows import command, post
from tests.test_flows import intake, confirm, TEXT
from tests.test_resolution_recheck_closure import recheck
from tests.test_resolution_recheck_edges import completed_contract, finish_review, close, archive
from tests.test_legal_resolution_sop import native_and_sop, rehash


def test_current_and_previous_contract_decision_lineage_remains_current_then_historical(client, tmp_path):
    previous_owner, old_ref = upload(client, contract(client, title='旧版本测试合同'), b'old owner original')
    previous = create(client, previous_owner, evidence=[old_ref], requires_external_review=True, responsible_due='2026-09-20')
    owner = confirm(client, intake(client, TEXT + '\n法务SOP真实替代链', previous_id=previous_owner['id']))
    owner, new_ref = upload(client, owner, b'new owner original')
    owner = completed_contract(client, owner)
    response, _ = recheck(client, owner, previous, requires_external_review=False, evidence=[new_ref])
    assert response.status_code == 200, response.text
    current = response.json()
    assert current['data']['external_review']['required'] is True
    current = finish_review(client, owner, current, [new_ref])
    assert close(client, owner, current, [new_ref]).status_code == 200
    response = archive(client, owner)
    assert response.status_code == 200, response.text
    owner = response.json()
    case = closed(client, owner)
    response = client.get(f"{BASE}/cases/{case['id']}/archive")
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as package:
        current_graph = json.loads(package.read(f"contracts/{owner['id']}/resolutions/ledger.json"))
        historical = json.loads(package.read(f"contracts/{previous_owner['id']}/resolutions/ledger.json"))
        assert current_graph['scope'] == 'current-required' and historical['scope'] == 'historical-only'
        assert {row['id'] for row in current_graph['records']} == {previous['id'], current['id']}
        assert {package.read(item['path']) for item in current_graph['originals']} == {b'old owner original', b'new owner original'}
        assert {row['id'] for row in historical['contracts']} == {owner['id'], previous_owner['id']}
    target = tmp_path / 'version-chain.zip'
    target.write_bytes(response.content)
    from core.archive_verify import verify
    assert verify(target)['result'] == 'PASS'


def test_returning_to_same_binding_does_not_demote_its_current_ledger(client, tmp_path):
    owner, case, previous, current, raw = native_and_sop(client)
    other, original = upload(client, contract(client, title='暂时误选的另一个合同'))
    case = act(client, case, 'reopen')
    case = post(client, f"{BASE}/cases/{case['id']}/binding", command(case, subject_id=other['id'], confirmed=True, reason='演示误选后保留历史'))
    case = post(client, f"{BASE}/cases/{case['id']}/binding", command(case, subject_id=owner['id'], confirmed=True, reason='本人重新选择正确合同'))
    for step in ('review', 'plan', 'perform', 'archive'):
        case = check(client, case, step)
    case = act(client, case, 'close')
    response = client.get(f"{BASE}/cases/{case['id']}/archive")
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as package:
        ledger = json.loads(package.read(f"contracts/{owner['id']}/resolutions/ledger.json"))
        assert ledger['scope'] == 'current-required'
    target = tmp_path / 'return-current.zip'
    target.write_bytes(response.content)
    from core.archive_verify import verify
    assert verify(target)['result'] == 'PASS'


def test_original_changed_after_native_close_blocks_sop_download_and_does_not_write(client, setup):
    owner, case, previous, current, raw = native_and_sop(client)
    legal = setup[1].state.domains['legal']
    ref = current['data']['evidence'][0]
    with legal.store.connect() as db:
        original = legal.store.get(ref, db)
        original['data']['content_base64'] = 'broken'
        db.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(original['data']), ref))
    before = legal.store.export()
    assert fresh(client, case)['business_check']['closed_current'] is False
    assert client.get(f"{BASE}/cases/{case['id']}/archive").status_code == 409
    assert legal.store.export() == before


def test_large_decision_is_rejected_before_json_materialization(client, setup, monkeypatch):
    owner, case, previous, current, raw = native_and_sop(client)
    legal = setup[1].state.domains['legal']
    with legal.store.connect() as db:
        row = legal.store.get(current['id'], db)
        data = deepcopy(row['data']); data['synthetic_padding'] = 'x' * 524289
        db.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(data), row['id']))
    original_row = legal.store.row
    def reject_unbounded_materialization(raw):
        if raw and raw['kind'] == 'legal-resolution':
            assert raw['data'] is not None and len(raw['data'].encode('utf-8')) <= 524288
        return original_row(raw)
    monkeypatch.setattr(legal.store, 'row', reject_unbounded_materialization)
    assert fresh(client, case)['business_check']['closed_current'] is False
    assert client.get(f"{BASE}/cases/{case['id']}/archive").status_code == 409


@pytest.mark.parametrize('damage', ['add-unrelated-owner', 'missing-predecessor', 'cycle-owner', 'extra-sidecar'])
def test_outer_scope_rejects_unrelated_or_incomplete_rehashed_graph(client, tmp_path, damage):
    owner, case, previous, current, raw = native_and_sop(client)
    with ZipFile(BytesIO(raw)) as package:
        contents = {name: package.read(name) for name in package.namelist()}
    path = f"contracts/{owner['id']}/resolutions/ledger.json"
    ledger = json.loads(contents[path])
    if damage == 'add-unrelated-owner':
        unrelated = deepcopy(ledger['contracts'][0]); unrelated['id'] = str(uuid4())
        unrelated['data'].pop('previous_id', None); unrelated['data'].pop('replaced_by', None)
        ledger['contracts'].append(unrelated)
    elif damage == 'missing-predecessor':
        ledger['records'] = [row for row in ledger['records'] if row['id'] != previous['id']]
    elif damage == 'cycle-owner':
        ledger['contracts'][0]['data']['previous_id'] = owner['id']
        ledger['contracts'][0]['data']['replaced_by'] = owner['id']
        ledger['contracts'][0]['data']['status'] = 'superseded'
    else:
        contents[f"contracts/{owner['id']}/resolutions/unrelated.txt"] = b'not part of a decision graph'
        manifest = json.loads(contents['manifest.json'])
        manifest['files'][f"contracts/{owner['id']}/resolutions/unrelated.txt"] = dict(role='unrelated', size=0, sha256='0' * 64)
        contents['manifest.json'] = json.dumps(manifest).encode('utf-8')
    contents[path] = json.dumps(ledger, ensure_ascii=False).encode('utf-8')
    target = tmp_path / 'bad-outer.zip'; rehash(contents, target)
    from core.archive_verify import verify
    with pytest.raises(ValueError):
        verify(target)


def test_trusted_stdlib_checker_is_deliverable_without_importing_application(client, tmp_path):
    owner, case, previous, current, raw = native_and_sop(client)
    target = tmp_path / 'deliverable.zip'; target.write_bytes(raw)
    from core.archive_verify import legal_workflow_source
    # Executing the trusted local assembled source, never trusting ZIP code.
    trusted = tmp_path / 'trusted-checker.py'; trusted.write_bytes(legal_workflow_source())
    result = subprocess.run([sys.executable, '-I', '-S', '-B', str(trusted), str(target)], capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 0, result.stderr + result.stdout
    assert json.loads(result.stdout)['result'] == 'PASS'
