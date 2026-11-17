"""Unsigned review evidence must close independently from signature/fulfillment."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from core.store import encoded
from tests import test_legal_review_sop as review
from tests import test_legal_document_workflows as documents
from tests import test_legal_document_versions as native
from tests.test_flows import TEXT, confirm, intake, completion
from tests.test_workflows import command, post


def closed(client, row=None):
    row = row or native.finalize(client, confirm(client, intake(client)))
    case = review.begin(client, row)
    for step in review.STEPS:
        case = review.act(client, case, step=step)
    return review.act(client, case, 'close'), row


def packet(client, row):
    response = client.get(review.BASE+'/cases/'+row['id']+'/archive')
    assert response.status_code == 200, response.text
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
    return response.content


def trusted(raw):
    from core.legal_review_workflow_verify import verify_bytes
    return verify_bytes(raw)


def test_unsigned_review_archive_has_four_checks_and_complete_native_evidence(client, setup):
    case, row = closed(client)
    before = documents.snapshot(setup)
    raw = packet(client, case)
    assert documents.snapshot(setup) == before
    result = trusted(raw)
    assert result['review_checkpoints'] == 4 and result['contract_id'] == row['id']
    assert result['signature_verified'] is False and result['fulfillment_closed_verified'] is False
    with ZipFile(BytesIO(raw)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['format'] == 'function-legal-review-workflow-archive/1'
        assert manifest['review_current_at_export'] is True
        assert all(manifest[key] is False for key in ('signature_verified','fulfillment_closed_verified',
                                                      'professional_approval_verified','source_authenticity_verified'))
        evidence = archive.read('reviews/'+row['id']+'/materials.zip')
    with ZipFile(BytesIO(evidence)) as archive:
        assert archive.read('contracts/'+row['id']+'/source.txt').decode('utf-8') == row['data']['source']
    assert native.view(client, row)['execution']['current'] is False


def test_open_review_cannot_download_closed_materials(client, setup):
    row = confirm(client, intake(client))
    case = review.begin(client, row)
    before = documents.snapshot(setup)
    response = client.get(review.BASE+'/cases/'+case['id']+'/archive')
    assert response.status_code == 409
    assert documents.snapshot(setup) == before


def test_withdrawal_refuses_new_archive_but_keeps_old_snapshot_checkable(client, setup):
    case, row = closed(client)
    raw = packet(client, case)
    post(client, native.path(row,'/withdraw-final'), completion(row))
    before = documents.snapshot(setup)
    assert client.get(review.BASE+'/cases/'+case['id']+'/archive').status_code == 409
    assert documents.snapshot(setup) == before
    assert trusted(raw)['review_checkpoints'] == 4


def test_rebound_unfinalized_contract_is_retained_as_history_not_current(client):
    first = confirm(client, intake(client))
    case = review.begin(client, first)
    case = review.act(client, case, step='intake')
    current = native.finalize(client, confirm(client, intake(client, TEXT+'\n说明：这是独立的测试文稿乙。')))
    case = post(client, review.BASE+'/cases/'+case['id']+'/binding', command(case,
        subject_id='review:'+current['id'], confirmed=True, reason='本人改选本次实际审查合同，保留前次核对。'))
    for step in review.STEPS:
        case = review.act(client, case, step=step)
    case = review.act(client, case, 'close')
    raw = packet(client, case)
    result = trusted(raw)
    assert result['historical_bindings'] == 1
    with ZipFile(BytesIO(raw)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert {item['id'] for item in manifest['sources']} == {first['id'], current['id']}
        assert next(item for item in manifest['sources'] if item['id']==first['id'])['relationship']=='previous-binding'
        assert 'reviews/'+first['id']+'/materials.zip' in archive.namelist()


@pytest.mark.parametrize('change',['wrong-binding','skip-step','wrong-actor','wrong-snapshot','missing-proof',
                                  'extra-member','signature-claim','professional-claim','wrong-mode'])
def test_recomputed_hashes_do_not_hide_semantic_archive_tampering(client, change):
    case, _ = closed(client)
    raw = packet(client, case)
    def mutate(files, manifest):
        envelope = json.loads(files['workflow/record.json'])
        payload = envelope['payload']; data = payload['case']['data']
        if change=='wrong-binding':data['binding']['id']='00000000-0000-4000-8000-000000000000'
        elif change=='skip-step':data['steps']['opinions']['status']='skipped'
        elif change=='wrong-actor':data['steps']['opinions']['result']['business']['actor']='其他人'
        elif change=='wrong-snapshot':data['steps']['final']['result']['business']['snapshot']['full_document_checked']=False
        elif change=='missing-proof':files['workflow/commands.json']=b'[]'
        elif change=='extra-member':files['unrelated.txt']=b'not selected'
        elif change=='signature-claim':manifest['signature_verified']=True
        elif change=='professional-claim':manifest['professional_approval_verified']=True
        elif change=='wrong-mode':manifest['mode']='production'
        envelope['sha256']=sha256(encoded(payload).encode('utf-8')).hexdigest()
        files['workflow/record.json']=encoded(envelope).encode('utf-8')
    altered = documents.rewrite(raw, mutate)
    with pytest.raises(ValueError):
        trusted(altered)


def test_trusted_isolated_cli_uses_fixed_companions_and_never_zip_programs(client, tmp_path):
    case, _ = closed(client)
    raw = packet(client, case)
    target = tmp_path/'review.zip'; target.write_bytes(raw)
    checker = Path(__file__).parents[1]/'core/legal_review_workflow_verify.py'
    result = subprocess.run([sys.executable,'-I','-S',str(checker),str(target)],capture_output=True,
                            text=True,encoding='utf-8',timeout=30)
    assert result.returncode == 0, result.stdout+'\n'+result.stderr
    assert result.stdout.startswith('PASS:')
    marker = tmp_path/'MUST-NOT-EXIST.txt'
    def change(files,manifest):
        files['Verify-Contract-Review.py']=('from pathlib import Path\nPath('+repr(str(marker))+').write_text("bad")\n').encode('utf-8')
    target.write_bytes(documents.rewrite(raw,change))
    rejected = subprocess.run([sys.executable,'-I','-S',str(checker),str(target)],capture_output=True,
                              text=True,encoding='utf-8',timeout=30)
    assert rejected.returncode == 2 and rejected.stdout.startswith('FAIL:')
    assert not marker.exists()
