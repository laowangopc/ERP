"""A-12 service requests: a repair is closed by evidence and human acceptance."""

from datetime import date
from io import BytesIO
from urllib.parse import quote
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app import create_app
from core.archive_verify import verify
from core.mode import data_root
from tests.conftest import PASSWORD


ROOT = '/api/admin/service-requests'


def key():
    return str(uuid4())


def put(client, path, body, status=200):
    result = client.post(path, json=body)
    assert result.status_code == status, (path, result.status_code, result.text)
    return result.json()


def cmd(row, **body):
    return {'key': key(), 'version': row['version'], **body}


def create(client, *, code='TEST-SR-01', synthetic=True, recurrence_of=None, request_type='repair'):
    return put(client, ROOT, {
        'key': key(), 'code': code, 'request_type': request_type,
        'title': '测试办公室空调报修', 'location': '测试办公室东侧',
        'description': '空调无法制冷，需要检查并恢复正常使用。',
        'requester': '测试负责人', 'acceptance_criteria': '现场制冷正常并记录处理依据',
        'due': '2026-09-20', 'recurrence_of': recurrence_of, 'synthetic': synthetic,
    })


def upload(client, row, raw=b'Fictional service result', name='测试处理记录.txt', status=200):
    response = client.post(ROOT + '/' + row['id'] + '/originals', content=raw, headers={
        'content-type': 'application/octet-stream', 'x-command-key': key(),
        'x-record-version': str(row['version']), 'x-file-name': quote(name),
        'x-change-reason': quote('上传已核对的测试处理依据'),
    })
    assert response.status_code == status, response.text
    return response.json()


def assign(client, row, *, due='2026-09-18'):
    return put(client, ROOT + '/' + row['id'] + '/assign', cmd(row,
        assignee='测试行政负责人', provider='测试维修服务方', planned_due=due,
        note='已联系服务方并约定上门处理', confirmed=True))


def progress(client, row, text='已现场检查空调并更换故障部件'):
    return put(client, ROOT + '/' + row['id'] + '/progress', cmd(row,
        update=text, occurred_on='2026-09-14', confirmed=True))


def result(client, row, evidence_ids):
    return put(client, ROOT + '/' + row['id'] + '/result', cmd(row,
        summary='已更换故障部件，现场试运行正常', result_reference='测试维修工单 SR-01',
        completed_on='2026-09-14', evidence_ids=evidence_ids, confirmed=True))


def accept(client, row, decision='accept'):
    return put(client, ROOT + '/' + row['id'] + '/review', cmd(row,
        decision=decision, outcome='现场核对制冷效果与验收标准',
        evidence_reference='测试现场验收记录 AC-01', confirmed=True))


def test_full_service_request_repair_return_and_human_acceptance(client, setup):
    row = create(client)
    path = ROOT + '/' + row['id']
    assert row['data']['status'] == 'reported'
    assert client.get('/api/admin/service-requests').json()[0]['id'] == row['id']
    assert any(item['id'] == row['id'] for item in client.get('/api/admin/records').json())
    assert any(item['id'] == row['id'] for item in client.get('/api/admin/checks').json())
    put(client, '/api/admin/records/' + row['id'] + '/approve',
        cmd(row, note='不能从通用入口批准', confirmed=True), 404)
    put(client, path + '/review', cmd(row, decision='accept', outcome='不能跳过处理',
        evidence_reference='测试验收记录', confirmed=True), 409)
    row = assign(client, row)
    put(client, path + '/result', cmd(row, summary='未登记处理过程',
        result_reference='测试维修工单', completed_on='2026-09-14',
        evidence_ids=[], confirmed=True), 409)
    row = progress(client, row)
    row = upload(client, row)
    original = row['data']['originals'][0]
    row = result(client, row, [original])
    assert row['data']['status'] == 'awaiting_acceptance'
    assert row['data']['rounds'][0]['review'] is None
    row = accept(client, row, 'return')
    assert row['data']['status'] == 'working'
    assert row['data']['rounds'][0]['review']['decision'] == 'return'
    row = progress(client, row, '返工后再次试运行并检查温度')
    row = result(client, row, [original])
    stale = row
    row = accept(client, row)
    assert row['data']['status'] == 'accepted'
    assert row['data']['rounds'][1]['review']['actor'] == 'admin'
    assert len(row['data']['progress']) == 2
    put(client, path + '/review', cmd(stale, decision='return', outcome='旧页面操作',
        evidence_reference='测试旧记录', confirmed=True), 409)
    assert not [item for item in client.get('/api/admin/checks').json() if item['id'] == row['id']]
    assert client.get(path).json() == row
    assert client.get(path + '/originals/' + original).content == b'Fictional service result'
    assert client.get(path + '/evidence').json()[0]['id'] == original
    export = client.get(path + '/export').json()
    assert export['payload']['record']['id'] == row['id']
    assert len(export['payload']['events']) >= 9
    assert any(item['id'] == row['id'] for item in client.get('/api/admin/export').json()['payload']['records'])


