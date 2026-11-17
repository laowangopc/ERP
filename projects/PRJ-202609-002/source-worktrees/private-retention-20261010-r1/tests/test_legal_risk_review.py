from uuid import uuid4


def intake(client, text):
    response = client.post("/api/legal/intake", json={
        "text": "【测试资料】\n" + text,
        "key": str(uuid4()),
        "synthetic": True,
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_local_clause_review_returns_line_evidence_without_full_source(client):
    source_text = "合同名称：测试服务\n对方：甲方\n付款：验收后付款。\n发生违约金和赔偿。\n争议提交仲裁。\n交付地点：测试地点。\n其他说明：" + "补充条款。" * 60
    row = intake(client, source_text)

    response = client.get(f"/api/legal/records/{row['id']}/risk-review")
    assert response.status_code == 200
    review = response.json()
    assert review["schema"] == "contract-risk-review/1"
    assert review["candidate_count"] >= 3
    assert review["status"] == "pending"
    assert review["stale"] is False
    assert review["data_boundary"].startswith("仅扫描本地")
    payment = next(item for item in review["checks"] if item["id"] == "payment")
    assert payment["status"] == "candidate"
    assert payment["evidence"][0]["line"] == 4
    assert "付款" in payment["evidence"][0]["quote"]
    assert payment["evidence"][0]["quote"] != ("【测试资料】 " + source_text.replace("\n", " "))


def test_review_evidence_stays_on_matching_line_and_deduplicates_same_line(client):
    row = intake(client, "合同名称：测试服务\n付款：验收后付款。\n违约金按约定办理。\n争议提交仲裁。")
    review = client.get(f"/api/legal/records/{row['id']}/risk-review").json()
    payment = next(item for item in review["checks"] if item["id"] == "payment")
    assert len(payment["evidence"]) == 1
    assert payment["evidence"][0]["quote"] == "付款：验收后付款。"
    assert "合同名称" not in payment["evidence"][0]["quote"]
    assert "违约金" not in payment["evidence"][0]["quote"]


def test_review_requires_every_candidate_and_preserves_human_decisions(client):
    row = intake(client, "合同名称：测试服务\n付款：月结。\n自动续期。\n争议由仲裁解决。")
    review = client.get(f"/api/legal/records/{row['id']}/risk-review").json()
    candidates = [item["id"] for item in review["checks"] if item["status"] == "candidate"]
    assert len(candidates) >= 3

    incomplete = client.post(f"/api/legal/records/{row['id']}/risk-review", json={
        "version": row["version"], "key": str(uuid4()), "confirmed": True,
        "note": "只处理部分线索",
        "decisions": [{"check_id": candidates[0], "disposition": "deferred", "note": "需要逐条看原文"}],
    })
    assert incomplete.status_code == 409

    saved = client.post(f"/api/legal/records/{row['id']}/risk-review", json={
        "version": row["version"], "key": str(uuid4()), "confirmed": True,
        "note": "已按原件逐条核对，保留专业复核事项",
        "decisions": [{"check_id": check_id,
                       "disposition": "deferred" if check_id == candidates[-1] else "rejected",
                       "note": "已看原文，暂按人工记录处理"} for check_id in candidates],
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["risk_review"]["status"] == "pending"
    after = client.get(f"/api/legal/records/{row['id']}/risk-review").json()
    assert after["status"] == "pending"
    assert {item["check_id"] for item in after["decisions"]} == set(candidates)
    assert after["reviewed"]["by"] == "admin"


def test_review_can_be_closed_only_after_no_deferred_candidates(client):
    row = intake(client, "合同名称：测试服务\n付款：月结。\n")
    review = client.get(f"/api/legal/records/{row['id']}/risk-review").json()
    candidates = [item["id"] for item in review["checks"] if item["status"] == "candidate"]
    assert candidates
    response = client.post(f"/api/legal/records/{row['id']}/risk-review", json={
        "version": row["version"], "key": str(uuid4()), "confirmed": True,
        "note": "逐项看过原文并记录处理",
        "decisions": [{"check_id": check_id, "disposition": "rejected", "note": "已核对，无需保留线索"}
                      for check_id in candidates],
    })
    assert response.status_code == 200
    assert response.json()["data"]["risk_review"]["status"] == "reviewed"


def test_review_is_read_only_until_human_submit_and_requires_auth(client):
    row = intake(client, "合同名称：测试服务\n付款：月结。\n")
    assert client.get(f"/api/legal/records/{row['id']}").json()["data"].get("risk_review") is None
    client.headers.pop("x-csrf-token")
    response = client.post(f"/api/legal/records/{row['id']}/risk-review", json={
        "version": row["version"], "key": str(uuid4()), "confirmed": True,
        "note": "未经页面确认", "decisions": [],
    })
    assert response.status_code == 403
