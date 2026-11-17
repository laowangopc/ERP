from uuid import uuid4


ROOT = "/api/legal/records"


def contract(client, *, title="测试解除争议合同"):
    response = client.post("/api/legal/intake", json={
        "text": f"【测试资料】\n合同名称：{title}\n对方：测试公司甲\n金额：200.00\n履约日期：2026-09-30\n履约事项：测试履约",
        "key": str(uuid4()), "synthetic": True})
    assert response.status_code == 200, response.text
    row = response.json()
    response = client.post(f"{ROOT}/{row['id']}/confirm", json={
        "version": row["version"], "key": str(uuid4()), "title": title,
        "party": "测试公司甲", "amount": "200.00", "due": "2026-09-30",
        "obligation": "测试履约", "confirmed": True})
    assert response.status_code == 200, response.text
    return response.json()


def create(client, row, **changes):
    body = {"version": row["version"], "key": str(uuid4()), "kind": "termination",
            "decision": "terminate", "reason": "测试项目已停止，需记录解除决定。",
            "impact": "停止后续交付并由本人核对结算。", "occurred_on": "2026-09-14",
            "follow_up_due": "2026-09-20", "evidence": [], "confirmed": True}
    body.update(changes)
    response = client.post(f"{ROOT}/{row['id']}/resolutions", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def upload(client, row, content=b"synthetic termination evidence"):
    response = client.post(f"{ROOT}/{row['id']}/originals", content=content, headers={
        "content-type": "application/octet-stream", "x-command-key": str(uuid4()),
        "x-record-version": str(row["version"]), "x-file-name": "termination-note.txt",
        "x-change-reason": "resolution-evidence"})
    assert response.status_code == 200, response.text
    saved = response.json()
    return saved, saved["data"]["originals"][-1]


def action(client, contract_id, resolution, *, action_name, evidence=None, note="本人已核对本次操作"):
    response = client.post(f"{ROOT}/{contract_id}/resolutions/{resolution['id']}/action", json={
        "version": resolution["version"], "key": str(uuid4()), "action": action_name,
        "note": note, "evidence": evidence or [], "confirmed": True})
    return response


def test_resolution_records_human_termination_without_mutating_contract(client):
    row = contract(client)
    resolution = create(client, row)
    assert resolution["kind"] == "legal-resolution"
    assert resolution["data"]["status"] == "open"
    assert resolution["data"]["evidence_status"] == "missing"
    assert client.get(f"{ROOT}/{row['id']}").json()["data"]["status"] == "active"
    listing = client.get(f"{ROOT}/{row['id']}/resolutions").json()
    assert listing["schema"] == "legal-resolution/1"
    assert listing["items"][0]["decision"] == "terminate"
    assert "不会自动改变合同状态" in listing["notice"]


def test_close_requires_current_contract_and_verified_original(client):
    row = contract(client)
    resolution = create(client, row, kind="dispute", decision="escalate", reason="发生付款争议，需要升级。")
    blocked = action(client, row["id"], resolution, action_name="close")
    assert blocked.status_code == 409 and "至少上传" in blocked.json()["detail"]
    row, evidence_id = upload(client, row)
    blocked_stale = action(client, row["id"], resolution, action_name="close")
    assert blocked_stale.status_code == 409 and "版本或原文" in blocked_stale.json()["detail"]
    refreshed = client.get(f"{ROOT}/{row['id']}/resolutions/{resolution['id']}").json()
    assert refreshed["stale"] is True
    new = create(client, row, kind="dispute", decision="escalate", evidence=[evidence_id])
    closed = action(client, row["id"], new, action_name="close", evidence=[evidence_id])
    assert closed.status_code == 200, closed.text
    assert closed.json()["data"]["status"] == "closed"
    assert closed.json()["data"]["evidence"] == [evidence_id]


def test_reopen_preserves_history_and_allows_new_close(client):
    row = contract(client)
    row, evidence_id = upload(client, row)
    resolution = create(client, row, kind="exception", decision="waive", evidence=[evidence_id])
    closed = action(client, row["id"], resolution, action_name="close", evidence=[evidence_id])
    assert closed.status_code == 200
    reopened = action(client, row["id"], closed.json(), action_name="reopen")
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["data"]["status"] == "open"
    assert [event["action"] for event in reopened.json()["data"]["history"]] == ["created", "closed", "reopened"]
    closed_again = action(client, row["id"], reopened.json(), action_name="close", evidence=[evidence_id])
    assert closed_again.status_code == 200


def test_resolution_rejects_future_and_bad_follow_up_dates(client):
    row = contract(client)
    body = {"version": row["version"], "key": str(uuid4()), "kind": "exception", "decision": "hold",
            "reason": "测试异常记录", "impact": "等待人工核对", "occurred_on": "2026-09-15",
            "follow_up_due": "2026-09-14", "evidence": [], "confirmed": True}
    response = client.post(f"{ROOT}/{row['id']}/resolutions", json=body)
    assert response.status_code == 422 and "发生日期" in response.json()["detail"]
    body["occurred_on"] = "2026-09-13"
    body["follow_up_due"] = "2026-09-12"
    response = client.post(f"{ROOT}/{row['id']}/resolutions", json=body)
    assert response.status_code == 422 and "跟进日期" in response.json()["detail"]
    body["follow_up_due"] = "2026-09-14"
    response = client.post(f"{ROOT}/{row['id']}/resolutions", json=body)
    assert response.status_code == 200


def test_resolution_is_idempotent_and_rejects_cross_contract_evidence(client):
    row = contract(client)
    payload = {"version": row["version"], "key": str(uuid4()), "kind": "exception", "decision": "continue",
               "reason": "测试例外继续履行", "impact": "需持续观察", "occurred_on": "2026-09-14",
               "follow_up_due": None, "evidence": [], "confirmed": True}
    first = client.post(f"{ROOT}/{row['id']}/resolutions", json=payload)
    second = client.post(f"{ROOT}/{row['id']}/resolutions", json=payload)
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    other = contract(client, title="另一份测试合同")
    other, other_evidence = upload(client, other)
    bad_payload = {"version": row["version"], "key": str(uuid4()), "kind": "termination",
                   "decision": "terminate", "reason": "跨合同依据不应被接受。", "impact": "测试边界",
                   "occurred_on": "2026-09-14", "evidence": [other_evidence], "confirmed": True}
    bad = client.post(f"{ROOT}/{row['id']}/resolutions", json=bad_payload)
    assert bad.status_code == 409 and "原件核对" in bad.json()["detail"]


def test_resolution_requires_authenticated_write(client, setup):
    row = contract(client)
    client.headers.pop("x-csrf-token")
    response = client.post(f"{ROOT}/{row['id']}/resolutions", json={
        "version": row["version"], "key": str(uuid4()), "kind": "exception", "decision": "hold",
        "reason": "未授权测试", "impact": "不应写入", "occurred_on": "2026-09-14",
        "evidence": [], "confirmed": True})
    assert response.status_code == 403


def test_resolution_followup_is_a_durable_reminder_and_closes_from_source_state(client):
    row = contract(client)
    row, evidence_id = upload(client, row)
    resolution = create(client, row, follow_up_due="2026-09-14", evidence=[evidence_id])

    refreshed = client.post("/api/reminders/legal/refresh", json={})
    assert refreshed.status_code == 200, refreshed.text
    reminder = next(item for item in refreshed.json()
                    if item["data"].get("source_type") == "legal_resolution"
                    and item["data"].get("case_id") == resolution["id"])
    assert reminder["data"]["status"] == "open"
    assert reminder["data"]["source_contract_id"] == row["id"]
    assert reminder["data"]["step"] == "follow_up"

    # Reading the reminder is not a legal decision and must not close it.
    read = client.post(
        f"/api/reminders/legal/{reminder['id']}/action?source=legal_resolution",
        json={"key": str(uuid4()), "version": reminder["version"], "action": "read"},
    )
    assert read.status_code == 200, read.text
    still_open = next(item for item in client.post("/api/reminders/legal/refresh", json={}).json()
                      if item["id"] == reminder["id"])
    assert still_open["data"]["status"] == "open"

    closed = action(client, row["id"], resolution, action_name="close", evidence=[evidence_id])
    assert closed.status_code == 200, closed.text
    after = next(item for item in client.post("/api/reminders/legal/refresh", json={}).json()
                 if item["id"] == reminder["id"])
    assert after["data"]["status"] == "closed"


def test_external_review_requirement_has_owner_deadline_reminder_and_close_gate(client):
    row = contract(client, title="测试需外部复核合同")
    row, evidence_id = upload(client, row, b"synthetic external review evidence")
    resolution = create(client, row, kind="dispute", decision="escalate",
                        responsible_party="测试外部复核方", responsible_due="2026-09-20",
                        requires_external_review=True, evidence=[evidence_id])
    assert resolution["data"]["external_review"]["status"] == "pending"
    blocked = action(client, row["id"], resolution, action_name="close", evidence=[evidence_id])
    assert blocked.status_code == 409 and "外部专业复核" in blocked.json()["detail"]
    refreshed = client.post("/api/reminders/legal/refresh", json={})
    assert refreshed.status_code == 200
    reminder = next(item for item in refreshed.json()
                    if item["data"].get("source_type") == "legal_resolution"
                    and item["data"].get("case_id") == resolution["id"])
    assert reminder["data"]["step"] == "external_review"
    assert "外部专业复核" in reminder["data"]["title"]
    review = client.post(f"{ROOT}/{row['id']}/resolutions/{resolution['id']}/review", json={
        "version": resolution["version"], "key": str(uuid4()), "reviewer": "测试外部复核方",
        "reference": "TEST-REVIEW-01", "outcome": "已完成虚构合同事实复核，仍需本人决定后续动作。",
        "reviewed_on": "2026-09-14", "evidence": [evidence_id], "confirmed": True})
    assert review.status_code == 200, review.text
    saved = review.json()
    assert saved["data"]["external_review"]["status"] == "completed"
    assert saved["data"]["history"][-1]["action"] == "external_review_completed"
    closed = action(client, row["id"], saved, action_name="close", evidence=[evidence_id])
    assert closed.status_code == 200, closed.text


def test_external_review_requires_a_deadline(client):
    row = contract(client, title="测试外部复核门禁")
    response = client.post(f"{ROOT}/{row['id']}/resolutions", json={
        "version": row["version"], "key": str(uuid4()), "kind": "termination",
        "decision": "terminate", "reason": "需要外部复核的虚构解除决定。",
        "impact": "等待复核后由本人决定下一步。", "occurred_on": "2026-09-14",
        "responsible_party": "测试复核方", "requires_external_review": True,
        "evidence": [], "confirmed": True})
    assert response.status_code == 422 and "责任期限" in response.json()["detail"]
