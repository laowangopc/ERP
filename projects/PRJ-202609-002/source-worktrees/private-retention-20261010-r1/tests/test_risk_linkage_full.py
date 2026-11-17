"""Synthetic full consumer chain, integrity rejection and genuine legacy code fixture."""
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from core.legal_document_archive import archive_documents
from core.legal_document_archive_verify import risk_checklist, risk_review_facts, verify_bytes
from core.legal_risk_review import build_review
from tests.test_flows import TEXT, cmd, confirm, intake, post
from tests import test_legal_document_versions as documents
from tests import test_legal_document_workflows as workflows
from tests.test_legal_document_package import download, members
from tests.admin_legal_test_inputs import legacy_documents_source
from tests.test_risk_finalization_closure import candidate_contract, record_decisions

# Parent tests/conftest.py is auto-loaded, including when run in isolation.


def complete_risk(client, row, disposition='rejected', note='虚构本人逐项核对并处理所有线索。'):
    return record_decisions(client, row, disposition, note)[0]


def signed_ready(client):
    row = documents.finalize(client, complete_risk(client, candidate_contract(client)))
    row, original = documents.upload(client, row, '【测试资料】测试双方已签文件、完整正文及日期。')
    row = documents.sign(client, row, original)
    row = post(client, documents.path(row, '/confirm-signed'), documents.signed_body(client, row, [original]))
    return row, original


def test_missing_review_with_candidates_rejects_without_any_business_change(client, setup):
    row = candidate_contract(client)
    assert documents.view(client, row)['proposal']['ready'] is False
    before = workflows.snapshot(setup)
    response = client.post(documents.path(row, '/finalize'), json=documents.final_body(client, row))
    assert response.status_code == 409
    assert workflows.snapshot(setup) == before


@pytest.mark.parametrize('disposition', ['accepted', 'rejected'])
def test_complete_operator_dispositions_are_not_automatic_legal_decisions(client, disposition):
    row = complete_risk(client, candidate_contract(client), disposition)
    saved = documents.finalize(client, row)
    value = documents.view(client, saved)
    assert value['finalization']['current'] and saved['data']['status'] == 'active'
    evidence = value['finalization']['record']['facts']['risk_review']
    assert evidence['method'] == 'human-checklist-reviewed' and evidence['reviewed']['by'] == 'admin'
    assert {item['disposition'] for item in evidence['decisions']} == {disposition}


@pytest.mark.parametrize('source', [TEXT, TEXT + '\n付款：月结。\n争议仲裁。',
    '【测试资料】\n' + '前置文字' * 30 + '付款' + '后置内容' * 30 + '\nPAYMENT\n自动续约\n保密\n个人信息\n责任限制\n知识产权\n验收。'])
def test_shared_stdlib_risk_checklist_exactly_matches_native_current_version(source):
    digest = sha256(source.encode('utf-8')).hexdigest()
    assert risk_checklist(source, digest) == build_review(source, digest)


@pytest.mark.parametrize('mutation', ['source', 'version', 'checks', 'count', 'missing', 'duplicate',
    'unknown', 'deferred', 'status', 'actor', 'timestamp', 'note', 'extra', 'boolean-count'])
def test_malformed_stored_risk_cannot_become_current_facts(client, mutation):
    row = complete_risk(client, candidate_contract(client))
    data = row['data']
    value = deepcopy(data['risk_review'])
    if mutation == 'source': value['source_sha256'] = '0' * 64
    elif mutation == 'version': value['checklist_version'] = 'unsupported/2'
    elif mutation == 'checks': value['checks'][0]['evidence'][0]['quote'] = '虚构错误原文'
    elif mutation == 'count': value['candidate_count'] += 1
    elif mutation == 'missing': value['decisions'].pop()
    elif mutation == 'duplicate': value['decisions'][1] = deepcopy(value['decisions'][0])
    elif mutation == 'unknown': value['decisions'][0]['check_id'] = 'unknown-review'
    elif mutation == 'deferred': value['decisions'][0]['disposition'] = 'deferred'
    elif mutation == 'status': value['status'] = 'pending'
    elif mutation == 'actor': value['reviewed']['by'] = ' '
    elif mutation == 'timestamp': value['reviewed']['at'] = '2026-09-14T12:00:00'
    elif mutation == 'note': value['reviewed']['note'] = ''
    elif mutation == 'extra': value['unknown_override'] = True
    else: value['candidate_count'] = True
    with pytest.raises(ValueError):
        risk_review_facts(data['source'], data['source_sha256'], value, present=True)


