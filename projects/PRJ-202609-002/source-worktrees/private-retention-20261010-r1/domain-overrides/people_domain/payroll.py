"""Human-owned monthly payroll inputs and external statement comparison.

No salary entitlement, payroll payment, withholding or statutory submission.
All figures and applicability are supplied by the authenticated owner.
"""
import calendar
import csv
from copy import deepcopy
from datetime import date,datetime,timezone
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import Field, model_validator

from core.contracts import Command, Completion, Input
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded
from core import payroll_scope as scope
from core.payroll_scope import office_scope
from core import people_authority as people_scope
from core.roster_sources import payroll_roster_sources


MONTH = r'^20[0-9]{2}-(0[1-9]|1[0-2])$'


def digest(value):
    return sha256(encoded(value).encode()).hexdigest()


def money(value):
    return format(Decimal(str(value)).quantize(Decimal('0.01')), '.2f')


def bounds(period):
    year, month = map(int, period.split('-'))
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


class PayrollBatch(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r'^TEST-[A-Za-z0-9-]{1,30}$')
    period: str = Field(pattern=MONTH)
    cutoff_on: date
    due: date
    note: str = Field(min_length=2, max_length=500)
    synthetic: Literal[True]

    @model_validator(mode='after')
    def cutoff(self):
        start, end = bounds(self.period)
        if not start <= self.cutoff_on <= end:
            raise ValueError('截止日期须在所选月份内。')
        return self


class RealPayrollBatch(PayrollBatch):
    code: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    synthetic: Literal[False]


class SourceCommand(Completion):
    source_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')


class SalaryLine(Input):
    label: str = Field(min_length=2, max_length=100)
    category: Literal['earning', 'deduction']
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    original_id: UUID
    reference: str = Field(min_length=2, max_length=200)


class EmployeeInput(SourceCommand):
    included: bool
    lines: list[SalaryLine] = Field(default_factory=list, max_length=40)

    @model_validator(mode='after')
    def items(self):
        if bool(self.lines) != self.included:
            raise ValueError('纳入员工须填写明细；不纳入时不保留本轮金额明细。')
        return self


class TimeInput(SourceCommand):
    included: bool


class AttendanceInput(SourceCommand):
    included: bool


class SettlementInput(SourceCommand):
    gross: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    deductions: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    net: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    original_id: UUID
    reference: str = Field(min_length=2, max_length=200)


class RefreshSources(SourceCommand):
    pass


