"""Supplement relationships are human records, not replacement or legal-effect decisions."""
import base64
from copy import deepcopy
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.store import encoded
from tests.conftest import PASSWORD
from tests.test_flows import TEXT, cmd, confirm, intake, key, post

SUPPLEMENT = TEXT.replace("测试办公服务", "测试补充协议") + "\n补充事项：增加测试交付资料；其他关系由本人对照完整原件核对。"


def base(client, suffix=""):
    return confirm(client, intake(client, TEXT + suffix))


def supplement(client, parent, *, text=SUPPLEMENT, document=False):
    if document:
        return post(client, "/api/legal/documents/intake", {"filename": "测试补充协议.txt",
            "content_base64": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "synthetic": True, "key": key(), "base_contract_id": parent["id"]})
    return intake(client, text, base_contract_id=parent["id"])


def related(client, record):
    response = client.get(f"/api/legal/records/{record['id']}/related-contracts")
    assert response.status_code == 200, response.text
    return response.json()


def review_body(record, parent):
    return cmd(record, confirmed=True, base_version=parent["version"],
               base_source_sha256=parent["data"]["source_sha256"], note="本人对照原合同原件核对本次关联记录。")


def review(client, record, parent, *, body=None, status=200):
    return post(client, f"/api/legal/records/{record['id']}/base-contract/review",
                body or review_body(record, parent), status)


def frozen(client, setup):
    return deepcopy(setup[1].state.domains["legal"].store.export())


def damage(setup, record, **values):
    store = setup[1].state.domains["legal"].store
    with store.connect() as db:
        current = store.get(record["id"], db)
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded({**current["data"], **values}), record["id"]))


@pytest.mark.parametrize("document", [False, True])
def test_supplement_intake_and_confirmation_preserve_parent_and_existing_checks(client, document):
    parent = base(client)
    before = deepcopy(parent)
    checks = [row for row in client.get("/api/legal/checks").json() if row["id"] == parent["id"]]
    assert checks
    child = supplement(client, parent, document=document)
    assert child["id"] != parent["id"] and child["data"]["status"] == "draft"
    assert child["data"]["base_contract_id"] == parent["id"] and child["data"]["previous_id"] is None
    snapshot = child["data"]["base_contract_snapshot"]
    assert snapshot["id"] == parent["id"] and snapshot["version"] == parent["version"]
    assert snapshot["source_sha256"] == parent["data"]["source_sha256"]
    assert snapshot["fields"] == parent["data"]["fields"]
    child = confirm(client, child)
    assert client.get(f"/api/legal/records/{parent['id']}").json() == before
    assert [row for row in client.get("/api/legal/checks").json() if row["id"] == parent["id"]] == checks
    assert child["data"]["status"] == "active" and not child["data"].get("execution")
    if document:
        original = client.get(f"/api/legal/documents/{child['id']}/original")
        assert original.status_code == 200 and original.content == SUPPLEMENT.encode("utf-8")
        assert original.headers["x-content-sha256"] == sha256(original.content).hexdigest()
    parent_view, child_view = related(client, parent), related(client, child)
    assert parent_view["base_contract"] is None
    assert any(row["id"] == child["id"] for row in parent_view["supplements"])
    assert child_view["base_contract"]["current"] and child_view["base_contract"]["id"] == parent["id"]


@pytest.mark.parametrize("document", [False, True])
def test_same_body_for_different_parents_never_mixes_supplement_identity(client, document):
    first, second = base(client, "\n原合同测试甲。"), base(client, "\n原合同测试乙。")
    a, b = supplement(client, first, document=document), supplement(client, second, document=document)
    assert a["id"] != b["id"]
    again = supplement(client, first, document=document)
    assert (again["id"], again["version"]) == (a["id"], a["version"])
    assert a["data"]["base_contract_id"] == first["id"] and b["data"]["base_contract_id"] == second["id"]


