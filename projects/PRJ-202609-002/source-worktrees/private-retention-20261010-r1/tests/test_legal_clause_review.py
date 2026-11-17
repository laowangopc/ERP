"""Exact source locations and independent human decisions for contract revisions."""
from copy import deepcopy
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from core.legal_revision_diff import build_diff
from core.store import encoded
from tests.conftest import PASSWORD
from tests.test_flows import TEXT, cmd, confirm, intake, key, post


OLD = TEXT + "\n第1条 交付\n交付原定测试资料。\n第2条 付款\n验收后十日内支付测试金额。\n"
NEW = TEXT + "\n第1条 交付\n交付新增测试资料。\n第2条 付款\n验收后二十日内支付测试金额。\n"


def row(identity, source):
    return {"id": identity, "kind": "contract", "version": 1,
            "data": {"status": "draft", "source": source,
                     "source_sha256": sha256(source.encode("utf-8")).hexdigest()}}


def compare(old=OLD, new=NEW):
    return build_diff(row("old", old), row("new", new))["clause_comparison"]


def pair(client, old=OLD, new=NEW, *, active=True):
    previous = confirm(client, intake(client, old))
    current = intake(client, new, previous_id=previous["id"])
    if active:
        current = confirm(client, current)
        review = client.get(f"/api/legal/records/{current['id']}/risk-review")
        assert review.status_code == 200, review.text
        candidates = [item['id'] for item in review.json()['checks'] if item['status'] == 'candidate']
        current = post(client, f"/api/legal/records/{current['id']}/risk-review", cmd(current,
            confirmed=True, note='虚构本人完整核对风险线索；本组测试继续独立检查版本意见。',
            decisions=[{'check_id': identifier, 'disposition': 'rejected',
                        'note': '虚构本人逐项处理，不构成实际法律意见。'} for identifier in candidates]))
    return previous, current


def preview(client, current):
    return client.get(f"/api/legal/records/{current['id']}/revision-diff").json()


def opinion_body(current, comparison, disposition="accepted", note="人工对照两份测试原文核对本项。"):
    return cmd(current, confirmed=True, comparison_fingerprint=comparison["comparison_fingerprint"],
               disposition=disposition, note=note)


def opinion(client, current, comparison, change, **values):
    return post(client, f"/api/legal/records/{current['id']}/revision-diff/clauses/{change['id']}/review",
                opinion_body(current, comparison, **values))


def overall(client, current, disposition="accepted", *, status=200):
    diff = preview(client, current)
    return post(client, f"/api/legal/records/{current['id']}/revision-diff/review",
                cmd(current, confirmed=True, comparison_fingerprint=diff["comparison_fingerprint"],
                    disposition=disposition, note="逐项对照测试原件后记录总体处理。"), status=status)


def mutate(client, setup, current, **values):
    store = setup[1].state.domains["legal"].store
    data = {**store.get(current["id"])["data"], **values}
    with store.connect() as db:
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(data), current["id"]))


def test_numbered_clauses_have_exact_multiline_raw_source_locations():
    value = compare(OLD.replace("\n", "\r\n"), NEW.replace("\n", "\r\n"))
    assert value["mode"] == "numbered_clauses" and value["available"]
    assert value["change_count"] == 2
    assert len({c["id"] for c in value["changes"]}) == 2
    for change in value["changes"]:
        assert change["kind"] == "changed"
        for name, source in (("previous", OLD.replace("\n", "\r\n")),
                             ("current", NEW.replace("\n", "\r\n"))):
            location = change[name]
            exact = source[location["char_start"]:location["char_end"]]
            assert exact == location["excerpt"]
            assert location["sha256"] == sha256(exact.encode("utf-8")).hexdigest()
            assert source[:location["char_start"]].count("\n") + 1 == location["line_start"]
            assert location["line_end"] >= location["line_start"]


def test_preamble_change_is_not_silently_dropped():
    value = compare(OLD, NEW.replace("测试公司甲", "测试公司乙"))
    assert value["change_count"] == 3
    assert any(c["label"] == "前言" for c in value["changes"])


