from datetime import date, timedelta
from decimal import Decimal
from threading import RLock
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, model_validator
from core.contracts import Input, Command, Completion, ToolCall
from core.store import Store, Conflict, Missing
from core import people_authority as office_access
from people_domain import transitions
from people_domain.transitions import ONBOARDING, OFFBOARDING
from people_domain.employment import Employment
from people_domain.employee_materials import EmployeeMaterials
from people_domain.private_materials import PrivateMaterials
from people_domain.recruitment import Recruitment
from people_domain.time_requests import TimeRequests
from people_domain.leave_balances import LeaveBalances
from people_domain.payroll import PayrollPreparation
from people_domain.policies import Policies
from people_domain.assets import Assets, ADMIN_KINDS
from people_domain.purchases import Purchases
from people_domain.stock import Stock
from people_domain.seals import Seals
from people_domain.meetings import Meetings
from people_domain.renewals import Renewals
from people_domain.documents import Documents
from people_domain.service_requests import ServiceRequests


class Employee(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r"^TEST-[A-Za-z0-9-]{1,30}$")
    name: str = Field(pattern=r"^测试.{1,40}$")
    role: str = Field(min_length=2, max_length=60)
    start: date
    probation_end: date
    synthetic: Literal[True]

    @model_validator(mode="after")
    def dates(self):
        if self.probation_end < self.start:
            raise ValueError("试用期结束不能早于入职日期")
        return self


class TaskCheck(Command):
    task: str = Field(max_length=40)
    done: bool


class Departure(Command):
    end: date
    confirmed: Literal[True]


class AdminRequest(Input):
    key: str = Field(min_length=8, max_length=128)
    category: Literal["asset", "purchase", "certificate", "meeting", "seal", "document"]
    title: str = Field(min_length=2, max_length=120)
    code: str = Field(pattern=r"^TEST-[A-Za-z0-9-]{1,30}$")
    due: date
    amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    note: str = Field(default="", max_length=500)
    synthetic: Literal[True]


class Loan(Command):
    employee_id: UUID
    confirmed: Literal[True]


class RealEmployee(Employee):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    name: str = Field(min_length=1, max_length=80, pattern=r"^\S(?:[^\r\n]*\S)?$")
    synthetic: Literal[False]


class RealAdminRequest(AdminRequest):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
    synthetic: Literal[False]


