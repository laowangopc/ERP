"""Employee-owned wage/compensation/loan review, not legal entitlement or payment execution."""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator
from core.contracts import Completion, Input
from core.attached_store import AttachedStore
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, Store, encoded

KINDS = {'salary', 'compensation', 'loan'}
LABELS = {'salary': '工资', 'compensation': '补偿', 'loan': '员工借款归还'}


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


class Item(Input):
    category: str
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    original_id: UUID
    reference: str = Field(min_length=2, max_length=200)
    explanation: str = Field(min_length=2, max_length=1000)

    @model_validator(mode='after')
    def category_check(self):
        if self.category not in KINDS:
            raise ValueError('请逐项核对工资、补偿和员工借款。')
        return self


class Create(Input):
    key: str = Field(min_length=8, max_length=128)
    employee_id: UUID


class Review(Completion):
    note: str = Field(min_length=2, max_length=1000)
    source_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    items: list[Item] = Field(min_length=3, max_length=3)

    @model_validator(mode='after')
    def coverage(self):
        if {item.category for item in self.items} != KINDS:
            raise ValueError('三个结算范围都须明确核对，不能重复或遗漏。')
        return self


class PeopleReads:
    """Qualify only trusted read queries against the employee participant."""
    def __init__(self, db, schema):
        if schema not in {'main', 'business_people'}:
            raise ValueError('Invalid people read participant')
        self.db, self.schema = db, schema

    def execute(self, sql, values=()):
        if not re.match(r'^\s*SELECT\b', sql, re.I):
            raise ValueError('Settlement source access is read-only')
        if re.search(r'\b(?:FROM|JOIN)\s+\w+\.', sql, re.I):
            raise ValueError('Caller-specified schemas refused')
        sql = re.sub(r'\b(FROM|JOIN)\s+(records|events|commands)\b',
                     lambda m: m[1] + ' ' + self.schema + '.' + m[2], sql, flags=re.I)
        return self.db.execute(sql, values)