def test_chinese_and_arabic_same_number_are_aligned_without_claiming_legal_equivalence():
    value = compare(OLD.replace("第1条", "第一条"), NEW)
    assert value["mode"] == "numbered_clauses"
    assert value["change_count"] == 2
    assert all(c["kind"] == "changed" for c in value["changes"])
    assert "编号" in value["notice"]


def test_insert_remove_and_move_are_distinct_and_insertion_does_not_fake_moves():
    old = TEXT + "\n第1条 甲\n测试原条款甲。\n第2条 乙\n测试原条款乙。\n第3条 丙\n测试原条款丙。\n"
    added = old.replace("第2条", "第4条 新增\n新增测试条款。\n第2条")
    assert [c["kind"] for c in compare(old, added)["changes"]] == ["added"]
    removed = old.replace("第2条 乙\n测试原条款乙。\n", "")
    assert [c["kind"] for c in compare(old, removed)["changes"]] == ["removed"]
    moved = TEXT + "\n第2条 乙\n测试原条款乙。\n第1条 甲\n测试原条款甲。\n第3条 丙\n测试原条款丙。\n"
    changes = compare(old, moved)["changes"]
    assert changes and all(c["kind"] == "moved" and c["moved"] for c in changes)


@pytest.mark.parametrize("old,new", [
    (TEXT, TEXT + "\n新增未编号测试内容。"),
    (OLD.replace("第2条", "第1条"), NEW.replace("第2条", "第1条")),
    (OLD, TEXT + "\n当前版本无可靠编号。"),
])
def test_unreliable_numbering_uses_honest_raw_fragments(old, new):
    value = compare(old, new)
    assert value["mode"] == "source_fragments" and value["changes"]
    assert "正文变更" in value["changes"][0]["label"]
    assert "编号" in value["notice"]
    for change in value["changes"]:
        for name, source in (("previous", old), ("current", new)):
            loc = change[name]
            if loc:
                assert source[loc["char_start"]:loc["char_end"]] == loc["excerpt"]


def test_excerpt_bounds_do_not_hide_full_identity_or_unreviewed_changes():
    old = TEXT + "\n第1条 正文\n" + "原测试正文。" * 700
    new = old + "结尾变化甲。"
    value = compare(old, new)
    assert value["changes"][0]["current"]["truncated"]
    assert len(value["changes"][0]["current"]["excerpt"]) <= 2001
    changed = compare(old, new[:-2] + "乙。")
    assert value["comparison_fingerprint"] != changed["comparison_fingerprint"]
    assert value["changes"][0]["id"] != changed["changes"][0]["id"]


def test_too_many_changes_never_expose_partial_coverage_as_acceptance_ready():
    old = TEXT + "\n" + "".join(f"第{i}条 原文\n原文测试{i}。\n" for i in range(1, 102))
    new = old.replace("原文测试", "修订测试")
    value = compare(old, new)
    assert value["available"] is False
    assert value["change_count"] == 101 and value["changes"] == []
    assert "原件" in value["reason"]


def test_mutable_record_version_is_not_source_or_change_identity():
    previous, current = row("old", OLD), row("new", NEW)
    before = build_diff(previous, current)["clause_comparison"]
    current["version"] += 3
    after = build_diff(previous, current)["clause_comparison"]
    assert before["comparison_fingerprint"] == after["comparison_fingerprint"]
    assert [c["id"] for c in before["changes"]] == [c["id"] for c in after["changes"]]


def test_overall_acceptance_is_atomic_and_blocked_until_each_change_is_accepted(client, setup):
    _, current = pair(client)
    store = setup[1].state.domains["legal"].store
    before = store.export()
    overall(client, current, status=409)
    assert store.export() == before
    comparison = preview(client, current)["clause_comparison"]
    current = opinion(client, current, comparison, comparison["changes"][0])
    overall(client, current, status=409)
    current = opinion(client, current, comparison, comparison["changes"][1])
    current = overall(client, current)
    assert preview(client, current)["status"] == "reviewed"
    assert current["data"]["status"] == "active"  # no signing/closing side effect
    assert "execution" not in current["data"]