def test_package_includes_original_and_offline_verifies(client, tmp_path):
    row = create(client)
    path = ROOT + '/' + row['id']
    assert client.get(path + '/archive-package').status_code == 409
    row = assign(client, row)
    row = progress(client, row)
    row = upload(client, row)
    original = row['data']['originals'][0]
    row = result(client, row, [original])
    row = accept(client, row)
    package = client.get(path + '/archive-package')
    assert package.status_code == 200
    saved = tmp_path / 'service-request.zip'
    saved.write_bytes(package.content)
    assert verify(saved)['result'] == 'PASS'
    with ZipFile(BytesIO(package.content)) as archive:
        names = archive.namelist()
        assert f'service-request/{row["id"]}/record.json' in names
        assert any(name.startswith(f'service-request/{row["id"]}/originals/{original}') for name in names)
        assert 'verify.py' in names
    put(client, path + '/progress', cmd(row, update='结案后不可篡改',
        occurred_on='2026-09-14', confirmed=True), 409)
    upload(client, row, status=409)


def test_recurrence_is_new_case_linked_to_accepted_prior(client):
    first = create(client)
    put(client, ROOT, {'key': key(), 'code': 'TEST-SR-02',
        'request_type': 'repair', 'title': '测试复发', 'location': '测试办公室东侧',
        'description': '同一空调再次发生制冷异常，需要重新处理。',
        'requester': '测试负责人', 'acceptance_criteria': '现场制冷恢复正常并记录原因',
        'due': '2026-09-20', 'recurrence_of': first['id'], 'synthetic': True}, 409)
    first = assign(client, first)
    first = progress(client, first)
    first = upload(client, first)
    first = result(client, first, first['data']['originals'])
    first = accept(client, first)
    second = create(client, code='TEST-SR-02', recurrence_of=first['id'])
    assert second['data']['recurrence_of'] == first['id']
    assert client.get(ROOT + '/' + first['id']).json() == first
    assert client.get(ROOT + '/' + first['id'] + '/recurrences').json()[0]['id'] == second['id']
    assert client.get(ROOT + '/' + second['id'] + '/archive-package').status_code == 409
    put(client, ROOT, {'key': key(), 'code': 'TEST-SR-02',
        'request_type': 'repair', 'title': '测试复发', 'location': '测试办公室东侧',
        'description': '同一空调再次发生制冷异常，需要重新处理。',
        'requester': '测试负责人', 'acceptance_criteria': '现场制冷恢复正常并记录原因',
        'due': '2026-09-20', 'recurrence_of': first['id'], 'synthetic': True}, 409)
    put(client, ROOT, {'key': key(), 'code': 'TEST-SR-03',
        'request_type': 'service', 'title': '测试不同事项不能冒充复发', 'location': '测试办公室东侧',
        'description': '这是一项不同类型的服务请求，不应关联维修复发。',
        'requester': '测试负责人', 'acceptance_criteria': '服务完成并人工验收',
        'due': '2026-09-20', 'recurrence_of': first['id'], 'synthetic': True}, 409)


