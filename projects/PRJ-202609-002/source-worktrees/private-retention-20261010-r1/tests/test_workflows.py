"""SOP execution contracts: no production data and no external business actions."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
import json
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.archive_verify import verify as verify_archive
from core.store import Store, encoded
from core.workflows import Workflows
from core.workflow_models import Definition
PASSWORD = 'Synthetic-Test-2026!'


BASE = '/api/workflows/admin'


def key():
    return str(uuid4())


def definition():
    return {'code': 'TEST-01', 'name': '测试采购办理', 'purpose': '测试缺件与变更后的重新确认',
            'materials': [{'key': 'amount', 'label': '采购金额', 'kind': 'money'},
                          {'key': 'arrival', 'label': '到货日期', 'kind': 'date'},
                          {'key': 'optional_note', 'label': '选办说明', 'required': False}],
            'steps': [{'key': 'review', 'title': '核对申请', 'instructions': '核对用途和金额', 'materials': ['amount']},
                      {'key': 'approve', 'title': '确认采购', 'instructions': '本人决定是否继续', 'depends_on': ['review']},
                      {'key': 'receive', 'title': '登记验收', 'instructions': '记录实际到货结果', 'depends_on': ['approve'], 'materials': ['arrival']},
                      {'key': 'extra', 'title': '补充说明', 'instructions': '不适用时说明原因', 'optional': True,
                       'depends_on': ['receive'], 'materials': ['optional_note']}]}


def post(c, path, body, status=200):
    response = c.post(path, json=body)
    assert response.status_code == status, (path, response.status_code, response.text)
    return response.json()


def command(row, **fields):
    return {'version': row['version'], 'key': key(), **fields}


def template(c, base=BASE, spec=None, publish=True, previous=None):
    row = post(c, base + '/templates', {'key': key(), 'definition': spec or definition(), 'previous_id': previous})
    if publish:
        row = post(c, base + f'/templates/{row["id"]}/action', command(row, action='publish', confirmed=True, note='已核对测试办理规则'))
    return row


def case(c, t, base=BASE, **values):
    return post(c, base + '/cases', {'key': key(), 'template_id': t['id'], 'title': '测试设备采购',
                                   'synthetic': True, **values})


def action(c, row, name, base=BASE, status=200, **fields):
    return post(c, base + f'/cases/{row["id"]}/action', command(row, action=name, confirmed=True, note='测试人员核实办理结果', **fields), status)


def complete(c, row, step, base=BASE, status=200):
    return action(c, row, 'complete_step', base, status, step=step, evidence=[{'description': '已线下核对测试材料，仅用于测试'}])


def test_sop_materials_dependencies_close_and_export(client):
    t = template(client)
    row = case(client, t)
    assert row['missing_materials'] and not row['ready_steps']
    complete(client, row, 'review', status=409)
    row = post(client, BASE + f'/cases/{row["id"]}/materials', command(row, confirmed=True, reason='补齐资料', materials={'amount': '200', 'arrival': '2026-09-14'}))
    assert row['data']['materials']['amount'] == '200.00'
    complete(client, row, 'approve', status=409)
    action(client, row, 'complete_step', step='review', status=409)
    action(client, row, 'skip_step', step='review', status=409)
    for step in ('review', 'approve', 'receive'):
        row = complete(client, row, step)
    action(client, row, 'close', status=409)
    row = action(client, row, 'skip_step', step='extra')
    row = action(client, row, 'close')
    assert row['data']['status'] == 'completed'
    assert row['data']['closed_by'] == 'admin'
    assert row['data']['external_action_performed'] is False
    assert client.get(BASE + '/tasks').json() == []
    bundle = client.get(BASE + f'/cases/{row["id"]}/export').json()
    assert bundle['payload']['case'] == row
    assert bundle['sha256'] == sha256(encoded(bundle['payload']).encode()).hexdigest()
    assert len(bundle['payload']['events']) == row['version']
    action(client, row, 'complete_step', step='review', status=409)


def test_closeout_summary_is_read_only_and_explains_archive_gate(client, tmp_path):
    t = template(client)
    row = case(client, t)
    before = client.get(BASE + f'/cases/{row["id"]}').json()['data']
    summary = client.get(BASE + f'/cases/{row["id"]}/closeout').json()
    assert summary['available'] is True
    assert summary['mode'] == 'deterministic-read-only'
    assert summary['mutated'] is False
    assert summary['requires_human_confirmation'] is True
    assert summary['case_status'] == 'active'
    assert summary['archive_ready'] is False
    assert '仍有步骤待办理' in summary['blockers']
    assert summary['missing_materials']
    assert client.get(BASE + f'/cases/{row["id"]}/archive').status_code == 409
    assert client.get(BASE + f'/cases/{row["id"]}').json()['data'] == before

    row = post(client, BASE + f'/cases/{row["id"]}/materials', command(row,
        confirmed=True, reason='补齐结案前测试材料',
        materials={'amount': '200', 'arrival': '2026-09-14'}))
    for step in ('review', 'approve', 'receive'):
        row = complete(client, row, step)
    row = action(client, row, 'skip_step', step='extra')
    row = action(client, row, 'close')
    summary = client.get(BASE + f'/cases/{row["id"]}/closeout').json()
    assert summary['case_status'] == 'completed'
    assert summary['blockers'] == []
    assert summary['archive_supported'] is True
    assert summary['archive_ready'] is True
    response = client.get(BASE + f'/cases/{row["id"]}/archive')
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('application/zip')
    package = tmp_path / 'generic-workflow.zip'
    package.write_bytes(response.content)
    result = verify_archive(package)
    assert result['result'] == 'PASS'
    assert result['workflow_id'] == row['id']


def test_generic_workflow_archive_retains_direct_original(client, tmp_path):
    spec = definition()
    spec['materials'].append({'key': 'proof', 'label': '测试原件', 'kind': 'file'})
    spec['steps'][0]['materials'].append('proof')
    t = template(client, spec=spec)
    row = case(client, t)
    row = post(client, BASE + f'/cases/{row["id"]}/materials', command(row,
        confirmed=True, reason='补齐结案测试材料',
        materials={'amount': '200', 'arrival': '2026-09-14'}))
    upload = client.post(BASE + f'/cases/{row["id"]}/attachments/proof',
        content='synthetic workflow original'.encode('utf-8'), headers={
            'content-type': 'application/octet-stream',
            'x-command-key': key(), 'x-record-version': str(row['version']),
            'x-file-name': 'workflow-proof.txt', 'x-change-reason': 'archive-original-test'})
    assert upload.status_code == 200, upload.text
    row = upload.json()
    attachment_id = row['data']['materials']['proof']
    for step in ('review', 'approve', 'receive'):
        row = complete(client, row, step)
    row = action(client, row, 'skip_step', step='extra')
    row = action(client, row, 'close')
    response = client.get(BASE + f'/cases/{row["id"]}/archive')
    assert response.status_code == 200
    package = tmp_path / 'generic-workflow-original.zip'
    package.write_bytes(response.content)
    result = verify_archive(package)
    assert result['result'] == 'PASS'
    with ZipFile(package) as archive:
        manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
        original = next(name for name in archive.namelist() if name.startswith('workflow/originals/'))
        assert original.endswith('.txt')
        assert manifest['files'][original]['attachment_id'] == attachment_id


def test_material_changes_invalidate_approvals_and_descendants(client):
    row = case(client, template(client), materials={'amount': '200', 'arrival': '2026-09-14'})
    for step in ('review', 'approve', 'receive'):
        row = complete(client, row, step)
    row = post(client, BASE + f'/cases/{row["id"]}/materials', command(row, confirmed=True, reason='金额需要重新核对', materials={'amount': '300'}))
    assert all(row['data']['steps'][s]['status'] == 'pending' for s in ('review', 'approve', 'receive'))
    assert row['data']['steps']['approve']['history'][0]['result']['actor'] == 'admin'
    assert row['data']['steps']['review']['history'][0]['evidence']
    action(client, row, 'close', status=409)
    row = complete(client, row, 'review')
    row = complete(client, row, 'approve')
    row = action(client, row, 'reopen_step', step='review')
    assert row['data']['steps']['approve']['status'] == 'pending'


def test_templates_draft_revision_pin_and_retirement(client):
    first = template(client, publish=False)
    post(client, BASE + '/cases', {'key': key(), 'template_id': first['id'], 'title': '测试事项', 'synthetic': True}, 409)
    spec = definition()
    spec['name'] = '核对后的测试采购'
    first = post(client, BASE + f'/templates/{first["id"]}/edit', command(first, definition=spec))
    first = post(client, BASE + f'/templates/{first["id"]}/action', command(first, action='publish', confirmed=True, note='已核对内容'))
    row = case(client, first)
    post(client, BASE + f'/templates/{first["id"]}/edit', command(first, definition=definition()), 409)
    second = template(client, spec=spec, publish=False, previous=first['id'])
    post(client, BASE + '/templates', {'key': key(), 'definition': spec, 'previous_id': first['id']}, 409)
    spec['purpose'] = '新版本的测试办理说明'
    second = post(client, BASE + f'/templates/{second["id"]}/edit', command(second, definition=spec))
    second = post(client, BASE + f'/templates/{second["id"]}/action', command(second, action='publish', confirmed=True, note='已核对新版'))
    assert second['data']['revision'] == 2
    assert client.get(BASE + f'/templates/{first["id"]}').json()['data']['status'] == 'retired'
    saved = client.get(BASE + f'/cases/{row["id"]}').json()
    assert saved['data']['definition']['purpose'] != spec['purpose']
    assert saved['data']['template_revision'] == 1
    post(client, BASE + '/cases', {'key': key(), 'template_id': first['id'], 'title': '旧版不再启动', 'synthetic': True}, 409)


def test_restart_replay_and_conflicting_versions(client, setup):
    row = case(client, template(client))
    body = command(row, action='pause', confirmed=True, note='等待补充材料')
    paused = post(client, BASE + f'/cases/{row["id"]}/action', body)
    assert post(client, BASE + f'/cases/{row["id"]}/action', body) == paused
    action(client, row, 'cancel', status=409)
    _, _, root = setup
    again = create_app(root, password=PASSWORD)
    c = TestClient(again, base_url='http://127.0.0.1')
    c.headers['x-csrf-token'] = c.post('/api/login', json={'username': 'admin', 'password': PASSWORD}).json()['csrf']
    assert post(c, BASE + f'/cases/{row["id"]}/action', body) == paused
    changed = {**body, 'note': '不同内容不重复使用请求'}
    post(c, BASE + f'/cases/{row["id"]}/action', changed, 409)
    resumed = action(c, paused, 'resume')
    cancelled = action(c, resumed, 'cancel')
    reopened = action(c, cancelled, 'reopen')
    assert reopened['data']['status'] == 'active'


def test_incident_retry_takeover_resolution_reopen_and_export(client):
    row = case(client, template(client), materials={'amount': '200'})
    path = BASE + f'/cases/{row["id"]}/incidents'
    incident = post(client, path, command(row, kind='failure', step='review',
                                          note='识别服务未返回结构化结果', confirmed=True))
    assert incident['kind'] == 'workflow_incident'
    assert incident['data']['status'] == 'open'
    assert incident['data']['case_version'] == row['version']
    assert incident['data']['external_action_performed'] is False
    assert client.get(path).json()[0]['id'] == incident['id']

    retry = post(client, path + f'/{incident["id"]}/action',
                 command(incident, action='retry', note='人工确认后请求第 1 次重试', confirmed=True))
    assert retry['data']['status'] == 'retry_pending'
    assert retry['data']['attempts'][0]['number'] == 1
    assert retry['data']['attempts'][0]['external_action_performed'] is False
    takeover = post(client, path + f'/{incident["id"]}/action',
                    command(retry, action='takeover', note='转人工核对原件', confirmed=True))
    assert takeover['data']['status'] == 'human_takeover'
    assert takeover['data']['assignee'] == 'admin'
    resolved = post(client, path + f'/{incident["id"]}/action',
                    command(takeover, action='resolve', note='已人工补齐并核对输出', confirmed=True,
                            evidence=[{'description': '人工核对原件与结构化结果一致'}]))
    assert resolved['data']['status'] == 'resolved'
    assert resolved['data']['resolution_confirmed'] is True
    assert resolved['data']['requires_human_confirmation'] is False
    reopened = post(client, path + f'/{incident["id"]}/action',
                    command(resolved, action='reopen', note='发现仍需补充核对', confirmed=True))
    assert reopened['data']['status'] == 'open'
    assert reopened['data']['requires_human_confirmation'] is True
    exported = client.get(BASE + f'/cases/{row["id"]}/export').json()['payload']
    assert len(exported['incidents']) == 1
    assert len(exported['incident_events']) == reopened['version']
    assert exported['incidents'][0]['data']['history'][-1]['action'] == 'reopen'


def test_incident_retry_is_bounded_and_stale_case_is_rejected(client):
    row = case(client, template(client), materials={'amount': '200'})
    path = BASE + f'/cases/{row["id"]}/incidents'
    incident = post(client, path, command(row, kind='blocked', step='review',
                                          note='缺少待核对材料', confirmed=True))
    changed = post(client, BASE + f'/cases/{row["id"]}/materials', command(row, confirmed=True,
        reason='补充触发版本变化', materials={'amount': '201'}))
    post(client, path + f'/{incident["id"]}/action',
         command(incident, action='retry', note='不能基于旧版本重试', confirmed=True), 409)

    # A fresh incident can be retried at most three times; after that the only
    # valid recovery path is explicit takeover or a new incident on the new case
    # version.
    fresh = post(client, path, command(changed, kind='failure', step='review',
                                       note='新版本仍需人工恢复', confirmed=True))
    for number in range(3):
        fresh = post(client, path + f'/{fresh["id"]}/action',
                     command(fresh, action='retry', note=f'第 {number + 1} 次人工确认重试', confirmed=True))
    post(client, path + f'/{fresh["id"]}/action',
         command(fresh, action='retry', note='超过上限应转人工', confirmed=True), 409)


def test_auth_csrf_isolation_and_unknown_domain(client, setup):
    raw, app, root = setup
    stranger = TestClient(app, base_url='http://127.0.0.1')
    assert stranger.get(BASE + '/templates').status_code == 401
    assert stranger.get('/api/workflows/catalog').status_code == 401
    row = template(client)
    assert client.get('/api/workflows/legal/templates/' + row['id']).status_code == 404
    assert client.get('/api/workflows/unknown/templates').status_code == 404
    client.headers.pop('x-csrf-token')
    post(client, BASE + '/cases', {'key': key(), 'template_id': row['id'], 'title': '不能保存', 'synthetic': True}, 403)
    assert app.state.domains['people_admin'].admin.list() == []
    assert (root / 'admin' / 'workflows' / 'test.sqlite3').is_file()


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
def test_domain_export_restore_and_mode_separation(client, tmp_path, domain):
    base = '/api/workflows/' + domain
    t = template(client, base)
    row = case(client, t, base)
    bundle = client.get(base + '/export').json()
    restored = Workflows(tmp_path / ('restore-' + domain), domain)
    restored.store.restore_empty(bundle)
    assert restored.store.export() == bundle
    assert restored.case(row['id'])['data'] == row['data']
    with pytest.raises(ValueError):
        Workflows(tmp_path / 'wrong-mode', domain, mode='production').store.restore_empty(bundle)
    if domain != 'finance':
        with pytest.raises(ValueError):
            Store(tmp_path / 'wrong-namespace', domain).restore_empty(bundle)
    post(client, base + '/cases', {'key': key(), 'template_id': t['id'], 'title': '模式不一致', 'synthetic': False}, 422)


@pytest.mark.parametrize('value', ['-1', '1e2', '1.001', 'NaN', '1,200', '１２３', '1.２'])
def test_money_rejects_noncanonical_values(client, value):
    t = template(client)
    post(client, BASE + '/cases', {'key': key(), 'template_id': t['id'], 'title': '测试金额', 'synthetic': True, 'materials': {'amount': value}}, 422)


@pytest.mark.parametrize('mutation', ['cycle', 'missing_step', 'missing_material', 'duplicate_step', 'duplicate_material'])
def test_invalid_template_graphs(mutation):
    spec = definition()
    if mutation == 'cycle': spec['steps'][0]['depends_on'] = ['receive']
    if mutation == 'missing_step': spec['steps'][0]['depends_on'] = ['missing']
    if mutation == 'missing_material': spec['steps'][0]['materials'] = ['missing']
    if mutation == 'duplicate_step': spec['steps'].append(spec['steps'][0])
    if mutation == 'duplicate_material': spec['materials'].append(spec['materials'][0])
    with pytest.raises(ValueError): Definition.model_validate(spec)


def test_deadline_tasks_and_metrics(client):
    row = case(client, template(client), materials={'amount': '200'})
    before = client.get(BASE + '/tasks').json()
    assert len(before) == 4
    assert sum(t['ready'] for t in before) == 1
    row = post(client, BASE + f'/cases/{row["id"]}/deadline', command(row, step='review', due='2026-09-01', reason='补记原办理期限', confirmed=True))
    tasks = client.get(BASE + '/tasks').json()
    assert {t['id'] for t in before} == {t['id'] for t in tasks}
    assert tasks[0]['overdue'] is True
    metrics = client.get(BASE + '/metrics').json()
    assert metrics['active'] == 1 and metrics['overdue_steps'] == 1
    row = action(client, row, 'pause')
    assert client.get(BASE + '/tasks').json() == []
    assert client.get(BASE + '/metrics').json()['paused'] == 1


def test_catalog_all_fourteen_templates_are_valid_and_require_explicit_enable(client):
    catalog = client.get('/api/workflows/catalog').json()
    assert {item['definition']['code'] for item in catalog} == {f'B-{i:02d}' for i in range(1, 15)}
    assert client.get(BASE + '/templates').json() == []
    for item in catalog:
        Definition.model_validate(item['definition'])
        assert len(item['definition']['steps']) >= 3
        assert all(s['instructions'] for s in item['definition']['steps'])


def test_reopen_rejects_unused_evidence(client):
    row = case(client, template(client), materials={'amount': '200'})
    row = complete(client, row, 'review')
    action(client, row, 'reopen_step', step='review', evidence=[{'description': '不能静默丢弃材料'}], status=422)


@pytest.mark.parametrize('code', [f'B-{i:02d}' for i in range(1, 15)])
def test_each_catalog_sop_can_run_its_manual_evidence_journey(client, code):
    """Tests template execution, NOT fourteen implemented domain-business flows."""
    item = next(c for c in client.get('/api/workflows/catalog').json() if c['definition']['code'] == code)
    base = '/api/workflows/' + item['domain']
    t = template(client, base, item['definition'])
    inputs = {m['key']: (m['choices'][0] if m['kind'] == 'choice' else
                         {'text': '测试材料编号及人工说明', 'date': '2026-09-20', 'money': '243.00'}[m['kind']])
              for m in item['definition']['materials']}
    row = case(client, t, base, materials=inputs)
    for step in item['definition']['steps']:
        if row['applicability'][step['key']] == 'inactive':
            assert step['key'] not in row['ready_steps']
            continue
        assert step['key'] in row['ready_steps']
        row = complete(client, row, step['key'], base)
    row = action(client, row, 'close', base)
    assert row['data']['status'] == 'completed'
    assert row['data']['external_action_performed'] is False
    assert client.get('/api/legal/records').json() == []
    assert client.get('/api/people/records').json() == []
    assert client.get('/api/admin/records').json() == []


def test_real_mode_cold_backup_keeps_workflow_templates_and_cases(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore
    root = data_root(tmp_path / 'real', 'production', initialize=True)
    app = create_app(root, password=PASSWORD, mode='production')
    c = TestClient(app, base_url='http://127.0.0.1')
    c.headers['x-csrf-token'] = post(c, '/api/login', {'username': 'admin', 'password': PASSWORD})['csrf']
    t = template(c)
    row = case(c, t, synthetic=False, materials={'amount': '243', 'arrival': '2026-09-20'})
    row = complete(c, row, 'review')
    archive = tmp_path / 'workflow-cold-backup.zip'
    backup(root, archive)
    target = tmp_path / 'restored'
    restore(archive, target)
    restored = create_app(target, password=PASSWORD, mode='production')
    engine = restored.state.workflows['admin']
    assert engine.case(row['id']) == row
    assert engine.template(t['id']) == t
    assert engine.store.export() == app.state.workflows['admin'].store.export()


def test_parallel_steps_and_unrelated_material_changes(client):
    spec = definition()
    spec['steps'] = [
        {'key': 'amount_check', 'title': '核对金额', 'instructions': '独立核对金额', 'materials': ['amount']},
        {'key': 'date_check', 'title': '核对日期', 'instructions': '独立核对日期', 'materials': ['arrival']},
        {'key': 'final', 'title': '最终确认', 'instructions': '两项均完成后确认', 'depends_on': ['amount_check', 'date_check']},
    ]
    row = case(client, template(client, spec=spec), materials={'amount': '200', 'arrival': '2026-09-20'})
    assert set(row['ready_steps']) == {'amount_check', 'date_check'}
    row = complete(client, row, 'date_check')
    row = complete(client, row, 'amount_check')
    row = complete(client, row, 'final')
    row = action(client, row, 'close')
    row = action(client, row, 'reopen')
    row = post(client, BASE + f'/cases/{row["id"]}/materials', command(row, materials={'amount': '201'}, confirmed=True, reason='纠正金额'))
    assert row['data']['steps']['date_check']['status'] == 'done'
    assert row['data']['steps']['amount_check']['status'] == 'pending'
    assert row['data']['steps']['final']['status'] == 'pending'


def test_template_publish_transaction_survives_export_restore(client, tmp_path):
    t = template(client)
    template(client, previous=t['id'])
    bundle = client.get(BASE + '/export').json()
    restored = Workflows(tmp_path / 'restore-revisions', 'admin')
    restored.store.restore_empty(bundle)
    assert restored.store.export() == bundle
    assert len([r for r in restored.templates() if r['data']['status'] == 'active']) == 1


def test_unknown_material_and_invalid_date_rejected_without_records(client):
    t = template(client)
    for inputs in ({'unknown': '不能忽略'}, {'arrival': '20260920'}, {'arrival': '2026-02-30'}):
        post(client, BASE + '/cases', {'key': key(), 'template_id': t['id'], 'title': '测试输入校验', 'materials': inputs, 'synthetic': True}, 422)
    assert client.get(BASE + '/cases').json() == []


def test_graph_error_is_actionable_and_never_reflects_user_payload(client):
    spec = definition()
    spec['steps'][0]['depends_on'] = ['receive']
    error = post(client, BASE + '/templates', {'key': key(), 'definition': spec}, 422)
    assert error['detail'] == '步骤相互等待，请修改前后顺序。'
    spec['steps'][0]['depends_on'] = []
    spec['name'] = 'sensitive-' * 100
    error = post(client, BASE + '/templates', {'key': key(), 'definition': spec}, 422)
    assert 'sensitive-' not in str(error)


def test_write_rejects_foreign_origin_and_identity_forgery(client):
    spec = definition()
    response = client.post(BASE + '/templates', json={'key': key(), 'definition': spec}, headers={'origin': 'http://foreign.example'})
    assert response.status_code == 403
    post(client, BASE + '/templates', {'key': key(), 'definition': spec, 'actor': 'someone-else'}, 422)
    assert client.get(BASE + '/templates').json() == []