class PayrollPreparation:
    kind, domain = 'payroll_preparation', 'people'
    reminder_kind, reminder_source_type = 'payroll_reminder', 'payroll'

    def __init__(self, service, auth):
        self.service, self.store, self.lock = service, service.people, service.lock
        self.today = service.today
        self.files = RecordEvidence(self.store, self.kind, self.lock, self.upload_guard)
        Body = RealPayrollBatch if self.store.mode == 'production' else PayrollBatch
        router = self.router = APIRouter(prefix='/api/people/payroll', dependencies=[Depends(auth.read)])

        @router.get('')
        def records():
            return self.store.list(self.kind)

        @router.post('')
        def create(body: Body, identity=Depends(auth.write)):
            if body.cutoff_on > self.today():
                raise Conflict('截止日期不能晚于今天，请按已有事实准备资料。')
            data = body.model_dump(mode='json', exclude={'key', 'synthetic'})
            dedupe = 'payroll-office:' + digest([scope.current_tenant(),body.code]) if scope.current_tenant() else 'payroll:' + body.code

            def operation(db):
                prior = db.execute('SELECT * FROM records WHERE dedupe=?', (dedupe,)).fetchone()
                if prior:
                    row = self.store.row(prior)
                    scope.before('reuse',row,db)
                    if any(row['data'].get(k) != v for k, v in data.items()):
                        raise Conflict('批次编号已使用，请核对后更换。')
                    return row
                sources = self.sources(data['period'], data['cutoff_on'], db)
                value = {**data, 'currency': 'CNY', 'status': 'draft', 'originals': [],
                    'sources': sources, 'employees': {}, 'time_items': {}, 'attendance_inputs': {}, 'statements': {},
                    'cycles': [], 'history': [self.event('created', identity['username'], body.note)]}
                value=scope.after('create',None,value,db)
                return self._insert(db, self.kind, value, dedupe)
            with self.lock:
                return self.store.command(body.key, ['payroll.create', data, dedupe], operation, guard=scope.guard())

        @router.get('/{batch_id}')
        def record(batch_id: str):
            return self.get(batch_id)

        @router.get('/{batch_id}/review')
        def review(batch_id: str):
            with self.lock, self.store.connect() as db:
                row = self.get(batch_id, db)
                return {'record': row, 'originals': self.files.metadata(row, db),
                        **self.inspect(row, db)}

        @router.post('/{batch_id}/refresh-sources')
        def refresh_sources(batch_id: str, body: RefreshSources, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'draft')
                current = self.sources(data['period'], data['cutoff_on'], db)
                self.source_guard(current, body)
                data['history'].append(self.event('sources.refreshed', identity['username'], body.note,
                    previous_sources=data['sources'], previous_employees=deepcopy(data['employees']),
                    previous_time_items=deepcopy(data['time_items']),previous_attendance_inputs=deepcopy(data.get('attendance_inputs',{}))))
                people_ids = {r['id'] for r in current['employees']}
                time_ids = {r['record']['id'] for r in current['time_items']}
                data['employees'] = {k: v for k, v in data['employees'].items() if k in people_ids}
                data['time_items'] = {k: v for k, v in data['time_items'].items() if k in time_ids}
                attendance_ids={x['attendance_id'] for x in current.get('attendance_items',[])}
                data['attendance_inputs']={k:v for k,v in data.get('attendance_inputs',{}).items() if k in attendance_ids}
                data['sources'] = current
                self.source_guard(self.sources(data['period'], data['cutoff_on'], db), body)
                return data
            return self.change(batch_id, body, 'payroll.sources', change)

        @router.post('/{batch_id}/employees/{employee_id}')
        def inputs(batch_id: str, employee_id: str, body: EmployeeInput, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'draft')
                current = self.checked_sources(data, body, db)
                if employee_id not in {r['id'] for r in current['employees']}:
                    raise Missing('员工不在本轮来源中，请刷新资料后核对。')
                # Resolve every evidence reference while the batch boundary is
                # still authoritative.  A foreign original must stay a 404
                # even when the employee is already adopted by another batch;
                # do not reveal the existence of another batch's evidence.
                originals = [self.files.read(batch_id, str(line.original_id), db)[0] for line in body.lines]
                if data['employees'].get(employee_id,{}).get('compensation'):
                    raise Conflict('本员工已采用核准测算，请先解除采用并保留原金额，再填写人工核对明细。')
                if body.included:
                    from core.payroll_compensation import require_unique
                    require_unique(self,row,employee_id,db)
                value = {'included': body.included, 'note': body.note, 'actor': identity['username'],
                         'source_fingerprint': current['fingerprint'], 'lines': []}
                for line,meta in zip(body.lines,originals):
                    value['lines'].append({**line.model_dump(mode='json'), 'amount': money(line.amount),
                                          'original': meta})
                previous = data['employees'].get(employee_id)
                data['employees'][employee_id] = value
                data['history'].append(self.event('employee.compared', identity['username'], body.note,
                    employee_id=employee_id, previous=previous, result=value))
                self.checked_sources(data, body, db)
                return data
            return self.change(batch_id, body, 'payroll.employee-input', change)

        @router.post('/{batch_id}/time-items/{item_id}')
        def time_input(batch_id: str, item_id: str, body: TimeInput, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'draft')
                current = self.checked_sources(data, body, db)
                item = next((r for r in current['time_items'] if r['record']['id'] == item_id), None)
                if not item:
                    raise Missing('人事事项不在本轮来源中，请刷新后核对。')
                if body.included and not item['usable']:
                    raise Conflict('尚未记录实际结果或制度依据待重核，不能作为本轮输入参考。')
                value = {'included': body.included, 'note': body.note, 'actor': identity['username'],
                         'source_fingerprint': current['fingerprint']}
                previous = data['time_items'].get(item_id)
                data['time_items'][item_id] = value
                data['history'].append(self.event('time.compared', identity['username'], body.note,
                                                item_id=item_id, previous=previous, result=value))
                self.checked_sources(data, body, db)
                return data
            return self.change(batch_id, body, 'payroll.time-input', change)

        @router.post('/{batch_id}/attendance-items/{attendance_id}')
        def attendance_input(batch_id:str,attendance_id:str,body:AttendanceInput,identity=Depends(auth.write)):
            def change(row,db):
                data=self.editable(row,'draft');current=self.checked_sources(data,body,db)
                item=next((x for x in current.get('attendance_items',[]) if x['attendance_id']==attendance_id),None)
                if not item:raise Missing('日考勤不在本轮公司与期间的来源中，请刷新后核对。')
                if body.included and not item['usable']:raise Conflict('日考勤尚未独立核准或依据待重核，不能纳入本轮工资参考。')
                value={'included':body.included,'note':body.note,'actor':identity['username'],'source_fingerprint':current['fingerprint']}
                inputs=data.setdefault('attendance_inputs',{});previous=inputs.get(attendance_id);inputs[attendance_id]=value
                data['history'].append(self.event('attendance.compared',identity['username'],body.note,attendance_id=attendance_id,previous=previous,result=value))
                self.checked_sources(data,body,db);return data
            return self.change(batch_id,body,'payroll.attendance-input',change)

        @router.post('/{batch_id}/prepare')
        def prepare(batch_id: str, body: SourceCommand, identity=Depends(auth.write)):
            def change(row, db):
                return self.transition_data(row, db, body, identity['username'], 'prepare')
            return self.change(batch_id, body, 'payroll.prepare', change)

        @router.post('/{batch_id}/statements/{employee_id}')
        def statement(batch_id: str, employee_id: str, body: SettlementInput, identity=Depends(auth.write)):
            def change(row, db):
                data = self.editable(row, 'prepared')
                self.checked_sources(data, body, db)
                if not data['employees'].get(employee_id, {}).get('included'):
                    raise Missing('这位员工未纳入本轮准备资料，请先核对名单。')
                meta = self.files.read(batch_id, str(body.original_id), db)[0]
                if str(body.original_id) in {line['original_id'] for item in data['employees'].values()
                                           for line in item['lines']}:
                    raise Conflict('请上传独立结算表依据，不要直接沿用工资输入的原件。')
                value = {'gross': money(body.gross), 'deductions': money(body.deductions), 'net': money(body.net),
                    'original_id': str(body.original_id), 'original': meta, 'reference': body.reference,
                    'note': body.note, 'actor': identity['username']}
                previous = data['statements'].get(employee_id)
                data['statements'][employee_id] = value
                data['cycles'][-1]['statements'] = deepcopy(data['statements'])
                data['history'].append(self.event('statement.compared', identity['username'], body.note,
                    employee_id=employee_id, previous=previous, result=value))
                self.checked_sources(data, body, db)
                return data
            return self.change(batch_id, body, 'payroll.statement', change)

        for action, initial, final in (('reconcile', 'prepared', 'reconciled'), ('archive', 'reconciled', 'archived')):
            def register_transition(action=action, initial=initial, final=final):
                @router.post('/{batch_id}/' + action)
                def transition(batch_id: str, body: SourceCommand, identity=Depends(auth.write)):
                    def change(row, db):
                        return self.transition_data(row, db, body, identity['username'], action)
                    return self.change(batch_id, body, 'payroll.' + action, change)
            register_transition()

        @router.post('/{batch_id}/reopen')
        def reopen(batch_id: str, body: Completion, identity=Depends(auth.write)):
            def change(row, _db):
                data = self.editable(row, 'prepared', 'reconciled', 'archived')
                event = self.event('reopened', identity['username'], body.note)
                data['cycles'][-1]['reopened'] = event
                data.update(status='draft', statements={})
                data['history'].append(event)
                return data
            return self.change(batch_id, body, 'payroll.reopen', change)

        @router.post('/{batch_id}/cancel')
        def cancel(batch_id: str, body: Completion, identity=Depends(auth.write)):
            def change(row, _db):
                data = self.editable(row, 'draft', 'prepared')
                data['status'] = 'cancelled'
                data['history'].append(self.event('cancelled', identity['username'], body.note))
                return data
            return self.change(batch_id, body, 'payroll.cancel', change)

        self.files.routes(router, auth)

        @router.get('/{batch_id}/archive-package')
        def archive_package(batch_id: str):
            from .payroll_archive import archive_payroll
            raw = archive_payroll(self, batch_id)
            return Response(raw, media_type='application/zip', headers={'Cache-Control': 'no-store',
                'X-Content-Type-Options': 'nosniff', 'X-Archive-SHA256': sha256(raw).hexdigest(),
                'Content-Disposition': f'attachment; filename="payroll-archive-{batch_id}.zip"'})

        @router.get('/{batch_id}/export')
        def export(batch_id: str):
            with self.lock, self.store.connect() as db:
                row = self.get(batch_id, db)
                originals = []
                for ref in row['data']['originals']:
                    self.files.read(batch_id, ref, db)
                    originals.append(self.store.get(ref, db))
                payload = {'format': 'people-payroll-preparation/1', 'domain': self.domain,
                    'record': row, 'current_check': self.inspect(row, db), 'originals': originals,
                    'events': [dict(r) for r in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (batch_id,))],
                    'payment_verified': False, 'professional_approval_verified': False}
                return {'payload': payload, 'sha256': digest(payload)}

        @router.get('/{batch_id}/inputs.csv')
        def csv_export(batch_id: str):
            with self.lock, self.store.connect() as db:
                row = self.get(batch_id, db)
                data = row['data']
                output = StringIO(newline='')
                writer = csv.writer(output)
                writer.writerow(['月份', '截止日期', '批次', '员工编号', '员工', '项目', '收入或扣款', '金额', '币种', '依据参考', '说明'])
                names = {r['id']: r['data'] for r in data['sources']['employees']}
                for employee_id, item in data['employees'].items():
                    person = names.get(employee_id, {'code': '来源待核对', 'name': '来源待核对'})
                    for line in item['lines']:
                        writer.writerow([self.csv_text(value) for value in [data['period'], data['cutoff_on'], data['code'],
                            person['code'], person['name'], line['label'], '收入' if line['category'] == 'earning' else '扣款',
                            line['amount'], 'CNY', line['reference'], item['note']]])
                return Response(('\ufeff' + output.getvalue()).encode('utf-8'), media_type='text/csv; charset=utf-8',
                    headers={'Cache-Control': 'no-store', 'Content-Disposition': f'attachment; filename="payroll-inputs-{batch_id}.csv"'})

    @scope.scoped_batch
    def transition_data(self, row, db, body, actor, action):
        """The same guarded transition for native forms and an attached SOP transaction.

        Returns data only: the caller owns version-CAS, audit and commit.
        Never opens a second database or accepts model-supplied payroll inputs.
        """
        self.accounting_unlocked(row,db)
        states = {'prepare': ('draft', 'prepared'), 'reconcile': ('prepared', 'reconciled'),
                  'archive': ('reconciled', 'archived')}
        if action not in states:
            raise ValueError('请从工资资料页选择本次准备、核对或归档步骤。')
        initial, final = states[action]
        data = self.editable(row, initial)
        self.checked_sources(data, body, db)
        check = self.inspect(row, db)
        if not check['can_' + action]:
            raise Conflict('资料仍有未核对项，请先处理人员、事项和金额明细。' if action == 'prepare'
                else '来源或结算金额仍有差异，请先核对，不要跳过差异确认。')
        if action == 'prepare':
            if len(data['cycles']) >= 20:
                raise Conflict('更正轮次已达上限，请先核对历史和归档方案。')
            cycle = {'number': len(data['cycles']) + 1, 'sources': deepcopy(data['sources']),
                'employees': deepcopy(data['employees']), 'time_items': deepcopy(data['time_items']),
                'attendance_inputs':deepcopy(data.get('attendance_inputs',{})),
                'totals': check['totals'], 'prepared': self.event('prepared', actor, body.note),
                'statements': {}, 'reconciled': None, 'archived': None, 'reopened': None}
            data['cycles'].append(cycle)
            data.update(status='prepared', statements={})
            data['history'].append(cycle['prepared'])
        else:
            event = self.event(final, actor, body.note)
            data['status'] = final
            data['cycles'][-1][final] = event
            data['history'].append(event)
        self.checked_sources(data, body, db)
        return data

    @staticmethod
    def csv_text(value):
        text = str(value)
        return "'" + text if text.lstrip().startswith(('=', '+', '-', '@', '\t', '\r', '\n')) else text

    def sources(self, period, cutoff_on, db):
        start, _end = bounds(period)
        cutoff = date.fromisoformat(cutoff_on)
        employees = []
        tenant=scope.current_tenant()
        sql="SELECT * FROM records WHERE kind='employee'";args=[]
        if tenant:
            sql+=" AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?))"
            args=[tenant,people_scope.SCOPE,tenant]
        for raw in db.execute(sql+' ORDER BY id',args):
            row = self.store.row(raw)
            if tenant:people_scope.employee(self.store,row['id'],tenant,db)
            try:
                begin = date.fromisoformat(row['data']['start'])
                end = date.fromisoformat(row['data']['end']) if row['data'].get('end') else None
                if begin <= cutoff and (end is None or end >= start):
                    employees.append(row)
            except (KeyError, TypeError, ValueError):
                raise Conflict('员工日期记录待核对，请先修正员工资料。') from None
        if len(employees) > 200:
            raise Conflict('本月名单超过单批容量，请先核对拆分和资料方案。')
        ids = {r['id'] for r in employees}
        time_items = []
        # Exclude unrelated employees before decoding any HR case history.
        time_sql="SELECT * FROM records WHERE kind='time_request'";time_args=[]
        if tenant:
            if not ids:
                time_sql+=' AND 0'
            else:
                time_sql+=" AND json_extract(data,'$.employee_id') IN ("+','.join('?' for _ in ids)+')'
                time_args=sorted(ids)
        for raw in db.execute(time_sql+' ORDER BY id',time_args):
            row = self.store.row(raw)
            data = row['data']
            if tenant:scope.time_record(self.store,row['id'],tenant,db)
            try:
                relevant = (data['employee_id'] in ids and date.fromisoformat(data['starts_on']) <= cutoff
                            and date.fromisoformat(data['ends_on']) >= start)
            except (KeyError, TypeError, ValueError):
                raise Conflict('人事事项日期记录待核对，请先打开原事项修正。') from None
            if relevant:
                policy = self.service.time_requests.policy_evidence.inspect(row, db)
                actual = [e for e in data.get('history', []) if e.get('action') in {'recorded','actual.corrected'}]
                actual_on = actual[-1].get('occurred_on',actual[-1]['on']) if actual else None
                usable = (data.get('status') == 'recorded' and bool(actual)
                    and actual_on <= cutoff_on and not (policy and policy['needs_recheck']))
                time_items.append({'record': row, 'policy_check': policy, 'usable': usable,
                    'crosses_period': data['starts_on'] < start.isoformat() or data['ends_on'] > cutoff_on})
        if len(time_items) > 1000:
            raise Conflict('本月人事事项超过单批容量，请先核对拆分和资料方案。')
        value = {'period': period, 'cutoff_on': cutoff_on, 'employees': employees, 'time_items': time_items}
        if tenant and scope.projected():
            attendance=getattr(self.service,'office_attendance',None)
            if attendance is None:raise Conflict('日考勤来源尚未接入当前工作台，请保留原批次并联系维护人员。')
            value={**scope.public(value),'schema':'company/1','tenant_id':tenant,
                'attendance_items':attendance.payroll_sources(tenant,employees,period,cutoff_on,db),
                'roster_items':payroll_roster_sources(db,tenant,employees,period,cutoff_on)}
        return {**value, 'fingerprint': digest(value)}

    @staticmethod
    def source_guard(current, body):
        if current['fingerprint'] != body.source_fingerprint:
            raise Conflict('人事来源已变化，请重新打开本批核对。')

    def checked_sources(self, data, body, db):
        current = self.sources(data['period'], data['cutoff_on'], db)
        self.source_guard(current, body)
        if current['fingerprint'] != data['sources']['fingerprint']:
            raise Conflict('本批来源已变化，请先重新打开并刷新来源，再逐项核对。')
        return current

    def original_problem(self, batch_id, value, db):
        try:
            meta = self.files.read(batch_id, value['original_id'], db)[0]
            pinned = value['original']
            if any(meta.get(k) != pinned.get(k) for k in ('id', 'filename', 'size', 'sha256', 'mime')):
                return '已关联材料发生变化，请重新核对明细。'
        except (Missing, Conflict, KeyError, TypeError):
            return '工资或结算依据无法读取，请重新上传并核对。'
        return None

    @scope.scoped_batch
    def inspect(self, row, db):
        self.validate_data(row)
        data = row['data']
        current = self.sources(data['period'], data['cutoff_on'], db)
        stale = data['sources']['fingerprint'] != current['fingerprint']
        problems, differences, amounts = [], [], []
        if data['status'] in {'prepared', 'reconciled', 'archived'}:
            cycle = data['cycles'][-1]
            if any(data[key] != cycle[key] for key in ('sources', 'employees', 'time_items', 'statements')):
                problems.append('当前明细与已确认的本轮资料不相符，请保留记录并重新打开核对。')
            if data.get('attendance_inputs',{})!=cycle.get('attendance_inputs',{}):
                problems.append('当前日考勤参考与已确认本轮资料不相符，请保留原轮次并重新核对。')
        if stale:
            problems.append('员工或人事依据发生变化，请刷新来源并逐项重核。')
        ids = {r['id'] for r in current['employees']}
        times = {r['record']['id']: r for r in current['time_items']}
        for employee in current['employees']:
            employee_id, person = employee['id'], employee['data']
            item = data['employees'].get(employee_id)
            if not item:
                problems.append(person['name'] + '：尚未核对是否纳入本轮资料。')
                continue
            if item.get('source_fingerprint') != current['fingerprint']:
                problems.append(person['name'] + '：原填写明细保留，需按当前来源重新核对。')
            if not item['included']:
                continue
            from core.payroll_compensation import duplicate_batches,origin_problem
            if duplicate_batches(self,row,employee_id,db):
                problems.append(person['name']+'：同月还有其他工资批次采用本员工，或旧批次公司归属待核对；请先核对原批次。')
            adopted_issue=origin_problem(self,row,employee_id,item,db)
            if adopted_issue:problems.append(person['name']+'：'+adopted_issue)
            if person['status'] not in {'active', 'offboarding', 'departed'}:
                problems.append(person['name'] + '：入职尚未确认，不能纳入准备资料。')
            if not item['lines']:
                problems.append(person['name'] + '：收入或扣款明细尚未填写。')
            gross, deductions = Decimal('0'), Decimal('0')
            for line in item['lines']:
                issue = self.original_problem(row['id'], line, db)
                if issue:
                    problems.append(person['name'] + '：' + issue)
                if line['category'] == 'earning':
                    gross += Decimal(line['amount'])
                else:
                    deductions += Decimal(line['amount'])
            net = gross - deductions
            if gross >= Decimal('1000000000000') or deductions >= Decimal('1000000000000'):
                problems.append(person['name'] + '：汇总金额超过单人核对容量，请先核对资料方案。')
            if net < 0:
                problems.append(person['name'] + '：扣款超过收入，请核对资料或专业更正方式。')
            amounts.append({'employee_id': employee_id, 'name': person['name'], 'code': person['code'],
                            'gross': money(gross), 'deductions': money(deductions), 'net': money(net)})
        if set(data['employees']) - ids:
            problems.append('旧名单中有不在当前来源的员工，请先核对更正方式。')
        for item_id, source in times.items():
            item = data['time_items'].get(item_id)
            if not item or item.get('source_fingerprint') != current['fingerprint']:
                problems.append(source['record']['data']['code'] + '：尚未核对本轮参考方式。')
            elif item['included'] and not source['usable']:
                problems.append(source['record']['data']['code'] + '：实际结果或制度依据尚待核对。')
        if set(data['time_items']) - set(times):
            problems.append('旧的人事事项已不在来源中，请先核对更正方式。')
        attendance={x['attendance_id']:x for x in current.get('attendance_items',[])}
        for attendance_id,source in attendance.items():
            item=data.get('attendance_inputs',{}).get(attendance_id)
            if not item or item.get('source_fingerprint')!=current['fingerprint']:
                problems.append(source['code']+'：尚未核对本轮日考勤参考方式。')
            elif item['included'] and not source['usable']:
                problems.append(source['code']+'：日考勤尚未核准或依据待重核。')
        if set(data.get('attendance_inputs',{}))-set(attendance):
            problems.append('旧日考勤已不在当前来源中，请先保留原轮次并刷新核对。')
        if not amounts:
            problems.append('本批尚无纳入准备的员工，请核对名单或取消空批次。')
        input_refs = {line['original_id'] for item in data['employees'].values() for line in item['lines']}
        for amount in amounts:
            statement = data['statements'].get(amount['employee_id'])
            if not statement:
                differences.append({'employee_id': amount['employee_id'], 'name': amount['name'], 'message': '尚未登记独立结算表。'})
                continue
            issue = self.original_problem(row['id'], statement, db)
            if issue or statement['original_id'] in input_refs:
                differences.append({'employee_id': amount['employee_id'], 'name': amount['name'],
                                    'message': issue or '结算表应使用独立依据。'})
            if Decimal(statement['gross']) - Decimal(statement['deductions']) != Decimal(statement['net']):
                differences.append({'employee_id': amount['employee_id'], 'name': amount['name'], 'message': '结算表自身的收入、扣款与净额不相符。'})
            for field, title in (('gross', '收入'), ('deductions', '扣款'), ('net', '净额')):
                if statement[field] != amount[field]:
                    differences.append({'employee_id': amount['employee_id'], 'name': amount['name'], 'field': field,
                        'expected': amount[field], 'actual': statement[field], 'message': title + '与准备明细不相符。'})
        if set(data['statements']) - {item['employee_id'] for item in amounts}:
            differences.append({'message': '结算表包含未纳入本轮的员工，请重新打开后核对。'})
        totals = {field: money(sum((Decimal(item[field]) for item in amounts), Decimal('0')))
                  for field in ('gross', 'deductions', 'net')}
        good = not problems
        return {'current_sources': current, 'source_stale': stale, 'problems': problems,
            'amounts': amounts, 'totals': totals, 'differences': differences,
            'prepared_totals': deepcopy(data['cycles'][-1]['totals']) if data['cycles'] else None,
            'can_prepare': data['status'] == 'draft' and good,
            'can_reconcile': data['status'] == 'prepared' and good and not differences,
            'can_archive': data['status'] == 'reconciled' and good and not differences,
            'needs_recheck': data['status'] in {'prepared', 'reconciled', 'archived'} and not good,
            'payment_verified': False, 'professional_approval_verified': False,
            'read_only': True, 'mutated': False}

    def get(self, object_id, db=None):
        row = self.store.get(object_id, db)
        if row['kind'] != self.kind:
            raise Missing('未找到本批工资资料，请从列表重新打开。')
        self.validate_data(row)
        return row

    @staticmethod
    def validate_data(row):
        data = row['data']
        try:
            if not isinstance(data, dict) or data['status'] not in {'draft', 'prepared', 'reconciled', 'archived', 'cancelled'}:
                raise ValueError()
            if not all(isinstance(data[k], dict) for k in ('sources', 'employees', 'time_items', 'statements')):
                raise ValueError()
            if not all(isinstance(data[k], list) for k in ('originals', 'cycles', 'history')):
                raise ValueError()
            if len(data['cycles']) > 20 or (data['status'] in {'prepared', 'reconciled', 'archived'} and not data['cycles']):
                raise ValueError()
            originals = data['originals']
            if len(originals) > 160 or len(set(originals)) != len(originals):
                raise ValueError()
            for original_id in originals:UUID(str(original_id))
            for number, cycle in enumerate(data['cycles'], 1):
                if not isinstance(cycle, dict) or cycle['number'] != number:
                    raise ValueError()
                if not all(isinstance(cycle[key], dict) for key in ('sources', 'employees', 'time_items', 'statements', 'totals', 'prepared')):
                    raise ValueError()
                if cycle['totals'] != PayrollPreparation.input_totals(cycle['employees']):
                    raise ValueError()
            PayrollPreparation.input_totals(data['employees'])
            referenced={line['original_id'] for item in data['employees'].values() for line in item['lines']}
            if not referenced.issubset(set(data['originals'])):
                raise ValueError()
            for inputs in [data.get('attendance_inputs',{}),*[x.get('attendance_inputs',{}) for x in data['cycles']]]:
                if not isinstance(inputs,dict) or len(inputs)>6200:raise ValueError()
                for attendance_id,item in inputs.items():
                    UUID(attendance_id)
                    if not isinstance(item,dict) or type(item['included']) is not bool or not isinstance(item['note'],str):raise ValueError()
            for item in data['time_items'].values():
                if not isinstance(item, dict) or type(item['included']) is not bool:
                    raise ValueError()
            for item in data['statements'].values():
                if not isinstance(item, dict) or not isinstance(item['original'], dict):
                    raise ValueError()
                for field in ('gross', 'deductions', 'net'):
                    value = Decimal(item[field])
                    if not value.is_finite() or value < 0 or value.as_tuple().exponent < -2:
                        raise ValueError()
        except (KeyError, TypeError, ValueError, ArithmeticError):
            raise Conflict('本批资料结构待核对，请保留记录并联系维护人员。') from None

    @staticmethod
    def input_totals(employees):
        if not isinstance(employees, dict) or len(employees) > 200:
            raise ValueError()
        gross, deductions = Decimal('0'), Decimal('0')
        for item in employees.values():
            if not isinstance(item, dict) or type(item['included']) is not bool or not isinstance(item['lines'], list):
                raise ValueError()
            if len(item['lines']) > 40 or bool(item['lines']) != item['included']:
                raise ValueError()
            for line in item['lines']:
                parsed = SalaryLine.model_validate({k: line[k] for k in ('label', 'category', 'amount', 'original_id', 'reference')})
                if not isinstance(line['original'], dict):
                    raise ValueError()
                original_id=str(parsed.original_id)
                if parsed.category == 'earning':
                    gross += parsed.amount
                else:
                    deductions += parsed.amount
        return {'gross': money(gross), 'deductions': money(deductions), 'net': money(gross - deductions)}

    def editable(self, row, *states):
        self.get_kind(row)
        self.validate_data(row)
        if row['data']['status'] not in states:
            raise Conflict('本批状态已变化，请重新打开核对；已确认资料需先重新打开更正。')
        return deepcopy(row['data'])

    def get_kind(self, row):
        if row['kind'] != self.kind:
            raise Missing('未找到本批工资资料，请从列表重新打开。')

    def accounting_unlocked(self,row,db):
        from core.payroll_receipt_sources import guard_batch as guard_income_receipts
        guard_income_receipts(row,db)
        from core.salary_slip_sources import guard_batch
        guard_batch(row,db)
        active=db.execute("SELECT 1 FROM records WHERE kind='erp_payroll_release' AND json_extract(data,'$.batch_id')=? AND json_extract(data,'$.status') IN ('pending','approved','revocation_pending') LIMIT 1",(row['id'],)).fetchone()
        if active:raise Conflict('本批已有待审批或已批准的财务汇总，请先撤回或撤销汇总；已入账的还须先冲销凭证。')

    def upload_guard(self, row, _db):
        scope.before('original.upload',row,_db)
        self.accounting_unlocked(row,_db)
        self.editable(row, 'draft', 'prepared')

    def change(self, batch_id, body, action, callback, *, payload=None):
        def checked(row,db):
            scope.before(action,row,db)
            self.accounting_unlocked(row,db)
            with scope.source_scope(scope.company(row,db),row['data'].get('office_payroll_source')):
                return scope.after(action,row,callback(row,db),db)
        with self.lock:
            return self.store.change(batch_id, body.version, action, body.key, body.model_dump(mode='json') if payload is None else payload, checked, guard=scope.guard())

    def event(self, action, actor, note, **values):
        result={'action': action, 'actor': actor, 'on': self.today().isoformat(), 'note': note, **values}
        guard=scope.guard()
        if guard:
            identity=guard()
            if identity['username']!=actor:raise Conflict('当前办理账号已改变，请重新登录后核对。')
            result['actor_identity']={k:deepcopy(identity[k]) for k in ('tenant_id','username','display_name','roles')}
            result['at']=datetime.now(timezone.utc).isoformat()
        return result

    def reminder_sources(self, db):
        result = []
        for raw in db.execute('SELECT * FROM records WHERE kind=? ORDER BY id', (self.kind,)):
            row = self.store.row(raw)
            data, check = row['data'], self.inspect(row, db)
            definitions = [('prepare', '核对工资输入资料', 'draft'), ('reconcile', '核对独立结算表', 'prepared'),
                           ('archive', '保存本批核对结果', 'reconciled'), ('recheck', '重新核对变化的人事来源', None)]
            steps = {key: {'due': data['due'], 'status': 'pending' if (check['needs_recheck'] if key == 'recheck'
                     else data['status'] == status) else 'done', 'history': [],
                     'cycle': check['current_sources']['fingerprint'] if key == 'recheck' else len(data['cycles'])}
                     for key, _title, status in definitions}
            steps['recheck']['notify_on'] = self.today().isoformat()
            result.append({'id': row['id'], 'data': {'title': data['period'] + ' · ' + data['code'],
                'status': 'active' if data['status'] not in {'archived', 'cancelled'} or check['needs_recheck'] else 'completed',
                'definition': {'steps': [{'key': k, 'title': t} for k, t, _s in definitions]},
                'steps': steps, 'history': []}})
        return result

    def _insert(self, db, kind, data, dedupe=None):
        object_id = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, kind, 1, encoded(data), dedupe))
        self.store.event(db, object_id, 'created', 1)
        return self.store.get(object_id, db)

    def _replace(self, db, row, data, action):
        db.execute('UPDATE records SET version=?,data=? WHERE id=?', (row['version'] + 1, encoded(data), row['id']))
        self.store.event(db, row['id'], action, row['version'] + 1)
        return self.store.get(row['id'], db)