@pytest.mark.parametrize("disposition", ["rejected", "deferred"])
def test_overall_acceptance_cannot_override_nonaccepted_individual_opinion(client, disposition):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    for change in comparison["changes"]:
        current = opinion(client, current, comparison, change, disposition=disposition)
    overall(client, current, status=409)
    assert not preview(client, current)["clause_comparison"]["all_accepted"]


def test_individual_opinion_history_and_edit_invalidates_overall_acceptance(client):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    for change in comparison["changes"]:
        current = opinion(client, current, comparison, change)
    current = overall(client, current)
    current = opinion(client, current, comparison, comparison["changes"][0], disposition="rejected",
                      note="复核发现本项应退回重新修改。")
    result = preview(client, current)
    assert result["status"] == "pending" and result["reviewed"] is None
    assert result["historical_review"]["disposition"] == "accepted"
    change = result["clause_comparison"]["changes"][0]
    assert change["reviewed"]["disposition"] == "rejected"
    assert change["reviewed"]["by"] == "admin" and change["reviewed"]["at"]
    assert len(change["history"]) == 2
    assert change["history"][0]["disposition"] == "accepted"


def test_changed_source_retains_old_opinions_but_not_as_current_approvals(client, setup):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    current = opinion(client, current, comparison, comparison["changes"][0])
    revised_text = NEW + "\n第3条 新增\n新的测试条件。"
    mutate(client, setup, current, source=revised_text, source_sha256=sha256(revised_text.encode()).hexdigest())
    result = preview(client, current)["clause_comparison"]
    assert result["stale"] and result["reviewed_count"] == 0
    assert all(c["reviewed"] is None for c in result["changes"])
    current = opinion(client, current, result, result["changes"][0])
    saved = current["data"]["clause_revision_review"]
    assert saved["prior_comparisons"][0]["comparison_fingerprint"] == comparison["comparison_fingerprint"]
    assert len(saved["prior_comparisons"][0]["decisions"]) == 1


@pytest.mark.parametrize("case", ["fingerprint", "unknown", "version", "unconfirmed", "empty_note"])
def test_rejected_clause_commands_are_atomic(client, setup, case):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    body = opinion_body(current, comparison)
    identity = comparison["changes"][0]["id"]
    expected = 409
    if case == "fingerprint": body["comparison_fingerprint"] = "0" * 64
    elif case == "unknown": identity = "0" * 64
    elif case == "version": body["version"] += 1
    elif case == "unconfirmed": body["confirmed"] = False; expected = 422
    elif case == "empty_note": body["note"] = "  "; expected = 422
    store = setup[1].state.domains["legal"].store
    before = store.export()
    post(client, f"/api/legal/records/{current['id']}/revision-diff/clauses/{identity}/review", body, status=expected)
    assert store.export() == before


@pytest.mark.parametrize("status", ["completed", "archived", "superseded"])
def test_readonly_contract_cannot_save_either_clause_or_overall_review(client, setup, status):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    mutate(client, setup, current, status=status)
    post(client, f"/api/legal/records/{current['id']}/revision-diff/clauses/{comparison['changes'][0]['id']}/review",
         opinion_body(current, comparison), status=409)
    overall(client, current, disposition="deferred", status=409)


def test_draft_can_record_review_without_confirming_or_signing_contract(client):
    _, current = pair(client, active=False)
    comparison = preview(client, current)["clause_comparison"]
    current = opinion(client, current, comparison, comparison["changes"][0])
    assert current["data"]["status"] == "draft"
    assert current["data"]["clause_revision_review"]["decisions"]


def test_clause_retry_is_idempotent_but_same_key_different_clause_is_rejected(client):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    body = opinion_body(current, comparison)
    url = f"/api/legal/records/{current['id']}/revision-diff/clauses/{comparison['changes'][0]['id']}/review"
    once = post(client, url, body)
    assert post(client, url, body) == once
    assert len(preview(client, once)["clause_comparison"]["changes"][0]["history"]) == 1
    other = url.replace(comparison["changes"][0]["id"], comparison["changes"][1]["id"])
    post(client, other, body, status=409)


