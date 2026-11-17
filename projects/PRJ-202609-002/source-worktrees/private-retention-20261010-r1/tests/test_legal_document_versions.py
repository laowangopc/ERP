"""Explicit document finalization is distinct from signature facts and fulfillment."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from core.store import encoded
from tests.test_flows import TEXT, cmd, confirm, intake, post
from tests.test_legal_milestones import upload as upload_original
from tests.test_legal_clause_review import pair, preview, opinion, overall


def path(row, suffix=""):
    return f"/api/legal/records/{row['id']}/document-versions" + suffix


def view(client, row):
    response = client.get(path(row))
    assert response.status_code == 200, response.text
    return response.json()


def upload(client, row, body="【测试资料】验收签收及付款回执"):
    row, original_id = upload_original(client, row, body)
    assert isinstance(original_id, str), "The existing upload helper returns an owned reference, not metadata."
    response = client.get(f"/api/legal/records/{row['id']}/milestones")
    assert response.status_code == 200, response.text
    original = next(item for item in response.json()["originals"] if item["id"] == original_id)
    assert original["owner_id"] == row["id"] and "error" not in original
    return row, original


def final_body(client, row, **changes):
    proposal = view(client, row)["proposal"]
    return cmd(row, confirmed=True, full_document_checked=True,
               source_sha256=proposal.get("source_sha256") or "0" * 64,
               review_fingerprint=proposal.get("review_fingerprint") or "0" * 64,
               note="本人对照完整测试正文及原件确认此稿。", **changes)


def finalize(client, row):
    return post(client, path(row, "/finalize"), final_body(client, row))


def sign(client, row, original):
    return post(client, f"/api/legal/records/{row['id']}/execution/sign", cmd(row,
        confirmed=True, signed_on="2026-09-14", method="paper", our_signer="测试本人",
        counterparty_signer="测试对方", evidence=[original["id"]], note="虚构线下签署结果。"))


def signed_body(client, row, originals, **changes):
    value = view(client, row)
    final = value["finalization"]["record"] or {}
    signing = value["execution"]["record"] or {}
    body = cmd(row, confirmed=True, pages_checked=True,
        finalization_id=final.get("id", str(uuid4())),
        signing_event_id=signing.get("event_id", signing.get("at", "missing")),
        signed_originals=[original["id"] for original in originals],
        note="本人逐页核对虚构签署文件与定稿对应。")
    return {**body, **changes}


def ready_signed(client):
    row = finalize(client, confirm(client, intake(client)))
    row, original = upload(client, row, "【测试资料】合同已签原件第一页，测试双方签署。")
    return sign(client, row, original), original


def accept_revision(client, row):
    for change in preview(client, row)["clause_comparison"]["changes"]:
        row = opinion(client, row, preview(client, row)["clause_comparison"], change)
    return overall(client, row)


def atomic(client, setup, row, suffix, body, expected=409):
    store = setup[1].state.domains["legal"].store
    before = store.export()
    response = client.post(path(row, suffix), json=body)
    assert response.status_code == expected, response.text
    assert store.export() == before, "Rejected operation changed records, audit events or commands."


def corrupt(setup, row, **values):
    store = setup[1].state.domains["legal"].store
    value = {**store.get(row["id"])["data"], **values}
    with store.connect() as db:
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(value), row["id"]))


def test_draft_fields_final_and_signature_are_separate(client):
    row = intake(client)
    value = view(client, row)
    assert value["stage"] == "draft" and not value["proposal"]["ready"]
    row = confirm(client, row)
    value = view(client, row)
    assert value["stage"] == "reviewed" and value["proposal"]["ready"]
    assert not value["finalization"]["current"] and not value["signed"]["current"]
    assert row["data"]["status"] == "active"


def test_new_upload_adapter_reads_real_owned_metadata(client):
    row = confirm(client, intake(client))
    row, original = upload(client, row, "【测试资料】已签文件适配回归。")
    assert original["id"] in row["data"]["originals"]
    assert original["filename"] and original["owner_id"] == row["id"]
    response = client.get(f"/api/legal/records/{row['id']}/originals/{original['id']}")
    assert response.status_code == 200 and response.content.decode("utf-8") == "【测试资料】已签文件适配回归。"


def test_signature_fact_does_not_implicitly_finalize_or_match(client):
    row = confirm(client, intake(client))
    row, original = upload(client, row, "【测试资料】线下已签原件，仅登记事实。")
    row = sign(client, row, original)
    value = view(client, row)
    assert value["execution"]["current"] and value["stage"] == "reviewed"
    assert not value["finalization"]["current"] and not value["signed"]["current"]


def test_explicit_finalization_preserves_identified_human_history(client):
    row = finalize(client, confirm(client, intake(client)))
    value = view(client, row)
    record = value["finalization"]["record"]
    assert value["stage"] == "finalized" and value["finalization"]["current"]
    assert record["actor"] == "admin" and record["at"] and record["id"]
    assert record["source_sha256"] == row["data"]["source_sha256"]
    assert record["full_document_checked"] is True
    assert len(record["fingerprint"]) == 64
    assert value["history"][0]["action"] == "finalize"
    assert row["data"]["status"] == "active", "Document finalization is not fulfillment completion."


@pytest.mark.parametrize("field,value,expected", [
    ("source_sha256", "0" * 64, 409), ("review_fingerprint", "0" * 64, 409),
    ("full_document_checked", False, 422), ("confirmed", False, 422),
    ("note", "", 422), ("version", 999, 409),
], ids=['wrong-source', 'wrong-review', 'incomplete-document', 'unconfirmed', 'empty-note', 'stale-version'])
def test_finalization_bad_or_unconfirmed_request_is_atomic(client, setup, field, value, expected):
    row = confirm(client, intake(client))
    body = {**final_body(client, row), field: value}
    atomic(client, setup, row, "/finalize", body, expected)


def test_finalize_idempotent_and_changed_retry_atomic(client, setup):
    row = confirm(client, intake(client))
    body = final_body(client, row)
    first = post(client, path(row, "/finalize"), body)
    assert post(client, path(row, "/finalize"), body) == first
    assert len(view(client, first)["history"]) == 1
    atomic(client, setup, first, "/finalize", {**body, "note": "同一请求改内容。"})


def test_unprocessed_or_only_partial_revision_cannot_finalize(client, setup):
    _, row = pair(client)
    atomic(client, setup, row, "/finalize", final_body(client, row))
    diff = preview(client, row)["clause_comparison"]
    row = opinion(client, row, diff, diff["changes"][0])
    atomic(client, setup, row, "/finalize", final_body(client, row))


@pytest.mark.parametrize("disposition", ["rejected", "deferred"])
def test_nonaccepted_overall_cannot_finalize(client, setup, disposition):
    _, row = pair(client)
    for change in preview(client, row)["clause_comparison"]["changes"]:
        row = opinion(client, row, preview(client, row)["clause_comparison"], change)
    row = overall(client, row, disposition)
    atomic(client, setup, row, "/finalize", final_body(client, row))


def test_all_clauses_and_overall_accept_enable_finalization(client):
    _, row = pair(client)
    row = finalize(client, accept_revision(client, row))
    assert view(client, row)["finalization"]["current"]


def test_new_opinion_invalidates_old_final_without_erasing_it(client):
    _, row = pair(client)
    row = finalize(client, accept_revision(client, row))
    identity = view(client, row)["finalization"]["record"]["id"]
    comparison = preview(client, row)["clause_comparison"]
    row = opinion(client, row, comparison, comparison["changes"][0], note="重新核对并补充说明。")
    value = view(client, row)
    assert value["stage"] == "needs_review" and not value["finalization"]["current"]
    assert value["finalization"]["record"]["id"] == identity and len(value["history"]) == 1


def test_signed_confirmation_requires_current_final(client, setup):
    row = confirm(client, intake(client))
    row, original = upload(client, row, "【测试资料】线下签署事实文件。")
    row = sign(client, row, original)
    atomic(client, setup, row, "/confirm-signed", signed_body(client, row, [original]))


@pytest.mark.parametrize("field,value,expected", [
    ("finalization_id", str(uuid4()), 409), ("signing_event_id", str(uuid4()), 409),
    ("pages_checked", False, 422), ("signed_originals", [], 422), ("confirmed", False, 422),
], ids=['wrong-finalization', 'wrong-signing-event', 'unchecked-pages', 'missing-originals', 'unconfirmed'])
def test_signed_confirmation_invalid_binding_atomic(client, setup, field, value, expected):
    row, original = ready_signed(client)
    atomic(client, setup, row, "/confirm-signed", signed_body(client, row, [original], **{field: value}), expected)


def test_signed_foreign_unselected_or_duplicate_original_atomic(client, setup):
    row, original = ready_signed(client)
    foreign = confirm(client, intake(client, TEXT + "\n另一个合同的资料。"))
    foreign, alien = upload(client, foreign)
    atomic(client, setup, row, "/confirm-signed", signed_body(client, row, [alien]))
    row, unrelated = upload(client, row, "【测试资料】本合同其他履约资料，不是本次签署依据。")
    atomic(client, setup, row, "/confirm-signed", signed_body(client, row, [unrelated]))
    atomic(client, setup, row, "/confirm-signed", signed_body(client, row, [original, original]))


def test_unchanged_source_cannot_masquerade_as_signed_file(client, setup):
    row = finalize(client, confirm(client, intake(client)))
    row, original = upload(client, row, row["data"]["source"])
    row = sign(client, row, original)
    assert view(client, row)["execution"]["current"], "Do not rewrite the registered offline fact."
    atomic(client, setup, row, "/confirm-signed", signed_body(client, row, [original]))


def test_explicit_signed_match_is_identified_and_idempotent(client):
    row, original = ready_signed(client)
    body = signed_body(client, row, [original])
    first = post(client, path(row, "/confirm-signed"), body)
    assert post(client, path(row, "/confirm-signed"), body) == first
    value = view(client, first)
    record = value["signed"]["record"]
    assert value["stage"] == "signed" and value["signed"]["current"]
    assert record["finalization_id"] == value["finalization"]["record"]["id"]
    assert record["signing_event_id"] == first["data"]["execution"]["event_id"]
    assert record["signed_originals"] == [original["id"]] and record["pages_checked"] is True
    assert [h["action"] for h in value["history"]] == ["finalize", "confirm_signed"]


def test_signature_revoke_invalidates_match_preserves_history(client):
    row, original = ready_signed(client)
    row = post(client, path(row, "/confirm-signed"), signed_body(client, row, [original]))
    identity = view(client, row)["signed"]["record"]["id"]
    row = post(client, f"/api/legal/records/{row['id']}/execution/revoke", cmd(row,
               confirmed=True, evidence=[original["id"]], note="虚构签署登记更正，保留原历史。"))
    value = view(client, row)
    assert not value["signed"]["current"] and value["signed"]["record"]["id"] == identity
    assert value["finalization"]["current"] and len(value["history"]) == 2


def test_withdraw_final_keeps_real_signing_fact_and_old_signed_match(client):
    row, original = ready_signed(client)
    row = post(client, path(row, "/confirm-signed"), signed_body(client, row, [original]))
    previous = deepcopy(view(client, row)["signed"]["record"])
    row = post(client, path(row, "/withdraw-final"), cmd(row, confirmed=True, note="本人撤回测试定稿，另行准备新稿。"))
    value = view(client, row)
    assert value["stage"] == "reviewed" and value["execution"]["current"]
    assert not value["finalization"]["current"] and not value["signed"]["current"]
    assert value["signed"]["record"] == previous
    assert [h["action"] for h in value["history"]] == ["finalize", "confirm_signed", "withdraw_final"]


def test_replacement_does_not_inherit_final_or_signed_status(client, setup):
    old, original = ready_signed(client)
    old = post(client, path(old, "/confirm-signed"), signed_body(client, old, [original]))
    new = confirm(client, intake(client, TEXT + "\n新版本正文。", previous_id=old["id"]))
    assert view(client, new)["history"] == [] and view(client, new)["stage"] == "reviewed"
    historical = view(client, old)
    assert not historical["editable"] and historical["finalization"]["record"]
    assert historical["signed"]["record"] and not historical["signed"]["current"]
    atomic(client, setup, old, "/withdraw-final", cmd(old, confirmed=True, note="被替代的历史不能继续办理。"))


def test_supplement_base_change_requires_recheck_and_new_final(client):
    base = confirm(client, intake(client))
    row = confirm(client, intake(client, TEXT + "\n【测试资料】独立补充协议。", base_contract_id=base["id"]))
    row = finalize(client, row)
    original_id = view(client, row)["finalization"]["record"]["id"]
    base, _ = upload(client, base, "【测试资料】原合同新增原件。")
    value = view(client, row)
    assert not value["proposal"]["ready"] and not value["finalization"]["current"]
    row = post(client, f"/api/legal/records/{row['id']}/base-contract/review", cmd(row,
        confirmed=True, base_version=base["version"], base_source_sha256=base["data"]["source_sha256"],
        note="本人重新对照原合同核对补充协议关联。"))
    row = finalize(client, row)
    value = view(client, row)
    assert value["finalization"]["current"] and value["finalization"]["record"]["id"] != original_id
    assert len(value["history"]) == 2


@pytest.mark.parametrize("corruption", ["source", "previous", "history"])
def test_corrupt_source_previous_or_history_fail_closed(client, setup, corruption):
    previous, row = pair(client)
    row = finalize(client, accept_revision(client, row))
    if corruption == "source":
        corrupt(setup, row, source=row["data"]["source"] + "损坏字节")
    elif corruption == "previous":
        corrupt(setup, previous, source=previous["data"]["source"] + "损坏字节")
    else:
        ledger = deepcopy(row["data"]["document_versions"])
        ledger["history"] = "malformed"
        corrupt(setup, row, document_versions=ledger)
    value = view(client, row)
    assert value["stage"] == "needs_review" and not value["finalization"]["current"]
    assert not value["proposal"]["ready"]
    atomic(client, setup, row, "/finalize", final_body(client, row))


def test_authentication_and_csrf_are_required(client, setup):
    row = confirm(client, intake(client))
    stranger = TestClient(setup[1], base_url="http://127.0.0.1")
    assert stranger.get(path(row)).status_code == 401
    body = final_body(client, row)
    token = client.headers.pop("x-csrf-token")
    try:
        atomic(client, setup, row, "/finalize", body, 403)
    finally:
        client.headers["x-csrf-token"] = token
