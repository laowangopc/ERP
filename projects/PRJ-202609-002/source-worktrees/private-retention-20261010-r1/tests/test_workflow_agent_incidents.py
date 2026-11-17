"""All four agents must observe exception recovery, without reading its private contents."""
from contextlib import closing
from copy import deepcopy
from uuid import uuid4
import pytest

from agents.conversations import _source_token
from core.store import encoded
from tests.test_workflows import action, case, command, complete, post, template
from tests.test_agent_workflow_guide import ask
from tests.test_agent_conversations import start, turn
from tests.test_harness_case_tools import grant, tool_client, tool_post

DOMAINS = ("finance", "legal", "people", "admin")
PRIVATE = "SYN-PRIVATE-INCIDENT-NOTE-AND-EVIDENCE"

@pytest.fixture(params=DOMAINS)
def selected_case(request, client, setup):
    domain = request.param
    base = "/api/workflows/" + domain
    spec = {"code": "SYN-AGENT-INC-" + uuid4().hex[:10], "name": "虚构流程异常核对",
        "purpose": "只核对本机合成流程，不替代实际办理或专业判断", "materials": [],
        "steps": [{"key": "review", "title": "核对虚构结果", "instructions": "本人核对测试依据"}]}
    row = case(client, template(client, base, spec), base)
    row = complete(client, row, "review", base)
    return domain, base, row, setup[1].state.workflows[domain]

def report(client, base, row):
    return post(client, base + f'/cases/{row["id"]}/incidents', command(row,
        kind="blocked", step="review", note=PRIVATE, confirmed=True,
        evidence=[{"description": PRIVATE}]))

def recover(client, base, row, incident, operation):
    return post(client, base + f'/cases/{row["id"]}/incidents/{incident["id"]}/action',
        command(incident, action=operation, case_version=row["version"], confirmed=True,
            note=PRIVATE, evidence=[{"description": PRIVATE}]))

@pytest.mark.parametrize("focus", ("next", "missing", "blockers", "progress"))
def test_guidance_never_promises_closeout_while_incident_unresolved(client, selected_case, focus):
    domain, base, row, engine = selected_case
    incident = report(client, base, row)
    before = engine.store.export()
    result = ask(client, row["id"], focus=focus, domain=domain)
    assert "1 条异常" in result["answer"] and "不能结案" in result["answer"]
    assert all("核对并结案" not in step for step in result["next_steps"])
    assert any("异常" in step for step in result["next_steps"])
    assert result["case"]["version"] == row["version"]
    assert any(item["kind"] == "workflow_incident" and item["id"] == incident["id"] for item in result["evidence"])
    assert PRIVATE not in encoded(result)
    assert result["mutated"] is False and result["requires_human_confirmation"] is True
    assert engine.store.export() == before
    assert action(client, row, "close", base, status=409)["detail"]

def test_lifecycle_changes_invalidate_old_conversation_without_changing_case_version(client, selected_case):
    domain, base, row, engine = selected_case
    session = turn(client, start(client, row["id"], domain), domain=domain)
    original = engine.case(row["id"])
    incident = report(client, base, row)
    tokens = [_source_token(original)]
    for operation in (None, "retry", "takeover", "resolve", "reopen"):
        if operation:
            incident = recover(client, base, row, incident, operation)
        current = engine.case(row["id"])
        assert current["version"] == row["version"]
        tokens.append(_source_token(current))
        assert tokens[-1] not in tokens[:-1]
        before = engine.store.export()
        saved = client.get(f'/api/agents/{domain}/conversations/{session["id"]}').json()
        assert saved["data"]["turns"][0]["needs_recheck"] is True
        session = turn(client, saved, domain=domain)
        assert session["data"]["turns"][-1]["needs_recheck"] is False
        if operation != "resolve":
            assert "不能结案" in session["data"]["turns"][-1]["answer"]
        else:
            assert any("核对并结案" in item for item in session["data"]["turns"][-1]["next_steps"])
        assert PRIVATE not in encoded(session)
        assert engine.store.export() == before

def test_harness_tokens_context_plan_and_guidance_observe_each_incident_transition(client, setup, selected_case):
    domain, base, row, engine = selected_case
    permission = grant(client, row, domain)
    with closing(tool_client(setup[1], permission)) as tool:
        previous = tool.get(f'/api/harness-workflows/{domain}/context').json()
        incident = report(client, base, row)
        for operation in (None, "retry", "takeover", "resolve", "reopen"):
            if operation:
                incident = recover(client, base, row, incident, operation)
            before = engine.store.export()
            assert tool_post(tool, domain, "plan", {"source_token": previous["source_token"]}, 409)["detail"]
            assert tool_post(tool, domain, "guidance", {"source_token": previous["source_token"], "focus": "next"}, 409)["detail"]
            current = tool.get(f'/api/harness-workflows/{domain}/context').json()
            assert current["source_token"] != previous["source_token"]
            assert current["case_version"] == row["version"]
            planned = tool_post(tool, domain, "plan", {"source_token": current["source_token"]})
            guided = tool_post(tool, domain, "guidance", {"source_token": current["source_token"], "focus": "next"})
            for reply in (current, planned, guided):
                assert reply["incident_check"]["unresolved_count"] == int(operation != "resolve")
                assert reply["mutated"] is False and reply["requires_human_confirmation"] is True
                assert PRIVATE not in encoded(reply)
                if operation != "resolve":
                    assert "不能结案" in reply["answer"]
            assert engine.store.export() == before
            previous = current