@pytest.mark.parametrize("route", ["/api/legal/intake", "/api/legal/documents/intake"])
def test_ambiguous_replacement_and_supplement_intake_is_atomic(client, setup, route):
    parent = base(client)
    body = {"text": SUPPLEMENT} if route.endswith("/legal/intake") else {
        "filename": "测试补充协议.txt", "content_base64": base64.b64encode(SUPPLEMENT.encode()).decode()}
    body.update(synthetic=True, key=key(), previous_id=parent["id"], base_contract_id=parent["id"])
    before = frozen(client, setup)
    post(client, route, body, 409)
    assert frozen(client, setup) == before


@pytest.mark.parametrize("invalid", ["missing", "draft", "other_kind", "corrupt_source", "missing_fields"])
def test_invalid_parent_cannot_create_an_orphan_supplement(client, setup, invalid):
    parent = intake(client) if invalid == "draft" else base(client)
    if invalid == "missing": parent = {"id": "missing-synthetic-contract"}
    elif invalid == "other_kind":
        parent = setup[1].state.domains["legal"].store.create("synthetic-other", {"value": "synthetic-only"}, key())
    elif invalid == "corrupt_source": damage(setup, parent, source_sha256="0" * 64)
    elif invalid == "missing_fields": damage(setup, parent, fields=None)
    before = frozen(client, setup)
    post(client, "/api/legal/intake", {"text": SUPPLEMENT, "synthetic": True, "key": key(),
         "base_contract_id": parent["id"]}, 404 if invalid == "missing" else 409)
    assert frozen(client, setup) == before


def test_parent_changes_require_explicit_recheck_before_confirming_supplement(client, setup):
    parent = base(client)
    child = supplement(client, parent)
    parent = post(client, f"/api/legal/records/{parent['id']}/reschedule",
                  cmd(parent, due="2026-09-20", reason="测试原合同跟进日期调整"))
    before = frozen(client, setup)
    post(client, f"/api/legal/records/{child['id']}/confirm", cmd(child, title="测试补充协议", party="测试公司甲",
        amount="200.00", due="2026-09-15", obligation="交付测试材料", confirmed=True), 409)
    assert frozen(client, setup) == before
    assert not related(client, child)["base_contract"]["current"]
    child = review(client, child, parent)
    history = child["data"]["base_contract_history"]
    assert len(history) == 1 and history[0]["by"] == "admin" and history[0]["at"] and history[0]["note"]
    assert history[0]["before"]["version"] == parent["version"] - 1
    assert history[0]["after"]["version"] == parent["version"]
    assert confirm(client, child)["data"]["status"] == "active"


@pytest.mark.parametrize("invalid", ["stale_child", "stale_parent", "wrong_hash", "unconfirmed", "reassign"])
def test_invalid_recheck_keeps_all_contracts_events_and_commands_unchanged(client, setup, invalid):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    body = review_body(child, parent)
    if invalid == "stale_child": body["version"] -= 1
    elif invalid == "stale_parent": body["base_version"] += 1
    elif invalid == "wrong_hash": body["base_source_sha256"] = "0" * 64
    elif invalid == "unconfirmed": body["confirmed"] = False
    else: body["base_contract_id"] = "different-synthetic-parent"
    before = frozen(client, setup)
    review(client, child, parent, body=body, status=422 if invalid in {"unconfirmed", "reassign"} else 409)
    assert frozen(client, setup) == before


def test_current_opinion_replay_is_idempotent_and_keeps_prior_rechecks(client):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    original_body = review_body(child, parent)
    once = review(client, child, parent, body=original_body)
    assert review(client, child, parent, body=original_body) == once
    parent = post(client, f"/api/legal/records/{parent['id']}/reschedule", cmd(parent, due="2026-09-21", reason="第二次测试调整"))
    child = review(client, once, parent)
    assert len(child["data"]["base_contract_history"]) == 2
    assert child["data"]["base_contract_history"][0] == once["data"]["base_contract_history"][0]