class OffboardingSettlement:
    kind = 'employee_settlement'

    def __init__(self, people, finance, auth):
        self.people, self.finance, self.store, self.lock = people, finance, people.people, people.lock
        self.files = RecordEvidence(self.store, self.kind, self.lock, self.upload_guard)
        router = self.router = APIRouter(prefix='/api/people/settlements', dependencies=[Depends(auth.read)])
        self.files.routes(router, auth)

        @router.post('')
        def create(body: Create, identity=Depends(auth.write)):
            def operation(db):
                employee = people.employment.employee(str(body.employee_id), db)
                if employee['data']['status'] != 'offboarding':
                    raise Conflict('请先发起员工离职，再核对离职结算。')
                old = db.execute('SELECT * FROM records WHERE dedupe=?', ('employee-settlement:' + employee['id'],)).fetchone()
                if old:
                    return Store.row(old)
                identifier = str(uuid4())
                data = {'employee_id': employee['id'], 'status': 'draft', 'originals': [],
                        'items': [], 'review': None, 'history': [], 'created_by': identity['username']}
                db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                           (identifier, self.kind, 1, encoded(data), 'employee-settlement:' + employee['id']))
                self.store.event(db, identifier, 'created', 1)
                return self.store.get(identifier, db)
            with self.lock:
                return self.store.command(body.key, ['employee-settlement.create', str(body.employee_id), identity['username']], operation)

        @router.get('/{identifier}')
        def record(identifier: str):
            with self.lock, self.store.connect() as db:
                row = self.files.owner(identifier, db)
                person = people.employment.employee(row['data']['employee_id'], db)
                return {'record': row, 'originals': self.files.metadata(row, db),
                        **self.assessment(person, db)}

        @router.post('/{identifier}/review')
        def review(identifier: str, body: Review, identity=Depends(auth.write)):
            def change(row, db):
                self.files.owner(identifier, db)
                self.upload_guard(row, db)
                data = deepcopy(row['data'])
                items = []
                for item in body.items:
                    meta = self.files.read(identifier, str(item.original_id), db)[0]
                    items.append({**item.model_dump(mode='json'), 'amount': format(item.amount, '.2f'), 'original': meta})
                data['items'] = sorted(items, key=lambda x: x['category'])
                person = people.employment.employee(data['employee_id'], db)
                check = self.assessment(person, db, row={**row, 'data': data})
                if check['source_fingerprint'] != body.source_fingerprint:
                    raise Conflict('员工、工资或收付款依据已变化，请刷新后逐项重新核对。')
                if check['problems']:
                    raise Conflict('结算金额或依据仍待核对：' + '；'.join(check['problems']))
                data['history'].append({'previous': deepcopy(row['data'].get('review')), 'items': deepcopy(row['data']['items'])})
                if len(data['history']) > 200:
                    raise Conflict('重核次数较多，请先核对归档方案。')
                data['review'] = {'source_fingerprint': check['source_fingerprint'],
                                  'content_fingerprint': digest(data['items']),
                                  'actor': identity['username'], 'note': body.note}
                data['status'] = 'reviewed'
                return data
            with self.lock:
                return self.store.change(identifier, body.version, 'settlement.reviewed', body.key,
                                         [body.model_dump(mode='json'), identity['username']], change)

        checks = APIRouter(dependencies=[Depends(auth.read)])

        @checks.get('/api/people/employment/{employee_id}/settlement-check')
        def employee_check(employee_id: str):
            with self.lock, self.store.connect() as db:
                return self.assessment(people.employment.employee(employee_id, db), db)
        self.check_router = checks

    def upload_guard(self, row, db):
        person = self.people.employment.employee(row['data']['employee_id'], db)
        if person['data']['status'] != 'offboarding':
            raise Conflict('这位员工已不在离职办理阶段，结算历史保留，不直接改写。')

    def people_read(self, db):
        paths = {r[1]: r[2] for r in db.execute('PRAGMA database_list')}
        if Path(paths['main']).resolve() == self.store.path.resolve():
            return PeopleReads(db, 'main')
        participant = AttachedStore(db, self.store)
        return PeopleReads(db, participant.alias)

    def assessment(self, employee, db, *, row=None):
        try:
            return self._assessment(employee, db, row=row)
        except (Missing, Conflict):
            raise
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise Conflict('员工结算资料结构或金额待核对，请保留原资料并检查后重试。') from None

    def _assessment(self, employee, db, *, row=None):
        reads = self.people_read(db)
        if row is None:
            rows = reads.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.employee_id')=? ORDER BY id LIMIT 2",
                                 (self.kind, employee['id'])).fetchall()
            if len(rows) > 1:
                raise Conflict('员工结算记录重复，请保留资料并核对维护方案。')
            row = Store.row(rows[0]) if rows else None
        if row and (row['kind'] != self.kind or row['data']['employee_id'] != employee['id']):
            raise Conflict('结算清单不属于这位员工。')
        finance_read = self.people.offboarding_expenses._attach(db)
        obligations = finance_read.execute("SELECT * FROM records WHERE kind='obligation' AND json_extract(data,'$.facts.employee_id')=? ORDER BY id LIMIT 501",
                                          (employee['id'],)).fetchall()
        if len(obligations) > 500:
            raise Conflict('员工往来超过本次核对容量，请先核对拆分归档方案。')
        problems, financial = [], []
        totals = {category: Decimal(0) for category in KINDS}
        for raw in obligations:
            source = Store.row(raw)
            facts = source['data']['facts']
            category = facts.get('employee_category')
            if category not in KINDS or facts['basis_kind'] != 'manual' or facts['direction'] != ('receivable' if category == 'loan' else 'payable'):
                raise Conflict('员工结算往来归属或依据类型待核对。')
            check = self.finance.obligations.detail(source, finance_read)
            cancelled = source['data']['status'] == 'cancelled'
            ready = check['net'] == '0.00' and not any(a['data']['status'] == 'active' for a in check['settlements']) if cancelled else check['closed_current']
            if not cancelled:
                totals[category] += Decimal(facts['amount'])
            if not ready:
                problems.append(LABELS[category] + '往来尚未有效结清：' + facts['code'])
            if any(o.get('error') for o in check['originals']):
                problems.append('员工往来原件完整性待核对：' + facts['code'])
            financial.append({'id': source['id'], 'version': source['version'], 'category': category,
                              'code': facts['code'], 'title': facts['title'],
                              'amount': facts['amount'], 'net': check['net'], 'remaining': check['remaining'],
                              'status': source['data']['status'], 'ready': bool(ready),
                              'fingerprint': check['fingerprint'], 'problems': check['problems']})
        period = employee['data'].get('end', '')[:7]
        payroll_rows = reads.execute("SELECT * FROM records WHERE kind='payroll_preparation' AND json_extract(data,'$.period')=? AND json_extract(data,'$.status')!='cancelled' ORDER BY id LIMIT 201", (period,)).fetchall()
        if len(payroll_rows) > 200:
            raise Conflict('离职当月工资批次较多，请先核对归档范围。')
        payroll, salary = [], Decimal(0)
        for raw in payroll_rows:
            batch = Store.row(raw)
            check = self.people.payroll.inspect(batch, reads)
            if employee['id'] not in {p['id'] for p in check['current_sources']['employees']}:
                continue
            amount = next((a for a in check['amounts'] if a['employee_id'] == employee['id']), None)
            ready = batch['data']['status'] in {'reconciled', 'archived'} and not check['problems'] and not check['differences']
            if not ready:
                problems.append('离职当月工资资料尚未有效核对：' + batch['data']['code'])
            if amount:
                salary += Decimal(amount['net'])
            payroll.append({'id': batch['id'], 'version': batch['version'], 'period': period,
                            'code': batch['data']['code'],
                            'source_fingerprint': check['current_sources']['fingerprint'],
                            'amount': amount['net'] if amount else '0.00', 'ready': ready})
        if totals['salary'] > 0 and not payroll:
            problems.append('工资往来缺少离职当月工资批次及独立结算依据。')
        if salary != totals['salary']:
            problems.append('本人工资资料净额与工资往来金额不一致。')
        source = {'employee_id': employee['id'], 'employee_version': employee['version'],
                  'employee_status': employee['data']['status'], 'end': employee['data'].get('end'),
                  'financial': financial, 'payroll': payroll}
        source_fingerprint = digest(source)
        if row is None:
            problems.append('尚未建立并核对工资、补偿和借款结算清单。')
            items = []
        else:
            items = row['data']['items']
            if len(items) != 3 or {i['category'] for i in items} != KINDS:
                problems.append('工资、补偿和借款三个范围尚未全部核对。')
            for item in items:
                parsed = Item.model_validate({key: item[key] for key in ('category','amount','original_id','reference','explanation')})
                meta = self.files.read(row['id'], str(parsed.original_id), reads)[0]
                if meta != item['original']:
                    problems.append(LABELS[parsed.category] + '核对依据发生变化。')
                if parsed.amount != totals[parsed.category]:
                    problems.append(LABELS[parsed.category] + '清单金额与本人往来金额不一致。')
        review = row['data'].get('review') if row else None
        current = bool(review and review['source_fingerprint'] == source_fingerprint
                       and review['content_fingerprint'] == digest(items))
        result = {'format': 'offboarding-settlement-assessment/1', 'employee_id': employee['id'],
                  'employee_version': employee['version'], 'employee_status': employee['data']['status'],
                  'end': employee['data'].get('end'),
                  'scope': 'declared-salary-compensation-employee-loans-and-current-month-payroll',
                  'plan_id': row['id'] if row else None, 'plan_version': row['version'] if row else None,
                  'items': items, 'totals': {key: format(value,'.2f') for key,value in totals.items()},
                  'financial': financial, 'payroll': payroll, 'source_fingerprint': source_fingerprint,
                  'review_current': current, 'problems': list(dict.fromkeys(problems)),
                  'ready': not problems and current and employee['data']['status'] == 'offboarding',
                  'professional_approval_verified': False,
                  'notice': '记录人工核对与已有收付款，不计算法定工资补偿、税社保或发起付款；未登记及历史欠款仍须在依据中明确核对。'}
        result['fingerprint'] = digest(result)
        return result

    def reminder_steps(self, employee, db):
        """Project a bounded pending step; originals and money stay in their source stores.

        The ordinary employee reminder scanner persists delivery and follow-up
        history. A current business assessment, never marking a reminder read,
        decides whether this step is pending. The fingerprint carries source
        changes without copying the financial or original-document payload.
        """
        data = employee['data']
        key = 'offboarding_settlement'
        due = data.get('end') or data['start']
        pending = data['status'] == 'offboarding'
        cycle = digest({'employee_id': employee['id'], 'status': data['status'], 'end': data.get('end')})
        if pending:
            try:
                assessment = self.assessment(employee, db)
                pending = not assessment['ready']
                cycle = assessment['fingerprint']
            except (Conflict, Missing, ValueError):
                # Invalid/missing evidence remains an actionable blocker. Do
                # not serialize exception details or silently close the item.
                cycle = digest({'employee_id': employee['id'], 'version': employee['version'],
                                'status': 'settlement-source-unavailable'})
        return ([{'key': key, 'title': '核对工资、补偿和借款结算'}],
                {key: {'due': due, 'notify_on': self.people.today().isoformat(),
                       'status': 'pending' if pending else 'done', 'history': [], 'cycle': cycle}})

    def guard(self, employee, db):
        result = self.assessment(employee, db)
        if not result['ready']:
            raise Conflict('工资、补偿或借款结算仍待核对，请完成员工结算清单后再办结离职。')
        return result
