from datetime import date, timedelta
from contextlib import contextmanager
from threading import RLock
from decimal import Decimal
from hashlib import sha256
import re
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from core.contracts import Input, Command, Completion, Deadline, ToolCall
from core.store import Store, Conflict
from core.legal_contract_links import (BaseContractReview, intake_context, scoped_dedupe,
                                      validate_confirmation, related_contracts, recheck_base)


class Intake(Input):
    text: str = Field(min_length=15, max_length=100000)
    key: str = Field(min_length=8, max_length=128)
    synthetic: Literal[True]
    previous_id: str | None = None
    base_contract_id: str | None = Field(default=None, min_length=1, max_length=80)


class Review(Command):
    title: str = Field(min_length=2, max_length=120)
    party: str = Field(min_length=2, max_length=120)
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    due: date
    obligation: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class RealIntake(Intake):
    synthetic: Literal[False]


def extract(text):
    # Local label extraction, NOT an LLM or an OpenContracts installation.
    labels = {"title": "合同名称", "party": "对方", "amount": "金额", "due": "履约日期", "obligation": "履约事项"}
    fields = {}
    for name, label in labels.items():
        found = re.search(r"(?m)^" + label + r"[：:][ \t]*([^\r\n]+)", text)
        if found:
            raw = found.group(1)
            value = raw.strip()
            if not value:
                continue
            start = found.start(1) + len(raw) - len(raw.lstrip())
            fields[name] = {"value": value, "start": start, "end": start + len(value),
                            "line": text[:found.start(1)].count("\n") + 1, "method": "local-label"}
    return fields


class LegalStore(Store):
    """Acquire the shared local business lock before reserving a SQLite writer."""
    def __init__(self, root, *, mode, lock):
        self.lock=lock
        super().__init__(root,'legal',mode=mode)

    @contextmanager
    def connect(self):
        with self.lock,super().connect() as db:
            yield db


