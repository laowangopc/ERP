"""Source-bound inventory purchase advances and invoice clearing.

Cash is registered only after peer approval and by a different cashier;
clearing is a non-bank AP/advance movement. Refunds distinguish unused cash
from previously cleared invoice slices, retaining the original advance/apply.
"""
from collections import defaultdict
from copy import deepcopy
from uuid import uuid4

from core.store import Conflict,Missing
from .repository import fields,text,unique_lines,identifier,PREFIX,DIMENSIONS
from .upstream_rules import ZERO,decimal,money
from .payables import invoice_key

PURCHASE_ADVANCE_DOCUMENTS={'purchase_advance','purchase_advance_apply'}


class PurchaseAdvances:
    def _require_advance_journal_shape(self,row,*,application=False):
        """Require posted purchase advance vouchers to match the saved source."""
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账采购预付或核销引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账采购预付或核销的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账采购预付或核销的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list) or not entries:
            raise Conflict('已记账采购预付或核销的总账凭证明细不可读，请保留原记录并核对。')
        account_rows={x['data'].get('code'):x['data'] for x in self.rows('account')
                      if isinstance(x,dict) and isinstance(x.get('data'),dict)}
        expected_codes=self.settings()['data'].get('accounts') or {}
        try:
            total=decimal(data.get('total'),positive=True)
            debit_total=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit_total=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账采购预付或核销的总账金额不可读，请保留原记录并核对。') from None
        if debit_total!=credit_total:
            raise Conflict('已记账采购预付或核销的总账凭证借贷不平，请保留原记录并核对。')
        if application:
            expected={'advance':(ZERO,total),'payable':(total,ZERO)}
        elif data.get('direction')=='pay':
            expected={'advance':(total,ZERO),'bank':(ZERO,total)}
        elif data.get('direction')=='refund':
            try:
                applied=sum((decimal(part.get('amount'),positive=True) for part in data.get('applications') or []),ZERO)
                unused=decimal(data.get('unused_refund'),signed=True)
            except (Conflict,TypeError,KeyError,ValueError):
                raise Conflict('已记账采购预付退回的未用款或核销退款金额不可读，请保留原记录并核对。') from None
            if unused<ZERO or unused+applied!=total:
                raise Conflict('已记账采购预付退回的未用款、核销退款与退款总额不一致，请保留原记录并核对。')
            expected={'advance':(ZERO,unused),'bank':(total,ZERO)}
            if applied:
                expected['payable']=(ZERO,applied)
        else:
            raise Conflict('已记账采购预付或核销方向无法确认，请保留原记录并核对。')
        for purpose in expected:
            code=expected_codes.get(purpose)
            account=account_rows.get(code)
            if not code or not isinstance(account,dict) or account.get('status')!='active' or account.get('purpose')!=purpose:
                raise Conflict('账套缺少采购预付或核销所需的精确控制科目，请保留原记录并核对。')
        actual={purpose:[ZERO,ZERO] for purpose in expected};bank_accounts=set()
        try:
            for entry in entries:
                debit=decimal(entry.get('debit','0'));credit=decimal(entry.get('credit','0'))
                if not debit and not credit:
                    continue
                account=account_rows.get(entry.get('account'));purpose=account.get('purpose') if isinstance(account,dict) else None
                if purpose not in expected or entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账采购预付或核销的总账科目结构与原单不一致，请保留原记录并核对。')
                actual[purpose][0]+=debit;actual[purpose][1]+=credit
                if purpose=='bank':bank_accounts.add(entry.get('account'))
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账采购预付或核销的总账科目结构不可读，请保留原记录并核对。') from None
        if not application:
            bank_account=data.get('bank_account')
            if (account_rows.get(bank_account) or {}).get('purpose')!='bank' or bank_accounts!={bank_account}:
                raise Conflict('已记账采购预付实际银行科目与原单指定科目不一致，请保留原记录并核对。')
        elif bank_accounts:
            raise Conflict('已记账采购预付核销不应包含银行科目，请保留原记录并核对。')
        for purpose,(debit_expected,credit_expected) in expected.items():
            if tuple(actual[purpose])!=(debit_expected,credit_expected):
                raise Conflict('已记账采购预付或核销的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_advance_shape(self,row,*,application=False):
        """Reject incomplete historical funding snapshots without inventing links."""
        data=row.get('data') or {}
        expected=PREFIX+'purchase_advance_apply' if application else PREFIX+'purchase_advance'
        if not isinstance(data,dict) or row.get('kind')!=expected:
            raise Conflict('历史采购预付款记录类型或内容无法确认，不能重新提交或登记，请先核对原记录。')
        if data.get('status') not in {'draft','returned','pending','approved','posted','cancelled'}:
            raise Conflict('历史采购预付款记录状态无法确认，不能继续办理。')
        if application:
            required=('advance_id','advance_version','bill_id','bill_version','order_id','posting_date','total','references','slices')
            if any(data.get(key) is None for key in required) or type(data.get('advance_version')) is not int or type(data.get('bill_version')) is not int:
                raise Conflict('历史采购预付款核销缺少原预付、应付或版本快照，不能重新提交或登记，请先核对原记录。')
            supplier=((data.get('references') or {}).get('supplier') or {})
            if not isinstance(supplier,dict) or not supplier.get('id') or data.get('supplier_id')!=supplier['id']:
                raise Conflict('历史采购预付款核销缺少供应商归属快照，不能继续办理。')
            if not isinstance(data.get('slices'),list) or not data['slices']:
                raise Conflict('历史采购预付款核销缺少应付明细切片，不能重新提交或登记，请先核对原记录。')
            total=ZERO;seen=set()
            for line in data['slices']:
                if not isinstance(line,dict) or not isinstance(line.get('bill_line_id'),str) or line['bill_line_id'] in seen or not isinstance(line.get('references'),dict):
                    raise Conflict('历史采购预付款核销明细来源或归属不完整，不能继续办理。')
                seen.add(line['bill_line_id']);total+=decimal(line.get('amount'),positive=True)
            if total!=decimal(data['total'],positive=True):
                raise Conflict('历史采购预付款核销合计与应付明细切片不一致，不能继续办理。')
            if data['status']=='posted' and (not isinstance(data.get('approval'),dict) or not data['approval'].get('username') or not data.get('journal_id')):
                raise Conflict('历史采购预付款核销缺少独立审批或原凭证，不能冲销。')
            if data['status']=='posted':
                self._require_advance_journal_shape(row,application=True)
            return data
        required=('order_id','direction','posting_date','bank_account','total','references','applications','order_version','order_basis','title','business_participants','unused_refund')
        if any(data.get(key) is None for key in required):
            raise Conflict('历史采购预付款记录缺少资金、订单或归属快照，不能重新提交或登记，请先核对原记录。')
        if data.get('direction') not in {'pay','refund'} or not isinstance(data.get('business_participants'),list) or not isinstance(data.get('applications'),list):
            raise Conflict('历史采购预付款记录方向、参与人或核销退款数组无法确认，不能继续办理。')
        if type(data.get('order_version')) is not int or data['order_version']<1 or not isinstance(data.get('order_basis'),str):
            raise Conflict('历史采购预付款缺少原订单版本或来源指纹，不能继续办理。')
        if data['direction']=='refund' and (not data.get('advance_id') or type(data.get('advance_version')) is not int):
            raise Conflict('历史采购预付款退回缺少原预付版本，不能继续办理。')
        if data['direction']=='pay' and (data.get('advance_id') or data.get('applications')):
            raise Conflict('普通采购预付款不应携带退款原单或核销退款分配，请保留原记录并核对。')
        if decimal(data.get('total'),positive=True)<decimal(data.get('unused_refund'),signed=True):
            raise Conflict('历史采购预付款未用退回金额超过原资金总额，不能继续办理。')
        for part in data['applications']:
            if not isinstance(part,dict) or not isinstance(part.get('application_id'),str) or not isinstance(part.get('bill_id'),str) or not isinstance(part.get('slices'),list) or not part['slices']:
                raise Conflict('历史采购预付款退款缺少原核销或应付明细切片，不能继续办理。')
        supplier=((data.get('references') or {}).get('supplier') or {})
        if not isinstance(supplier,dict) or not supplier.get('id'):
            raise Conflict('历史采购预付款记录缺少供应商归属快照，不能重新提交或登记，请先核对原记录。')
        if data.get('supplier_id')!=supplier['id']:
            raise Conflict('历史采购预付款供应商编号与归属快照不一致，不能继续办理。')
        if data['status']=='approved' and (not isinstance(data.get('approval'),dict) or not data['approval'].get('username')):
            raise Conflict('历史采购预付款缺少独立审批，不能登记实际资金。')
        if data['status']=='posted' and (not data.get('bank_reference') or not data.get('journal_id')):
            raise Conflict('历史采购预付款缺少银行凭据或原凭证，不能冲销。')
        if data['status']=='posted':
            self._require_advance_journal_shape(row)
        return data

    def purchase_no_pending_void(self,object_id):
        if any(r['data']['target_id']==object_id for r in self.rows('void_request',status='pending')):
            raise Conflict('原记录已有待审批冲销，请先处理原更正，再办理新的资金事项。')

    def purchase_bill_order(self,line):return self.get(line['receipt_id'],'receipt')['data']['order_id']

    def purchase_bill_reservations(self,bill_id,direction,*,exclude=None):
        used=defaultdict(lambda:ZERO)
        for key,value in self.settlement_reserved(bill_id,'reduce_due' if direction=='pay' else 'waive_refund',exclude=exclude).items():used[key]+=value
        for row in self.rows('payment'):
            d=row['data']
            if row['id']==exclude or d['status'] not in {'pending','approved'} or d['direction']!=direction:continue
            for part in d.get('allocations') or []:
                if part['bill_id']==bill_id:
                    for line in part.get('slices') or []:used[line['bill_line_id']]+=decimal(line['amount'])
        if direction=='pay':
            for row in self.rows('purchase_advance_apply',status='pending'):
                if row['id']!=exclude and row['data'].get('bill_id')==bill_id:
                    for line in row['data'].get('slices') or []:used[line['bill_line_id']]+=decimal(line['amount'])
        else:
            for row in self.rows('purchase_advance'):
                d=row['data']
                if row['id']==exclude or d['status'] not in {'pending','approved'} or d['direction']!='refund':continue
                for part in d.get('applications') or []:
                    if part.get('bill_id')==bill_id:
                        for line in part.get('slices') or []:used[line['bill_line_id']]+=decimal(line['amount'])
        return used

    def purchase_paid_effects(self,row):
        d=row['data'];kind=row['kind'].removeprefix(PREFIX);effects=[]
        if kind=='payment':
            for a in d.get('allocations') or []:
                effects.extend((a['bill_id'],p['bill_line_id'],decimal(p['amount'])*(1 if d['direction']=='pay' else -1)) for p in a.get('slices') or [])
        elif kind=='purchase_advance_apply':effects=[(d['bill_id'],p['bill_line_id'],decimal(p['amount'])) for p in d.get('slices') or []]
        elif kind=='purchase_advance' and d['direction']=='refund':
            for a in d.get('applications') or []:effects.extend((a['bill_id'],p['bill_line_id'],-decimal(p['amount'])) for p in a.get('slices') or [])
        return effects

    def purchase_bill_timeline(self,bill,*,extra):
        events=defaultdict(lambda:defaultdict(lambda:ZERO))
        for kind in ('payment','purchase_advance','purchase_advance_apply'):
            for row in self.rows(kind):
                d=row['data']
                if not d.get('journal_id'):continue
                for bill_id,line_id,amount in self.purchase_paid_effects(row):
                    if bill_id!=bill['id']:continue
                    events[d['posting_date']][line_id]+=amount
                    if d['status']=='cancelled' and d.get('void_request_id'):
                        events[self.get(d['void_request_id'],'void_request')['data']['posting_date']][line_id]-=amount
        for bill_id,line_id,amount in extra[1]:
            if bill_id==bill['id']:events[extra[0]][line_id]+=amount
        paid=defaultdict(lambda:ZERO);limits={x['id']:decimal(x['net'])+decimal(x['tax']) for x in bill['data'].get('lines') or []}
        for _,deltas in sorted(events.items()):
            for key,amount in deltas.items():
                if key not in limits:raise Conflict('原发票明细缺失，请保留资料并核对。')
                paid[key]+=amount
                if paid[key]<0 or paid[key]>limits[key]:raise Conflict('该日期会使原发票明细结算超出核准金额，请核对付款、预付核销、退款和冲销顺序。')

    def purchase_bill_reversal_date(self,bill_id,when):
        for kind in ('payment','purchase_advance','purchase_advance_apply'):
            for row in self.rows(kind):
                d=row['data']
                if d.get('journal_id') and d.get('void_request_id') and any(x[0]==bill_id for x in self.purchase_paid_effects(row)):
                    self.chronology(when,self.get(d['void_request_id'],'void_request')['data']['posting_date'])
        for returned in self.rows('return',status='cancelled'):
            d=returned['data']
            if d.get('void_request_id') and any(x.get('bill_id')==bill_id for x in d.get('lines') or []):
                self.chronology(when,self.get(d['void_request_id'],'void_request')['data']['posting_date'])

    def purchase_advance_children(self,source,*,exclude=None,reserve=False,as_of=None):
        selected=lambda r:self.active_at(r,as_of) if as_of else r['data']['status'] in ({'pending','approved','posted'} if reserve else {'posted'})
        result=[]
        for kind in PURCHASE_ADVANCE_DOCUMENTS:
            for row in self.rows(kind):
                if row['id']==exclude or row['data'].get('advance_id')!=source['id'] or not selected(row):continue
                try:self._require_advance_shape(row,application=kind=='purchase_advance_apply')
                except Conflict:
                    if reserve:raise
                    continue
                result.append(row)
        return result

    def purchase_advance_position(self,source,*,exclude=None,reserve=False,as_of=None):
        unused=decimal(source['data']['total']);applied=refunded_unused=refunded_applied=ZERO;applications=defaultdict(lambda:ZERO)
        for row in self.purchase_advance_children(source,exclude=exclude,reserve=reserve,as_of=as_of):
            d=row['data']
            if row['kind']==PREFIX+'purchase_advance_apply':
                amount=decimal(d['total']);unused-=amount;applied+=amount;applications[row['id']]+=amount
            else:
                amount=decimal(d['unused_refund']);unused-=amount;refunded_unused+=amount
                for part in d.get('applications') or []:
                    amount=decimal(part['amount']);refunded_applied+=amount;applications[part['application_id']]-=amount
        if unused<0 or any(x<0 for x in applications.values()):raise Conflict('原预付款的核销和退款余额不一致，请先核对原记录。')
        return {'unused':money(unused),'applied':money(applied),'refunded_unused':money(refunded_unused),
            'refunded_applied':money(refunded_applied),'applications':{key:money(value) for key,value in applications.items()}}

    def purchase_advance_timeline(self,source,*,extra):
        self._require_advance_shape(source)
        events=defaultdict(lambda:defaultdict(lambda:ZERO));events[source['data']['posting_date']]['unused']+=decimal(source['data']['total'])
        def add(when,values,kind,sign):
            if kind=='purchase_advance_apply':events[when]['unused']-=sign*decimal(values['total']);events[when][values['id']]+=sign*decimal(values['total'])
            else:
                events[when]['unused']-=sign*decimal(values['unused_refund'])
                for part in values.get('applications') or []:events[when][part['application_id']]-=sign*decimal(part['amount'])
        for kind in PURCHASE_ADVANCE_DOCUMENTS:
            for row in self.rows(kind):
                d=row['data']
                if d.get('advance_id')!=source['id'] or not d.get('journal_id'):continue
                self._require_advance_shape(row,application=kind=='purchase_advance_apply')
                add(d['posting_date'],{**d,'id':row['id']},kind,1)
                if d['status']=='cancelled' and d.get('void_request_id'):
                    add(self.get(d['void_request_id'],'void_request')['data']['posting_date'],{**d,'id':row['id']},kind,-1)
        add(*extra);balances=defaultdict(lambda:ZERO)
        for _,deltas in sorted(events.items()):
            for key,value in deltas.items():balances[key]+=value
            if any(x<0 for x in balances.values()):raise Conflict('本次日期会提前用尽原预付款或已核销款项，请核对核销、退款及冲销的先后日期。')

    def purchase_order_cash_used(self,order_id,*,exclude=None):
        total=ZERO
        for row in self.rows('purchase_advance'):
            d=row['data']
            if row['id']==exclude or d['order_id']!=order_id:continue
            if d['direction']=='pay' and d['status'] in {'pending','approved','posted'}:total+=decimal(d['total'])
            if d['direction']=='refund' and d['status']=='posted':total-=decimal(d['total'])
        for row in self.rows('payment'):
            d=row['data']
            if row['id']==exclude or d['status'] not in ({'pending','approved','posted'} if d['direction']=='pay' else {'posted'}):continue
            for part in d.get('allocations') or []:
                bill=self.get(part['bill_id'],'bill');lines={x['id']:x for x in bill['data'].get('lines') or []}
                for line in part.get('slices') or []:
                    if self.purchase_bill_order(lines[line['bill_line_id']])==order_id:
                        total+=decimal(line['amount'])*(1 if d['direction']=='pay' else -1)
        return total

    def purchase_order_cash_cap(self,order_id):
        order=self.get(order_id,'order');month=order['data']['order_date'][:7]
        cache=getattr(self,'_purchase_cash_caps',{})
        if month not in cache:
            values=defaultdict(lambda:ZERO)
            for source in self.budget_sources('purchase',month,include_changes=False,bill_statuses={'posted'}):
                values[source['source_id']]+=decimal(source['amount'])
            cache[month]=values;self._purchase_cash_caps=cache
        actual=ZERO
        for bill in self.rows('bill',status='posted'):
            for line in bill['data'].get('lines') or []:
                if self.purchase_bill_order(line)!=order_id:continue
                credit=bill['data'].get('credited_lines',{}).get(line['id'],{})
                actual+=decimal(line['net'])+decimal(line['tax'])-decimal(credit.get('net','0'))-decimal(credit.get('tax','0'))
        return max(cache[month][order_id],actual,ZERO)

    def assert_no_pending_purchase_funds(self,order_id):
        if any(r['data']['order_id']==order_id and r['data']['direction']=='pay' and r['data']['status'] in {'pending','approved'} for r in self.rows('purchase_advance')):
            raise Conflict('本订单仍有待审批或待登记的预付款，请先处理资金申请，再变更或关闭订单。')

    def purchase_refunded_slice(self,application_id,line_id,*,exclude=None):
        return sum((decimal(line['amount']) for row in self.rows('purchase_advance')
            if row['id']!=exclude and row['data']['direction']=='refund' and row['data']['status'] in {'pending','approved','posted'}
            for part in row['data'].get('applications') or [] if part.get('application_id')==application_id
            for line in part.get('slices') or [] if line.get('bill_line_id')==line_id),ZERO)

    def purchase_refund_allocations(self,raw,source,when,*,exclude=None):
        parts=[];seen=set();local=defaultdict(lambda:ZERO)
        position=self.purchase_advance_position(source,exclude=exclude,reserve=True)
        for part in unique_lines(raw,minimum=0):
            v=fields(part,('id','application_id','amount'),('id','application_id','amount'));application=self.get(v['application_id'],'purchase_advance_apply');d=application['data']
            if application['id'] in seen or d['status']!='posted' or d['advance_id']!=source['id']:raise Conflict('请选择这笔原预付款不重复的已核销记录。')
            seen.add(application['id']);self.chronology(when,d['posting_date']);amount=decimal(v['amount'],positive=True)
            if amount>decimal(position['applications'].get(application['id'],'0')):raise Conflict('退回已核销款超过原核销尚未退回金额，请核对原退款。')
            bill=self.get(d['bill_id'],'bill');self.chronology(when,bill['data'].get('last_credit_date',bill['data']['posting_date']))
            if bill['data']['status']!='posted':raise Conflict('原发票已更正，请先核对原核销及抵减。')
            reserved=self.purchase_bill_reservations(bill['id'],'refund',exclude=exclude);lines={x['id']:x for x in bill['data'].get('lines') or []};remaining=amount;slices=[]
            reserved_total=sum(reserved.values(),ZERO)+sum((value for (bill_id,_),value in local.items() if bill_id==bill['id']),ZERO)
            if amount+reserved_total>decimal(self.bill_position(bill)['refund_due']):raise Conflict('本次退款超过原发票整体待收退款余额，请核对同票其他明细和待办。')
            for old in d.get('slices') or []:
                line=lines[old['bill_line_id']];credit=bill['data'].get('credited_lines',{}).get(line['id'],{})
                due=decimal(bill['data']['paid_lines'].get(line['id'],'0'))+decimal(credit.get('net','0'))+decimal(credit.get('tax','0'))-decimal(line['net'])-decimal(line['tax'])
                available=max(due-reserved[line['id']]-local[(bill['id'],line['id'])],ZERO)
                own=decimal(old['amount'])-self.purchase_refunded_slice(application['id'],line['id'],exclude=exclude)
                take=min(remaining,available,max(own,ZERO))
                if take:
                    slices.append({'bill_line_id':line['id'],'amount':money(take),'references':deepcopy(old.get('references') or {})})
                    remaining-=take;local[(bill['id'],line['id'])]+=take
            if remaining:raise Conflict('原核销明细尚无足额退货或抵减形成的待收退款，请核对发票抵扣和其他退款。')
            parts.append({'id':v['id'],'application_id':application['id'],'application_code':d['code'],'bill_id':bill['id'],'bill_code':bill['data']['code'],'amount':money(amount),'slices':slices})
        return parts

    def purchase_advance_values(self,body,*,exclude=None):
        v=fields(body,('order_id','source_version','direction','posting_date','bank_account','amount','advance_id','advance_version','applications','correction_of'),
            ('order_id','source_version','direction','posting_date','bank_account','amount'))
        order=self.get(v['order_id'],'order');d=order['data'];direction=v['direction']
        if not isinstance(direction,str) or direction not in {'pay','refund'}:raise Conflict('请选择采购预付或原预付款退回。')
        if type(v['source_version']) is not int or v['source_version']!=order['version']:raise Conflict('原订单已更新，请重新读取并核对资金申请。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,d['order_date']);self.account(v['bank_account'],purpose='bank');amount=decimal(v['amount'],positive=True)
        source=None;parts=[];unused=ZERO
        if direction=='pay':
            correcting=None
            if v.get('correction_of'):
                correcting=self.get(v['correction_of'],'purchase_advance')
                if correcting['data']['status']!='cancelled' or correcting['data']['direction']!='pay' or correcting['data']['order_id']!=order['id'] or not correcting['data'].get('bank_reference'):
                    raise Conflict('请关联本订单已冲销的原预付款登记。')
            if d['status']!='approved' and not (d['status']=='closed' and correcting):raise Conflict('请从已批准且仍执行的订单申请预付；已关闭订单仅办理原登记更正。')
            self.purchase_no_pending_void(order['id'])
            self.assert_no_pending_order_change(order['id'])
            order_references=d.get('references') or {}
            if not correcting:self.references({k:x['id'] if x else None for k,x in order_references.items()},supplier_required=True)
            if d.get('last_change_on'):self.chronology(when,d['last_change_on'])
            if v.get('advance_id') or v.get('applications',[])!=[]:raise Conflict('普通采购预付款不需要退款原单或核销退款分配。')
            if amount+self.purchase_order_cash_used(order['id'],exclude=exclude)>decimal(d['totals']['total']):raise Conflict('累计已登记和待办理资金超过原订单核准金额，请先核对原付款、退款或订单变更。')
            refs=deepcopy(order_references);participants=set(d.get('business_participants',[]))|set(d.get('fact_editors',[]))|{d['business_owner']}
        else:
            source=self.get(v.get('advance_id'),'purchase_advance');sd=source['data']
            self.purchase_no_pending_void(source['id'])
            if sd['direction']!='pay' or sd['status']!='posted' or sd['order_id']!=order['id']:raise Conflict('请选择本订单已经登记的原预付款。')
            if v.get('advance_version') is not None and (type(v['advance_version']) is not int or v['advance_version']!=source['version']):raise Conflict('原预付款已更新，请重新读取并核对退款依据。')
            self.chronology(when,sd['posting_date']);refs=deepcopy(sd.get('references') or {});participants=set(sd.get('business_participants',[]))
            parts=self.purchase_refund_allocations(v.get('applications',[]),source,when,exclude=exclude)
            unused=amount-sum((decimal(x['amount']) for x in parts),ZERO)
            if unused<0 or unused>decimal(self.purchase_advance_position(source,exclude=exclude,reserve=True)['unused']):raise Conflict('本次退款超出原未用预付款与选定核销款的可退金额，请核对原资金。')
        result={'order_id':order['id'],'order_code':d['code'],'order_version':order['version'],'order_basis':self.purchase_terms_basis(order),
            'title':d['title'],'posting_date':when,'bank_account':v['bank_account'],'direction':direction,'total':money(amount),
            'advance_id':source['id'] if source else None,'advance_code':source['data']['code'] if source else None,
            'advance_version':source['version'] if source else None,
            'applications':parts,'unused_refund':money(unused),'references':refs,'supplier_id':refs['supplier']['id'],
            'correction_of':identifier(v['correction_of']) if v.get('correction_of') else None,'business_participants':sorted(participants)}
        if source:self.purchase_advance_timeline(source,extra=(when,result,'purchase_advance',1))
        temp={'kind':PREFIX+'purchase_advance','data':result}
        for bill_id in {x['bill_id'] for x in parts}:self.purchase_bill_timeline(self.get(bill_id,'bill'),extra=(when,self.purchase_paid_effects(temp)))
        self.settlement_guard_event(temp)
        return result

    def create_purchase_advance(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('purchase_advance',{**self.purchase_advance_values(body),'status':'draft','reason':reason})

    def validate_purchase_advance(self,row):
        d=self._require_advance_shape(row)
        try:
            order=self.get(d.get('order_id'),'order')
        except (Conflict,Missing,TypeError,ValueError):
            raise Conflict('历史采购预付款记录缺少可读取的原订单，不能重新提交或登记，请先核对原记录。') from None
        raw={k:deepcopy(d.get(k)) for k in ('order_id','direction','posting_date','bank_account','advance_id','advance_version','correction_of')}
        raw.update(source_version=order['version'],amount=d['total'],
            applications=[{k:x[k] for k in ('id','application_id','amount')} for x in d.get('applications') or []])
        actual=self.purchase_advance_values(raw,exclude=row['id'])
        # A receiving/cash progress revision is observed again. Commercial
        # changes still invalidate the approval through the retained basis.
        if any(actual[k]!=d.get(k) for k in actual if k!='order_version'):raise Conflict('原订单、核销或退款依据已改变，请重新保存资金草稿后提交。')
        self.sale_evidence(row)

    def approve_purchase_advance(self,row,reason):
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交预付款或退回申请。')
        self.validate_purchase_advance(row)
        return self.save(row,{**row['data'],'status':'approved','approval':self.identity(),'approval_reason':reason},'approve',reason)

    def purchase_update_paid(self,bill,slices,sign,reason):
        data=deepcopy(bill['data'])
        for part in slices:
            old=decimal(data['paid_lines'].get(part['bill_line_id'],'0'));value=old+sign*decimal(part['amount'])
            if value<0:raise Conflict('本次更正会超过原明细已结算金额，请先处理后续退款。')
            data['paid_lines'][part['bill_line_id']]=money(value)
        data['paid_total']=money(decimal(data['paid_total'])+sign*sum((decimal(x['amount']) for x in slices),ZERO));self.bill_position({'data':data})
        return self.save(bill,data,'advance_settlement' if sign>0 else 'advance_refund_or_reverse',reason)

    def register_purchase_advance(self,row,body,reason):
        self.require('ADMIN','OPERATOR');d=row['data']
        if d['status']!='approved':raise Conflict('请先由其他审批人批准本次采购资金申请。')
        if d['approval']['username']==self.username:raise Conflict('审批人不能同时登记本次资金结果，请交由其他财务人员。')
        v=fields(body,('bank_reference',),('bank_reference',));reference=text(v['bank_reference'],'原银行流水或资金结果凭据',maximum=120)
        self.validate_purchase_advance(row);self.check_cash_reference(reference,d['bank_account'],d['posting_date'],'purchase_advance',exclude=row['id'])
        self.cash_registration_correction('purchase_advance',reference,d['bank_account'],d['posting_date'],d['correction_of'],exclude=row['id'])
        pay=d['direction']=='pay';entries=[]
        if pay:entries.append(self.entry('advance',d['total'],summary='库存采购预付款',dimensions=d['references']))
        else:
            entries.append(self.entry('advance',d['unused_refund'],debit=False,summary='退回原未用预付款',dimensions=d['references']))
            for part in d.get('applications') or []:
                for line in part['slices']:entries.append(self.entry('payable',line['amount'],debit=False,summary='退回原预付已核销款',dimensions=line['references']))
                self.purchase_update_paid(self.get(part['bill_id'],'bill'),part['slices'],-1,reason)
        entries.append({'id':str(uuid4()),'account':d['bank_account'],'summary':'采购预付实际资金登记' if pay else '原预付款实际退款登记',
            'debit':'0.00' if pay else d['total'],'credit':d['total'] if pay else '0.00','dimensions':deepcopy(d['references'])})
        source={**row,'data':{**d,'bank_reference':reference,'bank_reference_key':invoice_key(reference)}}
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id'],'registered_by':self.identity()},'register',reason)

    def purchase_advance_apply_values(self,body,*,exclude=None):
        v=fields(body,('advance_id','advance_version','bill_id','bill_version','posting_date','amount'),('advance_id','advance_version','bill_id','bill_version','posting_date','amount'))
        source=self.get(v['advance_id'],'purchase_advance');d=source['data'];bill=self.get(v['bill_id'],'bill');b=bill['data']
        self.purchase_no_pending_void(source['id']);self.purchase_no_pending_void(bill['id'])
        if source['version']!=v['advance_version'] or type(v['advance_version']) is not int or b['status']!='posted' or not self.bill_version_matches(bill,v['bill_version']) or type(v['bill_version']) is not int:raise Conflict('原预付款或发票已更新，请重新读取后保存核销草稿。')
        bill_supplier=((b.get('references') or {}).get('supplier') or {}).get('id')
        if d['status']!='posted' or d['direction']!='pay' or bill_supplier!=d.get('supplier_id'):raise Conflict('请选择同一供应商已登记的预付款与已入账发票。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,d['posting_date']);self.chronology(when,b['posting_date']);amount=decimal(v['amount'],positive=True)
        if amount>decimal(self.purchase_advance_position(source,exclude=exclude,reserve=True)['unused']):raise Conflict('本次核销超过原预付款尚未使用的余额，请核对退款及待审批核销。')
        occupied=sum(self.purchase_bill_reservations(bill['id'],'pay',exclude=exclude).values(),ZERO)
        if amount+occupied>decimal(self.bill_position(bill)['outstanding']):raise Conflict('本次核销超过原发票整体未结余额，请核对同票抵减和待办理付款。')
        slices=self.payment_slices(bill,money(amount),'pay',exclude=exclude,order_id=d['order_id'])
        result={'advance_id':source['id'],'advance_version':source['version'],'advance_code':d['code'],'order_id':d['order_id'],'order_code':d['order_code'],
            'bill_id':bill['id'],'bill_version':bill['version'],'bill_code':b['code'],'posting_date':when,'total':money(amount),'slices':slices,
            'title':d['title'],'supplier_id':d['supplier_id'],'references':deepcopy(d.get('references') or {}),
            'business_participants':sorted(set(d['business_participants'])|set(b.get('business_participants',[])))}
        self.purchase_advance_timeline(source,extra=(when,{**result,'id':exclude or 'new-application'},'purchase_advance_apply',1))
        self.purchase_bill_timeline(bill,extra=(when,self.purchase_paid_effects({'kind':PREFIX+'purchase_advance_apply','data':result})))
        self.settlement_guard_event({'kind':PREFIX+'purchase_advance_apply','data':result})
        return result

    def create_purchase_advance_apply(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new('purchase_advance_apply',{**self.purchase_advance_apply_values(body),'status':'draft','reason':reason})

    def validate_purchase_advance_apply(self,row):
        d=self._require_advance_shape(row,application=True)
        required=('advance_id','advance_version','bill_id','bill_version')
        if any(d.get(key) is None for key in required):
            raise Conflict('历史采购预付款核销缺少原预付或应付版本，不能重新提交或登记，请先核对原记录。')
        raw={k:d[k] for k in ('advance_id','advance_version','bill_id','bill_version','posting_date')};raw['amount']=d['total']
        actual=self.purchase_advance_apply_values(raw,exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):raise Conflict('原核销依据或分配余额已变化，请重新保存草稿。')
        self.sale_evidence(row)

    def approve_purchase_advance_apply(self,row,reason):
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交采购预付款核销审批。')
        self.validate_purchase_advance_apply(row);d=row['data'];entries=[self.entry('advance',d['total'],debit=False,summary='转出原采购预付款',dimensions=d['references'])]
        entries.extend(self.entry('payable',x['amount'],summary='原采购预付款核销应付',dimensions=x['references']) for x in d['slices'])
        self.purchase_update_paid(self.get(d['bill_id'],'bill'),d['slices'],1,reason)
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}};journal=self.post_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def reverse_purchase_advance(self,target,request,when,reason):
        d=target['data'];effects=self.purchase_paid_effects(target);opposite=[(bill_id,line_id,-amount) for bill_id,line_id,amount in effects]
        for bill_id in {x[0] for x in effects}:self.purchase_bill_timeline(self.get(bill_id,'bill'),extra=(when,opposite))
        if target['kind']==PREFIX+'purchase_advance_apply':
            source=self.get(d['advance_id'],'purchase_advance')
            if any(part.get('application_id')==target['id'] for row in self.purchase_advance_children(source,reserve=True) if row['kind']==PREFIX+'purchase_advance' for part in row['data'].get('applications') or []):raise Conflict('本核销已有原资金退款，请先处理退款记录，再更正核销。')
            self.purchase_advance_timeline(source,extra=(when,{**d,'id':target['id']},'purchase_advance_apply',-1))
            self.purchase_update_paid(self.get(d['bill_id'],'bill'),d['slices'],-1,reason)
        elif d['direction']=='refund':
            source=self.get(d['advance_id'],'purchase_advance');self.purchase_advance_timeline(source,extra=(when,d,'purchase_advance',-1))
            for part in d.get('applications') or []:self.purchase_update_paid(self.get(part['bill_id'],'bill'),part['slices'],1,reason)
        else:
            if self.purchase_advance_children(target,reserve=True):raise Conflict('原预付款仍有核销或退款，请先处理后续申请和凭证，再更正原资金。')
            # Source cancellation cannot precede a child's later cancellation.
            for kind in PURCHASE_ADVANCE_DOCUMENTS:
                for child in self.rows(kind,status='cancelled'):
                    if child['data'].get('advance_id')==target['id'] and child['data'].get('void_request_id'):
                        self.chronology(when,self.get(child['data']['void_request_id'],'void_request')['data']['posting_date'])

    def purchase_advances_at(self,as_of,filters=None):
        result=[];links_by_target=defaultdict(list)
        for link in self.rows('native_cash_link'):
            if link['data'].get('status') in {'pending','approved','posted'} and link['data'].get('target_document_id'):
                links_by_target[link['data']['target_document_id']].append(link)
        for row in self.rows('purchase_advance'):
            d=row['data']
            references=deepcopy(d.get('references') or {});supplier_reference=references.get('supplier') or {}
            if d.get('direction')!='pay' or not self.active_at(row,as_of) or filters and any((references.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            children=self.purchase_advance_children(row,as_of=as_of)
            refunds=[x for x in children if x['kind']==PREFIX+'purchase_advance' and x['data'].get('direction')=='refund']
            applications=[x for x in children if x['kind']==PREFIX+'purchase_advance_apply']
            native_links=[x for target in [row,*children] for x in links_by_target.get(target['id'],[])]
            journal_ids=sorted({x['data'].get('journal_id') for x in [row,*children,*native_links] if x['data'].get('journal_id')})
            journal_source_versions=[]
            for journal_id in journal_ids:
                try:version=self.get(journal_id,'journal')['data'].get('source_version')
                except (Conflict,Missing,TypeError,KeyError,ValueError):version=None
                journal_source_versions.append({'journal_id':journal_id,'version':version})
            result.append({'id':row['id'],'code':d.get('code',''),'order_id':d.get('order_id'),'order_code':d.get('order_code',''),'supplier':supplier_reference.get('name') or '未补充供应商采购档案',
                'posting_date':d.get('posting_date',''),'bank_reference':d.get('bank_reference',''),'total':d.get('total','0.00'),'version':row['version'],'references':references,
                'refund_codes':[x['data'].get('code','') for x in refunds],'application_codes':[x['data'].get('code','') for x in applications],
                'refund_total':money(sum((decimal(x['data'].get('total','0')) for x in refunds),ZERO)),
                'application_total':money(sum((decimal(x['data'].get('total','0')) for x in applications),ZERO)),
                'journal_ids':journal_ids,'journal_source_versions':journal_source_versions,
                'native_cash_link_codes':sorted({x['data'].get('code','') for x in native_links}),
                **self.purchase_advance_position(row,as_of=as_of)})
        return result

    def purchase_advance_basis(self,advance_id,*,q='',limit=100):
        self.require('ADMIN','OPERATOR','REVIEWER');source=self.get(advance_id,'purchase_advance');d=source['data']
        if d['direction']!='pay' or d['status']!='posted':raise Conflict('请选择已登记且尚未冲销的原采购预付款。')
        order=self.get(d['order_id'],'order');bills=[];query=q.strip().casefold()
        for bill in self.rows('bill',status='posted'):
            b=bill['data']
            supplier=(b.get('references') or {}).get('supplier') or {}
            if supplier.get('id')!=d['supplier_id'] or query and query not in (b.get('code','')+' '+b.get('invoice_number','')).casefold():continue
            reserved=self.purchase_bill_reservations(bill['id'],'pay');available=ZERO
            for line in b.get('lines') or []:
                if self.purchase_bill_order(line)!=d['order_id']:continue
                credit=(b.get('credited_lines') or {}).get(line['id'],{})
                available+=max(decimal(line['net'])+decimal(line['tax'])-decimal(credit.get('net','0'))-decimal(credit.get('tax','0'))-decimal((b.get('paid_lines') or {}).get(line['id'],'0'))-reserved[line['id']],ZERO)
            available=min(available,max(decimal(self.bill_position(bill)['outstanding'])-sum(reserved.values(),ZERO),ZERO))
            if available:bills.append({'id':bill['id'],'version':bill['version'],'code':b['code'],'invoice_number':b['invoice_number'],'available':money(available)})
        applications=[]
        for row in self.rows('purchase_advance_apply',status='posted'):
            a=row['data']
            if a['advance_id']!=source['id']:continue
            bill=self.get(a['bill_id'],'bill');b=bill['data'];reserved=self.purchase_bill_reservations(bill['id'],'refund');by_line={x['id']:x for x in b.get('lines') or []};available=ZERO
            for part in a.get('slices') or []:
                line=by_line[part['bill_line_id']];credit=(b.get('credited_lines') or {}).get(line['id'],{})
                due=decimal((b.get('paid_lines') or {}).get(line['id'],'0'))+decimal(credit.get('net','0'))+decimal(credit.get('tax','0'))-decimal(line['net'])-decimal(line['tax'])
                own=decimal(part['amount'])-self.purchase_refunded_slice(row['id'],line['id'])
                available+=max(min(due-reserved[line['id']],own),ZERO)
            available=min(available,max(decimal(self.bill_position(bill)['refund_due'])-sum(reserved.values(),ZERO),ZERO))
            applications.append({'id':row['id'],'code':a['code'],'bill_code':a['bill_code'],'total':a['total'],'refundable':money(available),'posting_date':a['posting_date']})
        return {'record':deepcopy(source),'order':{'id':order['id'],'version':order['version'],'code':order['data']['code'],'title':order['data']['title'],'status':order['data']['status']},
            'position':self.purchase_advance_position(source),'available_position':self.purchase_advance_position(source,reserve=True),
            'bills':bills[:limit],'more_bills':len(bills)>limit,'applications':applications}

    def purchase_advance_report_sheets(self,snapshot):
        from decimal import Decimal
        positions=[['原预付款','原订单','供应商','记账日期','原资金凭据','原预付金额','累计核销','已关联未用退款','已关联核销款退款','未用预付款','组织','供应商归属','项目','成本中心','总账凭证','凭证来源版本']]+[
            [x['code'],x['order_code'],x['supplier'],x['posting_date'],x['bank_reference'],*[Decimal(x[k]) for k in ('total','applied','refunded_unused','refunded_applied','unused')],
             *[((x.get('references') or {}).get(k) or {}).get('name','') for k in DIMENSIONS],
             '、'.join(x.get('journal_ids',[])) or '未记账',
             '、'.join(str(v.get('journal_id',''))+'：'+(str(v.get('version')) if v.get('version') is not None else '历史缺来源版本') for v in x.get('journal_source_versions',[])) or '—'] for x in snapshot.get('purchase_advances',[])]
        links=[['办理单','类型','原订单','原预付款','原核销单','原发票','核准办理金额','未用款退回','原资金凭据','记账日期','来源说明']]
        for row in snapshot.get('purchase_advance_records',[]):
            d=row['data'];kind=row['kind'].removeprefix(PREFIX)
            if kind=='purchase_advance_apply':links.append([d['code'],'预付核销',d['order_code'],d['advance_code'],'',d['bill_code'],Decimal(d['total']),'','','' if not d.get('posting_date') else d['posting_date'],'只转出原预付款并结算原发票，不再记银行或费用'])
            elif d['direction']=='pay':links.append([d['code'],'采购预付',d['order_code'],'','','',Decimal(d['total']),'',d.get('bank_reference',''),d['posting_date'],'核准后登记实际资金；冲销和原件保留'])
            else:
                links.append([d['code'],'原预付退回',d['order_code'],d['advance_code'],'','',Decimal(d['total']),Decimal(d['unused_refund']),d.get('bank_reference',''),d['posting_date'],'未用款退回与已核销款退款分别列示，不重复冲减费用'])
                links.extend([d['code'],'核销款退款明细',d['order_code'],d['advance_code'],p['application_code'],p['bill_code'],Decimal(p['amount']),'',d.get('bank_reference',''),d['posting_date'],'沿原核销和抵减明细退回'] for p in d.get('applications') or [])
        by_code={r['data']['code']:r['data'] for r in snapshot.get('purchase_advance_records',[])}
        links[0].insert(2,'当前状态')
        for line in links[1:]:
            data=by_code[line[0]]
            line.insert(2,{'draft':'草稿','returned':'已退回','pending':'待审批','approved':'待登记资金结果','posted':'已登记或核销','cancelled':'已取消或冲销'}.get(data['status'],'待核对'))
        return [('采购预付款余额',positions),('预付核销退款关联',links)]