def test_reminders_follow_assignment_result_return_and_acceptance(client):
    row = create(client)
    base = ROOT + '/' + row['id']

    def reminders():
        put(client, '/api/reminders/admin/refresh', {})
        return [item for item in client.get('/api/reminders/admin').json()
                if item['data'].get('source_type') == 'service_request'
                and item['data']['case_id'] == row['id']]

    assert any(item['data']['step'] == 'assign' and item['data']['status'] == 'open'
               for item in reminders())
    row = assign(client, row, due='2026-09-14')
    active = next(item for item in reminders() if item['data']['step'] == 'work')
    assert active['data']['status'] == 'open'
    put(client, '/api/reminders/admin/' + active['id'] + '/action?source=service_request',
        cmd(active, action='read', note=''))
    assert next(item for item in reminders() if item['id'] == active['id'])['data']['status'] == 'open'
    row = progress(client, row)
    row = upload(client, row)
    row = result(client, row, row['data']['originals'])
    assert next(item for item in reminders() if item['data']['step'] == 'work')['data']['status'] == 'closed'
    assert next(item for item in reminders() if item['data']['step'] == 'accept')['data']['status'] in {'scheduled', 'open'}
    row = accept(client, row, 'return')
    assert next(item for item in reminders() if item['data']['step'] == 'work')['data']['status'] == 'open'
    row = progress(client, row)
    row = result(client, row, row['data']['originals'])
    row = accept(client, row)
    assert all(item['data']['status'] == 'closed' for item in reminders())
    assert client.get(base).json() == row


def test_auth_mode_and_cross_kind_guards(client, setup):
    row = create(client)
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    assert outsider.get(ROOT).status_code == 401
    assert outsider.post(ROOT, json={}).status_code == 401
    token = client.headers.pop('x-csrf-token')
    assert client.post(ROOT, json={}).status_code == 403
    client.headers['x-csrf-token'] = token
    put(client, ROOT, {'key': key(), 'code': 'SR-REAL', 'request_type': 'service',
        'title': '真实模式数据不可混入', 'location': '真实办公室', 'description': '这不是虚构资料，必须拒绝。',
        'requester': '真实用户', 'acceptance_criteria': '已核对结果', 'due': '2026-09-20',
        'synthetic': False}, 422)
    generic = put(client, '/api/admin/records', {'key': key(), 'code': 'TEST-SR-OLD',
        'category': 'document', 'title': '测试旧行政申请', 'due': '2026-09-20',
        'amount': '0', 'note': '旧资料', 'synthetic': True})
    assert client.get(ROOT + '/' + generic['id']).status_code == 404
    assert client.get(ROOT + '/' + row['id']).status_code == 200


def test_create_and_update_replays_are_idempotent_but_changed_or_stale_requests_fail(client):
    body = {'key': key(), 'code': 'TEST-IDEMP-01', 'request_type': 'service',
            'title': '测试网络服务请求', 'location': '测试会议室',
            'description': '网络连接不稳定，需检查设备和线路。',
            'requester': '测试负责人', 'acceptance_criteria': '现场可稳定连接并记录依据',
            'due': '2026-09-20', 'recurrence_of': None, 'synthetic': True}
    row = put(client, ROOT, body)
    assert put(client, ROOT, body) == row
    put(client, ROOT, {**body, 'title': '同一请求键改成其他标题'}, 409)
    put(client, ROOT, {**body, 'key': key()}, 409)
    command = cmd(row, assignee='测试负责人', provider='测试网络服务方',
                  planned_due='2026-09-20', note='已约定处理', confirmed=True)
    updated = put(client, ROOT + '/' + row['id'] + '/assign', command)
    assert put(client, ROOT + '/' + row['id'] + '/assign', command) == updated
    put(client, ROOT + '/' + row['id'] + '/assign', {**command, 'note': '更改了同一命令'}, 409)
    put(client, ROOT + '/' + row['id'] + '/assign', {**command, 'key': key()}, 409)
    assert len([item for item in updated['data']['history'] if item['action'] == 'assigned']) == 1