def test_replacing_supplement_only_supersedes_its_previous_version(client):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    child = review(client, child, parent)
    updated = confirm(client, intake(client, SUPPLEMENT + "\n新增测试版本说明。", previous_id=child["id"]))
    assert updated["data"]["base_contract_id"] == parent["id"]
    assert updated["data"]["base_contract_snapshot"] == child["data"]["base_contract_snapshot"]
    assert updated["data"]["base_contract_history"] == child["data"]["base_contract_history"]
    assert client.get(f"/api/legal/records/{parent['id']}").json() == parent
    assert client.get(f"/api/legal/records/{child['id']}").json()["data"]["status"] == "superseded"
    siblings = related(client, parent)["supplements"]
    assert {item["id"] for item in siblings} == {child["id"], updated["id"]}


@pytest.mark.parametrize("status", ["completed", "archived", "superseded"])
def test_readonly_supplement_cannot_write_new_association_opinion(client, setup, status):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    damage(setup, child, status=status)
    before = frozen(client, setup)
    review(client, child, parent, status=409)
    assert frozen(client, setup) == before


def test_source_damage_or_malformed_snapshot_is_reported_not_silently_current(client, setup):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    damage(setup, parent, source_sha256="0" * 64)
    assert not related(client, child)["base_contract"]["current"]
    before = frozen(client, setup)
    review(client, child, parent, status=409)
    assert frozen(client, setup) == before
    damage(setup, child, base_contract_snapshot={"version": "invalid-synthetic-state"})
    assert not related(client, child)["base_contract"]["current"]


def test_base_contract_remains_independent_after_supplement_completion(client):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    child = post(client, f"/api/legal/records/{child['id']}/complete", cmd(child, confirmed=True, note="测试补充事项实际完成。"))
    assert child["data"]["status"] == "completed"
    assert client.get(f"/api/legal/records/{parent['id']}").json() == parent


def test_association_get_and_write_require_existing_authentication_and_csrf(client, setup):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    anonymous = TestClient(setup[1], base_url="http://127.0.0.1")
    assert anonymous.get(f"/api/legal/records/{child['id']}/related-contracts").status_code == 401
    assert anonymous.post(f"/api/legal/records/{child['id']}/base-contract/review", json=review_body(child, parent)).status_code == 401
    token = client.headers.pop("x-csrf-token")
    try:
        before = frozen(client, setup)
        review(client, child, parent, status=403)
        assert frozen(client, setup) == before
    finally:
        client.headers["x-csrf-token"] = token


def test_relationship_and_history_survive_app_restart_without_new_identity(client, setup):
    parent = base(client)
    child = confirm(client, supplement(client, parent, document=True))
    child = review(client, child, parent)
    expected = related(client, child)
    restarted = TestClient(create_app(setup[2], password="ignored-existing-synthetic-password"), base_url="http://127.0.0.1")
    login = restarted.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert login.status_code == 200
    restarted.headers["x-csrf-token"] = login.json()["csrf"]
    assert related(restarted, child) == expected
    assert restarted.get(f"/api/legal/records/{child['id']}").json() == child
    assert restarted.get(f"/api/legal/documents/{child['id']}/original").content == SUPPLEMENT.encode("utf-8")


@pytest.mark.parametrize("invalid", ["review_list", "review_string", "status_list", "status_dict",
                                     "fields_list", "field_title_list", "field_amount_list"])
def test_corrupt_parent_metadata_is_readable_as_stale_and_rejected_atomically(client, setup, invalid):
    parent = base(client)
    child = supplement(client, parent)
    if invalid.startswith("review_"):
        changes = {"review": ["human-confirmed"] if invalid == "review_list" else "human-confirmed"}
    elif invalid.startswith("status_"):
        changes = {"status": ["active"] if invalid == "status_list" else {"state": "active"}}
    elif invalid == "fields_list":
        changes = {"fields": ["synthetic-invalid-fields"]}
    else:
        field = "title" if invalid == "field_title_list" else "amount"
        changes = {"fields": {**parent["data"]["fields"], field: ["synthetic-invalid-value"]}}
    damage(setup, parent, **changes)
    before = frozen(client, setup)
    view = related(client, child)["base_contract"]
    assert view["current"] is False and view["current_snapshot"] is None
    post(client, "/api/legal/intake", {"text": SUPPLEMENT + "\n另一份合成补充正文。", "synthetic": True,
         "key": key(), "base_contract_id": parent["id"]}, 409)
    review(client, child, parent, status=409)
    assert frozen(client, setup) == before


