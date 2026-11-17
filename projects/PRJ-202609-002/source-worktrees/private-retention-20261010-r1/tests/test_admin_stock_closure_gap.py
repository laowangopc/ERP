"""Three fictional stock checks against unchanged, frozen product sources.

These are expected-behavior probes, not a production repair. Existing fixture
and stock preparation helpers are imported without modifying any original test.
"""
import json
import os
from pathlib import Path

from tests.conftest import setup, client  # noqa: F401: pytest fixture reuse
from tests.test_stock import BASE, opening
from tests.admin_legal_test_inputs import evidence_file


def evidence(name, payload):
    target = evidence_file(name, "admin")
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def projections(c):
    token_response = c.post("/api/tools/token/admin")
    assert token_response.status_code == 200, token_response.text
    tool_response = c.post("/api/admin/tools/run", json={"name": "admin.review_checks"},
                           headers={"Authorization": "Bearer " + token_response.json()["token"]})
    assert tool_response.status_code == 200, tool_response.text
    reply_response = c.post("/api/agents/admin/ask", json={"question": "行政有哪些待办？", "synthetic": True})
    assert reply_response.status_code == 200, reply_response.text
    return tool_response.json(), reply_response.json()


def test_low_stock_is_visible_in_admin_checks_and_answer_with_native_record_lookup(client):
    stock = opening(client, "1", minimum="2", target="10")
    before = client.get(BASE + "/" + stock["id"]).json()
    tool, reply = projections(client)
    after = client.get(BASE + "/" + stock["id"]).json()
    matches = [item for item in tool["items"] if item.get("id") == stock["id"]]
    citations = [item for item in reply["evidence"] if item.get("id") == stock["id"]]
    evidence("low-stock", {"stock": before, "tool": tool, "reply": reply,
                           "native_lookup_path": BASE + "/" + stock["id"],
                           "after": after, "matched_tool_items": matches, "matched_answer_evidence": citations})
    assert before == after, "Read-only queries must not change native stock facts."
    assert before["item"]["id"] == stock["id"] and before["quantity"] == "1"
    assert before["item"]["data"]["replenishment"]["status"] == "open"
    missing = []
    if not matches:
        missing.append("admin.review_checks omitted the actual low-stock record")
    if not citations:
        missing.append("admin answer omitted the exact native stock lookup reference")
    if "没有发现需要跟进" in reply["answer"]:
        missing.append("admin answer incorrectly reported no pending follow-up")
    if matches and not any("补货" in item.get("message", "") for item in matches):
        missing.append("stock follow-up lacks an actionable replenishment message")
    assert not missing, "; ".join(missing)


def test_sufficient_stock_does_not_create_false_admin_followup(client):
    stock = opening(client, "10", minimum="2", target="10")
    before = client.get(BASE + "/" + stock["id"]).json()
    tool, reply = projections(client)
    after = client.get(BASE + "/" + stock["id"]).json()
    evidence("sufficient-stock", {"stock": before, "tool": tool, "reply": reply, "after": after})
    assert before == after and before["quantity"] == "10"
    assert before["item"]["data"]["replenishment"]["status"] == "closed"
    assert not any(item.get("id") == stock["id"] for item in tool["items"])
    assert not any(item.get("id") == stock["id"] for item in reply["evidence"])


def test_native_stock_reminder_source_and_materialized_attention_are_present(client, setup):
    stock = opening(client, "1", minimum="2", target="10")
    service = setup[1].state.domains["people_admin"]
    with service.admin.connect() as db:
        sources = service.stock.reminder_sources(db)
    refreshed = client.post("/api/reminders/admin/refresh", json={})
    assert refreshed.status_code == 200, refreshed.text
    attention_response = client.get("/api/reminders/admin/attention")
    assert attention_response.status_code == 200, attention_response.text
    reminders = [row for row in refreshed.json()
                 if row["data"].get("source_type") == "stock" and row["data"].get("case_id") == stock["id"]]
    attention = attention_response.json()
    evidence("native-stock-reminder", {"stock_id": stock["id"], "sources": sources,
                                     "reminders": reminders, "attention": attention})
    matching = [source for source in sources if source["id"] == stock["id"]]
    assert len(matching) == 1 and matching[0]["data"]["steps"]["low_stock"]["status"] == "pending"
    assert len(reminders) == 1 and reminders[0]["data"]["status"] == "open"
    assert any(item.get("reminder_id") == reminders[0]["id"] for item in attention["items"]), (
        "Existing native stock reminder must be visible in the bounded attention queue."
    )
