"""Human-recorded recruitment decisions and an atomic onboarding handoff.

This ledger does not contact applicants, send offers, make hiring decisions, or
activate an employee.  It stores only a minimal candidate reference; resumes,
identity documents, salary and health data are deliberately outside it.
"""

from copy import deepcopy
from datetime import date
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator

from core.contracts import Command, Input
from core.store import Conflict, Missing, encoded
from core import people_authority as office_access
from people_domain.transitions import ONBOARDING
from people_domain.recruitment_evidence import RecruitmentEvidence


class Candidate(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r"^TEST-[A-Za-z0-9-]{1,30}$")
    name: str = Field(pattern=r"^测试.{1,40}$")
    role: str = Field(min_length=2, max_length=60)
    applied_on: date
    review_due: date
    source_reference: str = Field(default="", max_length=120)
    evidence_mode: Literal['reference_only', 'originals_required'] = 'reference_only'
    synthetic: Literal[True]

    @model_validator(mode="after")
    def dates(self):
        if self.review_due < self.applied_on:
            raise ValueError("初次核对日期不能早于登记日期。")
        return self


class RealCandidate(Candidate):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    name: str = Field(min_length=1, max_length=80, pattern=r"^\S(?:[^\r\n]*\S)?$")
    synthetic: Literal[False]


class InterviewSchedule(Command):
    interview_on: date
    note: str = Field(min_length=2, max_length=500)


class InterviewResult(Command):
    result: Literal["passed", "rejected"]
    decided_on: date
    note: str = Field(min_length=2, max_length=1000)
    offer_due: date | None = None
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def next_due(self):
        if (self.result == "passed") != (self.offer_due is not None):
            raise ValueError("通过面试时请填写录用结果的跟进日期。")
        if self.offer_due is not None and self.offer_due < self.decided_on:
            raise ValueError("录用跟进日期不能早于面试结果日期。")
        return self


class OfferResult(Command):
    result: Literal["accepted", "declined"]
    decided_on: date
    note: str = Field(min_length=2, max_length=1000)
    approval_reference: str = Field(default="", max_length=300)
    acceptance_reference: str = Field(default="", max_length=300)
    handoff_due: date | None = None
    approval_evidence_ids: list[UUID] = Field(default_factory=list, max_length=10)
    acceptance_evidence_ids: list[UUID] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def accepted_basis(self):
        if self.result == "accepted":
            if len(self.approval_reference) < 2 or len(self.acceptance_reference) < 2 or self.handoff_due is None:
                raise ValueError("请登记录用批准、候选人接受依据及入职交接日期。")
            if self.handoff_due < self.decided_on:
                raise ValueError("入职交接日期不能早于接受日期。")
        elif self.approval_reference or self.acceptance_reference or self.handoff_due or self.approval_evidence_ids:
            raise ValueError("未接受录用时请勿填写交接依据。")
        return self


class Handoff(Command):
    employee_code: str = Field(min_length=1, max_length=40)
    start: date
    probation_end: date
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]

    @model_validator(mode="after")
    def dates(self):
        if self.probation_end < self.start:
            raise ValueError("试用期结束不能早于入职日期。")
        return self


