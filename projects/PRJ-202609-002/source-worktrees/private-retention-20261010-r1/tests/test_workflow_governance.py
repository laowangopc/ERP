"""SOP governance is versioned, visible and fail-closed at publish time."""

from datetime import date
from uuid import uuid4

from tests.test_workflows import definition, post


def key():
    return str(uuid4())


def test_template_defaults_responsible_to_authenticated_owner_and_records_review(client):
    row = post(client, "/api/workflows/admin/templates", {
        "key": key(), "definition": definition(), "previous_id": None,
    })
    assert row["data"]["definition"]["responsible"] == "admin"
    assert row["data"]["definition"]["review_cycle_days"] == 180
    row = post(client, f"/api/workflows/admin/templates/{row['id']}/action", {
        "key": key(), "version": row["version"], "action": "publish",
        "confirmed": True, "note": "已核对负责人和复核周期",
    })
    governance = row["data"]["governance"]
    assert governance["responsible"] == "admin"
    assert governance["reviewed_by"] == "admin"
    assert governance["review_cycle_days"] == 180
    assert date.fromisoformat(governance["review_due"]) >= date.today()
    assert row["data"]["approval"]["governance"] == governance


def test_template_revision_can_change_governance_without_mutating_prior_version(client):
    spec = definition()
    first = post(client, "/api/workflows/admin/templates", {
        "key": key(), "definition": spec, "previous_id": None,
    })
    first = post(client, f"/api/workflows/admin/templates/{first['id']}/action", {
        "key": key(), "version": first["version"], "action": "publish",
        "confirmed": True, "note": "启用初版",
    })
    revised = dict(spec)
    revised.update({"responsible": "法务负责人", "policy_reference": "LEGAL-SOP-001",
                    "review_cycle_days": 30})
    second = post(client, "/api/workflows/admin/templates", {
        "key": key(), "definition": revised, "previous_id": first["id"],
    })
    second = post(client, f"/api/workflows/admin/templates/{second['id']}/edit", {
        "key": key(), "version": second["version"], "definition": revised,
    })
    second = post(client, f"/api/workflows/admin/templates/{second['id']}/action", {
        "key": key(), "version": second["version"], "action": "publish",
        "confirmed": True, "note": "启用新版并记录制度依据",
    })
    assert second["data"]["definition"]["responsible"] == "法务负责人"
    assert second["data"]["definition"]["policy_reference"] == "LEGAL-SOP-001"
    assert second["data"]["governance"]["review_cycle_days"] == 30
    old = client.get(f"/api/workflows/admin/templates/{first['id']}").json()
    assert old["data"]["definition"]["responsible"] == "admin"
    assert old["data"]["governance"]["review_cycle_days"] == 180


def test_governance_rejects_blank_owner_and_invalid_review_cycle(client):
    bad = definition()
    bad["responsible"] = "   "
    response = client.post("/api/workflows/admin/templates", json={
        "key": key(), "definition": bad, "previous_id": None,
    })
    assert response.status_code == 422


def test_active_template_review_is_explicit_and_due_state_is_visible(client, setup):
    spec = definition()
    spec["review_cycle_days"] = 1
    row = post(client, "/api/workflows/admin/templates", {
        "key": key(), "definition": spec, "previous_id": None,
    })
    row = post(client, f"/api/workflows/admin/templates/{row['id']}/action", {
        "key": key(), "version": row["version"], "action": "publish",
        "confirmed": True, "note": "启用后登记治理周期",
    })
    reviews = client.get("/api/workflows/admin/template-reviews")
    assert reviews.status_code == 200
    item = next(item for item in reviews.json() if item["template_id"] == row["id"])
    assert item["state"] == "upcoming" and item["review_due"] == "2026-09-15"

    setup[1].state.workflows["admin"].today = lambda: date(2026, 9, 16)
    item = next(item for item in client.get("/api/workflows/admin/template-reviews").json()
                if item["template_id"] == row["id"])
    assert item["state"] == "overdue" and item["days_until_due"] == -1

    reviewed = post(client, f"/api/workflows/admin/templates/{row['id']}/action", {
        "key": key(), "version": row["version"], "action": "review",
        "confirmed": True, "note": "本人复核步骤、负责人和制度依据",
    })
    assert reviewed["data"]["governance"]["reviewed_by"] == "admin"
    assert reviewed["data"]["governance"]["review_due"] == "2026-09-17"
    assert len(reviewed["data"]["governance_history"]) == 2
    assert reviewed["data"]["approval"]["note"] == "启用后登记治理周期"

    retired = post(client, f"/api/workflows/admin/templates/{row['id']}/action", {
        "key": key(), "version": reviewed["version"], "action": "retire",
        "confirmed": True, "note": "复核后停用测试模板",
    })
    assert retired["data"]["status"] == "retired"
    assert all(item["template_id"] != row["id"]
               for item in client.get("/api/workflows/admin/template-reviews").json())
    bad = definition()
    bad["review_cycle_days"] = 0
    response = client.post("/api/workflows/admin/templates", json={
        "key": key(), "definition": bad, "previous_id": None,
    })
    assert response.status_code == 422