@pytest.mark.parametrize('stored', [None, {}, False])
def test_present_but_invalid_zero_hit_review_is_not_treated_as_missing(stored):
    digest = sha256(TEXT.encode('utf-8')).hexdigest()
    with pytest.raises(ValueError): risk_review_facts(TEXT, digest, stored, present=True)


def test_risk_current_document_package_has_same_basis_and_standalone_verifier(client, tmp_path):
    row, _ = signed_ready(client)
    raw = download(client, row)
    files = members(raw)
    record = json.loads(files[f"contracts/{row['id']}/record.json"])
    fact = record['data']['document_versions']['finalization']['facts']['risk_review']
    assert fact == risk_review_facts(record['data']['source'], record['data']['source_sha256'],
        record['data']['risk_review'], present=True)
    assert verify_bytes(raw)['contract_id'] == row['id']
    program = tmp_path / 'trusted-documents.py'
    program.write_bytes(Path(sys.modules['core.legal_document_archive_verify'].__file__).read_bytes())
    material = tmp_path / 'current-documents.zip'
    material.write_bytes(raw)
    actual = subprocess.run([sys.executable, '-I', '-S', '-B', str(program), str(material)],
        capture_output=True, text=True, encoding='utf-8', check=False)
    assert actual.returncode == 0, actual.stdout + actual.stderr
    assert actual.stdout.startswith('PASS:')


@pytest.mark.parametrize('new_disposition', ['deferred', 'accepted'])
def test_signed_review_is_immutable_and_revised_contract_requires_new_checks(client, setup, new_disposition):
    native, original = signed_ready(client)
    case = workflows.closed(client, native)
    old_history = deepcopy(native['data']['document_versions']['history'])
    old_steps = deepcopy(case['data']['steps'])
    old_package = download(client, native)
    old_sop_package = workflows.archive(client, case)
    old_native = deepcopy(native)
    review = client.get(f"/api/legal/records/{native['id']}/risk-review").json()
    before = workflows.snapshot(setup)
    response = client.post(f"/api/legal/records/{native['id']}/risk-review", json=cmd(native,
        confirmed=True, note='虚构已签稿不能原地修改审阅意见。',
        decisions=[{'check_id':item['id'],'disposition':new_disposition,
                    'note':'虚构重新审阅，应当建立新版本。'}
                   for item in review['checks'] if item['status']=='candidate']))
    assert response.status_code == 409 and '新版本' in response.json()['detail']
    assert workflows.snapshot(setup) == before, 'Rejected signed review must not alter any store or audit/command.'
    # The supported path creates another record and does not rebind the old
    # completed SOP or borrow its signing evidence for the replacement.
    native = confirm(client, intake(client, old_native['data']['source']+'\n【测试资料】新版付款核对说明。',
                                    previous_id=old_native['id']))
    native = complete_risk(client, native, new_disposition, '虚构本人在新版本中记录修改后的处理意见。')
    value = documents.view(client, native)
    assert not value['finalization']['current'] and not value['signed']['current']
    assert not value['execution']['current'], 'A replacement must not inherit the old recorded signing fact.'
    assert value['history'] == []
    retained = setup[1].state.domains['legal'].store.get(old_native['id'])
    for field in ('source', 'source_sha256', 'risk_review', 'document_versions', 'execution'):
        assert retained['data'][field] == old_native['data'][field], 'Replacement rewrote signed history: '+field
    assert retained['data']['document_versions']['history'] == old_history
    current = workflows.fresh(client, case)
    assert set(current['business_check']['stale_steps']) == set(workflows.STEPS)
    assert not current['business_check']['closed_current'] and current['data']['steps'] == old_steps
    before = workflows.snapshot(setup)
    assert client.get(documents.path(old_native, '/package')).status_code == 409
    assert client.get(workflows.BASE + '/cases/' + case['id'] + '/archive').status_code == 409
    assert workflows.snapshot(setup) == before
    assert verify_bytes(old_package)['contract_id'] == old_native['id'], 'Old exported material remains valid as its captured snapshot.'
    assert workflows.trusted(old_sop_package)['workflow_id'] == case['id']
    history = archive_documents(setup[1].state.domains['legal'].document_versions, old_native['id'], historical=True)
    assert verify_bytes(history, historical=True)['contract_id'] == old_native['id']
    native = documents.accept_revision(client, native)
    if new_disposition == 'deferred':
        before = workflows.snapshot(setup)
        assert client.post(documents.path(native, '/finalize'), json=documents.final_body(client, native)).status_code == 409
        assert workflows.snapshot(setup) == before
        native = complete_risk(client, native)
    native = documents.finalize(client, native)
    native, revised_original = documents.upload(client, native, '【测试资料】新版合同已签原件，重新逐页核对。')
    native = documents.sign(client, native, revised_original)
    native = post(client, documents.path(native, '/confirm-signed'), documents.signed_body(client, native, [revised_original]))
    current = workflows.case(client, {'id':case['data']['template_id']}, workflows.BASE,
                             subject_id='document:'+native['id'])
    for step in workflows.STEPS: current = workflows.act(client, current, step=step)
    current = workflows.act(client, current, 'close')
    assert current['business_check']['closed_current']
    raw = workflows.archive(client, current)
    assert workflows.trusted(raw)['document_checkpoints'] == 5
    assert current['id'] != case['id']
    assert workflows.fresh(client, case)['data']['steps'] == old_steps, 'Old fixed-source SOP confirmations remain retained.'
    assert setup[1].state.domains['legal'].store.get(old_native['id'])['data']['document_versions']['history'] == old_history