class CloseCandidate(Command):
    reason: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class Recruitment:
    kind = "recruitment_candidate"
    domain = "people"
    reminder_kind = "recruitment_reminder"
    reminder_source_type = "recruitment"

    def __init__(self, service, auth, employee_body):
        self.service, self.store, self.lock = service, service.people, service.lock
        self.today = service.today
        self.employee_body = employee_body
        CandidateBody = RealCandidate if self.store.mode == "production" else Candidate
        router = self.router = APIRouter(prefix="/api/people/recruitment", dependencies=[Depends(auth.read)])
        self.evidence = RecruitmentEvidence(self, auth)
        router.include_router(self.evidence.router)

        @router.get("")
        def candidates():
            return self.store.list(self.kind)

        @router.get("/{candidate_id}")
        def candidate(candidate_id: str):
            return self.get(candidate_id)

        @router.post("", dependencies=[Depends(auth.write)])
        def create(body: CandidateBody):
            data = body.model_dump(mode="json", exclude={"key", "synthetic"})
            data.update(status="applied", interview_on=None, offer_due=None, handoff_due=None,
                        accepted_on=None, employee_id=None, history=[], originals=[])
            dedupe = "candidate:" + body.code
            def operation(db):
                scoped=office_access.before("recruitment-create",None,db,data)
                if scoped is not None:data.update(scoped)
                prior = db.execute("SELECT * FROM records WHERE dedupe=?", (dedupe,)).fetchone()
                if prior:
                    row = self.store.row(prior)
                    office_access.before("recruitment-reuse",row,db)
                    if any(row["data"].get(field) != data[field]
                           for field in ("code", "name", "role", "applied_on", "review_due", "source_reference")):
                        raise Conflict("候选人编号已用于另一条记录，请核对后更换。")
                    if row['data'].get('evidence_mode', 'reference_only') != body.evidence_mode:
                        raise Conflict('该候选人的原件核对方式已经登记，请打开原记录核对。')
                    return row
                return self._insert(db, self.kind, data, dedupe)
            with self.lock:
                return self.store.command(body.key, ["create", self.kind, data, dedupe], operation,guard=office_access.guard())

        @router.post("/{candidate_id}/interview", dependencies=[Depends(auth.write)])
        def interview(candidate_id: str, body: InterviewSchedule, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._editable(row, "applied")
                if body.interview_on < date.fromisoformat(data["applied_on"]):
                    raise Conflict("面试日期不能早于候选人登记日期。")
                data.update(status="interviewing", interview_on=body.interview_on.isoformat())
                self._history(data, "interview_scheduled", identity["username"], body.interview_on, body.note)
                return data
            return self._change(candidate_id, body, "recruitment.interview", change)

        @router.post("/{candidate_id}/interview-result", dependencies=[Depends(auth.write)])
        def interview_result(candidate_id: str, body: InterviewResult, identity=Depends(auth.write)):
            def change(row, db):
                data = self._editable(row, "interviewing")
                if body.decided_on < date.fromisoformat(data["interview_on"]) or body.decided_on > self.today():
                    raise Conflict("请核对面试结果日期，不能早于面试或晚于今天。")
                data.update(status="offer_pending" if body.result == "passed" else "closed",
                            offer_due=body.offer_due.isoformat() if body.offer_due else None)
                proofs = self.evidence.bind(row, body.evidence_ids, 'interview_result', db,
                    required=data.get('evidence_mode') == 'originals_required')
                self._history(data, "interview_" + body.result, identity["username"], body.decided_on, body.note, proofs=proofs)
                return data
            return self._change(candidate_id, body, "recruitment.interview-result", change)

        @router.post("/{candidate_id}/offer-result", dependencies=[Depends(auth.write)])
        def offer_result(candidate_id: str, body: OfferResult, identity=Depends(auth.write)):
            def change(row, db):
                data = self._editable(row, "offer_pending")
                last = next(event for event in reversed(data["history"]) if event["action"] == "interview_passed")
                if body.decided_on < date.fromisoformat(last["on"]) or body.decided_on > self.today():
                    raise Conflict("请核对录用结果日期，不能早于面试结果或晚于今天。")
                data.update(status="accepted" if body.result == "accepted" else "closed",
                            handoff_due=body.handoff_due.isoformat() if body.handoff_due else None,
                            accepted_on=body.decided_on.isoformat() if body.result == "accepted" else None)
                required = data.get('evidence_mode') == 'originals_required'
                approval = self.evidence.bind(row, body.approval_evidence_ids, 'offer_approval', db,
                    required=required and body.result == 'accepted')
                acceptance = self.evidence.bind(row, body.acceptance_evidence_ids, 'offer_response', db, required=required)
                self._history(data, "offer_" + body.result, identity["username"], body.decided_on, body.note,
                              approval_reference=body.approval_reference,
                              acceptance_reference=body.acceptance_reference, approval_proofs=approval, acceptance_proofs=acceptance)
                return data
            return self._change(candidate_id, body, "recruitment.offer-result", change)

        @router.post("/{candidate_id}/handoff", dependencies=[Depends(auth.write)])
        def handoff(candidate_id: str, body: Handoff, identity=Depends(auth.write)):
            def operation(db):
                row = self.store.get(candidate_id, db)
                office_access.before("recruitment-handoff",row,db)
                if row["version"] != body.version:
                    raise Conflict("候选人记录已更新，请刷新后核对。")
                data = self._editable(row, "accepted")
                handoff_basis = self.evidence.basis(row, db)
                if body.start < date.fromisoformat(data["accepted_on"]):
                    raise Conflict("入职日期不能早于已登记的接受日期。")
                validated = self.employee_body.model_validate({
                    "key": body.key, "code": body.employee_code, "name": data["name"],
                    "role": data["role"], "start": body.start, "probation_end": body.probation_end,
                    "synthetic": self.store.mode != "production"})
                employee_data = validated.model_dump(mode="json", exclude={"key", "synthetic"})
                employee_data.update(status="onboarding", tasks={task: False for task in ONBOARDING},
                                     recruitment_candidate_id=candidate_id, recruitment_handoff_basis=handoff_basis)
                if db.execute("SELECT 1 FROM records WHERE dedupe=?", (body.employee_code,)).fetchone():
                    raise Conflict("员工编号已存在，请核对后更换。")
                scoped=office_access.before("recruitment-employee",row,db,employee_data)
                if scoped is not None:employee_data.update(scoped)
                employee_id = str(uuid4())
                db.execute("INSERT INTO records VALUES(?,?,?,?,?)",
                           (employee_id, "employee", 1, encoded(employee_data), body.employee_code))
                self.store.event(db, employee_id, "created", 1)
                data.update(status="handed_off", employee_id=employee_id)
                self._history(data, "onboarding_handoff", identity["username"], self.today(), body.note,
                              employee_code=body.employee_code, employee_id=employee_id, basis=deepcopy(handoff_basis))
                data=office_access.after("recruitment-handoff",row,data,db)
                db.execute("UPDATE records SET version=?, data=? WHERE id=?",
                           (row["version"] + 1, encoded(data), candidate_id))
                self.store.event(db, candidate_id, "recruitment.handoff", row["version"] + 1)
                return self.store.get(candidate_id, db)
            with self.lock:
                return self.store.command(body.key, [candidate_id, body.model_dump(mode="json"), "recruitment.handoff"], operation,guard=office_access.guard())

        @router.post("/{candidate_id}/close", dependencies=[Depends(auth.write)])
        def close(candidate_id: str, body: CloseCandidate, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._editable(row, "applied", "interviewing", "offer_pending", "accepted")
                data["status"] = "closed"
                self._history(data, "closed", identity["username"], self.today(), body.reason)
                return data
            return self._change(candidate_id, body, "recruitment.closed", change)

    def get(self, candidate_id, db=None):
        row = self.store.get(candidate_id, db)
        if row["kind"] != self.kind:
            raise Missing("没有找到这条候选人记录，请刷新列表。")
        return row

    def _editable(self, row, *states):
        if row["kind"] != self.kind:
            raise Missing("没有找到这条候选人记录，请刷新列表。")
        if row["data"]["status"] not in states:
            raise Conflict("这条候选人的办理阶段已变化，请刷新后核对。")
        return deepcopy(row["data"])

    def _change(self, candidate_id, body, action, change):
        with self.lock:
            return self.store.change(candidate_id, body.version, action, body.key,
                                     body.model_dump(mode="json"), office_access.wrap_change(change,action),guard=office_access.guard())

    @staticmethod
    def _history(data, action, actor, on, note, **details):
        data["history"].append({"action": action, "actor": actor, "on": on.isoformat(),
                                "note": note, **details})

    def checks(self):
        messages = {"applied": "请核对申请并安排面试。", "interviewing": "请登记面试结果。",
                    "offer_pending": "请登记录用结果及候选人答复。", "accepted": "请核对依据并建立入职清单。"}
        dates = {"applied": "review_due", "interviewing": "interview_on",
                 "offer_pending": "offer_due", "accepted": "handoff_due"}
        result = []
        for row in self.store.list(self.kind):
            data = row["data"]
            if data["status"] in messages:
                result.append({"id": row["id"], "kind": "recruitment", "due": data[dates[data["status"]]],
                               "message": data["name"] + " · " + data["role"] + "：" + messages[data["status"]]})
        return result

    def reminder_sources(self, db):
        sources = []
        definitions = [("review", "核对申请并安排面试", "applied", "review_due"),
                       ("interview", "登记面试结果", "interviewing", "interview_on"),
                       ("offer", "登记录用结果", "offer_pending", "offer_due"),
                       ("handoff", "建立入职清单", "accepted", "handoff_due")]
        for raw in db.execute("SELECT * FROM records WHERE kind=? ORDER BY rowid DESC", (self.kind,)):
            row = self.store.row(raw)
            data = row["data"]
            steps = {}
            for key, _title, status, date_field in definitions:
                steps[key] = {"due": data[date_field] or data["review_due"],
                              "status": "pending" if data["status"] == status else "done",
                              "history": [], "cycle": row["version"]}
            sources.append({"id": row["id"], "data": {
                "title": data["name"] + " · " + data["role"],
                "status": "completed" if data["status"] in {"closed", "handed_off"} else "active",
                "definition": {"steps": [{"key": key, "title": title} for key, title, *_ in definitions]},
                "steps": steps, "history": []}})
        return sources

    def _insert(self, db, kind, data, dedupe=None):
        object_id = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,?)",
                   (object_id, kind, 1, encoded(data), dedupe))
        self.store.event(db, object_id, "created", 1)
        return self.store.get(object_id, db)

    def _replace(self, db, row, data, action):
        db.execute("UPDATE records SET version=?, data=? WHERE id=?",
                   (row["version"] + 1, encoded(data), row["id"]))
        self.store.event(db, row["id"], action, row["version"] + 1)
        return self.store.get(row["id"], db)


__all__ = ["Recruitment"]