def test_clause_authentication_csrf_and_damaged_source_do_not_write(client, setup):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    url = f"/api/legal/records/{current['id']}/revision-diff/clauses/{comparison['changes'][0]['id']}/review"
    body = opinion_body(current, comparison)
    anonymous = TestClient(setup[1], base_url="http://127.0.0.1")
    assert anonymous.post(url, json=body).status_code == 401
    no_csrf = TestClient(setup[1], base_url="http://127.0.0.1")
    no_csrf.cookies.update(client.cookies)
    assert no_csrf.post(url, json=body).status_code == 403
    mutate(client, setup, current, source=NEW + "无哈希变更")
    post(client, url, body, status=409)


def test_oversized_comparison_cannot_be_accepted(client):
    old = TEXT + "\n" + "".join(f"第{i}条 原文\n原文测试{i}。\n" for i in range(1, 102))
    _, current = pair(client, old, old.replace("原文测试", "修订测试"))
    overall(client, current, status=409)


def test_clause_decisions_and_history_survive_real_app_restart(client, setup):
    from app import create_app
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    current = opinion(client, current, comparison, comparison["changes"][0])
    current = opinion(client, current, comparison, comparison["changes"][0], disposition="deferred")
    expected = deepcopy(preview(client, current)["clause_comparison"])
    restarted = TestClient(create_app(setup[2], password="ignored-existing-identity"), base_url="http://127.0.0.1")
    login = restarted.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert login.status_code == 200
    restarted.headers["x-csrf-token"] = login.json()["csrf"]
    assert preview(restarted, current)["clause_comparison"] == expected


@pytest.mark.parametrize("broken", ["source_hash", "actor", "history"])
def test_incomplete_persisted_opinion_is_not_a_current_approval(client, setup, broken):
    _, current = pair(client)
    comparison = preview(client, current)["clause_comparison"]
    for change in comparison["changes"]:
        current = opinion(client, current, comparison, change)
    current = overall(client, current)
    saved = deepcopy(current["data"]["clause_revision_review"])
    if broken == "source_hash": saved["previous_source_sha256"] = "0" * 64
    elif broken == "actor": saved["decisions"][comparison["changes"][0]["id"]]["by"] = ""
    else: saved["decisions"][comparison["changes"][0]["id"]]["history"] = []
    mutate(client, setup, current, clause_revision_review=saved)
    result = preview(client, current)
    assert not result["clause_comparison"]["all_accepted"] and result["status"] == "pending"
    overall(client, current, status=409)


def test_identical_versions_still_require_explicit_overall_confirmation(client, setup):
    previous, current = pair(client)
    # Public identical re-import is deduped. This explicit synthetic stored-state
    # edge exercises distinct restored/legacy version identities without changing
    # the production intake rule or weakening the human-confirmation assertions.
    assert previous["id"] != current["id"]
    # Intake normalizes outer whitespace. Reuse the exact stored source rather
    # than inventing an additional trailing-newline difference in the fixture.
    mutate(client, setup, current, source=previous["data"]["source"],
           source_sha256=previous["data"]["source_sha256"])
    comparison = preview(client, current)["clause_comparison"]
    assert comparison["change_count"] == 0
    assert preview(client, current)["status"] == "pending"
    current = overall(client, current)
    assert preview(client, current)["status"] == "reviewed"


def test_public_identical_reimport_keeps_identity_and_cannot_fake_a_revision(client, setup):
    previous = confirm(client, intake(client, OLD))
    duplicate = intake(client, OLD, previous_id=previous["id"])
    assert duplicate["id"] == previous["id"] and duplicate["version"] == previous["version"]
    assert preview(client, duplicate)["available"] is False
    # An unavailable comparison intentionally has no fingerprint. Send a
    # well-formed synthetic one so the request reaches the server's guard.
    store = setup[1].state.domains["legal"].store
    before = deepcopy(store.export())
    post(client, f"/api/legal/records/{duplicate['id']}/revision-diff/review",
         cmd(duplicate, confirmed=True, comparison_fingerprint="0" * 64,
             disposition="accepted", note="无上一版时不得伪造修订总体接受。"), status=409)
    assert store.export() == before
