from copy import deepcopy
from datetime import date
from hashlib import sha256
from uuid import uuid4
import pytest
from app import create_app
from core.store import Store, encoded

TEXT = "【测试资料】\n合同名称：测试办公服务\n对方：测试公司甲\n金额：200.00\n履约日期：2026-09-15\n履约事项：交付测试材料"


def key():
    return str(uuid4())


def post(c, path, body, status=200):
    result = c.post(path, json=body)
    assert result.status_code == status, (path, result.status_code, result.text)
    return result.json()


def cmd(row, **values):
    return {"version": row["version"], "key": key(), **values}


def completion(row, **values):
    return cmd(row, confirmed=True, note="测试人员核对完成", **values)


def intake(c, text=TEXT, **values):
    return post(c, "/api/legal/intake", {"text": text, "synthetic": True, "key": key(), **values})


def confirm(c, row):
    return post(c, f"/api/legal/records/{row['id']}/confirm", cmd(row, title="测试办公服务", party="测试公司甲",
        amount="200.00", due="2026-09-15", obligation="交付测试材料", confirmed=True))


def employee(c):
    row = post(c, "/api/people/records", {"key": key(), "code": "TEST-" + key()[:8], "name": "测试同事甲", "role": "测试运营",
        "start": "2026-09-01", "probation_end": "2026-09-30", "synthetic": True})
    return material_plan(c, row)


def material_plan(c, row, requirements=None):
    # Explicit human test setup through the real API, not a compatibility bypass.
    # Catalog-specific tests deliberately use raw_employee instead.
    return post(c, '/api/people/employment/'+row['id']+'/materials/catalog', cmd(row,
        requirements=requirements or [], approval_reference='虚构材料批准 TEST-MATERIALS-01',
        note='此关联测试独立核对原有任务、合同和原件',
        empty_reason='本关联测试没有另行补收材料，原有合同与办理依据门禁仍需逐项完成。', confirmed=True))


def tasks(c, row):
    for task in row["data"]["tasks"]:
        row = post(c, f"/api/people/records/{row['id']}/task", cmd(row, task=task, done=True))
    return row


def active(c):
    row = tasks(c, employee(c))
    return post(c, f"/api/people/records/{row['id']}/activate", completion(row))


def request(c, category="asset"):
    return post(c, "/api/admin/records", {"key": key(), "code": "TEST-" + key()[:8], "category": category,
        "title": "测试办公物品", "due": "2026-09-15", "amount": "250.00", "note": "测试用途", "synthetic": True})


def available(c):
    row = request(c)
    row = post(c, f"/api/admin/records/{row['id']}/approve", completion(row))
    return post(c, f"/api/admin/records/{row['id']}/fulfill", completion(row))


def test_contract_journey(client, setup):
    row = intake(client)
    assert intake(client)["id"] == row["id"]
    for field in row["data"]["candidates"].values():
        assert TEXT[field["start"]:field["end"]] == field["value"]
    assert row["data"]["source_sha256"] == sha256(TEXT.encode()).hexdigest()
    assert client.get("/api/legal/checks").json()[0]["kind"] == "review"
    post(client, f"/api/legal/records/{row['id']}/archive", completion(row), 409)
    row = confirm(client, row)
    stale = deepcopy(row)
    row = post(client, f"/api/legal/records/{row['id']}/reschedule", cmd(row, due="2026-09-20", reason="测试延期"))
    assert row['data']['fields']['due'] == '2026-09-15'
    assert row['data']['reminder_due'] == '2026-09-20'
    post(client, f"/api/legal/records/{row['id']}/complete", completion(stale), 409)
    row = post(client, f"/api/legal/records/{row['id']}/complete", completion(row))
    assert not client.get("/api/legal/checks").json()
    row = post(client, f"/api/legal/records/{row['id']}/archive", completion(row))
    assert row["data"]["status"] == "archived"
    _, app, root = setup
    again = create_app(root, password="not-used-existing-password", today=lambda: date(2026, 9, 14))
    assert again.state.domains["legal"].store.get(row["id"]) == row


def test_contract_new_revision(client):
    old = confirm(client, intake(client))
    new = intake(client, TEXT + "\n修订：测试补充", previous_id=old["id"])
    assert len([c for c in client.get("/api/legal/checks").json() if c["kind"] == "due"]) == 1
    new = confirm(client, new)
    assert client.get(f"/api/legal/records/{old['id']}").json()["data"]["status"] == "superseded"
    checks = client.get("/api/legal/checks").json()
    assert [c["id"] for c in checks if c["kind"] == "due"] == [new["id"]]


