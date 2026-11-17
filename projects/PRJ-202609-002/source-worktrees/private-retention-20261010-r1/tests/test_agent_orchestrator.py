import json

import pytest

from agent.orchestrator import AgentOrchestrator, ApprovalRequired, ExecutionUnavailable


def test_read_only_proposal_runs_without_approval():
    agent = AgentOrchestrator()
    proposal = agent.propose("legal", "legal.contract.review", {"id": "c-1", "text": "测试合同"})
    assert proposal["status"] == "ready"
    result = agent.execute(proposal["id"])
    assert result["mode"] == "deterministic-local"
    assert result["mutated"] is False
    assert result["action_performed"] is False
    assert agent.audit()[-1]["action"] == "proposal.executed"
    assert agent.audit()[-1]["details"]["mutated"] is False
    assert agent.execute(proposal["id"]) == result
    assert len(agent.audit()) == 2


def test_mutation_requires_named_human_and_is_idempotent(tmp_path):
    path = tmp_path / "agent-audit.jsonl"
    agent = AgentOrchestrator(path)
    first = agent.propose("finance", "finance.receipt.archive", {"id": "r-1"}, request_key="archive-r-1")
    again = agent.propose("finance", "finance.receipt.archive", {"id": "r-1"}, request_key="archive-r-1")
    assert again["id"] == first["id"]
    with pytest.raises(ValueError, match="payload mismatch"):
        agent.propose("finance", "finance.receipt.archive", {"id": "r-2"}, request_key="archive-r-1")
    assert agent.pending()[0]["id"] == first["id"]
    with pytest.raises(ApprovalRequired):
        agent.execute(first["id"])
    with pytest.raises(ValueError):
        agent.approve(first["id"], approver="agent")
    approved = agent.approve(first["id"], approver="admin")
    assert approved["status"] == "approved"
    assert agent.pending() == []
    for _ in range(2):
        with pytest.raises(ExecutionUnavailable):
            agent.execute(first["id"])
    assert agent.get_proposal(first["id"])["status"] == "approved"
    events = agent.audit()
    # No business handler exists, so neither attempt records a fake execution.
    assert [e["seq"] for e in events] == [1, 2]
    assert all(e["action"] != "proposal.executed" for e in events)
    assert all(len(e["digest"]) == 64 for e in events)
    # Existing JSONL is verified on startup; tampering must fail closed.
    lines = path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0]); tampered["actor"] = "forged"
    path.write_text(json.dumps(tampered, ensure_ascii=False) + "\n" + "\n".join(lines[1:]), encoding="utf-8")
    with pytest.raises(ValueError, match="audit"):
        AgentOrchestrator(path)


def test_unknown_domain_and_intent_shape_fail_closed():
    agent = AgentOrchestrator()
    with pytest.raises(ValueError):
        agent.propose("sales", "sales.quote.review")
    with pytest.raises(ValueError):
        agent.propose("admin", "not-namespaced")


def test_unknown_namespaced_mutation_cannot_report_execution():
    agent = AgentOrchestrator()
    proposal = agent.propose("finance", "finance.this.does.not.exist", {"id": "r-1"})
    agent.approve(proposal["id"], approver="admin")
    with pytest.raises(ExecutionUnavailable):
        agent.execute(proposal["id"])
    assert agent.get_proposal(proposal["id"])["status"] == "approved"
    assert all(event["action"] != "proposal.executed" for event in agent.audit())


