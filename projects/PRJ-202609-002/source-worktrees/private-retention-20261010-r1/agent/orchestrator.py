"""Local orchestration boundary for finance, legal, people and admin agents.

This module is intentionally model-agnostic.  The proposal text is generated
from fixed rules so that a future DeepSeek/Qwen adapter cannot silently perform
business writes.  Every transition is recorded in an append-only hash chain.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import threading
from uuid import uuid4
from uuid import UUID


class ApprovalRequired(RuntimeError):
    """Raised when a write is attempted before a human approval."""


class ExecutionUnavailable(RuntimeError):
    """Raised when no real business executor exists for a proposal."""


class ExecutionUncertain(RuntimeError):
    """Business may be durable while the orchestration audit is unavailable."""


class ProposalNotFound(KeyError):
    """Raised for an unknown proposal id."""


DOMAINS = frozenset({"finance", "legal", "people", "admin"})

# A proposal is read-only only when it is explicitly one of these operations.
# Everything else defaults to an approval gate (fail closed).
READ_ONLY_INTENTS = frozenset(
    {
        "finance.receipt.review",
        "finance.receipt.search",
        "legal.contract.review",
        "legal.obligation_summary",
        "people.employee.check",
        "people.time_summary",
        "admin.task.check",
    }
)
WORKFLOW_START_INTENTS = frozenset(f"{domain}.workflow.start" for domain in DOMAINS)
WORKFLOW_STEP_INTENTS = frozenset(f"{domain}.workflow.complete_step" for domain in DOMAINS)


def _workflow_step_payload(payload: dict) -> dict:
    """Private notes stay domain-local; the shared audit binds exact references."""
    import re
    if set(payload) != {'case_id', 'case_version', 'source_token', 'step', 'conversation_id', 'turn', 'turn_digest'}:
        raise ValueError('请从当前对话的明确步骤建议开始办理。')
    for key in ('case_id', 'conversation_id'):
        try:
            if not isinstance(payload[key], str) or str(UUID(payload[key])) != payload[key]: raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ValueError('请选择确切事项和对话。') from None
    if (type(payload['case_version']) is not int or payload['case_version'] < 1
            or type(payload['turn']) is not int or not 0 <= payload['turn'] < 30
            or not isinstance(payload['step'], str) or not re.fullmatch('[a-z][a-z0-9_]{0,39}', payload['step'])
            or any(not isinstance(payload[k], str) or not re.fullmatch('[a-f0-9]{64}', payload[k])
                   for k in ('source_token', 'turn_digest'))):
        raise ValueError('建议已变化，请重新核对对话。')
    return payload


def _approval_reference(value):
    import re
    if not isinstance(value, dict) or set(value) != {'id', 'sha256'}:
        raise ValueError('请先由本人填写实际核对依据。')
    try:
        if not isinstance(value['id'], str) or str(UUID(value['id'])) != value['id']: raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('核对依据未保存，请刷新后重试。') from None
    if not isinstance(value['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', value['sha256']):
        raise ValueError('核对依据未保存，请刷新后重试。')
    return deepcopy(value)


def _workflow_start_payload(payload: dict) -> dict:
    """Only opaque local references cross the orchestration audit boundary."""
    if set(payload) - {"template_id", "subject_id"} or "template_id" not in payload:
        raise ValueError("请选择流程模板；业务内容请在对应职能页面填写。")
    for key, value in payload.items():
        try:
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise ValueError("请从列表重新选择办理模板或对象。") from None
    return payload


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Proposal:
    id: str
    domain: str
    intent: str
    payload: dict
    reasoning: dict
    requires_approval: bool
    status: str
    created_at: str
    approved_by: str | None = None
    version: int = 1
    approval_ref: dict | None = None

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "domain": self.domain,
            "intent": self.intent,
            "payload": deepcopy(self.payload),
            "reasoning": deepcopy(self.reasoning),
            "requires_approval": self.requires_approval,
            "status": self.status,
            "created_at": self.created_at,
            "approved_by": self.approved_by,
            "version": self.version,
            "approval_ref": deepcopy(self.approval_ref),
        }


class AgentOrchestrator:
    """Coordinate deterministic agent proposals with a human approval gate.

    ``audit_path`` is optional for unit tests.  When provided, each event is
    written as UTF-8 JSONL and chained to the previous digest.  The file is
    never truncated; startup verifies existing events before accepting writes.
    """

    def __init__(self, audit_path: str | Path | None = None):
        self._lock = threading.RLock()
        self._proposals: dict[str, Proposal] = {}
        self._request_keys: dict[str, str] = {}
        self._request_fingerprints: dict[str, str] = {}
        self._results: dict[str, dict] = {}
        self._audit_path = Path(audit_path).absolute() if audit_path else None
        self._previous_digest = "0" * 64
        self._audit_faulted = False
        if self._audit_path:
            self._audit_path.parent.mkdir(parents=True, exist_ok=True)
            if self._audit_path.exists():
                self._verify_audit()
                self._restore_audit()

    @property
    def audit_path(self) -> Path | None:
        return self._audit_path

    def propose(
        self,
        domain: str,
        intent: str,
        payload: dict | None = None,
        *,
        request_key: str | None = None,
        actor: str = "agent",
    ) -> dict:
        """Create a deterministic proposal; no business data is mutated."""
        if domain not in DOMAINS:
            raise ValueError("unsupported agent domain")
        if not isinstance(intent, str) or "." not in intent:
            raise ValueError("intent must be namespaced, e.g. legal.contract.review")
        if not intent.startswith(domain + "."):
            raise ValueError("intent domain does not match agent domain")
        payload = deepcopy(dict(payload or {}))
        if intent in WORKFLOW_START_INTENTS:
            _workflow_start_payload(payload)
        if intent in WORKFLOW_STEP_INTENTS:
            _workflow_step_payload(payload)
        with self._lock:
            if request_key is not None:
                if not 8 <= len(request_key) <= 128:
                    raise ValueError("request_key must be 8-128 characters")
                fingerprint = sha256(_canonical([domain, intent, payload]).encode("utf-8")).hexdigest()
                prior = self._request_keys.get(request_key)
                if prior:
                    if self._request_fingerprints.get(request_key) != fingerprint:
                        raise ValueError("request_key payload mismatch; refresh and retry")
                    return self._proposals[prior].as_dict()
            else:
                fingerprint = None
            requires = intent not in READ_ONLY_INTENTS
            status = "pending_approval" if requires else "ready"
            proposal = Proposal(
                id=str(uuid4()),
                domain=domain,
                intent=intent,
                payload=payload,
                reasoning=self._reason(domain, intent, payload, requires),
                requires_approval=requires,
                status=status,
                created_at=_now(),
            )
            self._audit("proposal.created", proposal.id, actor, {
                "status": status, "request_key": request_key, "proposal": proposal.as_dict()
            })
            self._proposals[proposal.id] = proposal
            if request_key is not None:
                self._request_keys[request_key] = proposal.id
                self._request_fingerprints[request_key] = fingerprint
            return proposal.as_dict()

    def approve(self, proposal_id: str, *, approver: str, version=None, approval_ref=None) -> dict:
        """Record explicit human approval; approving does not execute work."""
        with self._lock:
            proposal = self._get(proposal_id)
            if not approver or approver == "agent":
                raise ValueError("a named human approver is required")
            if not proposal.requires_approval:
                return proposal.as_dict()
            if proposal.status != "pending_approval":
                raise ValueError("proposal is not awaiting approval")
            details = {"approver": approver}
            if proposal.intent in WORKFLOW_STEP_INTENTS:
                if type(version) is not int or version != proposal.version:
                    raise ValueError('建议已更新，请刷新后核对。')
                reference = _approval_reference(approval_ref)
                details.update(version=version + 1, approval_ref=reference)
                proposal = self._replace(proposal, version=version + 1, approval_ref=reference)
            proposal = self._replace(proposal, status="approved", approved_by=approver)
            self._audit("proposal.approved", proposal_id, approver, details)
            self._proposals[proposal.id] = proposal
            return proposal.as_dict()

    def cancel(self, proposal_id: str, *, actor: str, version=None) -> dict:
        """Withdraw a proposal that has not performed a business action."""
        with self._lock:
            proposal = self._get(proposal_id)
            if not actor or actor == "agent":
                raise ValueError("a named human is required")
            if proposal.status not in {"pending_approval", "approved"}:
                raise ValueError("这条建议不能再撤销，请核对办理记录。")
            details = {}
            if proposal.intent in WORKFLOW_STEP_INTENTS:
                if type(version) is not int or version != proposal.version:
                    raise ValueError('建议已更新，请刷新后核对。')
                details['version'] = version + 1
            updated = self._replace(proposal, status="cancelled", **details)
            self._audit("proposal.cancelled", proposal_id, actor, details)
            self._proposals[proposal.id] = updated
            return updated.as_dict()

    def execute(self, proposal_id: str, *, executor: str = "agent", business_executor=None, version=None) -> dict:
        """Execute only allowlisted actions through an idempotent business handler."""
        with self._lock:
            proposal = self._get(proposal_id)
            is_step = proposal.intent in WORKFLOW_STEP_INTENTS
            if is_step:
                accepted = {proposal.version, proposal.version - 1} if proposal.status == 'executed' else {proposal.version}
                if type(version) is not int or version not in accepted:
                    raise ValueError('建议已更新，请刷新后核对。')
                if proposal.status in {'approved', 'executed'} and executor != proposal.approved_by:
                    raise ApprovalRequired('本人批准与执行身份不一致。')
            if proposal.intent not in READ_ONLY_INTENTS:
                if proposal.status not in {"approved", "executed"}:
                    raise ApprovalRequired("human approval is required before execution")
                if proposal.intent not in WORKFLOW_START_INTENTS | WORKFLOW_STEP_INTENTS or business_executor is None:
                    raise ExecutionUnavailable("business execution is not implemented; no records were changed")
                if proposal.status == "executed":
                    if proposal_id not in self._results:
                        raise ExecutionUnavailable("verified business result is missing")
                    return deepcopy(self._results[proposal_id])
                if not proposal.approved_by:
                    raise ExecutionUnavailable("named approval is missing")
                self.audit()
                # The handler must use proposal.id as its business command key.
                # A process interruption after business commit but before audit
                # append can then be retried without creating a second case.
                business = business_executor(proposal.as_dict(), proposal.approved_by)
                if not isinstance(business, dict) or not business.get("case_id"):
                    raise ExecutionUnavailable("business executor did not verify a saved case")
                result = {
                    "proposal_id": proposal.id, "status": "executed", "domain": proposal.domain,
                    "intent": proposal.intent, "mode": "owner-approved-native-step" if is_step else "deterministic-local", "mutated": True,
                    "action_performed": True, "business_result": deepcopy(business),
                    "next_step": "这一步的结果已保存，请到事项页核对。" if is_step else "办理记录已建立，请打开对应职能流程，补齐材料并逐步核对。",
                }
                try:
                    self._audit("proposal.executed", proposal_id, executor, {
                        "mode": result['mode'], "mutated": True,
                        "action_performed": True, "business_result": deepcopy(business),
                        **({'version': proposal.version + 1} if is_step else {}),
                    })
                except Exception:
                    raise ExecutionUncertain("business result may be saved; audit confirmation unavailable") from None
                self._proposals[proposal.id] = self._replace(proposal, status="executed",
                    **({'version': proposal.version + 1} if is_step else {}))
                self._results[proposal.id] = deepcopy(result)
                return result
            if proposal.status == "executed":
                return self._result(proposal)
            if proposal.status not in {"ready", "approved"}:
                raise ValueError("proposal cannot be executed in its current state")
            proposal = self._replace(proposal, status="executed")
            self._audit("proposal.executed", proposal_id, executor, {
                "mode": "deterministic-local", "mutated": False, "action_performed": False
            })
            self._proposals[proposal.id] = proposal
            return self._result(proposal)

    def audit(self) -> list[dict]:
        """Return verified audit events without exposing hidden credentials."""
        with self._lock:
            if self._audit_faulted:
                raise ValueError("agent audit persistence is uncertain; restart required")
            if self._audit_path:
                if self._audit_path.exists():
                    return self._verify_audit()
                if self._previous_digest != "0" * 64:
                    raise ValueError("agent audit file is missing")
            return deepcopy(getattr(self, "_memory_audit", []))

    def get_proposal(self, proposal_id: str) -> dict:
        """Read one proposal for a review screen; this never changes state."""
        with self._lock:
            return self._get(proposal_id).as_dict()

    def proposals(self) -> list[dict]:
        with self._lock:
            self.audit()
            return [p.as_dict() for p in reversed(list(self._proposals.values()))]

    def find_request(self, request_key: str) -> dict | None:
        with self._lock:
            self.audit()
            identifier = self._request_keys.get(request_key)
            return self._get(identifier).as_dict() if identifier else None

    def saved_result(self, proposal_id: str) -> dict | None:
        with self._lock:
            self.audit()
            self._get(proposal_id)
            return deepcopy(self._results.get(proposal_id))

    def pending(self) -> list[dict]:
        """List proposals waiting for a human decision, newest first."""
        with self._lock:
            rows = [p.as_dict() for p in self._proposals.values() if p.status == "pending_approval"]
            return list(reversed(rows))

    def open_proposals(self) -> list[dict]:
        """Allow the owner to resume approved but not yet executed work."""
        with self._lock:
            self.audit()
            return [p.as_dict() for p in reversed(list(self._proposals.values()))
                    if p.status in {"pending_approval", "approved"}]

    def _get(self, proposal_id: str) -> Proposal:
        try:
            return self._proposals[proposal_id]
        except KeyError as exc:
            raise ProposalNotFound(proposal_id) from exc

    def _replace(self, proposal: Proposal, **changes: object) -> Proposal:
        data = proposal.as_dict()
        data.update(changes)
        return Proposal(**data)

    @staticmethod
    def _reason(domain: str, intent: str, payload: dict, requires: bool) -> dict:
        known = sorted(str(k) for k in payload)
        missing = []
        if not payload:
            missing.append("业务资料")
        if "id" not in payload and intent not in {"people.employee.check", "admin.task.check"}:
            missing.append("对象标识")
        return {
            "policy": "deterministic-local-v1",
            "domain": domain,
            "intent": intent,
            "evidence_keys": known,
            "missing_inputs": missing,
            "approval_boundary": "human_required" if requires else "read_only",
            "disclaimer": "这是流程建议，不是财税、法律或人力专业意见。",
        }

    @staticmethod
    def _result(proposal: Proposal) -> dict:
        return {
            "proposal_id": proposal.id,
            "status": "executed",
            "domain": proposal.domain,
            "intent": proposal.intent,
            "mode": "deterministic-local",
            "mutated": False,
            "action_performed": False,
            "next_step": "只读流程建议已完成；未调用业务执行器，也未修改业务记录。",
        }

    def _audit(self, action: str, proposal_id: str, actor: str, details: dict) -> None:
        payload = {
            "seq": len(self.audit()) + 1,
            "action": action,
            "proposal_id": proposal_id,
            "actor": actor,
            "at": _now(),
            "details": details,
            "previous": self._previous_digest,
        }
        digest = sha256(_canonical(payload).encode("utf-8")).hexdigest()
        event = {**payload, "digest": digest}
        if self._audit_path:
            try:
                with self._audit_path.open("a", encoding="utf-8") as stream:
                    stream.write(_canonical(event) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
            except OSError:
                # A partial append may exist; stop further writes until startup
                # validation can establish the durable state again.
                self._audit_faulted = True
                raise ValueError("agent audit persistence failed; restart required") from None
        else:
            if not hasattr(self, "_memory_audit"):
                self._memory_audit = []
            self._memory_audit.append(event)
        self._previous_digest = digest

    def _verify_audit(self) -> list[dict]:
        previous = "0" * 64
        events = []
        lines = self._audit_path.read_text(encoding="utf-8").splitlines()
        for seq, line in enumerate(lines, 1):
            event = json.loads(line)
            if event.get("seq") != seq or event.get("previous") != previous:
                raise ValueError("agent audit chain is invalid")
            supplied = event.get("digest")
            body = {key: event[key] for key in ("seq", "action", "proposal_id", "actor", "at", "details", "previous")}
            expected = sha256(_canonical(body).encode("utf-8")).hexdigest()
            if supplied != expected:
                raise ValueError("agent audit digest mismatch")
            previous = supplied
            events.append(event)
        if self._previous_digest != "0" * 64 and previous != self._previous_digest:
            raise ValueError("agent audit head changed unexpectedly")
        self._previous_digest = previous
        return events

    def _restore_audit(self) -> None:
        """Rebuild pending proposals from the already verified local audit chain."""
        for event in self.audit():
            details = event.get("details") or {}
            proposal_id = event.get("proposal_id")
            if event.get("action") == "proposal.created":
                raw = details.get("proposal")
                if not isinstance(raw, dict):
                    raise ValueError("agent audit proposal snapshot missing")
                proposal = Proposal(**raw)
                self._proposals[proposal.id] = proposal
                request_key = details.get("request_key")
                if request_key is not None:
                    self._request_keys[request_key] = proposal.id
                    self._request_fingerprints[request_key] = sha256(
                        _canonical([proposal.domain, proposal.intent, proposal.payload]).encode("utf-8")
                    ).hexdigest()
            elif event.get("action") == "proposal.approved" and proposal_id in self._proposals:
                self._proposals[proposal_id] = self._replace(self._proposals[proposal_id], status="approved", approved_by=details.get("approver"),
                    **({k: details[k] for k in ('version', 'approval_ref') if k in details}))
            elif event.get("action") == "proposal.cancelled" and proposal_id in self._proposals:
                self._proposals[proposal_id] = self._replace(self._proposals[proposal_id], status="cancelled",
                    **({'version': details['version']} if 'version' in details else {}))
            elif event.get("action") == "proposal.executed" and proposal_id in self._proposals:
                self._proposals[proposal_id] = self._replace(self._proposals[proposal_id], status="executed",
                    **({'version': details['version']} if 'version' in details else {}))
                proposal = self._proposals[proposal_id]
                business = details.get("business_result")
                if proposal.intent in WORKFLOW_START_INTENTS | WORKFLOW_STEP_INTENTS and isinstance(business, dict) and business.get("case_id"):
                    is_step = proposal.intent in WORKFLOW_STEP_INTENTS
                    self._results[proposal_id] = {
                        "proposal_id": proposal_id, "status": "executed", "domain": proposal.domain,
                        "intent": proposal.intent, "mode": "owner-approved-native-step" if is_step else "deterministic-local", "mutated": True,
                        "action_performed": True, "business_result": deepcopy(business),
                        "next_step": "这一步的结果已保存，请到事项页核对。" if is_step else "办理记录已建立，请打开对应职能流程，补齐材料并逐步核对。",
                    }
