"""Human-confirmed contract termination, dispute, and exception records.

This module records a decision and its evidence. It never changes a contract
status, signs, sends, settles, or gives a legal conclusion automatically.
"""

from copy import deepcopy
from datetime import date, datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from core.contracts import Command
from core.store import Conflict, Missing, encoded


KIND = "legal-resolution"
SCHEMA = "legal-resolution/1"


class ResolutionCreate(Command):
    kind: Literal["termination", "dispute", "exception"]
    decision: Literal["terminate", "continue", "settle", "escalate", "waive", "hold"]
    reason: str = Field(min_length=2, max_length=1000)
    impact: str = Field(min_length=2, max_length=1000)
    occurred_on: date
    follow_up_due: date | None = None
    responsible_party: str | None = Field(default=None, min_length=2, max_length=120)
    responsible_due: date | None = None
    requires_external_review: bool = False
    evidence: list[str] = Field(default_factory=list, max_length=20)
    confirmed: Literal[True]


class ResolutionAction(Command):
    action: Literal["close", "reopen"]
    note: str = Field(min_length=2, max_length=1000)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    confirmed: Literal[True]


class ResolutionReview(Command):
    """Record a human-provided external professional review fact."""

    reviewer: str = Field(min_length=2, max_length=120)
    reference: str = Field(min_length=2, max_length=240)
    outcome: str = Field(min_length=2, max_length=1000)
    reviewed_on: date
    evidence: list[str] = Field(default_factory=list, max_length=20)
    confirmed: Literal[True]


def _now():
    return datetime.now(timezone.utc).isoformat()