def test_snapshots_cannot_change_approved_payload_or_audit():
    agent = AgentOrchestrator()
    original = {"id": "r-1", "fields": {"amount": 200}}
    proposal = agent.propose("finance", "finance.receipt.archive", original)
    agent.approve(proposal["id"], approver="admin")
    original["fields"]["amount"] = 1
    proposal["payload"]["fields"]["amount"] = 2
    snapshot = agent.get_proposal(proposal["id"])
    snapshot["payload"]["id"] = "r-2"
    snapshot["reasoning"]["missing_inputs"].append("forged")
    audit = agent.audit()
    audit[0]["details"]["proposal"]["payload"]["fields"]["amount"] = 3
    assert agent.get_proposal(proposal["id"])["payload"] == {"id": "r-1", "fields": {"amount": 200}}
    assert "forged" not in agent.get_proposal(proposal["id"])["reasoning"]["missing_inputs"]
    assert agent.audit()[0]["details"]["proposal"]["payload"]["fields"]["amount"] == 200


def test_live_audit_tampering_blocks_read_and_approval_without_advancing_state(tmp_path):
    path = tmp_path / "audit.jsonl"
    agent = AgentOrchestrator(path)
    proposal = agent.propose("finance", "finance.receipt.archive", {"id": "r-1"})
    event = json.loads(path.read_text(encoding="utf-8"))
    event["actor"] = "private-forged-audit-body"
    path.write_text(json.dumps(event), encoding="utf-8")
    with pytest.raises(ValueError, match="audit") as error:
        agent.audit()
    assert "private-forged-audit-body" not in str(error.value)
    with pytest.raises(ValueError, match="audit"):
        agent.approve(proposal["id"], approver="admin")
    assert agent.get_proposal(proposal["id"])["status"] == "pending_approval"


def test_live_audit_rejects_valid_prefix_truncation(tmp_path):
    path = tmp_path / "audit.jsonl"
    agent = AgentOrchestrator(path)
    proposal = agent.propose("finance", "finance.receipt.archive", {"id": "r-1"})
    agent.approve(proposal["id"], approver="admin")
    path.write_text(path.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="audit head"):
        agent.audit()


def test_failed_audit_cannot_advance_read_only_execution(monkeypatch):
    agent = AgentOrchestrator()
    proposal = agent.propose("legal", "legal.contract.review", {"id": "c-1"})

    def failed_audit(*args, **kwargs):
        raise ValueError("audit unavailable")

    monkeypatch.setattr(agent, "_audit", failed_audit)
    with pytest.raises(ValueError, match="audit"):
        agent.execute(proposal["id"])
    assert agent.get_proposal(proposal["id"])["status"] == "ready"


def test_failed_append_does_not_publish_proposal_and_requires_restart(tmp_path, monkeypatch):
    from agent import orchestrator

    agent = AgentOrchestrator(tmp_path / "audit.jsonl")

    def failed_sync(fd):
        raise OSError("private-storage-error")

    monkeypatch.setattr(orchestrator.os, "fsync", failed_sync)
    with pytest.raises(ValueError, match="persistence failed") as error:
        agent.propose("finance", "finance.receipt.archive", {"id": "r-1"}, request_key="failed-r-1")
    assert "private-storage-error" not in str(error.value)
    assert agent.pending() == []
    with pytest.raises(ValueError, match="restart required"):
        agent.audit()
    with pytest.raises(ValueError, match="restart required"):
        agent.propose("finance", "finance.receipt.archive", {"id": "r-1"}, request_key="failed-r-1")

def test_verified_audit_restores_pending_proposal_after_restart(tmp_path):
    path = tmp_path / 'agent-audit.jsonl'
    first = AgentOrchestrator(path)
    proposal = first.propose('finance', 'finance.receipt.archive', {'id':'r-2'}, request_key='archive-r-2')
    second = AgentOrchestrator(path)
    assert second.propose('finance', 'finance.receipt.archive', {'id':'r-2'}, request_key='archive-r-2')['id'] == proposal['id']
    assert second.approve(proposal['id'], approver='admin')['status'] == 'approved'
    with pytest.raises(ExecutionUnavailable):
        second.execute(proposal['id'])
    third = AgentOrchestrator(path)
    assert third.get_proposal(proposal['id'])['status'] == 'approved'
    with pytest.raises(ExecutionUnavailable):
        third.execute(proposal['id'])