@pytest.mark.parametrize('new_disposition', ['deferred', 'accepted'])
def test_risk_change_before_signed_confirmation_invalidates_final_but_keeps_signing_fact(client, setup, new_disposition):
    native = documents.finalize(client, complete_risk(client, candidate_contract(client)))
    native, original = documents.upload(client, native, '【测试资料】已登记但尚未逐页核对的签署原件。')
    native = documents.sign(client, native, original)
    old_history = deepcopy(documents.view(client, native)['history'])
    signing = deepcopy(native['data']['execution'])
    native = complete_risk(client, native, new_disposition, '虚构在逐页核对签署文件之前重新处理审阅意见。')
    value = documents.view(client, native)
    assert not value['finalization']['current'] and not value['signed']['current']
    assert value['execution']['current'] and native['data']['execution'] == signing
    assert value['history'] == old_history
    if new_disposition == 'deferred':
        before = workflows.snapshot(setup)
        assert client.post(documents.path(native, '/finalize'), json=documents.final_body(client, native)).status_code == 409
        assert workflows.snapshot(setup) == before
        native = complete_risk(client, native)
    native = documents.finalize(client, native)
    native = post(client, documents.path(native, '/confirm-signed'), documents.signed_body(client, native, [original]))
    assert documents.view(client, native)['signed']['current']
    assert native['data']['document_versions']['history'][:len(old_history)] == old_history


def test_actual_legacy_module_finalization_requires_explicit_recheck_and_keeps_readable_history(client, setup):
    source = legacy_documents_source()
    spec = importlib.util.spec_from_file_location('synthetic_trusted_legacy_documents', source)
    legacy_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy_module)
    legacy = legacy_module.LegalDocumentVersions(setup[1].state.domains['legal'], setup[1].state.auth)
    # Dedicated fixture-only local route. It invokes original, unchanged legacy
    # code and existing login dependencies; no source edit, listener or restart.
    setup[1].include_router(legacy.router, prefix='/__synthetic_legacy_fixture')
    row = confirm(client, intake(client))
    fixture_path = '/__synthetic_legacy_fixture' + documents.path(row)
    proposal = client.get(fixture_path).json()['proposal']
    response = client.post(fixture_path + '/finalize', json=cmd(row, confirmed=True,
        full_document_checked=True, source_sha256=proposal['source_sha256'],
        review_fingerprint=proposal['review_fingerprint'], note='虚构旧版本人完整文稿确认。'))
    assert response.status_code == 200, response.text
    row = response.json()
    previous = deepcopy(row['data']['document_versions']['finalization'])
    assert 'risk_review' not in previous['facts']
    observed = documents.view(client, row)
    assert observed['history_valid'] and not observed['finalization']['current']
    raw = archive_documents(setup[1].state.domains['legal'].document_versions, row['id'], historical=True)
    assert verify_bytes(raw, historical=True)['document_operations'] == 1
    with pytest.raises(ValueError): verify_bytes(raw)
    row = documents.finalize(client, row)
    assert documents.view(client, row)['finalization']['current']
    assert row['data']['document_versions']['history'][0] == previous
    assert row['data']['document_versions']['finalization']['facts']['risk_review']['method'] == 'complete-document-check-zero-candidates'