@pytest.mark.parametrize("invalid", ["status_list", "wrong_parent", "empty_fields", "hash_list", "bool_version"])
def test_corrupt_saved_reference_cannot_be_confirmed_rechecked_or_carried_into_replacement(client, setup, invalid):
    parent = base(client)
    child = supplement(client, parent)
    saved = deepcopy(child["data"]["base_contract_snapshot"])
    field, value = {"status_list": ("status", ["active"]), "wrong_parent": ("id", "another-synthetic-parent"),
                    "empty_fields": ("fields", {}), "hash_list": ("source_sha256", ["0" * 64]),
                    "bool_version": ("version", True)}[invalid]
    saved[field] = value
    damage(setup, child, base_contract_snapshot=saved)
    before = frozen(client, setup)
    assert related(client, child)["base_contract"]["current"] is False
    post(client, f"/api/legal/records/{child['id']}/confirm", cmd(child, title="测试补充协议", party="测试公司甲",
         amount="200.00", due="2026-09-15", obligation="交付测试材料", confirmed=True), 409)
    review(client, child, parent, status=409)
    assert frozen(client, setup) == before
    damage(setup, child, status="active")
    before = frozen(client, setup)
    post(client, "/api/legal/intake", {"text": SUPPLEMENT + "\n合成替换版本。", "synthetic": True,
         "key": key(), "previous_id": child["id"]}, 409)
    assert frozen(client, setup) == before


@pytest.mark.parametrize("invalid_id", ["", [], {}])
def test_corrupt_reference_identifier_never_degrades_to_unrelated_root_contract(client, setup, invalid_id):
    parent = base(client)
    child = supplement(client, parent)
    damage(setup, child, base_contract_id=invalid_id)
    before = frozen(client, setup)
    response = client.get(f"/api/legal/records/{child['id']}/related-contracts")
    assert response.status_code == 409, response.text
    post(client, f"/api/legal/records/{child['id']}/confirm", cmd(child, title="测试补充协议", party="测试公司甲",
         amount="200.00", due="2026-09-15", obligation="交付测试材料", confirmed=True), 409)
    review(client, child, parent, status=409)
    assert frozen(client, setup) == before


@pytest.mark.parametrize("invalid_fields", [["synthetic-invalid-fields"], "synthetic-invalid-fields"])
def test_corrupt_supplement_fields_do_not_crash_parent_relationship_listing(client, setup, invalid_fields):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    damage(setup, child, fields=invalid_fields)
    before = frozen(client, setup)
    item = next(row for row in related(client, parent)["supplements"] if row["id"] == child["id"])
    assert item["title"] == "待核对的补充协议" and item["association_current"] is False
    review(client, child, parent, status=409)
    assert frozen(client, setup) == before


@pytest.mark.parametrize("invalid_history", [[None], [{"note": "未验证的合成历史"}]])
def test_corrupt_history_is_retained_but_never_extended_or_carried_forward(client, setup, invalid_history):
    parent = base(client)
    child = confirm(client, supplement(client, parent))
    damage(setup, child, base_contract_history=invalid_history)
    before = frozen(client, setup)
    assert related(client, child)["base_contract"]["current"] is False
    review(client, child, parent, status=409)
    post(client, "/api/legal/intake", {"text": SUPPLEMENT + "\n测试新版本。", "synthetic": True,
         "key": key(), "previous_id": child["id"]}, 409)
    assert frozen(client, setup) == before