def test_two_revisions_cannot_replace_the_same_old_version(client):
    old = confirm(client, intake(client))
    first = intake(client, TEXT + "\n第一修订", previous_id=old["id"])
    second = intake(client, TEXT + "\n第二修订", previous_id=old["id"])
    confirm(client, first)
    response = client.post(f"/api/legal/records/{second['id']}/confirm", json=cmd(second, title="测试合同", party="测试公司",
        amount="200", due="2026-09-15", obligation="测试交付", confirmed=True))
    assert response.status_code == 409


def test_hr_asset_departure_journey(client):
    from tests.test_offboarding_settlement import reviewed, check
    person = employee(client)
    post(client, f"/api/people/records/{person['id']}/activate", completion(person), 409)
    person = tasks(client, person)
    person = post(client, f"/api/people/records/{person['id']}/activate", completion(person))
    item = available(client)
    item = post(client, f"/api/admin/records/{item['id']}/loan", cmd(item, employee_id=person["id"], confirmed=True))
    post(client, f"/api/admin/records/{item['id']}/loan", cmd(item, employee_id=person["id"], confirmed=True), 409)
    person = post(client, f"/api/people/records/{person['id']}/depart", cmd(person, end="2026-09-14", confirmed=True))
    person = tasks(client, person)
    # Supply three owned zero-amount originals; missing registration is not zero.
    reviewed(client, person)
    assert check(client, person)['ready']
    post(client, f"/api/people/records/{person['id']}/finish", completion(person), 409)
    assert "物品未归还" in client.get("/api/people/checks").json()[0]["message"]
    item = post(client, f"/api/admin/records/{item['id']}/return", completion(item))
    assert check(client, person)['ready']
    person = post(client, f"/api/people/records/{person['id']}/finish", completion(person))
    assert person["data"]["status"] == "departed"
    post(client, f"/api/admin/records/{item['id']}/loan", cmd(item, employee_id=person["id"], confirmed=True), 409)


@pytest.mark.parametrize("category", ["purchase", "certificate", "document"])
def test_admin_general_request_journey(client, category):
    row = request(client, category)
    post(client, f"/api/admin/records/{row['id']}/fulfill", completion(row), 409)
    body = completion(row)
    first = post(client, f"/api/admin/records/{row['id']}/approve", body)
    assert post(client, f"/api/admin/records/{row['id']}/approve", body) == first
    row = post(client, f"/api/admin/records/{row['id']}/fulfill", completion(first))
    row = post(client, f"/api/admin/records/{row['id']}/archive", completion(row))
    assert row["data"]["status"] == "archived"


@pytest.mark.parametrize("domain", ["legal", "people", "admin"])
def test_export_restore_and_integrity(client, tmp_path, domain):
    intake(client); employee(client); request(client)
    bundle = client.get(f"/api/{domain}/export").json()
    restored = Store(tmp_path / ("restore-" + domain), domain)
    restored.restore_empty(bundle)
    assert restored.export() == bundle
    with pytest.raises(ValueError):
        restored.restore_empty(bundle)
    broken = deepcopy(bundle)
    broken["payload"]["events"][0]["action"] = "changed"
    empty = Store(tmp_path / ("empty-" + domain), domain)
    with pytest.raises(ValueError):
        empty.restore_empty(broken)
    broken["sha256"] = sha256(encoded(broken["payload"]).encode()).hexdigest()
    with pytest.raises(ValueError):
        empty.restore_empty(broken)
    assert empty.list() == []


def test_replay_key_cannot_change_meaning(client):
    row = request(client)
    body = completion(row)
    post(client, f"/api/admin/records/{row['id']}/approve", body)
    body["note"] = "其他说明"
    post(client, f"/api/admin/records/{row['id']}/approve", body, 409)


def test_contract_whitespace_preserves_exact_evidence_span(client):
    text = '【测试资料】\n合同名称：   测试合同  \n对方：\n金额：200.00 '
    row = intake(client, text)
    assert 'party' not in row['data']['candidates']
    for field in row['data']['candidates'].values():
        assert text[field['start']:field['end']] == field['value']
