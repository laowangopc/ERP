"""Renewal points at a separately signed successor, not a text revision."""
from io import BytesIO
from zipfile import ZipFile
from uuid import uuid4

from tests.test_flows import TEXT, intake, confirm, post, cmd, completion
from tests.test_legal_milestones import item, upload
from tests.test_contract_execution import sign


def old_contract(client):
    old = confirm(client, intake(client, TEXT + '\n测试编号：' + str(uuid4())))
    old = post(client, f"/api/legal/records/{old['id']}/plan", cmd(old, confirmed=True,
        reason='已核对完整续约安排', items=[item('续约决定', kind='renewal')]))
    old, proof = upload(client, old, body='【测试资料】旧合同续约审批记录')
    return old, proof


def successor(client, *, party='测试公司甲'):
    text = ('【测试资料】\n合同名称：第二期测试办公服务\n对方：' + party +
        '\n金额：300.00\n履约日期：2027-09-15\n履约事项：继续提供测试服务\n测试编号：' + str(uuid4()))
    row = intake(client, text)
    row = post(client, f"/api/legal/records/{row['id']}/confirm", cmd(row, title='第二期测试办公服务',
        party=party, amount='300.00', due='2027-09-15', obligation='继续提供测试服务', confirmed=True))
    return row


def target(client, old):
    row = successor(client)
    assert row['data']['previous_id'] is None
    assert client.get(f"/api/legal/records/{old['id']}").json()['data']['status'] == 'active'
    row, proof = upload(client, row, body='【测试资料】新合同双方已签原件')
    return sign(client, row, [proof])


def path(row):
    return f"/api/legal/records/{row['id']}/obligations/{row['data']['obligations'][0]['id']}"


def preview(client, row, new):
    return post(client, path(row) + '/renewal-preview', {'successor_id': new['id']})


def link(client, row, new, refs, status=200):
    check = preview(client, row, new)
    return post(client, path(row) + '/renewal-link', cmd(row, confirmed=True,
        successor_id=new['id'], source_fingerprint=check['fingerprint'],
        evidence=refs, note='旧约续签决定已与新约原件核对'), status)


def complete(client, row, refs, status=200):
    check = client.get(f"/api/legal/records/{row['id']}/milestones").json()['renewal_checks'][row['data']['obligations'][0]['id']]
    return post(client, path(row) + '/action', cmd(row, confirmed=True, action='complete',
        note='已按签署的新合同完成续约登记', occurred_on='2026-09-14',
        evidence=refs, renewal_fingerprint=check['fingerprint']), status)


def test_renewal_requires_distinct_signed_same_party_successor_and_archives_proof(client, tmp_path):
    old, proof = old_contract(client)
    unverified = successor(client)
    check = preview(client, old, unverified)
    assert check['problems']
    link(client, old, unverified, [proof], 409)
    other = successor(client, party='测试公司乙')
    other, ref = upload(client, other)
    other = sign(client, other, [ref])
    assert preview(client, old, other)['problems']
    link(client, old, other, [proof], 409)
    new = target(client, old)
    assert not preview(client, old, new)['problems']
    complete(client, old, [proof], 409)
    old = link(client, old, new, [proof])
    parents = client.get(f"/api/legal/records/{new['id']}/renewal-parents")
    assert parents.status_code == 200 and parents.json()['items'][0]['id'] == old['id']
    assert parents.json()['items'][0]['current']
    old = complete(client, old, [proof])
    assert old['data']['obligations'][0]['result']['renewal_check']['successor_id'] == new['id']
    old = post(client, f"/api/legal/records/{old['id']}/complete", completion(old))
    old = post(client, f"/api/legal/records/{old['id']}/archive", completion(old))
    assert client.get(f"/api/legal/records/{new['id']}").json()['data']['status'] == 'active'
    response = client.get(f"/api/legal/records/{old['id']}/archive-package")
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as z:
        assert f'renewals/{new["id"]}/signing.json' in z.namelist()
        assert '第二期测试办公服务'.encode('utf-8') in z.read(f'renewals/{new["id"]}/source.txt')
        assert any(name.startswith(f'renewals/{new["id"]}/originals/') for name in z.namelist())
    from core.archive_verify import verify
    saved = tmp_path / 'renewal.zip'
    saved.write_bytes(response.content)
    assert verify(saved)['result'] == 'PASS'


