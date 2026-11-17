"""Bounded human-reviewed comparison for successive contract versions."""

from hashlib import sha256

from core.legal_revision_diff import build_diff
from tests.test_flows import TEXT, cmd, confirm, intake, key, post


def _row(object_id, source):
    return {"id": object_id, "kind": "contract", "version": 1,
            "data": {"source": source, "source_sha256": sha256(source.encode("utf-8")).hexdigest(),
                     "status": "draft"}}


def test_revision_diff_refuses_oversized_line_comparison():
    old = _row("old", "合同正文\n" + "条款\n" * 2000)
    current = _row("new", old["data"]["source"] + "新增条款\n")
    result = build_diff(old, current)
    assert result["available"] is False
    assert "人工核对" in result["reason"]
    assert result["previous"]["line_count"] == 2001


def test_revision_diff_marks_hidden_lines_and_clipped_characters():
    old = _row("old", "合同正文\n" + "既有条款。" * 4)
    current = _row("new", old["data"]["source"] + "\n" + "\n".join(f"新增条款{i}" for i in range(20)))
    result = build_diff(old, current)
    assert result["available"] is True
    assert result["truncated"] is True
    assert result["hunks"][0]["new_omitted"] == 4

    long_line = _row("newer", old["data"]["source"] + "\n" + "新增内容" * 100)
    result = build_diff(old, long_line)
    assert result["truncated"] is True
    assert result["hunks"][0]["new_omitted"] == 0
    assert result["hunks"][0]["new_lines"][0].endswith("…")


def test_contract_without_previous_version_has_no_fake_diff(client):
    row = confirm(client, intake(client))
    result = client.get(f"/api/legal/records/{row['id']}/revision-diff")
    assert result.status_code == 200
    body = result.json()
    assert body["available"] is False
    assert body["status"] == "pending"
    assert "上一版" in body["reason"]


def test_revision_diff_is_bounded_and_keeps_version_metadata(client):
    old = confirm(client, intake(client))
    revised = intake(client, TEXT + "\n付款应在验收后十日内完成。\n新增审计配合义务。", previous_id=old["id"])
    result = client.get(f"/api/legal/records/{revised['id']}/revision-diff")
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["available"] is True
    assert body["previous"]["id"] == old["id"]
    assert body["current"]["id"] == revised["id"]
    assert body["current"]["stage"] == "草稿"
    assert body["change_count"] >= 1
    assert any("新增审计" in line for hunk in body["hunks"] for line in hunk["new_lines"])
    assert all(len(line) <= 361 for hunk in body["hunks"] for line in hunk["old_lines"] + hunk["new_lines"])
    assert len(body["comparison_fingerprint"]) == 64


def test_revision_review_requires_exact_fingerprint_and_keeps_human_disposition(client):
    old = confirm(client, intake(client))
    revised = intake(client, TEXT + "\n修订付款条件", previous_id=old["id"])
    before = client.get(f"/api/legal/records/{revised['id']}/revision-diff").json()
    revised = confirm(client, revised)
    stale = {"version": revised["version"], "key": key(), "confirmed": True,
             "comparison_fingerprint": "0" * 64,
             "disposition": "accepted", "note": "错误的比较指纹不能直接确认。"}
    assert client.post(f"/api/legal/records/{revised['id']}/revision-diff/review", json=stale).status_code == 409
    current = client.get(f"/api/legal/records/{revised['id']}/revision-diff").json()
    saved = post(client, f"/api/legal/records/{revised['id']}/revision-diff/review", {
        "version": revised["version"], "key": key(), "confirmed": True,
        "comparison_fingerprint": current["comparison_fingerprint"],
        "disposition": "deferred", "note": "交由法务按签署版逐条复核。"})
    assert saved["data"]["revision_review"]["status"] == "pending"
    assert saved["data"]["revision_review"]["reviewed"]["by"] == "admin"
    after = client.get(f"/api/legal/records/{revised['id']}/revision-diff").json()
    assert after["status"] == "pending"
    assert after["reviewed"]["disposition"] == "deferred"


def test_revision_diff_does_not_ignore_damaged_source_or_unauthenticated_access(client, setup):
    from fastapi.testclient import TestClient
    anonymous = TestClient(setup[1], base_url="http://127.0.0.1")
    row = confirm(client, intake(client))
    assert anonymous.get(f"/api/legal/records/{row['id']}/revision-diff").status_code == 401
    old = client.get(f"/api/legal/records/{row['id']}").json()
    store = setup[1].state.domains["legal"].store
    from core.store import encoded
    with store.connect() as db:
        data = {**old["data"], "source": old["data"]["source"] + "损坏"}
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(data), row["id"]))
    assert client.get(f"/api/legal/records/{row['id']}/revision-diff").status_code == 409