class PeopleDomain:
    def __init__(self, people_root, admin_root, auth, today=date.today, *, mode="synthetic-only"):
        self.people = Store(people_root, "people", mode=mode)
        self.admin = Store(admin_root, "admin", mode=mode)
        EmployeeBody = RealEmployee if mode == "production" else Employee
        AdminBody = RealAdminRequest if mode == "production" else AdminRequest
        self.lock = RLock()  # One-process test scope. Not a distributed transaction.
        self.today = today
        self.labor_contracts = None  # Wired by the complete workbench after legal services are ready.
        self.offboarding_expenses = None  # Wired to the same local finance workbench.
        self.offboarding_settlement = None
        self.employment = Employment(self, auth)
        self.materials = EmployeeMaterials(self, auth)
        self.private_materials = PrivateMaterials(self, auth)
        self.recruitment = Recruitment(self, auth, EmployeeBody)
        self.policies = Policies(self, auth)
        self.time_requests = TimeRequests(self, auth)
        self.leave_balances = LeaveBalances(self, auth)
        self.payroll = PayrollPreparation(self, auth)
        self.assets = Assets(self, auth)
        self.purchases = Purchases(self, auth)
        self.stock = Stock(self, auth)
        self.seals = Seals(self, auth)
        self.meetings = Meetings(self, auth)
        self.renewals = Renewals(self, auth)
        self.documents = Documents(self, auth)
        self.service_requests = ServiceRequests(self, auth)
        self.router = APIRouter(dependencies=[Depends(auth.read)])
        self.router.include_router(self.employment.router)
        self.router.include_router(self.materials.router)
        self.router.include_router(self.private_materials.router)
        self.router.include_router(self.recruitment.router)
        self.router.include_router(self.time_requests.router)
        self.router.include_router(self.leave_balances.router)
        self.router.include_router(self.payroll.router)
        self.router.include_router(self.policies.router)
        self.router.include_router(self.assets.router)
        self.router.include_router(self.purchases.router)
        self.router.include_router(self.stock.router)
        self.router.include_router(self.seals.router)
        self.router.include_router(self.meetings.router)
        self.router.include_router(self.renewals.router)
        self.router.include_router(self.documents.router)
        self.router.include_router(self.service_requests.router)
        r = self.router

        @r.get("/api/people/records")
        def employees():
            return self.people.list('employee')

        @r.post("/api/people/records", dependencies=[Depends(auth.write)])
        def add_employee(body: EmployeeBody):
            data = body.model_dump(mode="json", exclude={"key", "synthetic"})
            data.update(status="onboarding", tasks={task: False for task in ONBOARDING})
            with self.lock:
                return office_access.create_employee(self.people,data,body.key,body.code)

        @r.post("/api/people/records/{object_id}/task", dependencies=[Depends(auth.write)])
        def task(object_id: str, body: TaskCheck):
            def change(current, db):
                self.employment.employee(object_id, db)
                if body.done and body.task in {'核对入职资料', '确认资料归档'}:
                    self.materials.guard(current, 'onboarding' if body.task == '核对入职资料' else 'offboarding', db)
                if body.task == "确认账号关闭" and body.done and self.account_outstanding(object_id, db=db):
                    raise Conflict("还有办公账号未停用或取消，请先核对账号台账。")
                return transitions.task(current['data'], body.task, body.done)
            with self.lock:
                return office_access.employee_change(self.people, object_id, body.version, "task-reviewed", body.key, body.model_dump(), change)

        @r.post("/api/people/records/{object_id}/activate", dependencies=[Depends(auth.write)])
        def activate(object_id: str, body: Completion):
            def change(current, db):
                self.employment.employee(object_id, db)
                self.materials.guard(current, 'onboarding', db)
                review = self.labor_assessment(object_id, 'onboarding', db)
                data = transitions.employee(current['data'], 'activate', body.note)
                if review:
                    data['labor_review'] = {**review, 'note': body.note, 'via': 'employee-form'}
                return data
            with self.lock:
                return office_access.employee_change(self.people, object_id, body.version, "activated", body.key, body.model_dump(), change)

        @r.post("/api/people/records/{object_id}/depart", dependencies=[Depends(auth.write)])
        def depart(object_id: str, body: Departure):
            def change(current, db):
                self.employment.employee(object_id, db)
                return transitions.employee(current['data'], 'depart', end=body.end)
            with self.lock:
                return office_access.employee_change(self.people, object_id, body.version, "departure-started", body.key, body.model_dump(mode="json"), change)

        @r.post("/api/people/records/{object_id}/finish", dependencies=[Depends(auth.write)])
        def finish(object_id: str, body: Completion):
            def change(current, db):
                self.employment.employee(object_id, db)
                self.materials.guard(current, 'offboarding', db)
                review = self.labor_assessment(object_id, 'offboarding', db)
                if self.offboarding_expenses is None:
                    raise Conflict('当前工作区未连接员工报销，请检查财务台账后再办结离职。')
                expenses = self.offboarding_expenses.guard(current, db)
                if self.offboarding_settlement is None:
                    raise Conflict('当前工作区未连接员工结算，请核对部署后再办理。')
                settlement = self.offboarding_settlement.guard(current, db)
                data = transitions.employee(current['data'], 'finish', body.note,
                                            outstanding=self.outstanding(object_id, db=db),
                                            accounts=self.account_outstanding(object_id, db=db))
                if review:
                    data['labor_review'] = {**review, 'note': body.note, 'via': 'employee-form'}
                data['offboarding_expense_review'] = {'assessment': expenses, 'note': body.note,
                                                     'via': 'employee-form'}
                data['offboarding_settlement_review'] = {'assessment': settlement, 'note': body.note,
                                                        'via': 'employee-form'}
                return data
            with self.lock:
                return office_access.employee_change(self.people, object_id, body.version, "departed", body.key, body.model_dump(), change)

        @r.get("/api/people/checks")
        def people_checks():
            return self.people_checks()

        @r.get("/api/people/export")
        def export_people():
            with self.lock:
                with self.people.connect() as db:
                    if db.execute("SELECT 1 FROM records WHERE kind='employee_private_material' LIMIT 1").fetchone():
                        raise Conflict('人力资料含私密原件，请在对应员工的私密资料入口核对密码后下载材料；完整恢复请使用受保护备份。')
                    if db.execute("SELECT 1 FROM records WHERE kind='candidate_private_material' LIMIT 1").fetchone():
                        raise Conflict('人力资料含候选人私密原件，请在对应候选人的私密资料入口核对密码后下载；完整恢复请使用受保护备份。')
                return self.people.export()

        @r.get("/api/admin/records")
        def requests():
            return self.admin_records()

        @r.post("/api/admin/records", dependencies=[Depends(auth.write)])
        def add_request(body: AdminBody):
            if body.category == 'seal':
                raise Conflict('用印请使用专用申请，核对文件版本、授权和线下结果。')
            if body.category == 'meeting':
                raise Conflict('会议请使用专用决议办理，确认纪要后逐项跟进和验收。')
            data = body.model_dump(mode="json", exclude={"key", "synthetic"})
            data.update(status="requested", employee_id=None, result=None)
            with self.lock:
                return self.admin.create(body.category, data, body.key, dedupe=body.code)

        @r.post("/api/admin/records/{object_id}/approve", dependencies=[Depends(auth.write)])
        def approve(object_id: str, body: Completion, identity=Depends(auth.write)):
            def change(current, db):
                return transitions.admin(current, 'approve', body.note, occurred_on=self.today(), actor=identity['username'])
            with self.lock:
                return self.admin.change(object_id, body.version, "approved", body.key, body.model_dump(), change)

        @r.post("/api/admin/records/{object_id}/reject", dependencies=[Depends(auth.write)])
        def reject(object_id: str, body: Completion, identity=Depends(auth.write)):
            def change(current, db):
                return transitions.admin(current, 'reject', body.note, occurred_on=self.today(), actor=identity['username'])
            with self.lock:
                return self.admin.change(object_id, body.version, "rejected", body.key, body.model_dump(), change)

        @r.post("/api/admin/records/{object_id}/fulfill", dependencies=[Depends(auth.write)])
        def fulfill(object_id: str, body: Completion, identity=Depends(auth.write)):
            def change(current, db):
                return transitions.admin(current, 'fulfill', body.note, occurred_on=self.today(), actor=identity['username'])
            with self.lock:
                return self.admin.change(object_id, body.version, "fulfilled", body.key, body.model_dump(), change)

        @r.post("/api/admin/records/{object_id}/loan", dependencies=[Depends(auth.write)])
        def loan(object_id: str, body: Loan, identity=Depends(auth.write)):
            def change(current, db):
                # Only eligibility is returned by HR. No HR document is copied.
                return transitions.admin(current, 'loan', employee_id=str(body.employee_id),
                    eligible=self.employee_eligible(str(body.employee_id)), occurred_on=self.today(), actor=identity['username'])
            with self.lock:
                return self.admin.change(object_id, body.version, "loaned", body.key, body.model_dump(mode="json"), change)

        @r.post("/api/admin/records/{object_id}/return", dependencies=[Depends(auth.write)])
        def return_item(object_id: str, body: Completion, identity=Depends(auth.write)):
            def change(current, db):
                return transitions.admin(current, 'return', body.note, occurred_on=self.today(), actor=identity['username'])
            with self.lock:
                return self.admin.change(object_id, body.version, "returned", body.key, body.model_dump(), change)

        @r.post("/api/admin/records/{object_id}/archive", dependencies=[Depends(auth.write)])
        def archive(object_id: str, body: Completion, identity=Depends(auth.write)):
            def change(current, db):
                return transitions.admin(current, 'archive', body.note, occurred_on=self.today(), actor=identity['username'])
            with self.lock:
                return self.admin.change(object_id, body.version, "archived", body.key, body.model_dump(), change)

        @r.get("/api/admin/checks")
        def admin_checks():
            return self.admin_checks()

        @r.get("/api/admin/export")
        def export_admin():
            return self.admin.export()

        self.tools = APIRouter()

        @self.tools.post("/api/{domain}/tools/run")
        def tool(domain: str, body: ToolCall, request: Request):
            if domain not in {"people", "admin"}:
                raise HTTPException(404, "助手不存在。")
            auth.tool(request, domain)
            if body.name != domain + ".review_checks" or body.arguments:
                raise HTTPException(403, "此助手只支持查看待核对事项。")
            return {"mode": "deterministic-read-only", "items": self.people_checks() if domain == "people" else self.admin_checks()}

    def employee_eligible(self, employee_id):
        row = self.people.get(employee_id)
        return row['kind'] == 'employee' and row['data']['status'] == 'active'

    def labor_assessment(self, employee_id, stage, db=None, *, alias=''):
        if self.labor_contracts is None:
            return None
        review = self.labor_contracts.assessment(employee_id, stage, db, alias=alias)
        if not review['ready']:
            raise Conflict(review['message'])
        return review

    def outstanding(self, employee_id, *, db=None):
        if db is not None:
            from core.attached_store import AttachedStore
            admin = AttachedStore(db, self.admin)
            return db.execute(f"SELECT COUNT(*) FROM {admin.alias}.records WHERE kind='asset' "
                "AND json_extract(data,'$.status') IN ('loaned','repair','lost') "
                "AND json_extract(data,'$.employee_id')=?", (employee_id,)).fetchone()[0]
        return sum(r["data"].get("employee_id") == employee_id and r["data"]["status"] in {'loaned','repair','lost'}
                   for r in self.admin.list("asset"))

    def account_outstanding(self, employee_id, *, db=None):
        if db is not None:
            from core.attached_store import AttachedStore
            admin = AttachedStore(db, self.admin)
            return db.execute(f"SELECT COUNT(*) FROM {admin.alias}.records AS r, json_each(r.data,'$.accounts') AS a "
                "WHERE r.kind='renewal' AND json_extract(r.data,'$.category')='subscription' "
                "AND json_extract(a.value,'$.employee_id')=? "
                "AND json_extract(a.value,'$.status') IN ('requested','active')", (employee_id,)).fetchone()[0]
        return self.renewals.open_access_count(employee_id)

    def admin_records(self):
        with self.admin.connect() as db:
            kinds = tuple(sorted(ADMIN_KINDS))
            placeholders = ','.join('?' for _ in kinds)
            return [self.admin.row(row) for row in db.execute(
                f'SELECT * FROM records WHERE kind IN ({placeholders}) ORDER BY rowid DESC', kinds)]

    def people_checks(self):
        result = []
        with self.lock:
            for row in self.people.list('employee'):
                data = row["data"]
                expense_message = ''
                settlement_message = ''
                with self.people.connect() as db:
                    result.extend(self.materials.checks(row, db))
                    if data['status'] == 'offboarding':
                        if self.offboarding_expenses is None:
                            expense_message = '报销资料尚未连接，请先检查财务台账'
                        else:
                            try:
                                expenses = self.offboarding_expenses.assessment(row, db)
                                pending = sum(not item['ready'] for item in expenses['items'])
                                if pending:
                                    expense_message = f'还有 {pending} 笔报销需要处理，请打开员工报销核对'
                            except (Conflict, Missing, ValueError):
                                expense_message = '报销资料暂不可核对，请打开员工报销核对并检查财务台账'
                        if self.offboarding_settlement is None:
                            settlement_message = '结算资料尚未连接，请核对当前工作区'
                        else:
                            try:
                                settlement = self.offboarding_settlement.assessment(row, db)
                                if not settlement['ready']:
                                    settlement_message = '工资、补偿或借款仍待核对，请打开离职结算清单'
                            except (Conflict, Missing, ValueError):
                                settlement_message = '结算资料暂不可核对，请打开离职结算清单并检查原件'
                if data["status"] in {"onboarding", "offboarding"}:
                    missing = [t for t, done in data["tasks"].items() if not done]
                    loans = self.outstanding(row["id"]) if data["status"] == "offboarding" else 0
                    accounts = self.account_outstanding(row["id"]) if data["status"] == "offboarding" else 0
                    message = data["name"] + "：" + ("、".join(missing) if missing else
                        '离职清单已核对，请核对费用与办理依据' if data['status'] == 'offboarding' else
                        "清单已核对，可确认办理结果")
                    if expense_message:
                        message += '；' + expense_message
                    if settlement_message:
                        message += '；' + settlement_message
                    if loans:
                        message += f"；还有 {loans} 件物品未归还"
                    if accounts:
                        message += f"；还有 {accounts} 个办公账号待停用或取消"
                    if data["status"] == "offboarding" and self.labor_contracts is not None:
                        labor = self.labor_contracts.assessment(row["id"], "offboarding")
                        if labor["status"] in {"end_pending", "source_changed", "date_mismatch"}:
                            message += "；" + labor["message"]
                    result.append({"id": row["id"], "message": message, "kind": "review"})
                elif data["status"] == "active" and data.get('probation_status') != 'confirmed' and date.fromisoformat(data["probation_end"]) <= self.today() + timedelta(days=30):
                    result.append({"id": row["id"], "message": data["name"] + "：请核对试用期安排，不会自动变更任职。", "kind": "due", "due": data["probation_end"]})
                if data["status"] == "active" and self.labor_contracts is not None:
                    labor = self.labor_contracts.assessment(row["id"], "onboarding")
                    if labor["status"] in {"missing", "source_changed"}:
                        result.append({"id": row["id"], "message": data["name"] + "：" + labor["message"], "kind": "review"})
                for event in data.get('employment_history', []):
                    if event['status'] == 'blocked':
                        result.append({'id': row['id'], 'message': data['name'] + '：任职变更待核对，请查看人事办理记录。', 'kind': 'review'})
        return result + self.recruitment.checks() + self.leave_balances.checks()

    def admin_checks(self):
        result=[]
        for row in self.admin_records():
            if row['kind']=='seal':
                continue
            if row['kind']=='meeting' and row['data'].get('meeting_schema')==1:
                continue
            if row['kind']=='renewal':
                continue
            if row['kind']=='document_archive':
                continue
            if row['kind']=='service_request':
                continue
            d=row['data'];message=None;due=d['due']
            if d.get('inventory_issue',{}).get('status')=='open': message='盘点差异待核对，请进入资产办理。'
            elif d.get('disposal',{}).get('status') in {'requested','approved'}: message='报废申请待跟进，请核对批准或处置结果。'
            elif d.get('repair',{}).get('status')=='open':
                due=d['repair']['due']
                if date.fromisoformat(due)<=self.today()+timedelta(days=30): message='请跟进维修并登记验收结果。'
            elif row['kind']=='purchase' and d.get('procurement') and d['status']=='received': message='到货验收已结束，请继续核对合同、票据和付款结清。'
            elif d['status'] in {'requested','approved','loaned','ordered','receiving'} and date.fromisoformat(due)<=self.today()+timedelta(days=30): message='请跟进审批或办理结果。'
            if message: result.append({'id':row['id'],'message':d['title']+'：'+message,'kind':'due','due':due})
        return result + self.seals.checks() + self.meetings.checks() + self.renewals.checks() + self.documents.checks() + self.service_requests.checks()
