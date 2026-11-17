"""Native H-09 original evidence, explicit HR policy comparison and recovery."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from urllib.parse import quote
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.archive_verify import verify
from core.store import Store, encoded
from tests.test_flows import active, cmd, key, post
from tests.test_people_policies import BASE as POLICY, draft, enable
from tests.test_time_requests import BASE, request


def context(client, row):
    response = client.get(BASE + '/' + row['id'] + '/materials')
    assert response.status_code == 200, response.text
    return response.json()


def link(policy, stage='decision', **changes):
    return {'policy_id': policy['id'], 'policy_version': policy['version'], 'clause': 1,
            'stage': stage, **changes}


def bind(client, row, links, status=200):
    return post(client, BASE + '/' + row['id'] + '/policies', cmd(row, links=links,
        reason='虚构资料，已对照阶段及制度原件', confirmed=True), status)


def upload(client, row, raw=b'Fictional request material', name='测试事项原件.txt', status=200):
    response = client.post(BASE + '/' + row['id'] + '/originals', content=raw, headers={
        'content-type': 'application/octet-stream', 'x-command-key': key(),
        'x-record-version': str(row['version']), 'x-file-name': quote(name),
        'x-change-reason': quote('上传独立的虚构办理材料')})
    assert response.status_code == status, response.text
    return response.json()


def assign(client, row, policy, name, original_id, stage='decision', status=200):
    return post(client, BASE + '/' + row['id'] + '/materials', cmd(row,
        policy_id=policy['id'], clause=1, stage=stage, material=name, original_id=original_id,
        reason='虚构原件已逐项人工对照，不核验真实性', confirmed=True), status)


def fill(client, row, policy, stage='decision'):
    row = upload(client, row, raw=('Fictional ' + stage + ' materials').encode())
    ref = row['data']['originals'][-1]
    for name in policy['data']['clauses'][0]['materials']:
        row = assign(client, row, policy, name, ref, stage)
    return row


def decide(client, row, status=200, fingerprint=True):
    body = cmd(row, outcome='approved', reference='虚构线下批准编号', note='虚构审核结果已核对', confirmed=True)
    if fingerprint:
        check = context(client, row)['policy_check']
        if check:
            body['policy_fingerprint'] = check['fingerprint']
    return post(client, BASE + '/' + row['id'] + '/decision', body, status)


def actual(client, row, status=200):
    check = context(client, row)['policy_check']
    return post(client, BASE + '/' + row['id'] + '/actual', cmd(row,
        occurred_on='2026-09-14', reference='虚构实际结果编号', note='虚构结果已人工核对',
        confirmed=True, policy_fingerprint=check['fingerprint'] if check else None), status)


def recheck(client, row, status=200):
    check = context(client, row)['policy_check']
    return post(client, BASE + '/' + row['id'] + '/review', cmd(row,
        policy_fingerprint=check['fingerprint'], note='虚构资料，已重新对照现行依据及原结果', confirmed=True), status)


@pytest.mark.parametrize('category,quantity,unit', [('leave', '1', 'days'),
    ('overtime', '2', 'hours'), ('attendance_correction', '0', 'none')])
def test_native_lifecycle_stage_materials_pinned_sources_and_read_only_checks(client, setup, category, quantity, unit):
    policy = enable(client, draft(client))
    row = request(client, active(client), category=category, quantity=quantity, unit=unit,
                  starts_on='2026-09-12', ends_on='2026-09-12')
    row = bind(client, row, [link(policy), link(policy, 'actual')])
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    check = context(client, row)
    assert len(check['policy_check']['requirements']) == 4
    assert not check['policy_check']['can_decide']
    assert store.export() == before
    decide(client, row, status=409)
    row = fill(client, row, policy)
    assert context(client, row)['policy_check']['can_decide']
    decide(client, row, status=409, fingerprint=False)
    row = decide(client, row)
    assert row['data']['history'][-1]['policy_review']['sources'][0]['citation']['text']
    assert not context(client, row)['policy_check']['stale_stages']
    actual(client, row, status=409)
    row = fill(client, row, policy, 'actual')
    check = context(client, row)['policy_check']
    assert not check['stale_stages']  # Actual materials do not invalidate a decision-stage comparison.
    assert check['can_record_actual']
    row = actual(client, row)
    assert row['data']['status'] == 'recorded'
    assert not context(client, row)['policy_check']['needs_recheck']
    ref = row['data']['originals'][0]
    downloaded = client.get(BASE + '/' + row['id'] + '/originals/' + ref)
    assert downloaded.headers['cache-control'] == 'no-store'
    assert sha256(downloaded.content).hexdigest() == context(client, row)['originals'][0]['sha256']
    exported = client.get(BASE + '/' + row['id'] + '/export').json()
    assert exported['sha256'] == sha256(encoded(exported['payload']).encode()).hexdigest()
    assert len(exported['payload']['originals']) == 2
    assert len(exported['payload']['policy_snapshot']['originals']) == 1
    assert client.get(BASE + '/' + row['id']).json() == row


def test_originals_must_belong_to_this_native_record_and_all_materials_are_explicit(client):
    policy = enable(client, draft(client))
    person = active(client)
    row = bind(client, request(client, person), [link(policy)])
    other = upload(client, request(client, person))
    assign(client, row, policy, '请假申请', other['data']['originals'][0], status=404)
    assign(client, row, policy, '不存在的材料', None, status=404)
    assign(client, row, policy, '请假申请', policy['data']['originals'][0], status=404)
    row = upload(client, row)
    row = assign(client, row, policy, '请假申请', row['data']['originals'][0])
    check = context(client, row)['policy_check']
    assert [item['status'] for item in check['requirements']] == ['provided', 'missing']
    decide(client, row, status=409)


@pytest.mark.parametrize('changes,status', [({'stage': 'automatic'}, 422),
    ({'policy_version': 1}, 409), ({'clause': 20}, 404)])
def test_link_rejects_unknown_stage_stale_policy_or_invented_clause(client, changes, status):
    policy = enable(client, draft(client))
    row = request(client, active(client))
    bind(client, row, [link(policy, **changes)], status)
    assert not client.get(BASE + '/' + row['id']).json()['data']['policy_links']


def test_unreviewed_duplicate_wrong_kind_and_inactive_policy_cannot_be_bound(client):
    policy = draft(client)
    row = request(client, active(client))
    bind(client, row, [link(policy)], 409)
    policy = enable(client, policy)
    bind(client, row, [link(policy), link(policy)], 422)
    bind(client, row, [link(policy, policy_id=row['id'])], 404)
    post(client, POLICY + '/' + policy['id'] + '/retire', cmd(policy, reason='虚构停用', confirmed=True))
    bind(client, row, [link(policy)], 409)


def test_changed_material_requires_review_without_changing_original_approval(client):
    policy = enable(client, draft(client))
    row = decide(client, fill(client, bind(client, request(client, active(client)), [link(policy)]), policy))
    old_approval = deepcopy(next(event for event in row['data']['history'] if event['action'] == 'approved'))
    row = assign(client, row, policy, '请假申请', None)
    assert row['data']['status'] == 'approved'
    actual(client, row, 409)
    recheck(client, row, 409)
    row = assign(client, row, policy, '请假申请', row['data']['originals'][0])
    assert context(client, row)['policy_check']['needs_recheck']
    actual(client, row, 409)
    row = recheck(client, row)
    assert next(event for event in row['data']['history'] if event['action'] == 'approved') == old_approval
    row = actual(client, row)
    assert row['data']['status'] == 'recorded'


@pytest.mark.parametrize('cause', ['replacement', 'retirement', 'expiry'])
def test_source_changes_reopen_followup_without_rewriting_recorded_fact(client, setup, cause):
    policy = enable(client, draft(client, expires_on='2026-09-14' if cause == 'expiry' else None))
    row = actual(client, decide(client, fill(client,
        bind(client, request(client, active(client)), [link(policy)]), policy)))
    prior = deepcopy(row)
    service = setup[1].state.domains['people_admin']
    if cause == 'replacement':
        new = enable(client, draft(client, revision=2))
    elif cause == 'retirement':
        post(client, POLICY + '/' + policy['id'] + '/retire', cmd(policy, reason='虚构停用', confirmed=True))
    else:
        service.policies.today = lambda: date(2026, 9, 15)
    check = context(client, row)['policy_check']
    assert check['needs_recheck'] and not check['can_record_actual']
    assert client.get(BASE + '/' + row['id']).json() == prior
    notices = post(client, '/api/reminders/people/refresh?source=time_request', {})
    notice = next(n for n in notices if n['data']['case_id'] == row['id'] and n['data']['step'] == 'policy_review')
    assert notice['data']['status'] == 'open' and notice['data']['unread']
    read = post(client, '/api/reminders/people/' + notice['id'] + '/action?source=time_request', cmd(notice, action='read'))
    assert read['data']['status'] == 'open'
    recheck(client, row, 409)
    bind(client, row, [], 409)
    if cause == 'replacement':
        row = bind(client, row, [link(new)])
        row = fill(client, row, new)
        row = recheck(client, row)
        assert row['data']['status'] == 'recorded'
        assert next(event for event in row['data']['history'] if event['action'] == 'recorded') == prior['data']['history'][-1]
        notices = post(client, '/api/reminders/people/refresh?source=time_request', {})
        assert next(n for n in notices if n['id'] == notice['id'])['data']['status'] == 'closed'
        assert len(client.get(BASE + '/' + row['id'] + '/export').json()['payload']['policy_snapshot']['policies']) == 2


@pytest.mark.parametrize('damage', ['policy_bytes', 'material_bytes', 'mapping_shape', 'review_shape'])
def test_corruption_fails_closed_and_does_not_erase_existing_result(client, setup, damage):
    policy = enable(client, draft(client))
    row = decide(client, fill(client, bind(client, request(client, active(client)), [link(policy)]), policy))
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        if damage.endswith('_bytes'):
            ref = policy['data']['originals'][0] if damage == 'policy_bytes' else row['data']['originals'][0]
            original = store.get(ref, db)
            original['data']['content_base64'] = 'YnJva2Vu'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), ref))
        else:
            data = deepcopy(row['data'])
            if damage == 'mapping_shape':
                data['policy_links'][0]['material_refs'] = 'invalid'
            else:
                data['policy_reviews'] = 'invalid'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    checked = context(client, row)
    assert checked['record']['data']['status'] == 'approved'
    assert checked['policy_check']['needs_recheck']
    actual(client, checked['record'], 409)
    if damage.endswith('_bytes'):
        assert client.get(BASE + '/' + row['id'] + '/archive-package').status_code == 409


def test_old_current_fingerprint_cannot_confirm_after_policy_change_even_without_record_version_change(client):
    policy = enable(client, draft(client))
    row = fill(client, bind(client, request(client, active(client)), [link(policy)]), policy)
    fingerprint = context(client, row)['policy_check']['fingerprint']
    enable(client, draft(client, revision=2))
    post(client, BASE + '/' + row['id'] + '/decision', cmd(row, outcome='approved',
        reference='虚构审核', note='旧确认不能沿用', confirmed=True, policy_fingerprint=fingerprint), 409)
    assert client.get(BASE + '/' + row['id']).json() == row


def test_final_recheck_rolls_back_all_writes_when_source_changes_in_transaction(client, setup, monkeypatch):
    policy = enable(client, draft(client))
    row = fill(client, bind(client, request(client, active(client)), [link(policy)]), policy)
    fingerprint = context(client, row)['policy_check']['fingerprint']
    service = setup[1].state.domains['people_admin']
    before = service.people.export()
    original_check = service.policies.source_check
    calls = []
    def changed(policy_row, db=None, **kwargs):
        calls.append(policy_row['id'])
        if len(calls) == 2:
            original = service.people.get(policy['data']['originals'][0], db)
            original['data']['content_base64'] = 'YnJva2Vu'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
        return original_check(policy_row, db, **kwargs)
    monkeypatch.setattr(service.policies, 'source_check', changed)
    post(client, BASE + '/' + row['id'] + '/decision', cmd(row, outcome='approved',
        reference='虚构审核', note='源件变化须回滚', confirmed=True, policy_fingerprint=fingerprint), 409)
    assert len(calls) >= 2
    assert service.people.export() == before


def test_removed_draft_binding_preserves_historical_source_in_json_and_verified_zip(client, tmp_path):
    policy = enable(client, draft(client))
    row = fill(client, bind(client, request(client, active(client)), [link(policy)]), policy)
    row = bind(client, row, [])
    assert context(client, row)['policy_check'] is None
    envelope = client.get(BASE + '/' + row['id'] + '/export').json()
    assert not envelope['payload']['policy_snapshot']['links']
    assert len(envelope['payload']['policy_snapshot']['references']) == 1
    response = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
    saved = tmp_path / 'time-request.zip'
    saved.write_bytes(response.content)
    assert verify(saved)['result'] == 'PASS'
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['closed_at_export'] is False and not manifest['professional_approval_verified']
        assert any('/policy-originals/' in name for name in archive.namelist())
        assert any('/originals/' in name for name in archive.namelist())
        assert 'verify.py' in archive.namelist()


@pytest.mark.parametrize('tamper', ['finished_flag', 'professional_claim', 'proof_owner'])
def test_native_verifier_rejects_forged_finish_claim_or_cross_request_material(client, tmp_path, tamper):
    policy = enable(client, draft(client))
    row = fill(client, bind(client, request(client, active(client)), [link(policy)]), policy)
    response = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as source:
        files = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(files['manifest.json'])
    if tamper == 'finished_flag':
        manifest['closed_at_export'] = True
    elif tamper == 'professional_claim':
        manifest['professional_approval_verified'] = True
    else:
        name = 'time-request/' + row['id'] + '/policy-snapshot.json'
        snapshot = json.loads(files[name])
        snapshot['references'][0]['material_refs']['请假申请']['original']['id'] = key()
        files[name] = encoded(snapshot).encode()
        manifest['files'][name].update(size=len(files[name]), sha256=sha256(files[name]).hexdigest())
    files['manifest.json'] = encoded(manifest).encode()
    saved = tmp_path / 'forged-time-request.zip'
    with ZipFile(saved, 'w') as changed:
        for name, raw in files.items():
            changed.writestr(name, raw)
    with pytest.raises(ValueError):
        verify(saved)


def test_command_replay_versions_auth_csrf_and_typed_record_boundaries(client, setup):
    policy = enable(client, draft(client))
    person = active(client)
    row = request(client, person)
    body = cmd(row, links=[link(policy)], reason='虚构制度关联', confirmed=True)
    result = post(client, BASE + '/' + row['id'] + '/policies', body)
    assert post(client, BASE + '/' + row['id'] + '/policies', body) == result
    post(client, BASE + '/' + row['id'] + '/policies', {**body, 'reason': '不同关联'}, 409)
    post(client, BASE + '/' + row['id'] + '/policies', {**body, 'key': key()}, 409)
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    assert outsider.get(BASE + '/' + row['id'] + '/materials').status_code == 401
    assert outsider.get(BASE + '/' + row['id'] + '/archive-package').status_code == 401
    post(outsider, BASE + '/' + row['id'] + '/policies', body, 401)
    assert client.get(BASE + '/' + person['id'] + '/materials').status_code == 404
    assert client.get(BASE + '/' + person['id'] + '/archive-package').status_code == 404
    client.headers.pop('x-csrf-token')
    post(client, BASE + '/' + row['id'] + '/policies', body, 403)


def test_native_original_policy_comparison_and_result_survive_store_restore_and_app_rebuild(client, setup, tmp_path):
    policy = enable(client, draft(client))
    row = actual(client, decide(client, fill(client,
        bind(client, request(client, active(client)), [link(policy)]), policy)))
    context_before = context(client, row)
    source = setup[1].state.domains['people_admin'].people.export()
    restored = Store(tmp_path / 'time-evidence-restore', 'people')
    restored.restore_empty(source)
    assert restored.export() == source and restored.get(row['id']) == row
    ref = row['data']['originals'][0]
    assert restored.get(ref)['data']['content_base64']
    rebuilt = create_app(setup[2], password='unused-existing-identity', today=lambda: date(2026, 9, 14))
    service = rebuilt.state.domains['people_admin'].time_requests
    with service.store.connect() as db:
        assert service.policy_evidence.inspect(service.get(row['id'], db), db) == context_before['policy_check']


def test_unlinked_existing_approval_and_actual_remain_explicit_manual_facts(client):
    row = request(client, active(client))
    assert context(client, row)['policy_check'] is None
    row = actual(client, decide(client, row))
    assert row['data']['status'] == 'recorded'
    assert row['data']['history'][-1]['policy_review'] is None


@pytest.mark.parametrize('damage', ['links_collection', 'material_map', 'review_map', 'material_names'])
def test_malformed_persisted_evidence_refuses_writes_without_http_500_or_history_loss(client, setup, damage):
    policy = enable(client, draft(client))
    row = decide(client, fill(client, bind(client, request(client, active(client)), [link(policy)]), policy))
    changed = deepcopy(row['data'])
    if damage == 'links_collection':
        changed['policy_links'] = 'invalid'
    elif damage == 'material_map':
        changed['policy_links'][0]['material_refs'] = 'invalid'
    elif damage == 'review_map':
        changed['policy_reviews'] = 'invalid'
    else:
        changed['policy_links'][0]['citation']['materials'] = 'invalid'
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(changed), row['id']))
    prior = store.export()
    row = client.get(BASE + '/' + row['id']).json()
    check = context(client, row)['policy_check']
    assert check['needs_recheck'] and not check['can_record_actual']
    bind(client, row, [link(policy)], 409)
    assign(client, row, policy, '请假申请', row['data']['originals'][0], status=409)
    recheck(client, row, 409)
    if damage != 'review_map':
        assert client.get(BASE + '/' + row['id'] + '/archive-package').status_code == 409
    assert store.export() == prior


@pytest.mark.parametrize('archive_format', ['function-finance-workflow-archive/1',
    'function-legal-workflow-archive/1', 'function-admin-workflow-archive/1',
    'contract-obligations/1', 'seal-file/1', 'admin-document/1', 'admin-service-request/1'])
def test_native_snapshot_support_does_not_allow_unfinished_previous_archive_formats(tmp_path, archive_format):
    saved = tmp_path / 'unfinished-previous-format.zip'
    with ZipFile(saved, 'w') as package:
        package.writestr('manifest.json', encoded({'format': archive_format,
            'closed_at_export': False, 'files': {}}).encode())
    with pytest.raises(ValueError, match='Unsupported or unfinished'):
        verify(saved)


def test_production_cold_backup_recovers_originals_policy_versions_recheck_and_followup(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore
    from tests.test_flows import completion, tasks, material_plan
    from tests.test_real_mode import connect

    root = data_root(tmp_path / 'native-real', 'production', initialize=True)
    client, app = connect(root)
    person = post(client, '/api/people/records', {'key': key(), 'code': 'EMP-NATIVE-01',
        'name': '虚构恢复测试员工', 'role': '虚构岗位', 'start': '2026-09-01',
        'probation_end': '2026-10-01', 'synthetic': False})
    person = material_plan(client, person)
    person = tasks(client, person)
    person = post(client, '/api/people/records/' + person['id'] + '/activate', completion(person))
    policy = enable(client, draft(client, code='HR-NATIVE-01', synthetic=False))
    row = request(client, person, code='TIME-NATIVE-01', synthetic=False)
    row = bind(client, row, [link(policy), link(policy, 'actual')])
    row = fill(client, row, policy)
    row = decide(client, row)
    row = actual(client, fill(client, row, policy, 'actual'))
    new = enable(client, draft(client, code='HR-NATIVE-01', revision=2, synthetic=False))
    before = context(client, row)
    assert before['policy_check']['needs_recheck']
    notices = post(client, '/api/reminders/people/refresh?source=time_request', {})
    reminder = next(item for item in notices if item['data']['case_id'] == row['id']
                    and item['data']['step'] == 'policy_review')
    assert reminder['data']['status'] == 'open'
    people_before = app.state.domains['people_admin'].people.export()
    client.close()
    saved = tmp_path / 'native-production-backup.zip'
    backup(root, saved)
    recovered_root = tmp_path / 'native-production-restored'
    restore(saved, recovered_root)
    recovered, rebuilt = connect(recovered_root)
    assert rebuilt.state.domains['people_admin'].people.export() == people_before
    assert context(recovered, row) == before
    recovered_notices = recovered.get('/api/reminders/people?source=time_request').json()
    assert next(item for item in recovered_notices if item['id'] == reminder['id']) == reminder
    for original in before['originals']:
        raw = recovered.get(BASE + '/' + row['id'] + '/originals/' + original['id']).content
        assert sha256(raw).hexdigest() == original['sha256']
    old = deepcopy(row)
    row = bind(recovered, row, [link(new), link(new, 'actual')])
    row = fill(recovered, fill(recovered, row, new), new, 'actual')
    row = recheck(recovered, row)
    for action in ('approved', 'recorded'):
        assert next(item for item in row['data']['history'] if item['action'] == action) == next(
            item for item in old['data']['history'] if item['action'] == action)
    notices = post(recovered, '/api/reminders/people/refresh?source=time_request', {})
    assert next(item for item in notices if item['id'] == reminder['id'])['data']['status'] == 'closed'
    final = recovered.get(BASE + '/' + row['id'] + '/archive-package')
    assert final.status_code == 200
    package = tmp_path / 'native-production-recovered-package.zip'
    package.write_bytes(final.content)
    assert verify(package)['result'] == 'PASS'
    assert len(recovered.get(BASE + '/' + row['id'] + '/export').json()['payload']['policy_snapshot']['policies']) == 2
    assert (recovered_root / 'people' / 'records.sqlite3').is_file()
    assert not (recovered_root / 'people' / 'test.sqlite3').exists()
    recovered.close()
