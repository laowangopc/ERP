"""Owner-entered monthly cash plans and evidence-backed expense attribution.

This is a management cash view, not a ledger, tax return or bank balance.
Actual amounts come from confirmed cash entries only. Purchase, obligation and
reimbursement links never create another cash amount here.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator

from core.attached_store import AttachedStore
from core.contracts import Command, Input
from core.store import Conflict, Missing, Store, encoded
from .service import Amount, digest, money, now


CATEGORIES = {
    'personnel': '人员相关', 'office': '办公行政', 'technology': '技术与软件',
    'marketing': '市场推广', 'professional': '专业服务',
    'procurement': '采购物品', 'other': '其他经营费用',
}
Category = Literal['personnel', 'office', 'technology', 'marketing',
                   'professional', 'procurement', 'other']
def period_ok(value):
    if not re.fullmatch(r'20\d\d-(0[1-9]|1[0-2])', value):
        raise ValueError('请选择有效月份。')
    return value


class Line(Input):
    category: Category
    cost_center: str = Field(min_length=2, max_length=80)
    amount: Amount


class Classify(Command):
    version: int = Field(ge=0)
    entry_version: int = Field(ge=1)
    source_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')
    kind: Literal['operating', 'non_operating']
    lines: list[Line] = Field(default_factory=list, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False

    @model_validator(mode='after')
    def consistent(self):
        if self.kind == 'operating' and not self.lines:
            raise ValueError('经营费用至少填写一项归属。')
        if self.kind == 'non_operating' and self.lines:
            raise ValueError('非经营资金流出不填写经营费用归属。')
        return self


class BudgetLine(Input):
    category: Category
    cost_center: str = Field(min_length=2, max_length=80)
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)


class Plan(Command):
    version: int = Field(ge=0)
    planned_inflow: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    planned_outflow: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    lines: list[BudgetLine] = Field(max_length=60)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False

    @model_validator(mode='after')
    def consistent(self):
        pairs = [(line.category, line.cost_center.casefold()) for line in self.lines]
        if len(set(pairs)) != len(pairs):
            raise ValueError('同一费用类别和归属不能重复，请合并金额。')
        if sum((line.amount for line in self.lines), Decimal(0)) > self.planned_outflow:
            raise ValueError('经营费用预算明细不能超过计划总支出。')
        return self


class PlanApproval(Command):
    """本人对当前月度计划的明确批准，不是付款或会计授权。"""
    version: int = Field(ge=0)
    approval_reference: str = Field(min_length=2, max_length=300)
    note: str = Field(min_length=8, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False


class PlanReopen(Command):
    """撤回当前计划批准，使预算归属重新进入待核对状态。"""
    version: int = Field(ge=0)
    note: str = Field(min_length=8, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False


class IssueDecision(Command):
    version: int = Field(ge=0)
    issue_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')
    action: Literal['accept', 'reopen', 'verify']
    note: str = Field(min_length=8, max_length=1000)
    owner: str = Field(default='', max_length=120)
    cause: str = Field(default='', max_length=1000)
    corrective_action: str = Field(default='', max_length=1000)
    evidence_note: str = Field(default='', max_length=1000)
    verification_note: str = Field(default='', max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False

    @model_validator(mode='after')
    def verify_note_required(self):
        if self.action == 'verify' and len(self.verification_note.strip()) < 8:
            raise ValueError('整改后复核说明至少填写 8 个字符。')
        return self


class CommitmentBudget(Command):
    version: int = Field(ge=0)
    source_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')
    lines: list[Line] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=8, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False


class CommitmentRelease(Command):
    """释放预算标签，不结清来源单据，也不执行付款。"""
    version: int = Field(ge=1)
    source_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=8, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False


class FinancePlanning:
    def __init__(self, finance, auth):
        self.finance, self.store, self.lock = finance, finance.store, finance.lock
        router = self.router = APIRouter(prefix='/analysis', dependencies=[Depends(auth.read)])

        @router.get('/overview')
        def overview(period: str):
            with self.lock, self.store.connect() as db:
                return self.overview(period_ok(period), db)

        @router.get('/metrics')
        def metrics(start_period: str, end_period: str | None = None):
            """Return a bounded, read-only management trend projection.

            The projection is intentionally separate from ``overview`` so a
            caller can ask for a small period range without exposing the
            source rows or any command endpoint.  It is a cash-basis
            management view, not an accounting or tax report.
            """
            start = period_ok(start_period)
            end = period_ok(end_period or start)
            with self.lock, self.store.connect() as db:
                return self.metrics(start, end, db)

        @router.get('/entries/{identifier}')
        def entry(identifier: str):
            with self.lock, self.store.connect() as db:
                cash = self.finance.entry(identifier, db)
                fingerprint = self.finance.source(cash, db)
                if cash['data']['facts']['direction'] not in {'payment', 'refund_in'}:
                    raise Conflict('只有实际付款及收到退款可以归入经营费用。')
                attribution = self.attribution(identifier, db)
                parent = None
                if cash['data']['facts']['direction'] == 'refund_in':
                    parent = self.attribution(cash['data']['facts']['parent_id'], db)
                    if parent and not self.current(parent, db):
                        parent = None
                return {'entry': cash, 'fingerprint': fingerprint,
                        'attribution': attribution, 'parent_attribution': parent,
                        'attribution_current': bool(attribution and self.current(attribution, db))}

        @router.post('/entries/{identifier}/classify')
        def classify(identifier: str, body: Classify, identity=Depends(auth.write)):
            return self.classify(identifier, body, identity['username'])

        @router.get('/plans/{period}')
        def plan(period: str):
            with self.lock, self.store.connect() as db:
                return self.plan(period_ok(period), db)

        @router.post('/plans/{period}')
        def save_plan(period: str, body: Plan, identity=Depends(auth.write)):
            return self.save_plan(period_ok(period), body, identity['username'])

        @router.post('/plans/{period}/approve')
        def approve_plan(period: str, body: PlanApproval, identity=Depends(auth.write)):
            return self.approve_plan(period_ok(period), body, identity['username'])

        @router.post('/plans/{period}/reopen')
        def reopen_plan(period: str, body: PlanReopen, identity=Depends(auth.write)):
            return self.reopen_plan(period_ok(period), body, identity['username'])

        @router.post('/issues/{period}/{identifier}/decision')
        def decide_issue(period: str, identifier: str, body: IssueDecision,
                         identity=Depends(auth.write)):
            return self.decide_issue(period_ok(period), identifier, body, identity['username'])

        @router.post('/commitments/{kind}/{identifier}/budget/{period}')
        def tag_commitment(kind: Literal['purchase', 'payable', 'reimbursement'], identifier: str,
                           period: str, body: CommitmentBudget, identity=Depends(auth.write)):
            return self.tag_commitment(kind, identifier, period_ok(period), body, identity['username'])

        @router.post('/commitments/{kind}/{identifier}/budget/{period}/release')
        def release_commitment(kind: Literal['purchase', 'payable', 'reimbursement'], identifier: str,
                               period: str, body: CommitmentRelease, identity=Depends(auth.write)):
            return self.release_commitment(kind, identifier, period_ok(period), body, identity['username'])

    def attribution(self, identifier, db):
        row = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                         ('expense_attribution', 'expense:'+identifier)).fetchone()
        return Store.row(row) if row else None

    def plan(self, period, db):
        row = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                         ('cash_plan', 'cash-plan:'+period)).fetchone()
        if not row:
            return None
        result = Store.row(row)
        result['data'].setdefault('approval', {'status': 'draft', 'history': []})
        return result

    def issue_case(self, identifier, db):
        row = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                         ('finance_issue_case', 'finance-issue:'+identifier)).fetchone()
        return Store.row(row) if row else None

    def commitment_budget(self, kind, identifier, db):
        row = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                         ('commitment_budget', 'commitment-budget:'+kind+':'+identifier)).fetchone()
        return Store.row(row) if row else None

    def budget_current(self, assignment, item, db):
        if not assignment or assignment['data'].get('status', 'current') != 'current' or item['status'] != 'current' or not item['fingerprint']:
            return False
        try:
            data = assignment['data']
            if (data['source_fingerprint'] != item['fingerprint'] or
                    sum((Decimal(line['amount']) for line in data['lines']), Decimal(0)) != Decimal(item['remaining'])):
                return False
            plan = self.plan(data['period'], db)
            if not plan or plan['data'].get('approval', {}).get('status') != 'approved':
                return False
            available = {(line['category'], line['cost_center'].casefold()) for line in plan['data']['lines']} if plan else set()
            return all((line['category'], line['cost_center'].casefold()) in available for line in data['lines'])
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return False

    def tag_commitment(self, kind, identifier, period, body, actor):
        if self.store.mode == 'synthetic-only' and not body.synthetic:
            raise ValueError('测试工作区只接收虚构资料，请确认当前工作区。')
        if self.store.mode == 'production' and body.synthetic:
            raise ValueError('真实工作区不能混入测试资料。')
        payload = body.model_dump(mode='json')

        def operation(db):
            item = next((row for row in self.commitments(period, db)['items']
                         if row['kind'] == kind and row['id'] == identifier), None)
            if not item or item['status'] != 'current' or Decimal(item['remaining']) <= 0:
                raise Conflict('这项待付款已变化或不再需要归属，请刷新后核对原单。')
            if item['fingerprint'] != body.source_fingerprint:
                raise Conflict('待付款来源或金额已变化，请刷新后重新归属。')
            plan = self.plan(period, db)
            if not plan:
                raise Conflict('请先建立该月资金计划，再归属待付款。')
            if plan['data'].get('approval', {}).get('status') != 'approved':
                raise Conflict('请先批准该月资金计划，再归属待付款。')
            lines = [{**line.model_dump(mode='json'), 'amount': money(line.amount)} for line in body.lines]
            pairs = [(line['category'], line['cost_center'].casefold()) for line in lines]
            if len(set(pairs)) != len(pairs):
                raise Conflict('同一费用类别和归属不能重复，请合并金额。')
            available = {(line['category'], line['cost_center'].casefold()) for line in plan['data']['lines']}
            if any(pair not in available for pair in pairs):
                raise Conflict('所选费用归属不在该月计划中，请先核对计划。')
            if sum((Decimal(line['amount']) for line in lines), Decimal(0)) != Decimal(item['remaining']):
                raise Conflict('归属金额合计须等于当前未付款金额；付款或退款后请重新核对。')
            prior = self.commitment_budget(kind, identifier, db)
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('待付款预算归属已变化，请刷新后再保存。')
            value = {'source_kind': kind, 'source_id': identifier, 'source_fingerprint': body.source_fingerprint,
                     'period': period, 'lines': lines, 'note': body.note, 'actor': actor, 'at': now(),
                     'status': 'current', 'history': []}
            if prior:
                value['history'] = [*prior['data']['history'],
                                    {key: deepcopy(prior['data'].get(key)) for key in
                                     ('source_fingerprint', 'period', 'lines', 'note', 'actor', 'at', 'status', 'release')}]
                if len(value['history']) > 2000:
                    raise Conflict('预算归属修改历史已达上限，请先联系维护人员归档。')
                self.finance.replace(db, prior, value, 'commitment_budget.update')
                return self.store.get(prior['id'], db)
            new_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (new_id, 'commitment_budget', 1, encoded(value),
                        'commitment-budget:'+kind+':'+identifier))
            self.store.event(db, new_id, 'created', 1)
            return self.store.get(new_id, db)

        with self.lock:
            return self.store.command(body.key, ['commitment_budget.save', kind, identifier, period,
                                                  payload, actor], operation)

    def release_commitment(self, kind, identifier, period, body, actor):
        if self.store.mode == 'synthetic-only' and not body.synthetic:
            raise ValueError('测试工作区只接收虚构资料，请确认当前工作区。')
        if self.store.mode == 'production' and body.synthetic:
            raise ValueError('真实工作区不能混入测试资料。')
        payload = body.model_dump(mode='json')

        def operation(db):
            item = next((row for row in self.commitments(period, db)['items']
                         if row['kind'] == kind and row['id'] == identifier), None)
            prior = self.commitment_budget(kind, identifier, db)
            if not item or item['status'] != 'current' or Decimal(item['remaining']) <= 0:
                raise Conflict('这项待付款已变化或不再需要释放预算归属，请刷新后核对原单。')
            if not prior or prior['version'] != body.version:
                raise Conflict('待付款预算归属已变化，请刷新后再释放。')
            if prior['data'].get('status', 'current') != 'current':
                raise Conflict('这项预算归属已经释放，请刷新后查看。')
            if prior['data'].get('period') != period:
                raise Conflict('释放月份与当前预算归属不一致，请刷新后核对。')
            if item['fingerprint'] != body.source_fingerprint:
                raise Conflict('待付款来源或金额已变化，请刷新后再释放。')
            value = deepcopy(prior['data'])
            event = {'actor': actor, 'at': now(), 'reason': body.reason,
                     'source_fingerprint': body.source_fingerprint}
            value['status'] = 'released'
            value['release'] = event
            value['history'] = [*value.get('history', []),
                                {key: deepcopy(prior['data'].get(key)) for key in
                                 ('source_fingerprint', 'period', 'lines', 'note', 'actor', 'at', 'status', 'release')}]
            if len(value['history']) > 2000:
                raise Conflict('预算归属修改历史已达上限，请先联系维护人员归档。')
            self.finance.replace(db, prior, value, 'commitment_budget.release')
            return self.store.get(prior['id'], db)

        with self.lock:
            return self.store.command(body.key, ['commitment_budget.release', kind, identifier, period,
                                                  payload, actor], operation)

    def current(self, attribution, db):
        try:
            cash = self.finance.entry(attribution['data']['entry_id'], db)
            if self.finance.source(cash, db) != attribution['data']['source_fingerprint']:
                return False
            parent_version = attribution['data'].get('parent_attribution_version')
            if parent_version is not None:
                parent = self.attribution(cash['data']['facts']['parent_id'], db)
                return bool(parent and parent['version'] == parent_version and self.current(parent, db))
            return True
        except (Conflict, Missing, ValueError, KeyError):
            return False

    def classify(self, identifier, body, actor):
        if self.store.mode == 'synthetic-only' and not body.synthetic:
            raise ValueError('测试工作区只接收虚构资料，请确认当前工作区。')
        if self.store.mode == 'production' and body.synthetic:
            raise ValueError('真实工作区不能混入测试资料。')
        payload = body.model_dump(mode='json')

        def operation(db):
            cash = self.finance.entry(identifier, db)
            facts = cash['data']['facts']
            if cash['version'] != body.entry_version or self.finance.source(cash, db) != body.source_fingerprint:
                raise Conflict('收付款或凭据已变化，请重新打开后归类。')
            if facts['direction'] not in {'payment', 'refund_in'}:
                raise Conflict('只有实际付款及收到退款可以归入经营费用。')
            lines = [{**item.model_dump(mode='json'), 'amount': money(item.amount)} for item in body.lines]
            pairs = [(line['category'], line['cost_center'].casefold()) for line in lines]
            if len(set(pairs)) != len(pairs):
                raise Conflict('同一费用类别和归属不能重复，请合并金额。')
            if body.kind == 'operating' and sum((Decimal(line['amount']) for line in lines), Decimal(0)) != Decimal(facts['amount']):
                raise Conflict('归类金额合计须等于这笔收付款金额。')
            parent_version = None
            if facts['direction'] == 'refund_in':
                parent = self.attribution(facts['parent_id'], db)
                if not parent or not self.current(parent, db):
                    raise Conflict('请先核对原付款的费用归类，再归类这笔退款。')
                parent_version = parent['version']
                if parent['data'].get('kind', 'operating') != body.kind:
                    raise Conflict('退款性质须与原付款一致，请核对原付款归类。')
                if body.kind == 'operating':
                    available = {(line['category'], line['cost_center'].casefold()): Decimal(line['amount'])
                                 for line in parent['data']['lines']}
                    for sibling in self.finance.refunds(db, facts['parent_id']):
                        if sibling['id'] == identifier:
                            continue
                        prior = self.attribution(sibling['id'], db)
                        if prior and self.current(prior, db):
                            for line in prior['data']['lines']:
                                key = (line['category'], line['cost_center'].casefold())
                                available[key] = available.get(key, Decimal(0)) - Decimal(line['amount'])
                    for line in lines:
                        key = (line['category'], line['cost_center'].casefold())
                        available[key] = available.get(key, Decimal(0)) - Decimal(line['amount'])
                        if available[key] < 0:
                            raise Conflict('退款的费用归属超过原付款对应金额，请核对其他退款。')
            prior = self.attribution(identifier, db)
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('费用归类已变化，请刷新后再保存。')
            value = {'entry_id': identifier, 'source_fingerprint': body.source_fingerprint, 'kind': body.kind,
                     'parent_attribution_version': parent_version, 'lines': lines, 'note': body.note,
                     'actor': actor, 'at': now(), 'history': []}
            if prior:
                value['history'] = [*prior['data']['history'],
                                    {key: deepcopy(prior['data'].get(key)) for key in ('kind', 'lines', 'note', 'actor', 'at')}]
                if len(value['history']) > 2000:
                    raise Conflict('归类修改历史已达上限，请先联系维护人员归档。')
                self.finance.replace(db, prior, value, 'expense.classify')
                return self.store.get(prior['id'], db)
            identifier_new = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (identifier_new, 'expense_attribution', 1, encoded(value), 'expense:'+identifier))
            self.store.event(db, identifier_new, 'created', 1)
            return self.store.get(identifier_new, db)

        with self.lock:
            return self.store.command(body.key, ['expense.classify', identifier, payload, actor], operation)

    def save_plan(self, period, body, actor):
        if self.store.mode == 'synthetic-only' and not body.synthetic:
            raise ValueError('测试工作区只接收虚构资料，请确认当前工作区。')
        if self.store.mode == 'production' and body.synthetic:
            raise ValueError('真实工作区不能混入测试资料。')
        payload = body.model_dump(mode='json')

        def operation(db):
            prior = self.plan(period, db)
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('这份月度计划已变化，请刷新后再保存。')
            lines = [{**line.model_dump(mode='json'), 'amount': money(line.amount)} for line in body.lines]
            value = {'period': period, 'planned_inflow': money(body.planned_inflow),
                     'planned_outflow': money(body.planned_outflow), 'lines': lines,
                     'note': body.note, 'actor': actor, 'at': now(),
                     'approval': {'status': 'draft', 'history': []}, 'history': []}
            if prior:
                value['history'] = [*prior['data']['history'],
                                    {key: deepcopy(prior['data'][key]) for key in
                                     ('planned_inflow', 'planned_outflow', 'lines', 'note', 'actor', 'at', 'approval')}]
                if len(value['history']) > 2000:
                    raise Conflict('计划修改历史已达上限，请先联系维护人员归档。')
                self.finance.replace(db, prior, value, 'cash_plan.update')
                return self.store.get(prior['id'], db)
            identifier = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (identifier, 'cash_plan', 1, encoded(value), 'cash-plan:'+period))
            self.store.event(db, identifier, 'created', 1)
            return self.store.get(identifier, db)

        with self.lock:
            return self.store.command(body.key, ['cash_plan.save', period, payload, actor], operation)

    def approve_plan(self, period, body, actor):
        if self.store.mode == 'synthetic-only' and not body.synthetic:
            raise ValueError('测试工作区只接收虚构资料，请确认当前工作区。')
        if self.store.mode == 'production' and body.synthetic:
            raise ValueError('真实工作区不能混入测试资料。')
        payload = body.model_dump(mode='json')

        def operation(db):
            prior = self.plan(period, db)
            if not prior:
                raise Conflict('请先建立该月资金计划，再批准。')
            if prior['version'] != body.version:
                raise Conflict('这份月度计划已变化，请刷新后再批准。')
            approval = prior['data'].get('approval', {})
            if approval.get('status') == 'approved':
                raise Conflict('这份月度计划已经批准；如需修改请先重新打开。')
            value = deepcopy(prior['data'])
            value['approval'] = {'status': 'approved', 'reference': body.approval_reference,
                                 'note': body.note, 'actor': actor, 'at': now(),
                                 'history': [*approval.get('history', [])]}
            self.finance.replace(db, prior, value, 'cash_plan.approve')
            return self.store.get(prior['id'], db)

        with self.lock:
            return self.store.command(body.key, ['cash_plan.approve', period, payload, actor], operation)

    def reopen_plan(self, period, body, actor):
        if self.store.mode == 'synthetic-only' and not body.synthetic:
            raise ValueError('测试工作区只接收虚构资料，请确认当前工作区。')
        if self.store.mode == 'production' and body.synthetic:
            raise ValueError('真实工作区不能混入测试资料。')
        payload = body.model_dump(mode='json')

        def operation(db):
            prior = self.plan(period, db)
            if not prior:
                raise Conflict('尚未建立该月资金计划，无法重新打开。')
            if prior['version'] != body.version:
                raise Conflict('这份月度计划已变化，请刷新后再重新打开。')
            approval = prior['data'].get('approval', {})
            if approval.get('status') != 'approved':
                raise Conflict('这份月度计划当前没有已批准状态。')
            value = deepcopy(prior['data'])
            value['approval'] = {'status': 'reopened', 'reference': approval.get('reference', ''),
                                 'note': body.note, 'actor': actor, 'at': now(),
                                 'history': [*approval.get('history', []),
                                             {'status': 'approved', 'reference': approval.get('reference', ''),
                                              'note': approval.get('note', ''), 'actor': approval.get('actor', ''),
                                              'at': approval.get('at', '')}]}
            self.finance.replace(db, prior, value, 'cash_plan.reopen')
            return self.store.get(prior['id'], db)

        with self.lock:
            return self.store.command(body.key, ['cash_plan.reopen', period, payload, actor], operation)

    def decide_issue(self, period, identifier, body, actor):
        if self.store.mode == 'synthetic-only' and not body.synthetic:
            raise ValueError('测试工作区只接收虚构资料，请确认当前工作区。')
        if self.store.mode == 'production' and body.synthetic:
            raise ValueError('真实工作区不能混入测试资料。')
        if not re.fullmatch(r'[0-9a-f]{64}', identifier):
            raise ValueError('差异记录无效，请刷新月度情况。')
        payload = body.model_dump(mode='json')

        def operation(db):
            issue = next((item for item in self.overview(period, db)['issues']
                          if item.get('issue_id') == identifier), None)
            if not issue or issue['issue_fingerprint'] != body.issue_fingerprint:
                raise Conflict('这项计划差异已变化，请刷新后重新核对。')
            prior = self.issue_case(identifier, db)
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('差异处理记录已变化，请刷新后重新核对。')
            if body.action == 'accept' and issue['case_status'] == 'closed':
                raise Conflict('这项计划差异已记录处理结果，请刷新后查看。')
            if body.action == 'reopen' and issue['case_status'] != 'closed':
                raise Conflict('这项差异当前需要核对，无须重新打开。')
            if body.action == 'verify':
                if not prior or issue['case_status'] != 'open':
                    raise Conflict('只有当前仍在处理中的差异才能登记整改后复核；请先重新核对最新记录。')
                if not (body.corrective_action.strip() or prior['data'].get('corrective_action', '').strip()):
                    raise Conflict('整改后复核前请先填写整改措施。')
                if not (body.evidence_note.strip() or prior['data'].get('evidence_note', '').strip()):
                    raise Conflict('整改后复核前请先补充整改依据。')
            previous = prior['data'] if prior else {}
            owner = body.owner.strip() or previous.get('owner', '') or actor
            cause = body.cause.strip() or previous.get('cause', '')
            corrective_action = body.corrective_action.strip() or previous.get('corrective_action', '')
            evidence_note = body.evidence_note.strip() or previous.get('evidence_note', '')
            verification_note = body.verification_note.strip() if body.action == 'verify' else ''
            status = 'closed' if body.action in {'accept', 'verify'} else 'open'
            history = [] if not prior else [*prior['data']['history'],
                {key: deepcopy(prior['data'].get(key)) for key in
                 ('status', 'issue_fingerprint', 'note', 'actor', 'at', 'owner',
                  'cause', 'corrective_action', 'evidence_note', 'verification_note',
                  'verified_by', 'verified_at')}]
            if len(history) > 200:
                raise Conflict('差异处理历史已达上限，请先联系维护人员归档。')
            value = {'issue_id': identifier, 'period': period, 'kind': issue['kind'],
                     'category': issue['category'], 'cost_center': issue['cost_center'],
                     'issue_fingerprint': body.issue_fingerprint, 'status': status,
                     'note': body.note, 'actor': actor, 'at': now(), 'history': history,
                     'owner': owner, 'cause': cause,
                     'corrective_action': corrective_action,
                     'evidence_note': evidence_note,
                     'verification_note': verification_note,
                     'verified_by': actor if body.action == 'verify' else '',
                     'verified_at': now() if body.action == 'verify' else ''}
            if prior:
                self.finance.replace(db, prior, value, 'finance_issue.'+body.action)
                return self.store.get(prior['id'], db)
            identifier_new = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (identifier_new, 'finance_issue_case', 1, encoded(value),
                        'finance-issue:'+identifier))
            self.store.event(db, identifier_new, 'created', 1)
            return self.store.get(identifier_new, db)

        with self.lock:
            return self.store.command(body.key, ['finance_issue.decide', period, identifier,
                                                  payload, actor], operation)

    def commitments(self, period, db):
        """Current unpaid exposure, derived from source documents without booking cash again.

        Procurement is the primary source for purchase-linked payables. Its order
        date is a delivery deadline, not an assumed payment date. Unverifiable
        sources remain visible but never enter the trusted total.
        """
        first, end = period+'-01', period+'-31'
        items, linked_payables = [], []
        contract_ids = set()

        def add(kind, row, title, party, remaining, schedule=(), *, message='', delivery_due=None,
                source_fingerprint=None):
            due_in_month = sum((value for due, value in schedule if first <= due <= end), Decimal(0))
            overdue = sum((value for due, value in schedule if due < first), Decimal(0))
            value = {'kind': kind, 'id': row['id'], 'title': title, 'party': party,
                     'remaining': money(remaining) if remaining is not None else None,
                     'due_in_month': money(due_in_month), 'overdue': money(overdue),
                     'schedule': [{'due': due, 'remaining': money(amount)} for due, amount in schedule if amount > 0],
                     'delivery_due': delivery_due, 'status': 'needs_review' if message else 'current',
                     'message': message, 'fingerprint': source_fingerprint}
            assignment = self.commitment_budget(kind, row['id'], db)
            value['budget_assignment'] = assignment
            if message:
                value['budget_status'] = 'source_review'
            elif remaining <= 0:
                value['budget_status'] = 'settled'
            elif not assignment:
                value['budget_status'] = 'unassigned'
            elif assignment['data'].get('status', 'current') == 'released':
                value['budget_status'] = 'released'
            else:
                value['budget_status'] = 'current' if self.budget_current(assignment, value, db) else 'stale'
            items.append(value)

        def review_message(error):
            if isinstance(error, (Conflict, Missing)):
                return str(error)
            return '单据内容或金额需要重新核对，请打开原单检查。'

        # Reimbursement validation opens the admin store itself. Do that before
        # attaching the same database to this read transaction to avoid a
        # second connection contending with the attached SQLite journal.
        for row in self.finance.all(db, 'reimbursement'):
            d = row['data']; f = d['facts']
            if d['status'] not in {'approved', 'closed'}:
                continue
            try:
                detail = self.finance.reimbursements.detail(row, db)
                if detail['problems']:
                    raise Conflict(detail['problems'][0])
                if d['status'] == 'closed' and not detail['closed_current']:
                    raise Conflict('报销办结结果已变化，请重新核对。')
                remaining = Decimal(detail['remaining'])
                if remaining < 0:
                    raise Conflict('报销付款超过核准金额，请重新核对。')
                add('reimbursement', row, f['title'], f['claimant'], remaining,
                    [(f['due'], remaining)],
                    source_fingerprint=digest([row['id'], row['version'], detail['fingerprint'], detail['remaining']]))
            except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                add('reimbursement', row, f['title'], f['claimant'], None, message=review_message(exc))

        business = AttachedStore(db, self.finance.people.admin)

        for raw in db.execute(f'SELECT * FROM {business.alias}.records WHERE kind=?', ('purchase',)):
            row = Store.row(raw)
            d = row['data']; p = d.get('procurement') or {}
            if d.get('status') not in {'ordered', 'receiving', 'received', 'archived'} or not p.get('order'):
                continue
            order = p['order']
            title = d.get('code', '采购')+' · '+d.get('title', '采购订单')
            party = order.get('supplier', '')
            reference_problem = False
            for ref in p.get('references', []):
                source = ref.get('source') or {}
                if ref.get('status') == 'active':
                    if not source.get('kind') or not source.get('id'):
                        reference_problem = True
                    elif source['kind'] == 'contract':
                        contract_ids.add(source['id'])
            try:
                if reference_problem:
                    raise Conflict('采购关联的合同或发票资料不完整，请打开原单核对。')
                if not p.get('approval') or p['approval']['revision'] != p['revision']:
                    raise Conflict('采购批准依据已变化，请重新核对。')
                for event in p['history']:
                    self.finance.admin_evidence(row['id'], event['evidence_ids'], business, db)
                self.finance.admin_evidence(row['id'], order['evidence_ids'], business, db)
                totals = self.finance.purchases.totals(p)
                if d['status'] in {'received', 'archived'}:
                    gross = Decimal(totals['accepted_value'])
                else:
                    gross = sum(((Decimal(line['net'])+Decimal(line['remaining'])) *
                                 Decimal(order['prices'][line_id]) for line_id, line in totals['lines'].items()), Decimal(0))
                paid = refunded = Decimal(0)
                allocation_sources = []
                for allocation in self.finance.allocations(db, purchase=row['id'], active=True):
                    v = allocation['data']
                    cash = self.finance.entry(v['entry_id'], db)
                    facts = cash['data']['facts']
                    if (self.finance.source(cash, db) != v['source_fingerprint'] or
                            v['purchase_revision'] != p['revision']):
                        raise Conflict('采购付款关联的依据已变化，请重新核对。')
                    self.finance.files.check(cash['id'], v['evidence_ids'], db)
                    allocation_sources.append([allocation['id'], allocation['version'], cash['id'],
                                               cash['version'], self.finance.source(cash, db)])
                    if facts['direction'] == 'payment':
                        paid += Decimal(v['amount'])
                        for refund in self.finance.refunds(db, cash['id']):
                            allocation_sources.append([refund['id'], refund['version'], self.finance.source(refund, db)])
                            allocated = sum((Decimal(a['data']['amount']) for a in
                                             self.finance.allocations(db, entry=refund['id'], active=True)), Decimal(0))
                            if allocated != Decimal(refund['data']['facts']['amount']):
                                raise Conflict('采购付款有尚未核对归属的退款，请先处理。')
                    elif facts['direction'] == 'refund_in':
                        refunded += Decimal(v['amount'])
                    else:
                        raise Conflict('采购付款关联的收支方向需要重新核对。')
                remaining = gross-paid+refunded
                if gross < 0 or remaining < 0:
                    raise Conflict('采购付款超过当前订单未取消的金额，请重新核对。')
                add('purchase', row, title, party, remaining,
                    delivery_due=order.get('due'),
                    source_fingerprint=digest([row['id'], row['version'], p, totals,
                                               sorted(allocation_sources, key=str), money(remaining)]))
            except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                add('purchase', row, title, party, None, message=review_message(exc),
                    delivery_due=order.get('due'))

        for row in self.finance.all(db, 'obligation'):
            d = row['data']; f = d['facts']
            if f['direction'] != 'payable' or d['status'] not in {'active', 'closed'}:
                continue
            if f['basis_kind'] == 'purchase':
                linked_payables.append({'id': row['id'], 'purchase_id': f['basis_id'],
                                        'title': f['title']})
                continue
            title, party = f['title'], f['party']
            try:
                detail = self.finance.obligations.detail(row, db)
                remaining = Decimal(detail['remaining'])
                if detail['problems']:
                    raise Conflict(detail['problems'][0])
                if d['status'] == 'closed' and not detail['closed_current']:
                    raise Conflict('应付结清结果已变化，请重新核对。')
                if remaining < 0:
                    raise Conflict('应付结算超过确认金额，请重新核对。')
                if f['basis_kind'] == 'contract' and f['basis_id'] in contract_ids:
                    raise Conflict('此合同也关联了采购订单，请先核对是否为同一笔待付款，避免重复计算。')
                schedule = [(term['due'], Decimal(term['remaining'])) for term in detail['terms']]
                add('payable', row, title, party, remaining, schedule,
                    source_fingerprint=digest([row['id'], row['version'], detail['fingerprint'], detail['remaining']]))
            except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                add('payable', row, title, party, None, message=review_message(exc))

        current = [item for item in items if item['status'] == 'current' and Decimal(item['remaining']) > 0]
        due_in_month = sum((Decimal(item['due_in_month']) for item in current), Decimal(0))
        overdue = sum((Decimal(item['overdue']) for item in current), Decimal(0))
        undated = sum((Decimal(item['remaining']) for item in current if item['kind'] == 'purchase'), Decimal(0))
        return {'total': money(sum((Decimal(item['remaining']) for item in current), Decimal(0))),
                'due_in_month': money(due_in_month), 'overdue': money(overdue),
                'due_by_end': money(due_in_month+overdue), 'undated_purchase': money(undated),
                'needs_review_count': sum(item['status'] == 'needs_review' for item in items),
                'budget_unassigned_count': sum(item['budget_status'] == 'unassigned' for item in current),
                'budget_stale_count': sum(item['budget_status'] == 'stale' for item in current),
                 'budget_released_count': sum(item['budget_status'] == 'released' for item in current),
                'items': items, 'linked_purchase_payables': linked_payables,
                'data_boundary': '这是按当前单据推算的未付款，不是所选月份的历史快照或银行余额。采购交货日不等于付款日；已关联采购的应付不重复计入。依据有问题的金额不计入汇总，须打开原单核对。'}

    def overview(self, period, db):
        plan = self.plan(period, db)
        cash = {'payment': Decimal(0), 'refund_in': Decimal(0),
                'receipt': Decimal(0), 'refund_out': Decimal(0)}
        groups = {}
        entries = []
        issues = []
        for row in self.finance.all(db, 'cash_entry'):
            facts = row['data']['facts']
            if facts['occurred_on'][:7] != period or row['data']['status'] != 'confirmed':
                continue
            item = {'id': row['id'], 'version': row['version'], 'direction': facts['direction'],
                    'occurred_on': facts['occurred_on'], 'party': facts['party'],
                    'reference': facts['reference'], 'amount': facts['amount'],
                    'classification': 'not_applicable'}
            try:
                self.finance.source(row, db)
            except (Conflict, Missing, ValueError) as exc:
                item['classification'] = 'source_changed'
                issues.append({'kind': 'source_changed', 'entry_id': row['id'],
                               'message': '收付款凭据需要重新核对，金额暂未计入已确认汇总。',
                               'amount': facts['amount']})
                entries.append(item)
                continue
            amount = Decimal(facts['amount'])
            cash[facts['direction']] += amount
            if facts['direction'] in {'payment', 'refund_in'}:
                attribution = self.attribution(row['id'], db)
                if not attribution or not self.current(attribution, db):
                    item['classification'] = 'missing' if not attribution else 'stale'
                    issues.append({'kind': item['classification'], 'entry_id': row['id'],
                                   'message': '这笔付款尚未确定资金性质。' if not attribution else '资金归类的依据已变化，请重新核对。',
                                   'amount': facts['amount']})
                else:
                    item['classification'] = 'current' if attribution['data'].get('kind', 'operating') == 'operating' else 'non_operating'
                    for line in attribution['data']['lines'] if item['classification'] == 'current' else []:
                        key = (line['category'], line['cost_center'].casefold())
                        group = groups.setdefault(key, {'category': key[0], 'category_label': CATEGORIES[key[0]],
                                                         'cost_center': key[1], 'gross': Decimal(0),
                                                         'refund': Decimal(0), 'entry_ids': [],
                                                         'source_versions': []})
                        group['gross' if facts['direction'] == 'payment' else 'refund'] += Decimal(line['amount'])
                        group['entry_ids'].append(row['id'])
                        group['source_versions'].append([row['id'], row['version'],
                                                         attribution['id'], attribution['version']])
            entries.append(item)
        commitments = self.commitments(period, db)
        reserved = {}
        for item in commitments['items']:
            assignment = item['budget_assignment']
            if item['budget_status'] != 'current' or assignment['data']['period'] != period:
                continue
            for line in assignment['data']['lines']:
                key = (line['category'], line['cost_center'].casefold())
                group = reserved.setdefault(key, {'amount': Decimal(0), 'source_ids': []})
                group['amount'] += Decimal(line['amount'])
                group['source_ids'].append(item['id'])
        budget = {(line['category'], line['cost_center'].casefold()): Decimal(line['amount'])
                  for line in plan['data']['lines']} if plan else {}
        budget_labels = {(line['category'], line['cost_center'].casefold()): line['cost_center']
                         for line in plan['data']['lines']} if plan else {}
        breakdown = []
        budget_warnings = []
        for key in sorted(set(groups) | set(budget) | set(reserved)):
            group = groups.get(key, {'category': key[0], 'category_label': CATEGORIES[key[0]],
                                     'cost_center': budget_labels.get(key, key[1]), 'gross': Decimal(0), 'refund': Decimal(0),
                                     'entry_ids': [], 'source_versions': []})
            actual = group['gross'] - group['refund']
            planned = budget.get(key)
            committed = reserved.get(key, {'amount': Decimal(0), 'source_ids': []})
            projected = actual + committed['amount']
            breakdown.append({'category': key[0], 'category_label': group['category_label'],
                              'cost_center': budget_labels.get(key, group['cost_center']),
                              'planned': money(planned) if planned is not None else None,
                              'gross': money(group['gross']), 'refund': money(group['refund']),
                              'actual': money(actual), 'committed': money(committed['amount']),
                              'projected_use': money(projected),
                              'difference': money(planned-actual) if planned is not None else None,
                              'available_after_commitment': money(planned-projected) if planned is not None else None,
                              'commitment_ids': sorted(set(committed['source_ids'])),
                              'entry_ids': sorted(set(group['entry_ids']))})
            if plan and committed['amount'] > 0 and projected > (planned if planned is not None else 0):
                budget_warnings.append({'category': key[0],
                                        'cost_center': budget_labels.get(key, group['cost_center']),
                                        'amount': money(projected-(planned if planned is not None else 0)),
                                        'kind': 'over_committed' if planned is not None else 'unplanned_commitment',
                                        'commitment_ids': sorted(set(committed['source_ids']))})
            if plan and actual > (planned if planned is not None else 0):
                kind = 'over_plan' if planned is not None else 'unplanned'
                issue_id = digest([period, kind, key[0], key[1]])
                issue_fingerprint = digest([issue_id, plan['version'], money(actual),
                                            money(planned) if planned is not None else None,
                                            sorted(group['source_versions'])])
                case = self.issue_case(issue_id, db)
                case_status = ('open' if not case else 'stale' if
                               case['data']['issue_fingerprint'] != issue_fingerprint else
                               case['data']['status'])
                issues.append({'kind': kind,
                               'entry_id': None, 'category': key[0],
                               'cost_center': budget_labels.get(key, group['cost_center']),
                               'message': '该归属的实际净支出超过计划，请核对收付款和月度计划。'
                                          if planned is not None else '这项支出尚未列入月度计划，请核对。',
                               'amount': money(actual-(planned if planned is not None else 0)),
                               'issue_id': issue_id, 'issue_fingerprint': issue_fingerprint,
                               'case_status': case_status,
                               'case': None if not case else {'version': case['version'],
                                   'note': case['data']['note'], 'actor': case['data']['actor'],
                                   'at': case['data']['at'], 'history': case['data']['history'],
                                   'status': case['data'].get('status', 'open'),
                                   'owner': case['data'].get('owner', ''),
                                   'cause': case['data'].get('cause', ''),
                                   'corrective_action': case['data'].get('corrective_action', ''),
                                   'evidence_note': case['data'].get('evidence_note', ''),
                                   'verification_note': case['data'].get('verification_note', ''),
                                   'verified_by': case['data'].get('verified_by', ''),
                                   'verified_at': case['data'].get('verified_at', '')}})
        inflow = cash['receipt'] - cash['refund_out']
        outflow = cash['payment'] - cash['refund_in']
        result = {'period': period, 'plan': plan, 'actual': {
            'gross_inflow': money(cash['receipt']), 'refund_out': money(cash['refund_out']),
            'net_inflow': money(inflow), 'gross_outflow': money(cash['payment']),
            'refund_in': money(cash['refund_in']), 'net_outflow': money(outflow),
            'net_cashflow': money(inflow-outflow)},
            'breakdown': breakdown, 'entries': entries, 'issues': issues,
            'commitments': commitments, 'budget_warnings': budget_warnings,
            'data_boundary': '仅统计有有效原件的已确认收付款；是否属于经营费用、归属和计划均由本人核对。不是银行实时余额、会计利润或税务结论。'}
        if plan:
            result['planned_other_outflow'] = money(Decimal(plan['data']['planned_outflow'])-
                                                    sum((Decimal(line['amount']) for line in plan['data']['lines']), Decimal(0)))
            result['variance'] = {'inflow': money(inflow-Decimal(plan['data']['planned_inflow'])),
                                  'outflow': money(Decimal(plan['data']['planned_outflow'])-outflow),
                                  'net_cashflow': money((inflow-outflow)-(
                                      Decimal(plan['data']['planned_inflow'])-Decimal(plan['data']['planned_outflow'])))}
        else:
            result['variance'] = None
        return result

    @staticmethod
    def _period_sequence(start, end):
        """Build an inclusive YYYY-MM sequence with a hard query bound."""
        start_year, start_month = (int(part) for part in start.split('-'))
        end_year, end_month = (int(part) for part in end.split('-'))
        first = start_year * 12 + (start_month - 1)
        last = end_year * 12 + (end_month - 1)
        if last < first:
            raise ValueError('结束月份不能早于开始月份。')
        if last - first > 23:
            raise ValueError('趋势查询最多支持连续 24 个月。')
        return [f'{value // 12:04d}-{value % 12 + 1:02d}'
                for value in range(first, last + 1)]

    def metrics(self, start, end, db):
        """Aggregate owner-confirmed cash views for a short month range.

        Every amount is derived from ``overview`` and therefore inherits its
        source-fingerprint, original-evidence and manual-classification
        guards.  No record identifier, source path or command capability is
        included in this projection.
        """
        periods = self._period_sequence(start, end)
        rows = []
        totals = {
            'gross_inflow': Decimal(0), 'refund_out': Decimal(0),
            'net_inflow': Decimal(0), 'gross_outflow': Decimal(0),
            'refund_in': Decimal(0), 'net_outflow': Decimal(0),
            'net_cashflow': Decimal(0), 'operating_net_outflow': Decimal(0),
            'non_operating_net_outflow': Decimal(0),
            'unclassified_net_outflow': Decimal(0),
            'planned_outflow': Decimal(0), 'planned_inflow': Decimal(0),
        }

        def decimal(value):
            try:
                return Decimal(str(value or '0'))
            except (InvalidOperation, TypeError, ValueError):
                return Decimal(0)

        for period in periods:
            report = self.overview(period, db)
            actual = report.get('actual') or {}
            entries = report.get('entries') if isinstance(report.get('entries'), list) else []
            operating = sum((decimal(item.get('actual')) for item in report.get('breakdown', [])
                             if isinstance(item, dict)), Decimal(0))
            non_operating = Decimal(0)
            unclassified = Decimal(0)
            for item in entries:
                if not isinstance(item, dict):
                    continue
                amount = decimal(item.get('amount'))
                direction = item.get('direction')
                signed = amount if direction == 'payment' else -amount if direction == 'refund_in' else Decimal(0)
                classification = item.get('classification')
                if classification == 'non_operating':
                    non_operating += signed
                elif classification in {'missing', 'stale', 'source_changed'}:
                    unclassified += signed

            plan = report.get('plan') if isinstance(report.get('plan'), dict) else None
            plan_data = plan.get('data') if plan else None
            planned_inflow = decimal(plan_data.get('planned_inflow')) if isinstance(plan_data, dict) else Decimal(0)
            planned_outflow = decimal(plan_data.get('planned_outflow')) if isinstance(plan_data, dict) else Decimal(0)
            variance = report.get('variance') if isinstance(report.get('variance'), dict) else {}
            categories = []
            for item in report.get('breakdown', []) if isinstance(report.get('breakdown'), list) else []:
                if not isinstance(item, dict):
                    continue
                categories.append({
                    'category': str(item.get('category', ''))[:40],
                    'category_label': str(item.get('category_label', ''))[:80],
                    'cost_center': str(item.get('cost_center', ''))[:120],
                    'actual': str(item.get('actual', '0'))[:40],
                    'planned': None if item.get('planned') is None else str(item.get('planned'))[:40],
                    'difference': None if item.get('difference') is None else str(item.get('difference'))[:40],
                })
            categories.sort(key=lambda item: decimal(item['actual']), reverse=True)
            row = {
                'period': period,
                'actual': {key: str(actual.get(key, '0'))[:40] for key in (
                    'gross_inflow', 'refund_out', 'net_inflow', 'gross_outflow',
                    'refund_in', 'net_outflow', 'net_cashflow')},
                'operating_net_outflow': money(operating),
                'non_operating_net_outflow': money(non_operating),
                'unclassified_net_outflow': money(unclassified),
                'planned_inflow': money(planned_inflow) if plan else None,
                'planned_outflow': money(planned_outflow) if plan else None,
                'variance': {key: str(variance.get(key, '0'))[:40] for key in (
                    'inflow', 'outflow', 'net_cashflow')} if plan else None,
                'category_count': len(categories),
                'top_categories': categories[:5],
                'issue_count': len(report.get('issues', [])) if isinstance(report.get('issues'), list) else 0,
                'open_issue_count': sum(
                    item.get('case_status') not in {'closed'}
                    for item in report.get('issues', []) if isinstance(item, dict)),
                'budget_warning_count': len(report.get('budget_warnings', []))
                    if isinstance(report.get('budget_warnings'), list) else 0,
                'plan_approval_status': (plan_data.get('approval') or {}).get('status', 'draft')
                    if isinstance(plan_data, dict) else 'missing',
            }
            rows.append(row)
            for key in totals:
                if key in actual:
                    totals[key] += decimal(actual[key])
            totals['operating_net_outflow'] += operating
            totals['non_operating_net_outflow'] += non_operating
            totals['unclassified_net_outflow'] += unclassified
            totals['planned_inflow'] += planned_inflow
            totals['planned_outflow'] += planned_outflow

        return {
            'start_period': start, 'end_period': end, 'period_count': len(periods),
            'rows': rows,
            'totals': {key: money(value) for key, value in totals.items()},
            'data_boundary': ('仅统计有有效原件的已确认收付款，并按本人确认的经营/非经营归类汇总；'
                              '未分类金额、预算差异和异常数量需要人工逐项核对。'
                              '这是现金管理趋势，不是权责发生制、会计利润、税务申报或银行实时余额。'),
        }
