"""Synthetic real-route expectations for stale legal decisions, not legal advice."""
from uuid import uuid4

from tests.test_legal_resolution import contract, create, upload, ROOT


def recheck(client, owner, previous, **changes):
    body = {
        "version": previous["version"], "key": str(uuid4()),
        "target_contract_id": owner["id"], "contract_version": owner["version"],
        "kind": previous["data"]["kind"], "decision": previous["data"]["decision"],
        "reason": "本人核对新版原件后，明确替代旧版决定。",
        "impact": "继续由本人核对本次业务事实，不自动改变合同或付款。",
        "occurred_on": "2026-09-14", "follow_up_due": "2026-09-14",
        "evidence": owner["data"].get("originals", []), "confirmed": True,
    }
    body.update(changes)
    return client.post(f"{ROOT}/{previous['data']['contract_id']}/resolutions/{previous['id']}/recheck", json=body), body


def test_stale_create_is_not_silently_bound_to_new_contract_version(client):
    owner = contract(client)
    changed, original = upload(client, owner)
    response = client.post(f"{ROOT}/{owner['id']}/resolutions", json={
        "version": owner["version"], "key": str(uuid4()), "kind": "exception",
        "decision": "hold", "reason": "旧表单不应沿用新版合同。", "impact": "需要本人重新核对。",
        "occurred_on": "2026-09-14", "evidence": [original], "confirmed": True,
    })
    assert response.status_code == 409, response.text
    assert client.get(f"{ROOT}/{changed['id']}/resolutions").json()["items"] == []


def test_recheck_replaces_stale_record_and_reminder_then_can_close(client):
    owner = contract(client)
    previous = create(client, owner, kind="dispute", decision="escalate", follow_up_due="2026-09-14")
    before = client.post("/api/reminders/legal/refresh", json={}).json()
    old_reminder = next(row for row in before if row["data"].get("case_id") == previous["id"])
    current, original = upload(client, owner)
    stale = client.get(f"{ROOT}/{owner['id']}/resolutions/{previous['id']}").json()
    assert stale["stale"] is True
    response, body = recheck(client, current, previous)
    assert response.status_code == 200, response.text
    fresh = response.json()
    assert fresh["data"]["contract_version"] == current["version"]
    assert fresh["data"]["status"] == "open"
    assert fresh["data"]["supersedes"]["resolution_id"] == previous["id"]
    retained = client.get(f"{ROOT}/{owner['id']}/resolutions/{previous['id']}").json()
    assert retained["data"]["status"] == "superseded"
    assert retained["data"]["replaced_by"]["resolution_id"] == fresh["id"]
    assert retained["data"]["history"][:-1] == previous["data"]["history"]
    assert retained["data"]["history"][-1]["action"] == "superseded"
    repeated = client.post(f"{ROOT}/{owner['id']}/resolutions/{previous['id']}/recheck", json=body)
    assert repeated.status_code == 200 and repeated.json() == fresh
    reminders = client.post("/api/reminders/legal/refresh", json={}).json()
    assert next(row for row in reminders if row["id"] == old_reminder["id"])["data"]["status"] == "closed"
    assert any(row["data"].get("case_id") == fresh["id"] and row["data"]["status"] == "open" for row in reminders)
    closed = client.post(f"{ROOT}/{current['id']}/resolutions/{fresh['id']}/action", json={
        "version": fresh["version"], "key": str(uuid4()), "action": "close",
        "note": "本人已核对当前原件和后续结果。", "evidence": [original], "confirmed": True,
    })
    assert closed.status_code == 200, closed.text
    assert closed.json()["data"]["status"] == "closed"
    assert client.get(f"{ROOT}/{current['id']}").json()["data"]["status"] == "active"


def test_open_resolution_prevents_contract_archive(client):
    owner = contract(client)
    create(client, owner, kind="dispute", decision="hold")
    completed = client.post(f"{ROOT}/{owner['id']}/complete", json={
        "version": owner["version"], "key": str(uuid4()), "note": "虚构履约结果，争议仍未处理。", "confirmed": True,
    })
    assert completed.status_code == 200, completed.text
    done = completed.json()
    refused = client.post(f"{ROOT}/{done['id']}/archive", json={
        "version": done["version"], "key": str(uuid4()), "note": "未结争议不应被普通归档掩盖。", "confirmed": True,
    })
    assert refused.status_code == 409, refused.text
    assert client.get(f"{ROOT}/{done['id']}").json()["data"]["status"] == "completed"


def test_stale_undated_open_resolution_becomes_recheck_reminder(client):
    owner = contract(client)
    previous = create(client, owner, follow_up_due=None)
    initial = client.post("/api/reminders/legal/refresh", json={}).json()
    assert not any(row["data"].get("case_id") == previous["id"] for row in initial)
    upload(client, owner)
    after = client.post("/api/reminders/legal/refresh", json={}).json()
    reminder = next((row for row in after if row["data"].get("case_id") == previous["id"]), None)
    assert reminder is not None, after
    assert reminder["data"]["source_type"] == "legal_resolution"
    assert reminder["data"]["status"] == "open"
    assert "版本已变化" in reminder["data"]["title"]
