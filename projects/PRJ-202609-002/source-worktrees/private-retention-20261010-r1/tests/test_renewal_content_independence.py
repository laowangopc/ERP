"""Content independence is a result-stage guard, not global upload deduplication."""
from urllib.parse import quote

import pytest

from tests.conftest import client, setup
from tests.test_renewals import command, create, key, original, post, ready


def upload_same_bytes(client, row, material_id, filename):
    base = '/api/admin/renewals/' + row['id']
    raw = client.get(base + '/originals/' + material_id).content
    response = client.post(base + '/originals', content=raw, headers={
        'content-type': 'application/octet-stream', 'x-command-key': key(),
        'x-record-version': str(row['version']), 'x-file-name': quote(filename),
        'x-change-reason': quote('虚构重复字节核对，不是真实凭证')})
    assert response.status_code == 200, response.text
    changed = response.json()
    return changed, changed['data']['originals'][-1]


def decide(client, row, branch):
    return post(client, '/api/admin/renewals/' + row['id'] + '/decision',
                command(row, decision=branch, reason='虚构本人决定', confirmed=True))


def result_body(row, branch, evidence_ids, *, later=False):
    fields = {'evidence_ids': evidence_ids, 'result_reference': 'TEST-CONTENT-ONLY',
              'note': '虚构结果内容独立性检查', 'confirmed': True}
    if branch == 'renew':
        fields.update(new_from='2027-10-01' if later else '2026-10-01',
                      new_until='2028-09-30' if later else '2027-09-30', fee='1200.00')
    else:
        fields.update(stopped_on='2026-09-14')
    return command(row, **fields)


def finish_url(row, branch):
    return '/api/admin/renewals/' + row['id'] + ('/renewed' if branch == 'renew' else '/stopped')


def assert_rejected_unchanged(client, row, branch, evidence_ids, *, later=False):
    before = client.get('/api/admin/export').json()
    body = result_body(row, branch, evidence_ids, later=later)
    for _ in range(2):
        response = client.post(finish_url(row, branch), json=body)
        assert response.status_code == 409, response.text
        assert client.get('/api/admin/export').json()['payload'] == before['payload']
        assert client.get('/api/admin/renewals/' + row['id']).json()['record'] == row


@pytest.mark.parametrize('branch', ['renew', 'stop'])
@pytest.mark.parametrize('filename', ['续期准备材料.txt', '改名为实际结果.txt'])
def test_preparation_reupload_cannot_be_an_independent_result(client, branch, filename):
    row, material = ready(client, create(client))
    row = decide(client, row, branch)
    row, duplicate = upload_same_bytes(client, row, material, filename)
    assert duplicate != material
    detail = client.get('/api/admin/renewals/' + row['id']).json()
    metas = {item['id']: item for item in detail['originals']}
    assert metas[material]['sha256'] == metas[duplicate]['sha256']
    assert_rejected_unchanged(client, row, branch, [duplicate])


@pytest.mark.parametrize('branch', ['renew', 'stop'])
def test_one_duplicate_in_a_mixed_result_set_rejects_the_whole_command(client, branch):
    row, material = ready(client, create(client))
    row = decide(client, row, branch)
    row, duplicate = upload_same_bytes(client, row, material, '混入结果的准备资料.txt')
    row, new_result = original(client, row, '真正独立的虚构结果.txt')
    assert_rejected_unchanged(client, row, branch, [new_result, duplicate])


def test_previous_cycle_result_reupload_is_not_this_cycle_result(client):
    row, _ = ready(client, create(client))
    row = decide(client, row, 'renew')
    row, previous_result = original(client, row, '第一轮独立续办结果.txt')
    row = post(client, finish_url(row, 'renew'), result_body(row, 'renew', [previous_result]))
    row, _ = ready(client, row)
    row = decide(client, row, 'renew')
    row, copied_result = upload_same_bytes(client, row, previous_result, '第二轮改名结果.txt')
    assert_rejected_unchanged(client, row, 'renew', [copied_result], later=True)


@pytest.mark.parametrize('branch', ['renew', 'stop'])
def test_same_bytes_within_result_set_do_not_count_as_two_independent_originals(client, branch):
    row, _ = ready(client, create(client))
    row = decide(client, row, branch)
    row, result = original(client, row, '结果集合中的独立凭据.txt')
    row, copied = upload_same_bytes(client, row, result, '同一结果改名副本.txt')
    assert_rejected_unchanged(client, row, branch, [result, copied])


@pytest.mark.parametrize('branch', ['renew', 'stop'])
def test_distinct_result_succeeds_with_idempotency_and_does_not_delete_duplicates(client, branch):
    row, material = ready(client, create(client))
    row = decide(client, row, branch)
    row, duplicate = upload_same_bytes(client, row, material, '只留存不作为结果的重复件.txt')
    row, result = original(client, row, '本轮独立实际结果.txt')
    body = result_body(row, branch, [result])
    changed = post(client, finish_url(row, branch), body)
    assert post(client, finish_url(row, branch), body) == changed
    assert changed['data']['pending'] is None
    assert changed['data']['periods'][0]['renewal']['result']['evidence_ids'] == [result]
    detail = client.get('/api/admin/renewals/' + row['id']).json()
    assert set(changed['data']['originals']) == {material, duplicate, result}
    assert len(detail['originals']) == 3


def test_rechecked_preparation_may_reuse_content_but_not_as_result(client):
    row, first_material = ready(client, create(client))
    row = decide(client, row, 'renew')
    row, first_result = original(client, row, '第一轮内容不同的续办回执.txt')
    row = post(client, finish_url(row, 'renew'), result_body(row, 'renew', [first_result]))
    base = '/api/admin/renewals/' + row['id']
    row = post(client, base + '/start', command(row, note='明确开始下一轮', confirmed=True))
    row, repeated_material = upload_same_bytes(client, row, first_material, '下一轮重新核对准备材料.txt')
    row = post(client, base + '/materials', command(row, evidence_ids=[repeated_material],
               note='重新核对仍适用的准备资料，并不称作新结果', confirmed=True))
    row = decide(client, row, 'renew')
    row, second_result = original(client, row, '第二轮内容不同的续办回执.txt')
    changed = post(client, finish_url(row, 'renew'), result_body(row, 'renew', [second_result], later=True))
    assert changed['data']['period_no'] == 3
    assert len(changed['data']['periods']) == 2
