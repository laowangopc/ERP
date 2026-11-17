"""Native payroll archive evidence, guards and read-only integrity checks."""
import base64
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from core.store import Conflict, encoded
from people_domain.payroll_archive import archive_payroll
from people_domain.payroll_archive_verify import verify
from tests.test_flows import active, completion, employee, post, material_plan
from tests.test_payroll_preparation import BASE, batch, context, inputs, line, prepared, source_cmd, statement, upload
from tests.test_native_time_policy import actual, bind, decide, fill, link, upload as time_upload
from tests.test_people_policies import draft, enable
from tests.test_time_requests import request



def archive(client, row, person):
    row, ref = upload(client, row, '独立虚构结算表.txt', b'Fictional separate salary statement')
    row = statement(client, row, person, ref)
    row = post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row))
    return post(client, BASE + '/' + row['id'] + '/archive', source_cmd(client, row))


def save(tmp_path, raw):
    path = tmp_path / 'isolated-collector.zip'
    path.write_bytes(raw)
    return path


def ready_with_policy(client):
    person, policy = active(client), enable(client, draft(client))
    time = bind(client, request(client, person), [link(policy), link(policy, 'actual')])
    time = decide(client, fill(client, time, policy))
    time = actual(client, fill(client, time, policy, 'actual'))
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [line(ref), line(ref, '10.10', 'deduction', '测试扣款输入')])
    row = post(client, BASE + '/' + row['id'] + '/time-items/' + time['id'], source_cmd(client, row, included=True))
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    return archive(client, row, person), person, time, policy, ref


def test_collector_keeps_actual_time_materials_and_cited_policy_originals_without_writes(client, setup, tmp_path):
    row, person, time, policy, _ = ready_with_policy(client)
    payroll = setup[1].state.domains['people_admin'].payroll
    before = payroll.store.export()
    raw = archive_payroll(payroll, row['id'])
    assert payroll.store.export() == before
    result = verify(save(tmp_path, raw))
    assert result['cycles'] == 1 and result['result'] == 'PASS'
    with ZipFile(BytesIO(raw)) as package:
        manifest = json.loads(package.read('manifest.json'))
        originals = [meta for meta in manifest['files'].values() if meta['role'] == 'source-original']
        assert len(originals) == 5
        assert {meta['id'] for meta in originals if meta['kind'] == 'time_request_original'} == set(time['data']['originals'])
        assert {meta['id'] for meta in originals if meta['kind'] == 'hr_policy_original'} == {policy['data']['originals'][0]}
        retained = json.loads(package.read('sources/time/' + time['id'] + '/' + str(time['version']) + '.json'))
        assert retained == time


@pytest.mark.parametrize('state', ['draft', 'prepared', 'reconciled', 'cancelled'])
def test_nonarchived_batch_does_not_get_a_closed_package(client, setup, state):
    if state == 'draft':
        row = batch(client)
    else:
        row, person, _ = prepared(client)
        if state == 'reconciled':
            row, ref = upload(client, row, '独立虚构结算表.txt', b'Fictional separate salary statement')
            row = statement(client, row, person, ref)
            row = post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row))
        elif state == 'cancelled':
            row = post(client, BASE + '/' + row['id'] + '/cancel', completion(row))
    payroll = setup[1].state.domains['people_admin'].payroll
    before = payroll.store.export()
    with pytest.raises(Conflict):
        archive_payroll(payroll, row['id'])
    assert payroll.store.export() == before


def test_source_change_refuses_package_without_mutation(client, setup):
    row, person, _ = prepared(client)
    row = archive(client, row, person)
    employee(client)
    payroll = setup[1].state.domains['people_admin'].payroll
    before = payroll.store.export()
    with pytest.raises(Conflict):
        archive_payroll(payroll, row['id'])
    assert payroll.store.export() == before


def test_two_cycles_keep_both_time_versions_and_all_actual_materials(client, setup, tmp_path):
    row, person, time, policy, ref = ready_with_policy(client)
    old_time = time
    time = time_upload(client, time, raw=b'Fictional supplementary time source', name='第二轮事项补充.txt')
    row = post(client, BASE + '/' + row['id'] + '/reopen', completion(row))
    row = post(client, BASE + '/' + row['id'] + '/refresh-sources', source_cmd(client, row))
    row = inputs(client, row, person, [line(ref), line(ref, '10.10', 'deduction', '测试扣款输入')])
    row = post(client, BASE + '/' + row['id'] + '/time-items/' + time['id'], source_cmd(client, row, included=True))
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    row = archive(client, row, person)
    payroll = setup[1].state.domains['people_admin'].payroll
    raw = archive_payroll(payroll, row['id'])
    assert verify(save(tmp_path, raw))['cycles'] == 2
    with ZipFile(BytesIO(raw)) as package:
        for expected in (old_time, time):
            retained = json.loads(package.read('sources/time/' + time['id'] + '/' + str(expected['version']) + '.json'))
            assert retained == expected