class LegalResolution:
    domain = "legal"
    # Resolution follow-up is a separate durable reminder source.  It is not
    # the same as a contract obligation: a resolution may require a human
    # check even when the underlying contract has not reached an obligation
    # milestone, and closing the reminder must remain derived from the
    # resolution record itself.
    reminder_kind = "legal_resolution_reminder"
    reminder_source_type = "legal_resolution"

    def __init__(self, legal, auth):
        self.legal = legal
        self.store = legal.store
        self.today = legal.today
        self.evidence = legal.milestones.evidence
        router = APIRouter(prefix="/api/legal/records", dependencies=[Depends(auth.read)])
        self.router = router

        @router.get("/{contract_id}/resolutions")
        def list_resolutions(contract_id: str):
            with self.store.connect() as db:
                contract = self._contract(contract_id, db)
                originals = self.evidence.metadata(contract, db)
                rows = self._rows(contract_id, db)
                from core.legal_resolution_recheck import recheck_context
                context = recheck_context(self, contract, db)
            return {"schema": SCHEMA, "contract": {"id": contract_id, "version": contract["version"],
                    "status": contract["data"]["status"]},
                    "items": [self._summary(row, contract) for row in rows],
                    "originals": originals, "recheck_contract": context,
                    "notice": "这里记录本人对解除、争议或例外的决定及依据；不会自动改变合同状态、付款或签署。"}

        @router.get("/{contract_id}/resolutions/{resolution_id}")
        def detail(contract_id: str, resolution_id: str):
            with self.store.connect() as db:
                contract = self._contract(contract_id, db)
                row = self._resolution(resolution_id, contract_id, db)
                from core.legal_resolution_recheck import recheck_context
                context = recheck_context(self, contract, db)
            data = deepcopy(row)
            data["stale"] = self._stale(data["data"], contract)
            data["stale_reason"] = self._stale_reason(data["data"], contract)
            data["recheck_contract"] = context
            return data

        @router.post("/{contract_id}/resolutions")
        def create(contract_id: str, body: ResolutionCreate, request: Request, actor=Depends(auth.write)):
            def operation(db):
                contract = self._contract(contract_id, db)
                self._writable_contract(contract)
                if contract["version"] != body.version:
                    raise Conflict("合同版本已变化，请刷新并重新核对后登记。")
                refs = self._evidence_refs(contract_id, body.evidence, db)
                if body.occurred_on > self.today():
                    raise ValueError("发生日期不能晚于今天，请核对后保存。")
                if body.follow_up_due and body.follow_up_due < body.occurred_on:
                    raise ValueError("跟进日期不能早于发生日期。")
                if body.responsible_due and body.responsible_due < body.occurred_on:
                    raise ValueError("责任期限不能早于发生日期。")
                if body.requires_external_review and not body.responsible_due:
                    raise ValueError("需要外部专业复核时必须设置责任期限。")
                created = _now()
                data = {"schema": SCHEMA, "contract_id": contract_id,
                        "contract_version": contract["version"],
                        "contract_source_sha256": contract["data"].get("source_sha256"),
                        "kind": body.kind, "decision": body.decision,
                        "reason": body.reason, "impact": body.impact,
                        "occurred_on": body.occurred_on.isoformat(),
                        "follow_up_due": body.follow_up_due.isoformat() if body.follow_up_due else None,
                        "responsible": {"party": body.responsible_party,
                                         "due": body.responsible_due.isoformat() if body.responsible_due else None},
                        "external_review": {
                            "required": body.requires_external_review,
                            "status": "pending" if body.requires_external_review else "not_required",
                            "reviewer": None, "reference": None, "outcome": None,
                            "reviewed_on": None, "evidence": [], "recorded_by": None, "recorded_at": None,
                        },
                        "status": "open", "evidence": refs,
                        "evidence_status": "verified" if refs else "missing",
                        "created_by": actor["username"], "created_at": created,
                        "closed": None,
                        "history": [{"action": "created", "actor": actor["username"], "at": created,
                                     "note": body.reason, "evidence": refs}]}
                return self._insert(db, data)

            return self.store.command(body.key, ["resolution.create", contract_id, body.model_dump(mode="json")], operation,
                                      guard=lambda: auth.write(request))

        @router.post("/{contract_id}/resolutions/{resolution_id}/action")
        def action(contract_id: str, resolution_id: str, body: ResolutionAction, request: Request, actor=Depends(auth.write)):
            def change(current, db):
                contract = self._contract(contract_id, db)
                self._writable_contract(contract)
                resolution = self._resolution(resolution_id, contract_id, db)
                if current["version"] != resolution["version"]:
                    raise Conflict("解除/争议记录已变化，请刷新后重试。")
                data = deepcopy(resolution["data"])
                if body.action == "close":
                    if data["status"] != "open":
                        raise Conflict("只有进行中的记录可以关闭。")
                    if self._stale(data, contract):
                        raise Conflict("合同版本或原文已变化，请重新登记新的解除/争议决定。")
                    review = data.get("external_review") or {}
                    if review.get("required") and review.get("status") != "completed":
                        raise Conflict("该决定标记为需要外部专业复核，请先登记复核人、参考编号和依据。")
                    refs = self._evidence_refs(contract_id, body.evidence or data.get("evidence", []), db)
                    if not refs:
                        raise Conflict("关闭前至少上传并选择一件解除、争议或例外的原件依据。")
                    data["evidence"] = refs
                    data["evidence_status"] = "verified"
                    data["status"] = "closed"
                    data["closed"] = {"by": actor["username"], "at": _now(), "note": body.note}
                    event = {"action": "closed", "actor": actor["username"], "at": _now(),
                             "note": body.note, "evidence": refs}
                else:
                    if data["status"] != "closed":
                        raise Conflict("只有已关闭的记录可以重开。")
                    data["status"] = "open"
                    data["closed"] = None
                    event = {"action": "reopened", "actor": actor["username"], "at": _now(),
                             "note": body.note, "evidence": data.get("evidence", [])}
                data["history"].append(event)
                return data

            return self.store.change(resolution_id, body.version, "resolution." + body.action, body.key,
                                     body.model_dump(mode="json"), change, guard=lambda: auth.write(request))

        @router.post("/{contract_id}/resolutions/{resolution_id}/review")
        def review(contract_id: str, resolution_id: str, body: ResolutionReview, request: Request,
                   actor=Depends(auth.write)):
            def change(current, db):
                contract = self._contract(contract_id, db)
                self._writable_contract(contract)
                resolution = self._resolution(resolution_id, contract_id, db)
                if current["version"] != resolution["version"]:
                    raise Conflict("解除/争议记录已变化，请刷新后重试。")
                data = deepcopy(resolution["data"])
                review_state = data.get("external_review") or {}
                if not review_state.get("required"):
                    raise Conflict("该决定未标记需要外部专业复核，请先登记新的解除/争议决定。")
                if data.get("status") != "open":
                    raise Conflict("只有进行中的决定可以登记外部专业复核。")
                if self._stale(data, contract):
                    raise Conflict("合同版本或原文已变化，请重新登记新的解除/争议决定。")
                if body.reviewed_on > self.today():
                    raise ValueError("复核日期不能晚于今天，请核对后保存。")
                if body.reviewed_on < date.fromisoformat(data["occurred_on"]):
                    raise ValueError("复核日期不能早于决定发生日期。")
                refs = self._evidence_refs(contract_id, body.evidence, db)
                if not refs:
                    raise Conflict("登记外部专业复核至少需要一件已核对的原件依据。")
                recorded = _now()
                data["external_review"] = {
                    "required": True, "status": "completed", "reviewer": body.reviewer,
                    "reference": body.reference, "outcome": body.outcome,
                    "reviewed_on": body.reviewed_on.isoformat(), "evidence": refs,
                    "recorded_by": actor["username"], "recorded_at": recorded,
                }
                data["history"].append({"action": "external_review_completed", "actor": actor["username"],
                                        "at": recorded, "note": body.outcome, "evidence": refs})
                return data

            return self.store.change(resolution_id, body.version, "resolution.external_review", body.key,
                                     body.model_dump(mode="json"), change, guard=lambda: auth.write(request))

        from core.legal_resolution_recheck import install_recheck
        install_recheck(self, auth, router)

    def _contract(self, contract_id, db):
        try:
            row = self.store.get(contract_id, db)
        except Missing:
            raise HTTPException(404, "请选择合同记录。") from None
        if row["kind"] != "contract":
            raise HTTPException(404, "解除、争议和例外只能关联合同记录。")
        return row

    @staticmethod
    def _writable_contract(row):
        if row["data"].get("status") not in {"active", "completed"}:
            raise Conflict("只有已确认且未被替代的合同可以登记解除、争议或例外。")

    def _rows(self, contract_id, db):
        return [self.store.row(row) for row in db.execute(
            "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.contract_id')=? ORDER BY rowid DESC",
            (KIND, contract_id))]

    def _resolution(self, object_id, contract_id, db):
        try:
            row = self.store.get(object_id, db)
        except Missing:
            raise HTTPException(404, "未找到解除、争议或例外记录。") from None
        if row["kind"] != KIND or row["data"].get("contract_id") != contract_id:
            raise HTTPException(404, "这条记录不属于当前合同。")
        return row

    def _evidence_refs(self, contract_id, refs, db):
        if not refs:
            return []
        try:
            return self.evidence.check(contract_id, refs, db)
        except (Conflict, Missing, ValueError) as error:
            raise Conflict("解除、争议或例外依据未通过原件核对：" + str(error)) from None

    @staticmethod
    def _stale(data, contract):
        return data.get("contract_version") != contract["version"] or data.get("contract_source_sha256") != contract["data"].get("source_sha256")

    def _stale_reason(self, data, contract):
        if self._stale(data, contract):
            return "合同版本或正文哈希已变化；不能据此关闭原决定，请重新登记。"
        return None

    def _summary(self, row, contract):
        data = row["data"]
        responsible = data.get("responsible") or {}
        review = data.get("external_review") or {}
        return {"id": row["id"], "version": row["version"], "kind": data["kind"],
                "decision": data["decision"], "status": data["status"],
                "occurred_on": data["occurred_on"], "follow_up_due": data["follow_up_due"],
                "evidence_count": len(data.get("evidence", [])),
                "evidence_status": data.get("evidence_status"),
                "responsible_party": responsible.get("party"),
                "responsible_due": responsible.get("due"),
                "external_review_required": bool(review.get("required")),
                "external_review_status": review.get("status", "not_required"),
                "external_reviewer": review.get("reviewer"),
                "created_by": data["created_by"], "created_at": data["created_at"],
                "stale": self._stale(data, contract), "stale_reason": self._stale_reason(data, contract),
                "replaced_by": data.get("replaced_by"), "supersedes": data.get("supersedes")}

    def _insert(self, db, kind_or_data, data=None):
        # The durable reminder scanner shares the small store adapter used by
        # workflow engines and passes (kind, data).  Resolution creation
        # predates that adapter and passes only (data), so accept both forms
        # while keeping the source record kind explicit.
        kind = KIND if data is None else kind_or_data
        data = kind_or_data if data is None else data
        object_id = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,NULL)", (object_id, kind, 1, encoded(data)))
        self.store.event(db, object_id, "created", 1)
        return self.store.get(object_id, db)

    def _replace(self, db, row, data, action):
        db.execute("UPDATE records SET version=?, data=? WHERE id=?",
                   (row["version"] + 1, encoded(data), row["id"]))
        self.store.event(db, row["id"], action, row["version"] + 1)
        return self.store.get(row["id"], db)

    def reminder_sources(self, db):
        """Expose only dated, human-follow-up resolutions to the reminder scanner.

        The projection is read-only and contains no contract正文 or original
        bytes.  A stale contract version is surfaced as a same-day recheck;
        it never auto-closes or silently carries the old decision forward.
        Rows without a follow-up date intentionally do not create reminders.
        """
        rows = []
        records = db.execute(
            "SELECT * FROM records WHERE kind=? ORDER BY rowid", (KIND,)
        )
        for raw in records:
            row = self.store.row(raw)
            data = row["data"]
            review = data.get("external_review") or {}
            responsible = data.get("responsible") or {}
            review_pending = review.get("required") and review.get("status") != "completed" and data.get("status") == "open"
            step_key = "external_review" if review_pending else "follow_up"
            due = responsible.get("due") if review_pending else data.get("follow_up_due")
            contract_id = data.get("contract_id")
            contract = None
            try:
                contract = self.store.get(contract_id, db) if contract_id else None
            except Missing:
                contract = None
            stale = (
                contract is None
                or data.get("contract_version") != contract["version"]
                or data.get("contract_source_sha256") != contract["data"].get("source_sha256")
            )
            if not due and stale and data.get("status") == "open":
                due = self.today().isoformat()
            if not due and data.get("status") == "superseded":
                due = data.get("superseded_on")
            if not due:
                continue
            title = "解除 / 争议 / 例外决定"
            if contract:
                title = contract["data"].get("fields", {}).get("title") or title
            step_due = self.today().isoformat() if stale and data.get("status") == "open" else due
            step_status = "done" if data.get("status") in {"closed", "superseded"} else "pending"
            rows.append({
                "id": row["id"],
                "data": {
                    "title": ("登记外部专业复核" if review_pending else "核对法务决定") + ("（合同版本已变化）" if stale else ""),
                    "status": "completed" if step_status == "done" else "active",
                    "case_id": row["id"],
                    "case_title": title,
                    "definition": {"steps": [{"key": step_key, "title": ("核对法务决定（合同版本已变化）" if stale and data.get("status") == "open" else "外部专业复核" if review_pending else "跟进解除、争议或例外决定")}]},
                    "steps": {step_key: {
                        "due": step_due,
                        "notify_on": step_due,
                        "history": data.get("history", []),
                        "status": step_status,
                        "cycle": [row["version"], data.get("contract_version"),
                                  data.get("contract_source_sha256"), stale],
                    }},
                    "source_contract_id": contract_id,
                    "source_resolution_id": row["id"],
                    "review_required": bool(review.get("required")),
                },
            })
        return rows