def test_revoked_successor_proof_reopens_old_completion_check(client):
    old, proof = old_contract(client)
    new = target(client, old)
    old = link(client, old, new, [proof])
    old = complete(client, old, [proof])
    old = post(client, f"/api/legal/records/{old['id']}/complete", completion(old))
    old = post(client, f"/api/legal/records/{old['id']}/archive", completion(old))
    new = post(client, f"/api/legal/records/{new['id']}/execution/revoke", cmd(new,
        confirmed=True, evidence=new['data']['originals'], note='测试撤回续签原件'))
    details = client.get(f"/api/legal/records/{old['id']}/milestones").json()
    assert details['problems']
    assert not details['renewal_checks'][old['data']['obligations'][0]['id']]['current']
    assert client.get(f"/api/legal/records/{old['id']}/archive-package").status_code == 409


def test_renewal_claim_cannot_be_used_for_two_old_contracts(client):
    first, proof1 = old_contract(client)
    second, proof2 = old_contract(client)
    new = target(client, first)
    first = link(client, first, new, [proof1])
    assert preview(client, second, new)['problems']
    link(client, second, new, [proof2], 409)
    assert client.get(f"/api/legal/records/{second['id']}").json()['version'] == second['version']


def test_no_renewal_has_distinct_evidenced_decision_without_fabricating_successor(client):
    old, proof = old_contract(client)
    post(client, path(old) + '/action', cmd(old, confirmed=True, action='waive',
        note='不能把不续约写成解除', occurred_on='2026-09-14', evidence=[proof]), 409)
    old = post(client, path(old) + '/action', cmd(old, confirmed=True, action='not_renew',
        note='经人工核准不续约，原件已保存', occurred_on='2026-09-14', evidence=[proof]))
    assert not old['data']['obligations'][0].get('renewal_binding')
    assert old['data']['obligations'][0]['result']['action'] == 'not_renew'
    old = post(client, f"/api/legal/records/{old['id']}/complete", completion(old))
    assert old['data']['status'] == 'completed'


def test_not_renew_cannot_close_an_unrelated_obligation(client):
    row = confirm(client, intake(client))
    row = post(client, f"/api/legal/records/{row['id']}/plan", cmd(row, confirmed=True,
        reason='交付安排已核对', items=[item()]))
    row, proof = upload(client, row)
    post(client, path(row) + '/action', cmd(row, confirmed=True, action='not_renew',
        note='不能当作交付解除', occurred_on='2026-09-14', evidence=[proof]), 409)


def test_not_renew_after_link_requires_unlink_and_keeps_both_decisions(client):
    old, proof = old_contract(client)
    new = target(client, old)
    old = link(client, old, new, [proof])
    body = cmd(old, confirmed=True, action='not_renew',
        note='不能同时保留续约关联', occurred_on='2026-09-14', evidence=[proof])
    post(client, path(old) + '/action', body, 409)
    old = post(client, path(old) + '/renewal-unlink', cmd(old, confirmed=True,
        note='经核对取消新合同关联', evidence=[proof]))
    assert client.get(f"/api/legal/records/{new['id']}/renewal-parents").json()['items'] == []
    old = post(client, path(old) + '/action', cmd(old, confirmed=True, action='not_renew',
        note='核对后决定不续约', occurred_on='2026-09-14', evidence=[proof]))
    history = old['data']['obligations'][0]['history']
    assert [h['action'] for h in history[-3:]] == ['renewal_link', 'renewal_unlink', 'not_renew']
    old = post(client, f"/api/legal/records/{old['id']}/complete", completion(old))
    old = post(client, f"/api/legal/records/{old['id']}/archive", completion(old))
    package = client.get(f"/api/legal/records/{old['id']}/archive-package")
    assert package.status_code == 200
    with ZipFile(BytesIO(package.content)) as archive:
        assert not any(name.startswith('renewals/') for name in archive.namelist())


def test_renewal_preview_and_write_require_login_and_csrf(client, setup):
    from fastapi.testclient import TestClient
    old, proof = old_contract(client)
    new = target(client, old)
    anonymous = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anonymous.get(path(old) + '/renewal-options').status_code == 401
    assert anonymous.get(f"/api/legal/records/{new['id']}/renewal-parents").status_code == 401
    client.headers.pop('x-csrf-token')
    post(client, path(old) + '/renewal-preview', {'successor_id': new['id']}, 403)
    post(client, path(old) + '/renewal-link', cmd(old, confirmed=True, successor_id=new['id'],
        source_fingerprint='0' * 64, evidence=[proof], note='无授权不能关联'), 403)
