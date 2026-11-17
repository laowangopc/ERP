"""Bounded administrative term renewal with human decisions and file evidence."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator

from core.contracts import Command, Completion, Input
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded


class RenewalCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r"^TEST-[A-Za-z0-9-]{1,30}$")
    category: Literal["certificate", "lease", "service", "subscription"]
    title: str = Field(min_length=2, max_length=120)
    provider: str = Field(min_length=2, max_length=120)
    owner: str = Field(min_length=2, max_length=80)
    valid_from: date
    valid_until: date
    lead_days: int = Field(ge=1, le=365)
    fee: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    plan: str = Field(default="", max_length=80)
    seat_limit: int = Field(default=0, ge=0, le=1000)
    note: str = Field(min_length=2, max_length=1000)
    synthetic: Literal[True]

    @model_validator(mode="after")
    def valid_dates(self):
        if self.valid_until <= self.valid_from:
            raise ValueError("结束日期必须晚于开始日期。")
        if self.category == "subscription" and (len(self.plan) < 2 or self.seat_limit < 1):
            raise ValueError("订阅请填写套餐和可用账号数量。")
        if self.category != "subscription" and (self.plan or self.seat_limit):
            raise ValueError("只有办公订阅需要填写套餐和账号数量。")
        return self


class RealRenewalCreate(RenewalCreate):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    synthetic: Literal[False]


class MaterialsConfirm(Command):
    evidence_ids: list[UUID] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class RenewalDecision(Command):
    decision: Literal["renew", "stop"]
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class RenewalResult(Command):
    new_from: date
    new_until: date
    fee: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    evidence_ids: list[UUID] = Field(min_length=1, max_length=20)
    result_reference: str = Field(min_length=2, max_length=160)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]

    @model_validator(mode="after")
    def valid_dates(self):
        if self.new_until <= self.new_from:
            raise ValueError("新期限的结束日期必须晚于开始日期。")
        return self


class StopResult(Command):
    stopped_on: date
    evidence_ids: list[UUID] = Field(min_length=1, max_length=20)
    result_reference: str = Field(min_length=2, max_length=160)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class AccessRequest(Command):
    employee_id: UUID
    account_label: str = Field(min_length=2, max_length=160)
    permission: str = Field(min_length=2, max_length=80)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class AccessResult(Command):
    effective_on: date
    result_reference: str = Field(min_length=2, max_length=160)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


def stamp(actor, action, **detail):
    return {"actor": actor, "action": action,
            "at": datetime.now(timezone.utc).isoformat(), **detail}


class Renewals:
    domain = "admin"
    reminder_source_type = "renewal"
    reminder_kind = "renewal_reminder"

    def __init__(self, host, auth):
        self.host, self.store, self.today = host, host.admin, host.today
        self.files = RecordEvidence(self.store, "renewal", host.lock,
                                    upload_guard=self._upload_guard)
        self.router = APIRouter(prefix="/api/admin/renewals", dependencies=[Depends(auth.read)])
        self.files.routes(self.router, auth)
        body_type = RealRenewalCreate if self.store.mode == "production" else RenewalCreate
        r = self.router

        @r.get("")
        def list_renewals():
            return self.store.list("renewal")

        @r.post("")
        def create(body: body_type, identity=Depends(auth.write)):
            data = body.model_dump(mode="json", exclude={"key", "synthetic"})
            initial = dict(data)
            data.update(renewal_schema=1, status="active", period_no=1, pending=None,
                        periods=[], originals=[], accounts=[], initial=initial,
                        history=[stamp(identity["username"], "created")])
            with host.lock:
                existing = next((item for item in self.store.list()
                                 if item["data"].get("code") == body.code), None)
                if existing and (existing["kind"] != "renewal" or existing["data"].get("renewal_schema") != 1):
                    raise Conflict("该编号已用于其他行政事项，请换一个编号。")
                if existing and any(existing["data"].get("initial", {}).get(name, 0 if name == "seat_limit" else "") != initial[name] for name in
                                    ("code", "category", "title", "provider", "owner", "valid_from", "valid_until", "lead_days", "fee", "plan", "seat_limit", "note")):
                    raise Conflict("该编号对应其他内容，请打开原记录或换一个编号。")
                return self.store.create("renewal", data, body.key, dedupe=body.code)

        @r.get("/{object_id}")
        def detail(object_id: str):
            with self.store.connect() as db:
                row = self._record(object_id, db)
                return {"record": row, "originals": self.files.metadata(row, db)}

        @r.post("/{object_id}/accounts/request")
        def request_access(object_id: str, body: AccessRequest, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._subscription(row)
                if data["status"] != "active" or not date.fromisoformat(data["valid_from"]) <= self.today() <= date.fromisoformat(data["valid_until"]):
                    raise Conflict("订阅未生效、已停用或到期，请先核对当前期限。")
                if data["pending"] and (data["pending"].get("decision") or {}).get("value") == "stop":
                    raise Conflict("这项订阅正在办理停用，请先完成停用核对。")
                person = self._employee(str(body.employee_id))
                if person["data"]["status"] not in {"onboarding", "active"}:
                    raise Conflict("这位员工正在离职或已离职，请核对人员状态。")
                accounts = data.get("accounts", [])
                if sum(item["status"] in {"requested", "active"} for item in accounts) >= data["seat_limit"]:
                    raise Conflict("可用账号数量已满，请先核对停用记录或订阅数量。")
                if any(item["account_label"].casefold() == body.account_label.casefold() and
                       item["status"] in {"requested", "active"} for item in accounts):
                    raise Conflict("此订阅中已有同名账号待办理或正在使用，请打开原记录核对归属。")
                item = {"id": str(uuid4()), "employee_id": str(body.employee_id),
                        "account_label": body.account_label, "permission": body.permission,
                        "status": "requested", "history": [stamp(identity["username"], "access-requested", note=body.note)]}
                return {**data, "accounts": [*accounts, item],
                        "history": [*data["history"], stamp(identity["username"], "access-requested", account_id=item["id"])]}
            return self._change(object_id, body, "renewal.access-requested", change)

        @r.post("/{object_id}/accounts/{account_id}/activate")
        def activate_access(object_id: str, account_id: str, body: AccessResult, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._subscription(row)
                account = self._account(data, account_id, "requested")
                person = self._employee(account["employee_id"])
                if person["data"]["status"] != "active" or data["status"] != "active":
                    raise Conflict("账号只能在员工在职且订阅有效时确认开通。")
                if data["pending"] and (data["pending"].get("decision") or {}).get("value") == "stop":
                    raise Conflict("这项订阅已决定停用，待开通账号应取消申请。")
                if not date.fromisoformat(data["valid_from"]) <= body.effective_on <= min(self.today(), date.fromisoformat(data["valid_until"])):
                    raise Conflict("开通日期须在当前订阅期限内，且不能晚于今天。")
                event = stamp(identity["username"], "access-activated", effective_on=body.effective_on.isoformat(),
                              result_reference=body.result_reference, note=body.note)
                return self._account_change(data, account_id, "active", event)
            return self._change(object_id, body, "renewal.access-activated", change)

        @r.post("/{object_id}/accounts/{account_id}/disable")
        def disable_access(object_id: str, account_id: str, body: AccessResult, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._subscription(row)
                account = self._account(data, account_id, "active")
                activated = next(event for event in account["history"] if event["action"] == "access-activated")
                if not date.fromisoformat(activated["effective_on"]) <= body.effective_on <= self.today():
                    raise Conflict("停用日期不能早于开通日期，也不能晚于今天。")
                event = stamp(identity["username"], "access-disabled", effective_on=body.effective_on.isoformat(),
                              result_reference=body.result_reference, note=body.note)
                return self._account_change(data, account_id, "disabled", event)
            return self._change(object_id, body, "renewal.access-disabled", change)

        @r.post("/{object_id}/accounts/{account_id}/cancel")
        def cancel_access(object_id: str, account_id: str, body: Completion, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._subscription(row)
                self._account(data, account_id, "requested")
                return self._account_change(data, account_id, "cancelled",
                                            stamp(identity["username"], "access-cancelled", note=body.note))
            return self._change(object_id, body, "renewal.access-cancelled", change)

        @r.post("/{object_id}/start")
        def start(object_id: str, body: Completion, identity=Depends(auth.write)):
            def change(row, _db):
                data = self._data(row)
                if data["status"] != "active" or data["pending"]:
                    raise Conflict("当前期限已有续期办理，或该服务已停用；请核对原记录。")
                pending = {"id": str(uuid4()), "status": "preparing", "started_by": identity["username"],
                           "started_at": stamp(identity["username"], "start")["at"], "materials": [],
                           "decision": None, "result": None, "note": body.note}
                return {**data, "pending": pending,
                        "history": [*data["history"], stamp(identity["username"], "start", note=body.note)]}
            return self._change(object_id, body, "renewal.start", change)

        @r.post("/{object_id}/materials")
        def materials(object_id: str, body: MaterialsConfirm, identity=Depends(auth.write)):
            def change(row, db):
                data = self._data(row)
                pending = self._pending(data, "preparing")
                refs = self._recent_refs(object_id, body.evidence_ids, db, pending["started_at"])
                pending = {**pending, "status": "ready", "materials": refs,
                           "material_check": stamp(identity["username"], "materials-confirmed", note=body.note)}
                return {**data, "pending": pending,
                        "history": [*data["history"], pending["material_check"]]}
            return self._change(object_id, body, "renewal.materials", change)

        @r.post("/{object_id}/decision")
        def decide(object_id: str, body: RenewalDecision, identity=Depends(auth.write)):
            def change(row, db):
                data = self._data(row)
                pending = self._pending(data, "ready")
                self.files.check(object_id, [UUID(ref) for ref in pending["materials"]], db)
                decision = stamp(identity["username"], "decision", value=body.decision, reason=body.reason)
                return {**data, "pending": {**pending, "status": "awaiting-result", "decision": decision},
                        "history": [*data["history"], decision]}
            return self._change(object_id, body, "renewal.decision", change)

        @r.post("/{object_id}/renewed")
        def renewed(object_id: str, body: RenewalResult, identity=Depends(auth.write)):
            def change(row, db):
                data = self._data(row)
                pending = self._pending(data, "awaiting-result", "renew")
                if body.new_until <= date.fromisoformat(data["valid_until"]):
                    raise Conflict("新到期日必须晚于旧到期日，才能关闭本轮续期。")
                refs = self._result_refs(object_id, pending, body.evidence_ids, db)
                result = stamp(identity["username"], "renewed", new_from=body.new_from.isoformat(),
                               new_until=body.new_until.isoformat(), fee=str(body.fee),
                               evidence_ids=refs, result_reference=body.result_reference, note=body.note)
                old_period = {"number": data["period_no"], "valid_from": data["valid_from"],
                              "valid_until": data["valid_until"], "fee": data["fee"],
                              "renewal": {**pending, "status": "closed", "result": result}}
                return {**data, "valid_from": body.new_from.isoformat(), "valid_until": body.new_until.isoformat(),
                        "fee": str(body.fee), "period_no": data["period_no"] + 1, "pending": None,
                        "periods": [*data["periods"], old_period], "history": [*data["history"], result]}
            return self._change(object_id, body, "renewal.renewed", change)

        @r.post("/{object_id}/stopped")
        def stopped(object_id: str, body: StopResult, identity=Depends(auth.write)):
            def change(row, db):
                data = self._data(row)
                pending = self._pending(data, "awaiting-result", "stop")
                if any(item["status"] in {"requested", "active"} for item in data.get("accounts", [])):
                    raise Conflict("还有办公账号待取消或实际停用，请先逐个核对结果。")
                if body.stopped_on > host.today():
                    raise Conflict("停用日期不能晚于今天。")
                refs = self._result_refs(object_id, pending, body.evidence_ids, db)
                result = stamp(identity["username"], "stopped", stopped_on=body.stopped_on.isoformat(),
                               evidence_ids=refs, result_reference=body.result_reference, note=body.note)
                old_period = {"number": data["period_no"], "valid_from": data["valid_from"],
                              "valid_until": data["valid_until"], "fee": data["fee"],
                              "renewal": {**pending, "status": "closed", "result": result}}
                return {**data, "status": "stopped", "pending": None,
                        "periods": [*data["periods"], old_period], "history": [*data["history"], result]}
            return self._change(object_id, body, "renewal.stopped", change)

    def _record(self, object_id, db):
        row = self.store.get(object_id, db)
        self._data(row)
        return row

    @staticmethod
    def _data(row):
        if row["kind"] != "renewal" or row["data"].get("renewal_schema") != 1:
            raise Missing("未找到专用续期记录；旧证照申请仍从行政台账查看。")
        return row["data"]

    def _subscription(self, row):
        data = self._data(row)
        if data["category"] != "subscription":
            raise Conflict("只有办公订阅可以办理员工账号。")
        return data

    def _employee(self, employee_id):
        row = self.host.people.get(employee_id)
        if row["kind"] != "employee":
            raise Missing("未找到这位员工，请从人力名册重新选择。")
        return row

    @staticmethod
    def _account(data, account_id, status):
        account = next((item for item in data.get("accounts", []) if item["id"] == account_id), None)
        if not account or account["status"] != status:
            raise Conflict("账号办理状态已变化，请刷新记录再核对。")
        return account

    @staticmethod
    def _account_change(data, account_id, status, event):
        accounts = [{**item, "status": status, "history": [*item["history"], event]}
                    if item["id"] == account_id else item for item in data["accounts"]]
        return {**data, "accounts": accounts,
                "history": [*data["history"], {**event, "account_id": account_id}]}

    def open_access_count(self, employee_id):
        return sum(item["employee_id"] == employee_id and item["status"] in {"requested", "active"}
                   for row in self.store.list("renewal") if row["data"]["category"] == "subscription"
                   for item in row["data"].get("accounts", []))

    def _employees(self):
        return {row["id"]: row["data"] for row in self.host.people.list("employee")}

    @staticmethod
    def _pending(data, status, decision=None):
        pending = data["pending"]
        if data["status"] != "active" or not pending or pending["status"] != status:
            raise Conflict("这轮续期当前不能这样办理，请刷新记录并核对步骤。")
        if decision and pending["decision"]["value"] != decision:
            raise Conflict("本人选择的续办或停用结果不同，请核对后重试。")
        return pending

    def _upload_guard(self, row, _db):
        data = self._data(row)
        if data["status"] != "active" or not data["pending"]:
            raise Conflict("请先开始本轮续期办理，再上传这一轮的材料或结果凭证。")

    def _recent_refs(self, object_id, refs, db, after):
        checked = self.files.check(object_id, refs, db)
        cutoff = datetime.fromisoformat(after)
        if any(datetime.fromisoformat(self.files.read(object_id, ref, db)[0]["at"]) <= cutoff
               for ref in checked):
            raise Conflict("请上传本轮办理中新取得的原件，不能复用旧周期材料或结果。")
        return checked

    def _result_refs(self, object_id, pending, refs, db):
        checked = self._recent_refs(object_id, refs, db, pending["decision"]["at"])
        if set(checked) & set(pending["materials"]):
            raise Conflict("结果依据应为新上传的续办或停用凭证，不能复用准备材料。")
        self.files.check(object_id, [UUID(ref) for ref in pending["materials"]], db)
        # Uploads deliberately keep duplicates. New IDs/timestamps are not proof
        # that a result differs from preparation or an already completed cycle.
        result_hashes = [self.files.read(object_id, ref, db)[0]["sha256"] for ref in checked]
        if len(result_hashes) != len(set(result_hashes)):
            raise Conflict("结果原件中有相同内容的副本，请只选择一份并核对独立结果。")
        material_hashes = {self.files.read(object_id, ref, db)[0]["sha256"]
                           for ref in pending["materials"]}
        if set(result_hashes) & material_hashes:
            raise Conflict("结果凭证不能与本轮准备材料内容相同；改名或重新上传不能替代独立结果。")
        data = self._record(object_id, db)["data"]
        period_no = next((period["number"] for period in data["periods"]
                          if period["renewal"]["id"] == pending["id"]), data["period_no"])
        old_result_hashes = {self.files.read(object_id, ref, db)[0]["sha256"]
                             for period in data["periods"]
                             if period["number"] < period_no
                             for ref in period["renewal"]["result"]["evidence_ids"]}
        if set(result_hashes) & old_result_hashes:
            raise Conflict("结果凭证与旧周期结果内容相同，请核对本轮实际续办或停用凭证。")
        return checked

    def _change(self, object_id, body, action, change):
        with self.host.lock:
            return self.store.change(object_id, body.version, action, body.key,
                                     body.model_dump(mode="json"), change)

    def _insert(self, db, kind, data):
        ref = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,NULL)", (ref, kind, 1, encoded(data)))
        self.store.event(db, ref, "created", 1)
        return self.store.get(ref, db)

    def _replace(self, db, row, data, action):
        db.execute("UPDATE records SET version=?,data=? WHERE id=?",
                   (row["version"] + 1, encoded(data), row["id"]))
        self.store.event(db, row["id"], action, row["version"] + 1)
        return self.store.get(row["id"], db)

    def _local_day(self, value):
        china = timezone(timedelta(hours=8))
        return min(datetime.fromisoformat(value).astimezone(china).date(), self.today()).isoformat()

    def checks(self):
        result = []
        employees = self._employees()
        for row in self.store.list("renewal"):
            data = self._data(row)
            if data["category"] == "subscription":
                for account in data.get("accounts", []):
                    employee = employees.get(account["employee_id"], {})
                    employee_status = employee.get("status")
                    label = employee.get("name", "员工记录待核对") + " / " + account["account_label"]
                    if account["status"] == "active" and (employee_status in {"offboarding", "departed", None} or data["status"] == "stopped"):
                        result.append({"id": row["id"], "kind": "review", "due": self.today().isoformat(),
                                       "message": data["title"] + "：" + label + " 需要核对实际停用结果。"})
                    elif account["status"] == "requested" and employee_status in {"active", "offboarding", "departed", None}:
                        action = "核对开通或取消" if employee_status == "active" else "取消申请并核对人员状态"
                        result.append({"id": row["id"], "kind": "review", "due": self.today().isoformat(),
                                       "message": data["title"] + "：" + label + " 等待" + action + "。"})
            if data["status"] != "active":
                continue
            lead = date.fromisoformat(data["valid_until"]) - timedelta(days=data["lead_days"])
            pending = data["pending"]
            if pending is None and lead <= self.host.today():
                message = "请核对到期事项并开始续办或停用。"
                due = lead.isoformat()
            elif pending and pending["status"] == "preparing":
                message = "请上传并核对本轮准备材料。"
                due = self._local_day(pending["started_at"])
            elif pending and pending["status"] == "ready":
                message = "请本人决定续办或停用。"
                due = self._local_day(pending["material_check"]["at"])
            elif pending and pending["status"] == "awaiting-result":
                message = "请登记实际续办或停用结果与凭证。"
                due = self._local_day(pending["decision"]["at"])
            else:
                continue
            result.append({"id": row["id"], "kind": "due", "due": due,
                           "message": data["title"] + "：" + message})
        return result

    def reminder_sources(self, db):
        result = []
        employees = self._employees()
        for raw in db.execute("SELECT * FROM records WHERE kind='renewal' ORDER BY rowid DESC"):
            row = self.store.row(raw)
            data = self._data(row)
            pending = data["pending"]
            active = data["status"] == "active"
            lead = (date.fromisoformat(data["valid_until"]) - timedelta(days=data["lead_days"])).isoformat()
            materials_due = self._local_day(pending["started_at"]) if pending else data["valid_until"]
            decision_due = self._local_day(pending["material_check"]["at"]) if pending and pending.get("material_check") else data["valid_until"]
            result_due = self._local_day(pending["decision"]["at"]) if pending and pending.get("decision") else data["valid_until"]
            steps = [("start", "开始续办或停用核对", lead, active and pending is None),
                     ("materials", "核对续期准备材料", materials_due, active and pending is not None and pending["status"] == "preparing"),
                     ("decision", "本人确认续办或停用", decision_due, active and pending is not None and pending["status"] == "ready"),
                     ("result", "登记实际结果并关闭旧任务", result_due, active and pending is not None and pending["status"] == "awaiting-result")]
            account_events = {}
            for account in data.get("accounts", []):
                employee = employees.get(account["employee_id"], {})
                status = employee.get("status")
                pending_access = account["status"] == "requested" and status in {"active", "offboarding", "departed", None}
                revoke_access = account["status"] == "active" and (status in {"offboarding", "departed", None} or not active)
                key = "account_" + account["id"]
                account_events[key] = account["history"]
                label = employee.get("name", "员工记录待核对") + " / " + account["account_label"]
                title = ("核对账号开通或取消：" if pending_access else "核对账号实际停用：") + label
                steps.append((key, title, self.today().isoformat(), pending_access or revoke_access))
            source_active = active or any(open_ for key, _, _, open_ in steps if key.startswith("account_"))
            result.append({"id": row["id"], "data": {"title": data["title"],
                "status": "active" if source_active else "completed",
                "definition": {"steps": [{"key": key, "title": title} for key, title, _, _ in steps]},
                "steps": {key: {"due": due, "status": "pending" if open_ else "done", "history": account_events.get(key, []),
                                "cycle": data["period_no"]} for key, _, due, open_ in steps}, "history": []}})
        return result
