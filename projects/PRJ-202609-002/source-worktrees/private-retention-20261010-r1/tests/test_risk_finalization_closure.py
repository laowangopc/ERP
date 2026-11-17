"""Three synthetic expectations for risk-review to document-finalization linkage.

These tests record fictional operator decisions, not legal conclusions. Existing
product fixtures/helpers are imported unchanged; no storage fields are forged.
"""
import json
import os
from pathlib import Path
from uuid import uuid4

from tests.test_flows import TEXT, cmd, confirm, intake
from tests.test_legal_document_versions import final_body, finalize, path, view
from tests.admin_legal_test_inputs import evidence_file

# Parent tests/conftest.py is auto-loaded, including when run in isolation.


def observe(name, **values):
    target = evidence_file(name, "legal")
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(values, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def risk(client, row):
    response = client.get(f"/api/legal/records/{row['id']}/risk-review")
    assert response.status_code == 200, response.text
    return response.json()


def record_decisions(client, row, disposition, note):
    preview = risk(client, row)
    candidates = [item["id"] for item in preview["checks"] if item["status"] == "candidate"]
    response = client.post(f"/api/legal/records/{row['id']}/risk-review", json=cmd(row,
        confirmed=True, note=note,
        decisions=[{"check_id": identifier, "disposition": disposition,
                    "note": "虚构本人逐项核对记录，不是实际法律意见。"}
                   for identifier in candidates]))
    assert response.status_code == 200, response.text
    return response.json(), candidates


def candidate_contract(client):
    return confirm(client, intake(client, TEXT + "\n付款：验收后结算。\n争议：提交仲裁。"))


def test_deferred_risk_review_must_prevent_document_finalization(client, setup):
    row = candidate_contract(client)
    row, candidates = record_decisions(client, row, "deferred", "虚构问题尚待本人核对。")
    assert candidates and row["data"]["risk_review"]["status"] == "pending"
    before = setup[1].state.domains["legal"].store.export()
    proposal = view(client, row)
    response = client.post(path(row, "/finalize"), json=final_body(client, row))
    after = setup[1].state.domains["legal"].store.export()
    actual = client.get(f"/api/legal/records/{row['id']}").json()
    final_state = view(client, actual)
    observe("deferred_must_block", candidates=candidates, risk_status="pending",
        before_proposal=proposal["proposal"], actual_http=response.status_code,
        response=response.json(), final_state=final_state,
        business_store_unchanged=before == after,
        expected={"http": 409, "current_finalization": False, "business_store_unchanged": True})
    assert response.status_code == 409, "尚有deferred风险线索，实际却允许定稿。"
    assert before == after, "拒绝定稿不得新增业务、审计或命令记录。"
    assert not final_state["finalization"]["current"]


def test_changed_risk_decision_must_invalidate_retained_finalization(client):
    row = candidate_contract(client)
    row, candidates = record_decisions(client, row, "rejected", "虚构本人逐项处理全部线索。")
    assert candidates and row["data"]["risk_review"]["status"] == "reviewed"
    row = finalize(client, row)
    before = view(client, row)
    identity = before["finalization"]["record"]["id"]
    assert before["finalization"]["current"]
    row, _ = record_decisions(client, row, "deferred", "虚构重新核对，需要继续处理。")
    after = view(client, row)
    assert row["data"]["risk_review"]["status"] == "pending"
    observe("changed_opinion_must_invalidate", candidates=candidates,
        before_finalization=before["finalization"], changed_risk_review=row["data"]["risk_review"],
        after_state=after, old_finalization_id=identity,
        expected={"current_finalization": False, "retained_finalization_id": identity})
    assert not after["finalization"]["current"], "风险意见已重开，旧定稿实际仍显示当前有效。"
    assert after["finalization"]["record"]["id"] == identity, "旧定稿历史不能被删除。"


def test_explicitly_reviewed_no_candidate_control_can_finalize(client):
    row = confirm(client, intake(client))
    preview = risk(client, row)
    assert preview["candidate_count"] == 0
    row, candidates = record_decisions(client, row, "rejected", "虚构本人完整阅读，当前清单没有命中。")
    assert candidates == [] and row["data"]["risk_review"]["status"] == "reviewed"
    row = finalize(client, row)
    after = view(client, row)
    observe("explicit_no_candidate_control", risk_review=row["data"]["risk_review"],
        final_state=after, expected={"current_finalization": True})
    assert after["finalization"]["current"]
    assert row["data"]["status"] == "active", "定稿不应冒充合同履约办结。"