def test_changed_old_only_salary_original_refuses_even_when_current_inputs_are_consistent(client, setup):
    row, person, old_input = prepared(client)
    row = archive(client, row, person)
    row = post(client, BASE + '/' + row['id'] + '/reopen', completion(row))
    row, new_input = upload(client, row, '第二轮虚构工资输入.txt', b'New independent fictional salary inputs')
    row = inputs(client, row, person, [line(new_input), line(new_input, '10.10', 'deduction', '测试扣款输入')])
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    row = archive(client, row, person)
    payroll = setup[1].state.domains['people_admin'].payroll
    original = payroll.store.get(old_input)
    changed = b'Valid bytes but not the previously pinned salary evidence'
    original['data'].update(content_base64=base64.b64encode(changed).decode('ascii'),
                            size=len(changed), sha256=sha256(changed).hexdigest())
    with payroll.store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), old_input))
    assert not context(client, row)['problems']
    before = payroll.store.export()
    with pytest.raises(Conflict):
        archive_payroll(payroll, row['id'])
    assert payroll.store.export() == before


def test_closed_payroll_archive_route_returns_a_verified_download_without_writes(client, setup, tmp_path):
    row, person, _ = prepared(client)
    row = archive(client, row, person)
    before = setup[1].state.domains['people_admin'].people.export()
    response = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['x-archive-sha256'] == sha256(response.content).hexdigest()
    assert verify(save(tmp_path, response.content))['cycles'] == 1
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_archive_route_requires_session_and_a_payroll_kind(client, setup):
    from fastapi.testclient import TestClient
    row, person, _ = prepared(client)
    row = archive(client, row, person)
    unauthenticated = TestClient(setup[1], base_url='http://127.0.0.1')
    assert unauthenticated.get(BASE + '/' + row['id'] + '/archive-package').status_code == 401
    assert client.get(BASE + '/' + person['id'] + '/archive-package').status_code == 404


def test_archive_route_refuses_unfinished_and_stale_sources_without_writes(client, setup):
    row, person, _ = prepared(client)
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    assert client.get(BASE + '/' + row['id'] + '/archive-package').status_code == 409
    assert store.export() == before
    row = archive(client, row, person)
    employee(client)
    before = store.export()
    assert client.get(BASE + '/' + row['id'] + '/archive-package').status_code == 409
    assert store.export() == before


def test_production_fictional_cold_restore_keeps_all_archive_cycles_and_originals(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore
    from tests.test_flows import key, tasks
    from tests.test_real_mode import connect

    root = data_root(tmp_path / 'fictional-payroll-production', 'production', initialize=True)
    client, app = connect(root)
    person = post(client, '/api/people/records', {
        'key': key(), 'code': 'PAY-ARCHIVE-COLD-01', 'name': '虚构归档工资员工',
        'role': '虚构岗位', 'start': '2026-09-01', 'probation_end': '2026-10-01',
        'synthetic': False,
    })
    person = material_plan(client, person)
    person = post(client, '/api/people/records/' + person['id'] + '/activate', completion(tasks(client, person)))
    row, ref = upload(client, batch(client, code='PAY-ARCHIVE-COLD-01', synthetic=False))
    row = inputs(client, row, person, [line(ref), line(ref, '10.10', 'deduction', '虚构扣款输入')])
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    row = archive(client, row, person)
    row = post(client, BASE + '/' + row['id'] + '/reopen', completion(row))
    row, new_ref = upload(client, row, '第二轮虚构工资输入.txt', b'Fictional revised salary inputs')
    row = inputs(client, row, person, [line(new_ref, '150.55'), line(new_ref, '10.10', 'deduction', '虚构扣款输入')])
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    row, statement_ref = upload(client, row, '第二轮虚构独立结算表.txt', b'Fictional revised independent statement')
    row = statement(client, row, person, statement_ref, gross='150.55', net='140.45')
    row = post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row))
    row = post(client, BASE + '/' + row['id'] + '/archive', source_cmd(client, row))
    before = app.state.domains['people_admin'].people.export()
    original_package = client.get(BASE + '/' + row['id'] + '/archive-package')
    assert original_package.status_code == 200, original_package.text
    assert app.state.domains['people_admin'].people.export() == before
    client.close()

    # The private instance backup contains a test identity and never leaves tmp_path.
    private_backup = tmp_path / 'private-fictional-backup.zip'
    backup(root, private_backup)
    restored_root = tmp_path / 'fictional-payroll-restored'
    restore(private_backup, restored_root)
    recovered, rebuilt = connect(restored_root)
    try:
        assert rebuilt.state.domains['people_admin'].people.export() == before
        restored_package = recovered.get(BASE + '/' + row['id'] + '/archive-package')
        assert restored_package.status_code == 200, restored_package.text
        assert restored_package.headers['x-archive-sha256'] == sha256(restored_package.content).hexdigest()
        result = verify(save(tmp_path, restored_package.content))
        assert result['cycles'] == 2 and not result['payment_verified'] and not result['professional_approval_verified']
        with ZipFile(BytesIO(original_package.content)) as old, ZipFile(BytesIO(restored_package.content)) as new:
            old_manifest = json.loads(old.read('manifest.json'))
            new_manifest = json.loads(new.read('manifest.json'))
            assert old_manifest['mode'] == new_manifest['mode'] == 'production'
            assert old_manifest['files'] == new_manifest['files']
            for name in old_manifest['files']:
                assert old.read(name) == new.read(name)
        assert rebuilt.state.domains['people_admin'].people.export() == before
    finally:
        recovered.close()
