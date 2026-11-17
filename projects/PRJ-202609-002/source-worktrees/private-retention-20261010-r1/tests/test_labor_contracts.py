"""Synthetic H07 contract-link, renewal, termination, and reminder journeys."""

from datetime import date

from core.store import Store, encoded
from tests.test_employment import upload as employee_upload
from tests.test_flows import active, cmd, intake, key, post
from tests.test_legal_milestones import upload as legal_upload


def signed_for(client, employee, *, title="测试劳动合同", end="2026-10-15"):
    name = employee["data"]["name"]
    text = (f"【测试资料】\n合同名称：{title}\n对方：{name}\n金额：100.00\n"
            f"履约日期：{end}\n履约事项：测试岗位工作")
    row = intake(client, text=text)
    row = post(client, f"/api/legal/records/{row['id']}/confirm", cmd(row,
        title=title, party=name, amount="100.00", due=end,
        obligation="测试岗位工作", confirmed=True))
    row, proof = legal_upload(client, row, body="【测试资料】双方已签劳动合同原件")
    row = post(client, f"/api/legal/records/{row['id']}/execution/sign", cmd(row,
        confirmed=True, signed_on="2026-09-14", method="paper",
        our_signer="测试我方签署人", counterparty_signer=name,
        evidence=[proof], note="已逐项核对虚构签署原件"))
    return row, proof


def link(client, employee, legal, *, start="2026-09-01", end="2026-10-15", version=None):
    return post(client, f"/api/people/employment/{employee['id']}/labor-contracts",
        {"key": key(), "version": employee["version"] if version is None else version,
         "legal_contract_id": legal["id"], "start_on": start, "end_on": end,
         "note": "本人已核对线下合同期限和签署资料", "confirmed": True})


def renew(client, previous, legal, *, start="2026-10-16", end="2027-10-15"):
    return post(client, f"/api/people/labor-contracts/{previous['id']}/renew",
        cmd(previous, legal_contract_id=legal["id"], start_on=start, end_on=end,
            note="本人已核对续签原件和新的合同期限", confirmed=True))


def scan(client):
    return post(client, "/api/reminders/people/refresh", {})


def test_signed_contract_link_and_expiry_reminder(client, setup):
    person = active(client)
    legal, _ = signed_for(client, person)
    linked = link(client, person, legal)
    assert linked["data"]["legal"]["source_sha256"] == legal["data"]["source_sha256"]
    assert linked["data"]["legal"]["signing_fingerprint"] == legal["data"]["execution"]["fingerprint"]
    listing = client.get(f"/api/people/employment/{person['id']}/labor-contracts").json()
    assert listing["items"][0]["source_check"]["current"]
    assert listing["items"][0]["status"] == "current"
    assert legal["id"] in [item["id"] for item in listing["candidates"]]
    notices = [r for r in scan(client) if r["data"]["source_type"] == "labor_contract"]
    expiry = next(r for r in notices if r["data"]["step"] == "expiry")
    assert expiry["data"]["due"] == "2026-10-15"
    assert expiry["data"]["status"] == "open"
    post(client, f"/api/reminders/people/{expiry['id']}/action?source=labor_contract",
         cmd(expiry, action="read"))
    assert client.get(f"/api/people/labor-contracts/{linked['id']}").json()["record"]["data"]["status"] == "current"
    exported = client.get("/api/people/export").json()
    restored = Store(setup[2] / "labor-restore", "people")
    restored.restore_empty(exported)
    assert restored.get(linked["id"])["data"] == linked["data"]


def test_unsigned_or_wrong_signer_and_duplicate_source_fail_closed(client):
    person = active(client)
    legal, _ = signed_for(client, person)
    linked = link(client, person, legal)
    post(client, f"/api/people/employment/{person['id']}/labor-contracts",
         {"key": key(), "version": person["version"], "legal_contract_id": legal["id"],
          "start_on": "2026-09-01", "end_on": "2026-10-15", "note": "重复绑定同一合同", "confirmed": True}, 409)
    other = active(client)
    post(client, f"/api/people/employment/{other['id']}/labor-contracts",
         {"key": key(), "version": other["version"], "legal_contract_id": legal["id"],
          "start_on": "2026-09-01", "end_on": "2026-10-15", "note": "错误关联其他员工", "confirmed": True}, 409)
    assert linked["data"]["status"] == "current"


