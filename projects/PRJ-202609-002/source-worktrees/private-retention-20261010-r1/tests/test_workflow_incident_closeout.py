"""SOP exceptions must be resolved before closure; current review never erases origin."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest
from core.store import Conflict, encoded
from core.workflow_catalog import catalog
from core.workflow_models import CaseAction, IncidentCreate
from tests.test_workflows import action, case, command, complete, post, template

DOMAINS = ("finance", "legal", "people", "admin")


def spec():
    return {"code": "SYN-EXCEPTION", "name": "虚构异常结案核对", "purpose": "只核对本机合成流程，不办理外部业务",
        "materials": [{"key": "reference", "label": "核对依据", "kind": "text"}],
        "steps": [{"key": "review", "title": "核对办理结果", "instructions": "保留实际人工核对依据", "materials": ["reference"]}]}


@pytest.fixture(params=DOMAINS)
def wf(request, client, setup):
    domain = request.param
    base = "/api/workflows/" + domain
    engine = setup[1].state.workflows[domain]
    return client, base, engine


def ready(wf):
    c, base, _ = wf
    definition = spec()
    definition["code"] = "SYN-EXCEPTION-" + uuid4().hex[:12]
    row = case(c, template(c, base, spec=definition), base, materials={"reference": "SYN-本机虚构核对原件"})
    return complete(c, row, "review", base)


def report(wf, row, kind="blocked"):
    c, base, _ = wf
    return post(c, base + f'/cases/{row["id"]}/incidents', command(row,
        kind=kind, step=row["data"]["definition"]["steps"][0]["key"], note="虚构原件核对仍有未处理问题", confirmed=True))


def change_incident(wf, row, incident, operation, status=200, **fields):
    c, base, _ = wf
    return post(c, base + f'/cases/{row["id"]}/incidents/{incident["id"]}/action',
        command(incident, action=operation, note="本人对照当前合成办理记录核对处理结果", confirmed=True,
            evidence=[{"description": "SYN-人工核对结果与当前材料一致"}], **fields), status)


@pytest.mark.parametrize("state", ["open", "retry_pending", "human_takeover"])
def test_unresolved_exception_blocks_close_without_changing_case_or_history(wf, state):
    c, base, engine = wf
    row = ready(wf)
    incident = report(wf, row)
    if state != "open":
        incident = change_incident(wf, row, incident, "retry" if state == "retry_pending" else "takeover")
    before = engine.store.export()
    action(c, row, "close", base, status=409)
    summary = c.get(base + f'/cases/{row["id"]}/closeout').json()
    assert summary["unresolved_incident_count"] == 1
    assert summary["archive_ready"] is False
    assert any("异常" in text for text in summary["blockers"])
    assert engine.store.export() == before
    assert engine.case(row["id"])["data"]["status"] == "active"
    assert engine.incident(incident["id"])["data"]["status"] == state


def test_explicit_current_review_resolves_old_exception_preserves_origin_and_allows_close(wf):
    c, base, engine = wf
    row = ready(wf)
    incident = report(wf, row)
    original = deepcopy(incident["data"])
    row = post(c, base + f'/cases/{row["id"]}/materials', command(row, confirmed=True,
        reason="补齐虚构缺件后重新核对", materials={"reference": "SYN-补充材料"}))
    row = complete(c, row, "review", base)
    change_incident(wf, row, incident, "resolve", status=409)
    resolved = change_incident(wf, row, incident, "resolve", case_version=row["version"])
    assert resolved["data"]["case_version"] == original["case_version"]
    assert resolved["data"]["created_at"] == original["created_at"]
    assert resolved["data"]["history"][0] == original["history"][0]
    assert resolved["data"]["resolution"]["case_version"] == row["version"]
    assert resolved["data"]["history"][-1]["case_version"] == row["version"]
    assert resolved["data"]["external_action_performed"] is False
    closed = action(c, row, "close", base)
    assert closed["data"]["status"] == "completed"
    assert engine.closeout_summary(row["id"])["unresolved_incident_count"] == 0
    assert engine.store.export()["payload"]["records"]


@pytest.mark.parametrize("operation", ["retry", "takeover", "resolve", "reopen"])
def test_changed_case_requires_exact_current_review_for_every_exception_transition(wf, operation):
    c, base, engine = wf
    row = ready(wf)
    incident = report(wf, row)
    if operation == "reopen":
        incident = change_incident(wf, row, incident, "resolve")
    row = action(c, row, "pause", base)
    row = action(c, row, "resume", base)
    before = engine.store.export()
    change_incident(wf, row, incident, operation, status=409)
    change_incident(wf, row, incident, operation, status=409, case_version=row["version"] - 1)
    assert engine.store.export() == before
    updated = change_incident(wf, row, incident, operation, case_version=row["version"])
    assert updated["data"]["case_version"] < row["version"]
    assert updated["data"]["history"][-1]["case_version"] == row["version"]
    assert updated["data"]["status"] == {"retry": "retry_pending", "takeover": "human_takeover", "resolve": "resolved", "reopen": "open"}[operation]


@pytest.mark.parametrize("value", [True, "2", 0, 1.5])
def test_current_review_version_is_a_positive_strict_integer(wf, value):
    c, base, engine = wf
    row = ready(wf)
    incident = report(wf, row)
    before = engine.store.export()
    change_incident(wf, row, incident, "resolve", status=422, case_version=value)
    assert engine.store.export() == before


def test_resolution_evidence_still_required_and_retry_limit_never_resets(wf):
    c, base, engine = wf
    row = ready(wf)
    incident = report(wf, row)
    path = base + f'/cases/{row["id"]}/incidents/{incident["id"]}/action'
    before = engine.store.export()
    post(c, path, command(incident, action="resolve", note="没有核对依据不能解决", confirmed=True,
        evidence=[], case_version=row["version"]), 409)
    assert engine.store.export() == before
    for number in range(3):
        incident = change_incident(wf, row, incident, "retry", case_version=row["version"])
        assert len(incident["data"]["attempts"]) == number + 1
    row = action(c, row, "pause", base)
    row = action(c, row, "resume", base)
    before = engine.store.export()
    change_incident(wf, row, incident, "retry", status=409, case_version=row["version"])
    assert engine.store.export() == before
    assert engine.incident(incident["id"])["data"]["attempt_limit"] == 3


def test_legacy_command_fingerprint_is_retained_and_successful_response_replay_is_idempotent(wf):
    c, base, engine = wf
    row = ready(wf)
    incident = report(wf, row)
    body = command(incident, action="resolve", note="按旧协议记录人工核对结果", confirmed=True,
        evidence=[{"kind": "manual", "description": "SYN-旧请求结果依据"}])
    path = base + f'/cases/{row["id"]}/incidents/{incident["id"]}/action'
    result = post(c, path, body)
    expected = sha256(encoded([incident["id"], incident["version"], "incident.resolve", [body, "admin"]]).encode()).hexdigest()
    with engine.store.connect() as db:
        assert db.execute("SELECT fingerprint FROM commands WHERE key=?", (body["key"],)).fetchone()[0] == expected
    before = engine.store.export()
    assert post(c, path, body) == result
    assert engine.store.export() == before
    post(c, path, {**body, "case_version": row["version"]}, 409)
    assert engine.store.export() == before


def legacy_closed(wf):
    c, base, engine = wf
    row = ready(wf)
    incident = report(wf, row)
    # Deliberately seed the old product's invalid closed-plus-open condition in
    # this test's own synthetic store. No production gate is bypassed by code.
    closed = engine.store.change(row["id"], row["version"], "fixture.legacy.closed", str(uuid4()), ["SYN-only"],
        lambda record, db: {**record["data"], "status": "completed", "closed_at": "2026-09-14T12:00:00+00:00", "closed_by": "admin"})
    return closed, incident


def test_legacy_closed_case_does_not_export_a_success_archive_and_raw_history_remains_readable(wf):
    c, base, engine = wf
    row, incident = legacy_closed(wf)
    before = engine.store.export()
    summary = engine.closeout_summary(row["id"])
    assert summary["unresolved_incident_count"] == 1
    assert summary["archive_ready"] is False
    assert c.get(base + f'/cases/{row["id"]}/archive').status_code == 409
    raw = c.get(base + f'/cases/{row["id"]}/export')
    assert raw.status_code == 200
    assert raw.json()["payload"]["incidents"][0]["id"] == incident["id"]
    assert engine.store.export() == before


def test_legacy_closed_case_can_reopen_resolve_existing_exception_and_close_without_duplicate(wf):
    c, base, engine = wf
    row, incident = legacy_closed(wf)
    row = action(c, row, "reopen", base)
    resolved = change_incident(wf, row, incident, "resolve", case_version=row["version"])
    row = action(c, row, "close", base)
    assert row["data"]["status"] == "completed"
    assert len(engine.incidents(row["id"])) == 1
    assert engine.incident(incident["id"])["data"]["history"][0]["action"] == "reported"
    assert resolved["data"]["resolution"]["case_version"] < row["version"]


@pytest.mark.parametrize("damage", ["evidence", "confirmation"])
def test_resolved_label_without_valid_resolution_evidence_is_not_a_closure(wf, damage):
    c, base, engine = wf
    row = ready(wf)
    incident = change_incident(wf, row, report(wf, row), "resolve")
    def damage_record(record, db):
        data = deepcopy(record["data"])
        if damage == "evidence":
            data["resolution"]["evidence"] = []
        else:
            data["resolution_confirmed"] = False
        return data
    engine.store.change(incident["id"], incident["version"], "fixture.invalid.resolution", str(uuid4()), ["SYN-only"], damage_record)
    before = engine.store.export()
    action(c, row, "close", base, status=409)
    assert engine.closeout_summary(row["id"])["unresolved_incident_count"] == 1
    assert engine.store.export() == before


def test_unrelated_case_exception_does_not_block_this_case_and_cancel_keeps_exception(wf):
    c, base, engine = wf
    row = ready(wf)
    other = ready(wf)
    incident = report(wf, other)
    closed = action(c, row, "close", base)
    assert closed["data"]["status"] == "completed"
    assert engine.closeout_summary(row["id"])["unresolved_incident_count"] == 0
    cancelled = action(c, other, "cancel", base)
    assert cancelled["data"]["status"] == "cancelled"
    assert engine.incident(incident["id"])["data"]["status"] == "open"
    assert c.get(base + f'/cases/{other["id"]}/archive').status_code == 409


def test_concurrent_exception_report_and_case_close_cannot_create_closed_with_open_exception(wf):
    _, _, engine = wf
    row = ready(wf)
    barrier = Barrier(2)
    def closing():
        barrier.wait()
        try:
            return engine.act_case(row["id"], CaseAction(**command(row, action="close", confirmed=True, note="虚构并发结案核对")), "admin")
        except Conflict:
            return None
    def reporting():
        barrier.wait()
        try:
            return engine.create_incident(row["id"], IncidentCreate(**command(row, kind="blocked", note="虚构并发异常登记", confirmed=True)), "admin")
        except Conflict:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        close_future, report_future = pool.submit(closing), pool.submit(reporting)
        close_result, report_result = close_future.result(), report_future.result()
    assert (close_result is None) != (report_result is None)
    current = engine.case(row["id"])
    incidents = engine.incidents(row["id"])
    assert not (current["data"]["status"] == "completed" and incidents)
    assert current["data"]["status"] == ("completed" if close_result else "active")


@pytest.mark.parametrize("entry", catalog(), ids=lambda item: item["definition"]["code"])
def test_all_fourteen_reference_sops_require_exception_resolution_before_close(client, entry):
    base = "/api/workflows/" + entry["domain"]
    values = {}
    for field in entry["definition"]["materials"]:
        values[field["key"]] = ("无需用印" if field["key"] == "handling" else field.get("choices", ["虚构核对依据"])[0]
            if field["kind"] == "choice" else "2026-09-14" if field["kind"] == "date" else "12.00" if field["kind"] == "money"
            else "SYN-本机虚构流程材料")
    row = case(client, template(client, base, spec=entry["definition"]), base, materials=values)
    for step in entry["definition"]["steps"]:
        if row["applicability"][step["key"]] == "active":
            row = complete(client, row, step["key"], base)
    report((client, base, None), row)
    action(client, row, "close", base, status=409)
    assert client.get(base + f'/cases/{row["id"]}/closeout').json()["unresolved_incident_count"] == 1