class LegalDomain:
    def __init__(self, root, auth, today=date.today, *, mode="synthetic-only", lock=None):
        self.store = LegalStore(root, mode=mode, lock=lock or RLock())
        IntakeBody = RealIntake if mode == "production" else Intake
        self.today = today
        router = APIRouter(prefix="/api/legal", dependencies=[Depends(auth.read)])
        self.router = router
        from legal_domain.milestones import Milestones
        self.milestones = Milestones(self, auth)

        @router.get("/records")
        def records():
            return self.store.list('contract')

        @router.get("/records/{object_id}")
        def record(object_id: str):
            with self.store.connect() as db:
                return self.milestones.contract(object_id, db)

        @router.post("/intake", dependencies=[Depends(auth.write)])
        def intake(body: IntakeBody):
            if mode != "production" and not body.text.startswith("【测试资料】"):
                raise ValueError("此版本仅接收以【测试资料】开头的测试文本，请勿上传真实合同。")
            previous = self.store.get(body.previous_id) if body.previous_id else None
            if previous and previous['kind'] != 'contract':
                raise Conflict('请选择合同记录作为上一版，不要选择原件或提醒。')
            if previous and previous["data"]["status"] not in {"active", "completed"}:
                raise Conflict("请选择尚未被替代或归档的合同作为上一版。")
            context = intake_context(self.store, previous, body.base_contract_id)
            digest = sha256(body.text.encode()).hexdigest()
            data = {"status": "draft", "source": body.text, "source_sha256": digest,
                    "candidates": extract(body.text), "fields": None,
                    "previous_id": body.previous_id, "previous_version": previous["version"] if previous else None,
                    "result": None, "review": None, **context}
            return self.store.create("contract", data, body.key, dedupe=scoped_dedupe(digest, context))

        @router.get("/records/{object_id}/related-contracts")
        def associations(object_id: str):
            with self.store.connect() as db:
                return related_contracts(self.store, self.store.get(object_id, db), db)

        @router.post("/records/{object_id}/base-contract/review", dependencies=[Depends(auth.write)])
        def association_review(object_id: str, body: BaseContractReview, actor=Depends(auth.write)):
            return self.store.change(object_id, body.version, "legal.base_contract_reviewed", body.key,
                body.model_dump(mode="json"), lambda current, db: recheck_base(self.store, current, body, actor, db))

        @router.post("/records/{object_id}/confirm", dependencies=[Depends(auth.write)])
        def confirm(object_id: str, body: Review):
            def change(current, db):
                self.milestones.contract(object_id, db)
                data = current["data"]
                if data["status"] != "draft":
                    raise Conflict("合同已确认；请导入新版本保留修改记录。")
                validate_confirmation(self.store, data, db)
                fields = body.model_dump(mode="json", exclude={"key", "version", "confirmed"})
                if data["previous_id"]:
                    prior = self.store.get(data["previous_id"], db)
                    if prior["version"] != data["previous_version"] or prior["data"]["status"] not in {"active", "completed"}:
                        raise Conflict("上一版合同已有变化，请重新导入后核对。")
                    prior_data = {**prior["data"], "status": "superseded", "replaced_by": object_id}
                    from core.store import encoded
                    db.execute("UPDATE records SET version=?,data=? WHERE id=?",
                               (prior["version"] + 1, encoded(prior_data), prior["id"]))
                    self.store.event(db, prior["id"], "superseded", prior["version"] + 1)
                return {**data, "status": "active", "fields": fields,
                        "review": {"by": "admin", "date": self.today().isoformat(),
                                   "method": "human-confirmed", "source_sha256": data["source_sha256"]}}
            return self.store.change(object_id, body.version, "confirmed", body.key, body.model_dump(mode="json"), change)

        @router.post("/records/{object_id}/complete", dependencies=[Depends(auth.write)])
        def complete(object_id: str, body: Completion):
            def change(current, db):
                self.milestones.contract(object_id, db)
                if current["data"]["status"] != "active":
                    raise Conflict("只有已确认且未办结的合同可以登记履约结果。")
                self.milestones.validate_closed(current, db)
                return {**current["data"], "status": "completed", "result": body.note}
            return self.store.change(object_id, body.version, "completed", body.key, body.model_dump(), change)

        @router.post("/records/{object_id}/reschedule", dependencies=[Depends(auth.write)])
        def reschedule(object_id: str, body: Deadline):
            def change(current, db):
                self.milestones.contract(object_id, db)
                if current["data"]["status"] != "active":
                    raise Conflict("只有待履约合同可以调整提醒日期。")
                if 'obligations' in current['data']:
                    raise Conflict('请在履约清单中逐项调整提醒，合同约定日期保持不变。')
                return {**current["data"], "reminder_due": body.due.isoformat(),
                        "date_change_reason": body.reason}
            return self.store.change(object_id, body.version, "rescheduled", body.key, body.model_dump(mode="json"), change)

        @router.post("/records/{object_id}/archive", dependencies=[Depends(auth.write)])
        def archive(object_id: str, body: Completion):
            def change(current, db):
                self.milestones.contract(object_id, db)
                if current["data"]["status"] != "completed":
                    raise Conflict("请先登记履约结果，再归档合同。")
                self.milestones.validate_closed(current, db)
                from core.legal_resolution_recheck import resolution_ledger
                resolution_ledger(self, current, db)
                return {**current["data"], "status": "archived", "archive_note": body.note}
            return self.store.change(object_id, body.version, "archived", body.key, body.model_dump(), change)

        @router.get("/checks")
        def checks():
            return self.checks()

        @router.get("/export")
        def export():
            return self.store.export()

        # A separate router deliberately uses scoped bearer auth, not UI session auth.
        self.tools = APIRouter(prefix="/api/legal/tools")

        @self.tools.post("/run")
        def tool(body: ToolCall, request: Request):
            auth.tool(request, "legal")
            if body.arguments or body.name not in {"legal.review_checks", "legal.obligation_summary"}:
                raise HTTPException(403, "此助手只支持查看待核对事项或合同履约汇总。")
            if body.name == "legal.obligation_summary":
                return self.milestones.agent_summary()
            return {"mode": "deterministic-read-only", "items": self.checks()}

    def checks(self):
        checks = []
        for row in self.store.list('contract'):
            data = row["data"]
            if data["status"] == "draft":
                missing = [name for name in ("title", "party", "amount", "due", "obligation") if name not in data["candidates"]]
                checks.append({"id": row["id"], "message": "合同待核对" + ("，有信息需要补充。" if missing else "，请对照原文确认。"), "kind": "review"})
            elif data["status"] == "active":
                signing_invalid = False
                if data.get('execution_history') and self.milestones.execution:
                    with self.store.connect() as db:
                        signing = self.milestones.execution.status(row, db)
                    if not signing['current']:
                        signing_invalid = True
                        checks.append({'id': row['id'], 'kind': 'review',
                            'message': data['fields']['title'] + '：签署结果已撤回或失效，请核对原件后重新登记。'})
                if 'obligations' in data:
                    with self.store.connect() as db:
                        for item in data['obligations']:
                            terms=item['terms']
                            due=item.get('reminder_due') or terms['due']
                            problems = self.milestones.item_problems(row,item,db)
                            if problems and item['status'] != 'pending' and not signing_invalid:
                                checks.append({'id':row['id'],'item_id':item['id'],'kind':'review',
                                    'message':data['fields']['title']+'：'+terms['title']+'的原办理结果需重新核对，请打开履约清单。'})
                            elif problems and item['status'] == 'pending' and date.fromisoformat(due) <= self.today()+timedelta(days=terms['notice_days']):
                                checks.append({'id':row['id'],'item_id':item['id'],'kind':'due','due':due,
                                    'message':data['fields']['title']+'：'+terms['title']+'，请由'+terms['responsible']+'核对办理。'})
                    continue
                due = data.get("reminder_due") or data["fields"]["due"]
                if date.fromisoformat(due) <= self.today() + timedelta(days=30):
                    checks.append({"id": row["id"], "message": data["fields"]["title"] + "：请跟进履约并登记结果。", "kind": "due", "due": due})
            elif data["status"] in {"completed", "archived"} and ('obligations' in data or data.get('execution_history')):
                with self.store.connect() as db:
                    problems = self.milestones.problems(row, db)
                if problems:
                    checks.append({'id': row['id'], 'kind': 'review',
                        'message': data['fields']['title'] + '：原办理结果需重新核对。请打开履约清单；已归档合同须先重开。'})
        return checks