def test_cancel_preserves_work_and_closes_reminders(client):
    row = create(client)
    row = assign(client, row, due='2026-09-14')
    row = progress(client, row)
    put(client, '/api/reminders/admin/refresh', {})
    assert any(item['data']['status'] == 'open' for item in client.get('/api/reminders/admin').json()
               if item['data'].get('source_type') == 'service_request')
    row = put(client, ROOT + '/' + row['id'] + '/cancel', cmd(row,
        reason='测试问题已不再需要继续处理', confirmed=True))
    assert row['data']['status'] == 'cancelled'
    assert len(row['data']['progress']) == 1
    assert row['data']['history'][-1]['action'] == 'cancelled'
    put(client, '/api/reminders/admin/refresh', {})
    assert all(item['data']['status'] == 'closed' for item in client.get('/api/reminders/admin').json()
               if item['data'].get('source_type') == 'service_request')
    assert client.get(ROOT + '/' + row['id'] + '/archive-package').status_code == 409
    put(client, ROOT + '/' + row['id'] + '/assign', cmd(row,
        assignee='测试负责人', provider='测试服务方', planned_due='2026-09-20',
        note='不能再指派', confirmed=True), 409)


def test_corrupted_original_blocks_closed_package_without_erasing_history(client, setup):
    from core.store import encoded

    row = create(client)
    row = assign(client, row)
    row = progress(client, row)
    row = upload(client, row)
    original = row['data']['originals'][0]
    row = result(client, row, [original])
    row = accept(client, row)
    assert client.get(ROOT + '/' + row['id'] + '/archive-package').status_code == 200
    store = setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        original_row = store.get(original, db)
        changed = {**original_row['data'], 'sha256': '0' * 64}
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(changed), original))
    assert client.get(ROOT + '/' + row['id'] + '/archive-package').status_code == 409
    assert client.get(ROOT + '/' + row['id']).json() == row
    assert client.get(ROOT + '/' + row['id'] + '/evidence').json()[0]['error']


def test_production_backup_recovers_service_request_and_original(tmp_path):
    from deploy.recovery import backup, restore

    root = data_root(tmp_path / 'real', 'production', initialize=True)
    app = create_app(root, password=PASSWORD, mode='production', today=lambda: date(2026, 9, 14))
    client = TestClient(app, base_url='http://127.0.0.1')
    client.headers['x-csrf-token'] = put(client, '/api/login',
        {'username': 'admin', 'password': PASSWORD})['csrf']
    row = create(client, code='SR-REAL-01', synthetic=False)
    row = assign(client, row)
    row = progress(client, row)
    row = upload(client, row)
    row = result(client, row, row['data']['originals'])
    row = accept(client, row)
    assert (root / 'admin' / 'records.sqlite3').is_file()
    archive = tmp_path / 'service-backup.zip'
    backup(root, archive)
    restored_root = tmp_path / 'restored'
    restore(archive, restored_root)
    recovered = TestClient(create_app(restored_root, password=PASSWORD, mode='production',
                                      today=lambda: date(2026, 9, 14)), base_url='http://127.0.0.1')
    recovered.headers['x-csrf-token'] = put(recovered, '/api/login',
        {'username': 'admin', 'password': PASSWORD})['csrf']
    assert recovered.get(ROOT + '/' + row['id']).json() == row
    saved = tmp_path / 'recovered-service-request.zip'
    saved.write_bytes(recovered.get(ROOT + '/' + row['id'] + '/archive-package').content)
    assert verify(saved)['result'] == 'PASS'
    assert not (restored_root / 'admin' / 'test.sqlite3').exists()
