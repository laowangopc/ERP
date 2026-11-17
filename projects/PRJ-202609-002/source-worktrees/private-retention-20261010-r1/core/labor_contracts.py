"""Human-confirmed employment contract links and follow-up.

This records offline facts from the legal and people ledgers. It does not sign,
terminate employment, decide legal validity, or calculate payroll obligations.
"""

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from core.contracts import Command
from core.store import Conflict, Missing, encoded


KIND = "labor_contract"
SCHEMA = "labor-contract/1"


class LaborLink(Command):
    legal_contract_id: UUID
    start_on: date
    end_on: date
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class LaborEnd(Command):
    result: Literal["expired", "early"]
    effective_on: date
    reason: str = Field(min_length=2, max_length=1000)
    evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    legal_resolution_id: UUID | None = None
    confirmed: Literal[True]


def now():
    return datetime.now(timezone.utc).isoformat()


class LaborContracts:
    domain = "people"
    reminder_source_type = "labor_contract"
    reminder_kind = "labor_contract_reminder"

    def __init__(self, people, legal, auth):
        self.people, self.legal = people, legal
        self.store, self.lock, self.today = people.people, people.lock, people.today
        router = self.router = APIRouter(dependencies=[Depends(auth.read)])

        @router.get("/api/people/employment/{employee_id}/labor-contracts")
        def listing(employee_id: str):
            with self.lock, self.store.connect() as db:
                employee = self._employee(employee_id, db)
                rows = self._rows(employee_id, db)
                originals = []
                for ref in employee["data"].get("originals", []):
                    try:
                        originals.append(self.people.employment.original(employee_id, ref, db)[0])
                    except (Conflict, Missing) as error:
                        originals.append({"id": ref, "error": str(error)})
                items = [self._summary(row, db) for row in rows]
                candidates = self._candidates(employee)
                stage = ("onboarding" if employee["data"]["status"] == "onboarding" else
                         "offboarding" if employee["data"]["status"] == "offboarding" else None)
            return {"schema": SCHEMA, "employee": {"id": employee_id, "version": employee["version"],
                    "name": employee["data"]["name"], "code": employee["data"]["code"],
                    "status": employee["data"]["status"]}, "items": items,
                    "candidates": candidates, "originals": originals,
                    "readiness": self.assessment(employee_id, stage) if stage else None,
                    "notice": "只关联已核对线下签署结果的法务合同；期限和续签/终止由本人登记，不自动改变员工在职状态。"}

        @router.get("/api/people/labor-contracts/{record_id}")
        def detail(record_id: str):
            with self.lock, self.store.connect() as db:
                row = self._record(record_id, db)
                employee = self._employee(row["data"]["employee_id"], db)
                check = self._source_check(row, db)
            return {"record": row, "employee": {"id": employee["id"],
                    "name": employee["data"]["name"], "code": employee["data"]["code"]},
                    "source_check": check}

        @router.post("/api/people/employment/{employee_id}/labor-contracts")
        def create(employee_id: str, body: LaborLink, actor=Depends(auth.write)):
            def operation(db):
                employee = self._employee(employee_id, db)
                if employee["version"] != body.version:
                    raise Conflict("员工资料已变化，请刷新后核对。")
                if employee["data"]["status"] not in {"onboarding", "active"}:
                    raise Conflict("请先核对员工入职或在职状态。")
                if any(row["data"]["status"] == "current" for row in self._rows(employee_id, db)):
                    raise Conflict("这位员工已有当前劳动合同，请从原记录办理续签。")
                self._dates(body.start_on, body.end_on)
                source = self._source(str(body.legal_contract_id), employee)
                self._unique_source(source["id"], db)
                return self._insert(db, KIND, self._data(employee, source, body, actor["username"]))

            with self.lock:
                return self.store.command(body.key, ["labor.create", employee_id, body.model_dump(mode="json")], operation)

        @router.post("/api/people/labor-contracts/{record_id}/renew")
        def renew(record_id: str, body: LaborLink, actor=Depends(auth.write)):
            def operation(db):
                previous = self._record(record_id, db)
                if previous["version"] != body.version:
                    raise Conflict("劳动合同记录已变化，请刷新后核对。")
                if previous["data"]["status"] != "current":
                    raise Conflict("只有当前劳动合同可以办理续签。")
                employee = self._employee(previous["data"]["employee_id"], db)
                if employee["data"]["status"] != "active":
                    raise Conflict("员工不是在职状态，请先核对人员资料。")
                self._dates(body.start_on, body.end_on)
                if body.end_on <= date.fromisoformat(previous["data"]["end_on"]):
                    raise ValueError("新合同结束日期须晚于上一期；否则请先核对是否属于更正。")
                source = self._source(str(body.legal_contract_id), employee)
                if source["id"] == previous["data"]["legal"]["id"]:
                    raise Conflict("续签须关联新的已签法务合同，不能复用上一期原件。")
                self._unique_source(source["id"], db)
                data = self._data(employee, source, body, actor["username"], previous_id=record_id)
                next_row = self._insert(db, KIND, data)
                old = deepcopy(previous["data"])
                old.update(status="renewed", renewed_by=next_row["id"])
                old["history"].append({"action": "renewed", "actor": actor["username"], "at": now(),
                                       "next_id": next_row["id"], "note": body.note})
                self._replace(db, previous, old, "labor.renewed")
                return next_row

            with self.lock:
                return self.store.command(body.key, ["labor.renew", record_id, body.model_dump(mode="json")], operation)

        @router.post("/api/people/labor-contracts/{record_id}/end")
        def end(record_id: str, body: LaborEnd, actor=Depends(auth.write)):
            def change(current, db):
                row = self._record(record_id, db)
                if row["data"]["status"] != "current":
                    raise Conflict("只有当前劳动合同可以登记终止结果。")
                employee_id = row["data"]["employee_id"]
                self._employee(employee_id, db)
                check = self._source_check(row, db)
                if not check["current"]:
                    raise Conflict("法务签署依据已变化，请先核对原合同：" + check["problem"])
                if body.effective_on > self.today():
                    raise ValueError("终止结果不能登记未来日期。")
                expiry = date.fromisoformat(row["data"]["end_on"])
                if body.result == "expired":
                    if body.effective_on < expiry or body.legal_resolution_id is not None:
                        raise ValueError("到期终止日期须不早于本期结束日期，且无需选择提前解除决定。")
                    resolution_id = None
                else:
                    if body.effective_on >= expiry or body.legal_resolution_id is None:
                        raise ValueError("提前终止须早于本期结束日期，并选择已核对关闭的解除决定。")
                    resolution_id = str(body.legal_resolution_id)
                    self._resolution(row, resolution_id)
                refs = self._employee_evidence(employee_id, body.evidence_ids, db)
                data = deepcopy(current["data"])
                data.update(status="ended", end_result={"type": body.result,
                    "effective_on": body.effective_on.isoformat(), "reason": body.reason,
                    "evidence": refs, "legal_resolution_id": resolution_id,
                    "actor": actor["username"], "at": now()})
                data["history"].append({"action": "ended", "actor": actor["username"], "at": now(),
                    "result": body.result, "effective_on": body.effective_on.isoformat(),
                    "reason": body.reason, "evidence": refs, "legal_resolution_id": resolution_id})
                return data

            with self.lock:
                return self.store.change(record_id, body.version, "labor.ended", body.key,
                                         body.model_dump(mode="json"), change)

    def _employee(self, employee_id, db):
        try:
            return self.people.employment.employee(employee_id, db)
        except Missing:
            raise HTTPException(404, "未找到员工记录。") from None

    def _record(self, record_id, db):
        try:
            row = self.store.get(record_id, db)
        except Missing:
            raise HTTPException(404, "未找到劳动合同记录。") from None
        if row["kind"] != KIND:
            raise HTTPException(404, "未找到劳动合同记录。")
        return row

    def _rows(self, employee_id, db):
        return [self.store.row(row) for row in db.execute(
            "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.employee_id')=? ORDER BY rowid DESC",
            (KIND, employee_id))]

    @staticmethod
    def _dates(start_on, end_on):
        if end_on <= start_on:
            raise ValueError("劳动合同结束日期须晚于开始日期，请对照已签原件核对。")

    def _source(self, contract_id, employee):
        with self.legal.store.connect() as db:
            try:
                contract = self.legal.milestones.contract(contract_id, db)
            except Missing:
                raise Conflict("请选择已有的法务合同记录。") from None
            signing = self.legal.execution.require_current(contract, db)
            fields = contract["data"]["fields"]
            name = employee["data"]["name"]
            if fields["party"] != name or signing["record"]["counterparty_signer"] != name:
                raise Conflict("法务合同相对方和线下签署人均须与员工姓名一致，请逐项核对。")
            originals = []
            for ref in signing["record"]["evidence"]:
                meta, _ = self.legal.milestones.evidence.read(contract_id, ref, db)
                originals.append({key: meta[key] for key in ("id", "sha256", "size", "filename")})
            return {"id": contract_id, "version": contract["version"],
                    "source_sha256": contract["data"]["source_sha256"],
                    "title": fields["title"], "party": fields["party"],
                    "signing_fingerprint": signing["fingerprint"],
                    "signed_on": signing["record"]["signed_on"], "originals": originals}

    def _source_check(self, row, db, employee=None):
        try:
            employee = employee or self._employee(row["data"]["employee_id"], db)
            current = self._source(row["data"]["legal"]["id"], employee)
            if current["source_sha256"] != row["data"]["legal"]["source_sha256"] or current["signing_fingerprint"] != row["data"]["legal"]["signing_fingerprint"]:
                raise Conflict("法务合同原文或签署依据已变化。")
            return {"current": True, "problem": None, "legal_version": current["version"]}
        except (Conflict, Missing, HTTPException, KeyError, TypeError, ValueError) as error:
            return {"current": False, "problem": str(error), "legal_version": None}

    def assessment(self, employee_id, stage, db=None, *, alias=""):
        """A current evidence snapshot shared by direct forms and linked SOP actions.

        Missing paperwork is recorded as an exception, not used to falsify a
        person's actual employment status. A broken source or an open linked
        contract at offboarding is a blocking inconsistency.
        """
        if stage not in {"onboarding", "offboarding"}:
            raise ValueError("不支持的劳动合同核对阶段。")
        if alias not in {"", "business_people"}:
            raise ValueError("劳动合同核对不能使用未授权的数据表。")
        if db is None:
            if alias:
                raise ValueError("关联台账核对需要同一个事务。")
            with self.lock, self.store.connect() as connection:
                return self.assessment(employee_id, stage, connection)
        if alias:
            employee = self.store.row(db.execute(f"SELECT * FROM {alias}.records WHERE id=?", (employee_id,)).fetchone())
            if employee["kind"] != "employee":
                raise Missing("未找到员工记录。")
            rows = [self.store.row(row) for row in db.execute(
                f"SELECT * FROM {alias}.records WHERE kind=? AND json_extract(data,'$.employee_id')=? ORDER BY rowid DESC",
                (KIND, employee_id))]
        else:
            employee = self._employee(employee_id, db)
            rows = self._rows(employee_id, db)
        current = next((row for row in rows if row["data"]["status"] == "current"), None)
        ended = next((row for row in rows if row["data"]["status"] == "ended"), None)
        matched_end = (ended if ended and stage == "offboarding" and
                       (ended["data"].get("end_result") or {}).get("effective_on") == employee["data"].get("end") else None)
        selected = current or (ended if stage == "offboarding" else None)
        check = self._source_check(selected, db, employee) if selected else None
        if check and not check["current"]:
            status, message = "source_changed", "已关联劳动合同的签署依据无法核对，请先处理来源异常。"
        elif current and stage == "offboarding":
            status, message = "end_pending", "劳动合同仍是当前状态，请先核对并登记终止结果。"
        elif current:
            status, message = "current", "已关联当前签署依据可核对的劳动合同。"
        elif matched_end:
            status, message = "ended", "已登记劳动合同终止结果，请继续核对离职交接和其他事项。"
        elif ended and stage == "offboarding":
            status, message = "date_mismatch", "已有劳动合同终止记录，但生效日期与本次离职日期不同；请核对并在办理说明中记录差异，不把旧结果当本次依据。"
        else:
            status, message = "missing", "没有可用的当前劳动合同记录；如已实际入职或离职，须保留缺件说明并继续补收。"
        snapshot = {"stage": stage, "status": status,
                    "record_id": selected["id"] if selected else None,
                    "record_version": selected["version"] if selected else None,
                    "source_current": check["current"] if check else None,
                    "source_problem": check["problem"] if check else None,
                    "end_result": selected["data"].get("end_result") if selected else None}
        return {**snapshot, "fingerprint": sha256(encoded(snapshot).encode("utf-8")).hexdigest(),
                "ready": status in {"current", "ended", "missing", "date_mismatch"},
                "exception": status in {"missing", "date_mismatch"}, "message": message}

    def _candidates(self, employee):
        result = []
        for row in self.legal.store.list("contract"):
            if row["data"].get("status") not in {"active", "completed", "archived"}:
                continue
            if (row["data"].get("fields") or {}).get("party") != employee["data"]["name"]:
                continue
            try:
                source = self._source(row["id"], employee)
            except (Conflict, Missing, ValueError, KeyError):
                continue
            result.append(source)
        return result

    def _unique_source(self, contract_id, db):
        used = db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.legal.id')=? LIMIT 1",
                          (KIND, contract_id)).fetchone()
        if used:
            raise Conflict("这份已签法务合同已关联劳动合同记录，请先核对原关联。")

    @staticmethod
    def _data(employee, source, body, actor, previous_id=None):
        created = now()
        return {"schema": SCHEMA, "employee_id": employee["id"],
                "employee": {"name": employee["data"]["name"], "code": employee["data"]["code"]},
                "legal": source, "start_on": body.start_on.isoformat(), "end_on": body.end_on.isoformat(),
                "status": "current", "previous_id": previous_id, "renewed_by": None,
                "end_result": None, "created_by": actor, "created_at": created,
                "history": [{"action": "linked" if not previous_id else "renewal.linked", "actor": actor,
                             "at": created, "note": body.note, "legal_contract_id": source["id"]}]}

    def _employee_evidence(self, employee_id, refs, db):
        if len(set(refs)) != len(refs):
            raise ValueError("同一人力原件无需重复选择。")
        return [self.people.employment.original(employee_id, str(ref), db)[0]["id"] for ref in refs]

    def _resolution(self, row, resolution_id):
        with self.legal.store.connect() as db:
            try:
                resolution = self.legal.store.get(resolution_id, db)
                contract = self.legal.milestones.contract(row["data"]["legal"]["id"], db)
            except Missing:
                raise Conflict("提前解除决定或法务合同不可用，请核对原记录。") from None
            data = resolution["data"]
            if (resolution["kind"] != "legal-resolution" or data.get("contract_id") != contract["id"]
                    or data.get("kind") != "termination" or data.get("decision") != "terminate"
                    or data.get("status") != "closed" or not data.get("evidence")
                    or data.get("contract_version") != contract["version"]
                    or data.get("contract_source_sha256") != contract["data"].get("source_sha256")):
                raise Conflict("提前终止须关联当前法务合同上已关闭、未过期且有原件依据的解除决定。")
            self.legal.milestones.evidence.check(contract["id"], data["evidence"], db)

    def _summary(self, row, db):
        data = row["data"]
        return {"id": row["id"], "version": row["version"], "status": data["status"],
                "start_on": data["start_on"], "end_on": data["end_on"],
                "legal": data["legal"], "previous_id": data.get("previous_id"),
                "renewed_by": data.get("renewed_by"), "end_result": data.get("end_result"),
                "source_check": self._source_check(row, db)}

    def _insert(self, db, kind, data):
        record_id = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,NULL)", (record_id, kind, 1, encoded(data)))
        self.store.event(db, record_id, "created", 1)
        return self.store.get(record_id, db)

    def _replace(self, db, row, data, action):
        version = row["version"] + 1
        db.execute("UPDATE records SET version=?,data=? WHERE id=?", (version, encoded(data), row["id"]))
        self.store.event(db, row["id"], action, version)

    def reminder_sources(self, db):
        result = []
        for row in [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind=?", (KIND,))]:
            data = row["data"]
            expiry = date.fromisoformat(data["end_on"])
            check = self._source_check(row, db)
            pending = data["status"] == "current"
            steps = {"expiry": {"due": data["end_on"],
                      "notify_on": (expiry - timedelta(days=60)).isoformat(),
                      "status": "pending" if pending else "done", "history": data["history"]},
                     "source": {"due": self.today().isoformat(),
                      "status": "pending" if pending and not check["current"] else "done",
                      "history": data["history"], "cycle": check["legal_version"] or "needs-review"}}
            result.append({"id": row["id"], "data": {"title": data["employee"]["name"] + " · 劳动合同",
                "status": "active", "steps": steps,
                "definition": {"steps": [{"key": "expiry", "title": "核对劳动合同到期与续签"},
                                         {"key": "source", "title": "核对法务合同签署依据"}]},
                "history": []}})
        return result
