"""Native manual order change facts, in the existing guarded transaction."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4
from pydantic import Field
from core.contracts import Input
from core.store import Conflict
from core.purchase_order_terms import (applied_changes as applied, change_fingerprint,
    current_terms as terms, delivery_progress as progress, order_snapshot as snapshot,
    terms_digest as digest, prospective_total, validate_order_changes)
from people_domain.purchases import Money, PurchaseCommand, money, quantity


Nonnegative = Annotated[Decimal, Field(ge=0, le=10000, max_digits=8, decimal_places=3)]


class ChangedLine(Input):
    line_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,32}$')
    ordered_quantity: Nonnegative
    future_unit_price: Money


class Proposal(PurchaseCommand):
    reference: str = Field(min_length=2, max_length=100)
    due: date
    lines: list[ChangedLine] = Field(min_length=1, max_length=50)
    price_scope: Literal['future_receipts'] = 'future_receipts'


class Approval(PurchaseCommand):
    change_id: UUID
    approval_reference: str = Field(min_length=2, max_length=300)
    budget_exception: str = Field(default='', max_length=1000)


class Result(PurchaseCommand):
    change_id: UUID
    supplier_reference: str = Field(min_length=2, max_length=300)
    supplier_confirmed: Literal[True]


class Withdrawal(PurchaseCommand):
    change_id: UUID

class OrderChanges:
    """Manual facts in existing guarded transaction; no supplier/payment calls."""
    def __init__(self, purchases):
        self.purchases = purchases

    def verify_basis(self, ref, p, db):
        validate_order_changes(p)
        quote = next(value for value in p['quotes'] if value['id'] == p['order']['quote_id'])
        for fact in [p['plans'][-1], quote, p['selection'], p['approval'], p['order'],
                     *p['receipts'], *p['returns'], *p.get('receipt_corrections', []), *p['waivers']]:
            self.purchases.files.check(ref, fact['evidence_ids'], db)
        for change in applied(p):
            for fact in [change['proposal'], change['approval'], change['result']]:
                self.purchases.files.check(ref, fact['evidence_ids'], db)

    def open(self, ref, d, db):
        if d['status'] not in {'ordered', 'receiving'}:
            raise Conflict('请先在原台账登记订单；已结束验收须明确重开后才能办理变更。')
        p = d['procurement']
        self.verify_basis(ref, p, db)
        return p

    def chosen(self, ref, d, body, db, status):
        p = self.open(ref, d, db)
        change = next((v for v in p.get('order_changes', []) if v['id'] == str(body.change_id)), None)
        if not change or change['status'] != status:
            raise Conflict('该变更不属于本采购或已处理，请刷新后核对。')
        self.purchases.files.check(ref, change['proposal']['evidence_ids'], db)
        if change['base_fingerprint'] != digest(snapshot(p)):
            raise Conflict('提出变更后的收退货、取消或订单依据已变化，请撤回后重新核对。')
        return p, change

    @staticmethod
    def fact(body, actor, evidence):
        return {'actor': actor, 'occurred_on': body.occurred_on.isoformat(),
                'note': body.note, 'evidence_ids': evidence}

    @staticmethod
    def proposed_total(p, proposed):
        return prospective_total(p, proposed)

    def propose(self, ref, d, body, actor, evidence, db):
        p = self.open(ref, d, db)
        if any(v['status'] in {'proposed', 'approved'} for v in p.get('order_changes', [])):
            raise Conflict('尚有未结束的订单变更，请先继续办理或明确撤回。')
        if len(p.get('order_changes', [])) >= 50:
            raise Conflict('订单变更已达上限，请核对历史。')
        self.purchases.unique(body.lines)
        if {v.line_id for v in body.lines} != {v['line_id'] for v in p['lines']}:
            raise ValueError('请逐项核对全部既有明细；新增或换品不能冒充原订单变更。')
        if body.due < body.occurred_on:
            raise ValueError('新交期不能早于本次提出变更的日期。')
        current = self.purchases.totals(p)
        proposed = {'due': body.due.isoformat(), 'lines': {v.line_id: {
            'ordered_quantity': quantity(v.ordered_quantity), 'future_unit_price': money(v.future_unit_price)}
            for v in body.lines}}
        for line in body.lines:
            old = next(v for v in p['lines'] if v['line_id'] == line.line_id)
            counted = current['lines'][line.line_id]
            if old['category'] == 'asset' and line.ordered_quantity != int(line.ordered_quantity):
                raise ValueError('单件资产的订单数量须为整数。')
            if line.ordered_quantity < Decimal(counted['net']) + Decimal(counted['waived']):
                raise Conflict('新总量不能低于净实收与此前已取消数量；旧事实不能被改写。')
        before = terms(p)
        if proposed == {key: before[key] for key in ('due', 'lines')}:
            raise Conflict('数量、后续单价和交期没有变化，无需建立重复变更。')
        value = {'id': str(uuid4()), 'reference': body.reference, 'status': 'proposed',
                 'price_scope': body.price_scope, 'before_terms': before,
                 'before_progress': progress(p), 'base_fingerprint': digest(snapshot(p)),
                 'proposed_terms': proposed, 'anticipated_net_value': self.proposed_total(p, proposed),
                 'proposal': self.fact(body, actor, evidence), 'approval': None, 'result': None}
        p.setdefault('order_changes', []).append(value)
        applied(p)  # Enforce the bounded ledger before the transaction can commit.

    def approve(self, ref, d, body, actor, evidence, db):
        p, change = self.chosen(ref, d, body, db, 'proposed')
        if change['anticipated_net_value'] != self.proposed_total(p, change['proposed_terms']):
            raise Conflict('变更预计金额与逐批事实不一致，请重新核对。')
        if Decimal(change['anticipated_net_value']) > Decimal(p['budget']) and len(body.budget_exception.strip()) < 2:
            raise Conflict('变更后的预计净验收金额超过预算，请记录本人追加核准依据。')
        change['approval'] = {**self.fact(body, actor, evidence), 'reference': body.approval_reference,
                              'budget_exception': body.budget_exception,
                              'proposal_fingerprint': change_fingerprint(change)}
        change['status'] = 'approved'

    def record(self, ref, d, body, actor, evidence, db):
        p, change = self.chosen(ref, d, body, db, 'approved')
        self.purchases.files.check(ref, change['approval']['evidence_ids'], db)
        if change['approval'].get('proposal_fingerprint') != change_fingerprint(change):
            raise Conflict('本人核准后的变更内容已改变，请撤回后重新核对。')
        if change['proposed_terms']['due'] < body.occurred_on.isoformat():
            raise ValueError('新交期已早于实际登记日期，请撤回后重新确认。')
        prepared = {self.purchases.files.read(ref, value, db)[0]['sha256']
                    for value in change['proposal']['evidence_ids'] + change['approval']['evidence_ids']}
        prepared.update(self.purchases.files.read(ref, value, db)[0]['sha256']
            for previous in applied(p) for value in previous['result']['evidence_ids'])
        results = [self.purchases.files.read(ref, value, db)[0]['sha256'] for value in evidence]
        if any(value in prepared for value in results):
            raise Conflict('准备、核准或既往结果的相同字节不能作为本轮独立供应商结果。')
        change['result'] = {**self.fact(body, actor, evidence), 'reference': body.supplier_reference,
                            'supplier_confirmed': True, 'approved_fingerprint': digest(change['approval'])}
        change['status'] = 'recorded'
        terms(p)
        d['due'] = change['proposed_terms']['due']
        d['amount'] = change['anticipated_net_value']

    def withdraw(self, ref, d, body, actor, evidence, db):
        p = self.open(ref, d, db)
        change = next((v for v in p.get('order_changes', []) if v['id'] == str(body.change_id)), None)
        if not change or change['status'] not in {'proposed', 'approved'}:
            raise Conflict('只有尚未实际生效的变更可以撤回；已生效结果须另建变更保留历史。')
        change.update(status='withdrawn', withdrawal=self.fact(body, actor, evidence))