def test_renewal_keeps_history_and_closes_old_expiry(client):
    person = active(client)
    legal, _ = signed_for(client, person)
    old = link(client, person, legal)
    assert any(r["data"].get("case_id") == old["id"] and r["data"].get("step") == "expiry"
               for r in scan(client))
    other, _ = signed_for(client, person, title="测试续签合同", end="2027-10-15")
    post(client, f"/api/people/labor-contracts/{old['id']}/renew",
         cmd(old, legal_contract_id=legal["id"], start_on="2026-10-16",
             end_on="2027-10-15", note="不得复用原合同", confirmed=True), 409)
    new = renew(client, old, other)
    old_detail = client.get(f"/api/people/labor-contracts/{old['id']}").json()["record"]
    assert old_detail["data"]["status"] == "renewed"
    assert old_detail["data"]["renewed_by"] == new["id"]
    assert new["data"]["previous_id"] == old["id"]
    notices = [r for r in scan(client) if r["data"]["source_type"] == "labor_contract"]
    assert next(r for r in notices if r["data"]["case_id"] == old["id"] and r["data"]["step"] == "expiry")["data"]["status"] == "closed"
    assert next(r for r in notices if r["data"]["case_id"] == new["id"] and r["data"]["step"] == "expiry")["data"]["status"] == "scheduled"


def test_expiry_end_requires_employee_original_and_does_not_change_employee_status(client):
    person = active(client)
    legal, _ = signed_for(client, person, end="2026-09-10")
    linked = link(client, person, legal, end="2026-09-10")
    scan(client)
    endpoint = f"/api/people/labor-contracts/{linked['id']}/end"
    post(client, endpoint, cmd(linked, result="expired", effective_on="2026-09-14",
        reason="线下到期情况已核对", evidence_ids=[], confirmed=True), 422)
    person = employee_upload(client, person)
    ended = post(client, endpoint, cmd(linked, result="expired", effective_on="2026-09-14",
        reason="线下到期情况已核对", evidence_ids=person["data"]["originals"][-1:], confirmed=True))
    assert ended["data"]["end_result"]["type"] == "expired"
    assert next(r for r in client.get("/api/people/records").json() if r["id"] == person["id"])["data"]["status"] == "active"
    assert next(r for r in scan(client) if r["data"].get("case_id") == linked["id"] and r["data"]["step"] == "expiry")["data"]["status"] == "closed"


def test_corrupt_signing_source_opens_warning_and_blocks_end(client, setup):
    person = active(client)
    legal, proof = signed_for(client, person)
    linked = link(client, person, legal)
    store = setup[1].state.domains["legal"].store
    with store.connect() as db:
        original = store.get(proof, db)
        original["data"]["content_base64"] = "YnJva2Vu"
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(original["data"]), proof))
    assert not client.get(f"/api/people/labor-contracts/{linked['id']}").json()["source_check"]["current"]
    notices = [r for r in scan(client) if r["data"]["source_type"] == "labor_contract"]
    assert next(r for r in notices if r["data"]["step"] == "source")["data"]["status"] == "open"
    person = employee_upload(client, person)
    post(client, f"/api/people/labor-contracts/{linked['id']}/end",
         cmd(linked, result="early", effective_on="2026-09-14", reason="签署依据已损坏",
             evidence_ids=person["data"]["originals"][-1:],
             legal_resolution_id=key(), confirmed=True), 409)


def test_early_end_requires_closed_matching_legal_decision_and_employee_evidence(client):
    person = active(client)
    legal, proof = signed_for(client, person)
    linked = link(client, person, legal)
    person = employee_upload(client, person)
    endpoint = f"/api/people/labor-contracts/{linked['id']}/end"
    body = cmd(linked, result="early", effective_on="2026-09-14",
        reason="本人已核对虚构提前解除事实", evidence_ids=person["data"]["originals"][-1:],
        legal_resolution_id=key(), confirmed=True)
    post(client, endpoint, body, 409)
    resolution = post(client, f"/api/legal/records/{legal['id']}/resolutions",
        cmd(legal, kind="termination", decision="terminate", reason="双方已核对虚构解除事实",
            impact="后续人事交接和财务事项另行办理", occurred_on="2026-09-14",
            evidence=[proof], confirmed=True))
    body["legal_resolution_id"] = resolution["id"]
    body["key"] = key()
    post(client, endpoint, body, 409)
    resolution = post(client, f"/api/legal/records/{legal['id']}/resolutions/{resolution['id']}/action",
        cmd(resolution, action="close", note="已核对签署和解除原件", evidence=[proof], confirmed=True))
    body["key"] = key()
    ended = post(client, endpoint, body)
    assert ended["data"]["end_result"]["legal_resolution_id"] == resolution["id"]
    assert ended["data"]["end_result"]["evidence"] == person["data"]["originals"][-1:]
    assert next(r for r in client.get("/api/people/records").json() if r["id"] == person["id"])["data"]["status"] == "active"