@pytest.mark.parametrize("corruption", ("confirmation", "evidence", "partial-evidence", "unknown-status"))
def test_invalid_resolved_label_is_not_accepted_as_recovery_proof(client, selected_case, corruption):
    domain, base, row, engine = selected_case
    incident = recover(client, base, row, report(client, base, row), "resolve")
    data = deepcopy(incident["data"])
    if corruption == "confirmation":
        data["resolution_confirmed"] = "true"
    elif corruption == "evidence":
        data["resolution"]["evidence"] = [{"description": " \t "}]
    elif corruption == "partial-evidence":
        data["resolution"]["evidence"].append({"description": ""})
    else:
        data["status"] = "synthetic-invalid-status"
    with engine.store.connect() as db:
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(data), incident["id"]))
    before = engine.store.export()
    result = ask(client, row["id"], domain=domain)
    assert "不能结案" in result["answer"]
    check = engine.case(row["id"])["incident_check"]
    assert check["unresolved_count"] == 1 and check["items"][0]["needs_resolution_review"] is True
    assert "synthetic-invalid-status" not in encoded(check)
    assert PRIVATE not in encoded(check)
    assert engine.store.export() == before
    assert action(client, row, "close", base, status=409)["detail"]

def test_other_case_exceptions_do_not_change_selected_advice_or_token(client, selected_case):
    domain, base, row, engine = selected_case
    original = _source_token(engine.case(row["id"]))
    other = case(client, client.get(base + "/templates").json()[0], base)
    incident = report(client, base, other)
    for operation in (None, "retry", "resolve"):
        if operation:
            incident = recover(client, base, other, incident, operation)
        assert _source_token(engine.case(row["id"])) == original
        answer = ask(client, row["id"], domain=domain)
        assert any("核对并结案" in item for item in answer["next_steps"])
        assert incident["id"] not in encoded(answer) and PRIVATE not in encoded(answer)

def test_all_unresolved_incidents_count_but_only_bounded_metadata_is_returned(client, selected_case):
    domain, base, row, engine = selected_case
    incidents = [report(client, base, row) for _ in range(23)]
    before = engine.store.export()
    projected = engine.case(row["id"])
    check = projected["incident_check"]
    assert check["unresolved_count"] == check["total_count"] == 23
    assert len(check["items"]) == 20 and check["omitted_count"] == 3
    token = _source_token(projected)
    # The oldest item is omitted from the bounded list but still affects freshness.
    recover(client, base, row, incidents[0], "retry")
    assert _source_token(engine.case(row["id"])) != token
    assert PRIVATE not in encoded(check)
    assert set(check["items"][0]) == {"id", "version", "status", "step", "needs_resolution_review"}
    # Observation above is read-only; this equality is checked before the explicit recovery.
    assert before["payload"]["records"] != engine.store.export()["payload"]["records"]

def test_confirmed_recovery_restores_closeout_and_readonly_archive(client, selected_case):
    domain, base, row, engine = selected_case
    incident = report(client, base, row)
    assert action(client, row, "close", base, status=409)["detail"]
    incident = recover(client, base, row, incident, "resolve")
    answer = ask(client, row["id"], domain=domain)
    assert any("核对并结案" in item for item in answer["next_steps"])
    assert engine.case(row["id"])["incident_check"]["unresolved_count"] == 0
    closed = action(client, row, "close", base)
    assert closed["data"]["status"] == "completed" and closed["data"]["external_action_performed"] is False
    assert client.get(base + f'/cases/{row["id"]}/closeout').json()["archive_ready"] is True
    before = engine.store.export()
    if domain != "people":
        assert client.get(base + f'/cases/{row["id"]}/archive').status_code == 200
    assert engine.store.export() == before

def test_pending_step_suggestion_requires_recheck_after_exception_report(client, selected_case):
    from agents.harness_case_tools import bound_source
    from agents.harness_step_candidate import current_candidate
    from core.store import Conflict
    domain, base, row, engine = selected_case
    pending = case(client, client.get(base + "/templates").json()[0], base)
    candidate = {"case_id": pending["id"], "case_version": pending["version"],
                 "source_token": bound_source(domain, pending), "step": "review"}
    current_candidate(candidate, pending, domain)
    report(client, base, pending)
    before = engine.store.export()
    current = engine.case(pending["id"])
    assert current["version"] == pending["version"] and current["ready_steps"] == ["review"]
    with pytest.raises(Conflict, match="已变化"):
        current_candidate(candidate, current, domain)
    # A fresh human-reviewed suggestion can still concern a pending step;
    # this fix does not invent a blanket prohibition on all step handling.
    candidate["source_token"] = bound_source(domain, current)
    current_candidate(candidate, current, domain)
    assert engine.store.export() == before
