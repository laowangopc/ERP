"""The shipped smoke journey must honor employee material completion gates."""
import importlib.util
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile


def test_four_domain_smoke_preserves_onboarding_and_departure_materials(client, tmp_path):
    source = Path(__file__).resolve().parents[1] / 'scripts' / 'Smoke-Integration.py'
    spec = importlib.util.spec_from_file_location('package_smoke_materials', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    evidence = tmp_path / 'journey-evidence'
    evidence.mkdir()
    result = module.new_journeys(client, evidence)
    assert result['legal_closed_resolution_rechecked'] is True
    legal_packet = evidence / 'legal-resolution-recheck-archive.zip'
    from core.archive_verify import verify
    assert verify(legal_packet)['result'] == 'PASS'
    with ZipFile(legal_packet) as archive:
        ledger = json.loads(archive.read('resolutions/ledger.json'))
        assert ledger['professional_approval_verified'] is False
        assert ledger['source_authenticity_verified'] is False
        previous = next(row for row in ledger['records'] if row['data']['status'] == 'superseded')
        current = next(row for row in ledger['records'] if row['data']['status'] == 'closed')
        assert len(ledger['records']) == 2
        assert previous['data']['replaced_by']['resolution_id'] == current['id']
        assert current['data']['supersedes']['resolution_id'] == previous['id']
        assert current['data']['contract_version'] == ledger['contracts'][0]['version'] - 1
        assert {item['contract_id'] for item in ledger['originals']} == {current['data']['contract_id']}
        for original in ledger['originals']:
            assert sha256(archive.read(original['path'])).hexdigest() == original['sha256']
    assert result['employee_departed'] is True
    assert result['departure_blocked_until_return'] is True
    assert result['employee_material_gates_and_originals'] is True
    assert result['employee_settlement_scope_and_owned_originals'] is True
    assert result['departure_blocked_until_settlement'] is True
    employee = next(row for row in client.get('/api/people/records').json()
                    if row['data']['code'] == 'TEST-SMOKE-P01')
    assert employee['data']['status'] == 'departed'
    settlement = employee['data']['offboarding_settlement_review']['assessment']
    assert settlement['ready'] and settlement['review_current']
    assert settlement['professional_approval_verified'] is False
    assert settlement['totals'] == {'salary': '0.00', 'compensation': '0.00', 'loan': '0.00'}
    assert len(settlement['items']) == 3
    for item in settlement['items']:
        original = client.get('/api/people/settlements/' + settlement['plan_id'] +
                              '/originals/' + item['original_id'])
        assert original.status_code == 200
        assert sha256(original.content).hexdigest() == item['original']['sha256']
    catalog = employee['data']['material_catalog']
    assert catalog['actor'] == 'admin'
    assert len(catalog['requirements']) == 2
    assert len(employee['data']['originals']) == 2
    base = '/api/people/employment/' + employee['id']
    for key, stage in [('offer', 'onboarding'), ('handover', 'offboarding')]:
        entry = catalog['entries'][key]
        assert entry['decision'] == 'accepted'
        assert entry['original_id'] in employee['data']['originals']
        assert entry['history'][-1]['actor'] == 'admin'
        original = client.get(base + '/originals/' + entry['original_id'])
        assert original.status_code == 200
        assert sha256(original.content).hexdigest() == entry['original_sha256']
        assessment = client.get(base + '/materials', params={'stage': stage})
        assert assessment.status_code == 200
        assert assessment.json()['assessment']['ready'] is True
