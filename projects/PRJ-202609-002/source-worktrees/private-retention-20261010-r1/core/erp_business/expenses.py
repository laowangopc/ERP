"""Approved native expense and cash allocation to immutable journal bridge.

This is first-party integration code. Native claims, duplicate decisions,
approved amounts, evidence and payment allocations remain authoritative.
"""
from copy import deepcopy
from collections import defaultdict
from uuid import uuid4
from hashlib import sha256

from core.erp_office_policy import owner
from core.store import Conflict,Missing,encoded
from .repository import fields, day, PREFIX,DIMENSIONS
from .upstream_rules import ZERO, decimal, money
from .expense_sources import ExpenseNative, basis


class Expenses(ExpenseNative):
    def _require_expense_accrual_journal_shape(self,row,data=None):
        """Require a posted expense accrual to match its source voucher shape."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账费用入账引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账费用入账的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账费用入账的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账费用入账的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            amount=decimal(data.get('total','0'),positive=True)
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账费用入账的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:
            raise Conflict('已记账费用入账的总账凭证借贷不平，请保留原记录并核对。')
        expected={'expense':(amount,ZERO),'expense_payable':(ZERO,amount)}
        expected_codes={purpose:self.settings()['data']['accounts'].get(purpose) for purpose in expected}
        actual={purpose:[ZERO,ZERO] for purpose in expected}
        try:
            for entry in entries:
                entry_debit=decimal(entry.get('debit','0'));entry_credit=decimal(entry.get('credit','0'))
                if not entry_debit and not entry_credit:continue
                purpose=accounts.get(entry.get('account'))
                if purpose not in expected or entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账费用入账的总账科目结构与业务登记不一致，请保留原记录并核对。')
                actual[purpose][0]+=entry_debit;actual[purpose][1]+=entry_credit
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账费用入账的总账科目结构不可读，请保留原记录并核对。') from None
        if tuple(actual['expense'])!=(amount,ZERO) or tuple(actual['expense_payable'])!=(ZERO,amount):
            raise Conflict('已记账费用入账的费用或报销应付款科目方向、金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_expense_settlement_journal_shape(self,row,data=None):
        """Require a posted expense payment/refund to match its bank voucher shape."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账报销资金引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账报销资金的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账报销资金的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账报销资金的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            amount=decimal(data.get('total','0'),positive=True)
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账报销资金的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:
            raise Conflict('已记账报销资金的总账凭证借贷不平，请保留原记录并核对。')
        direction=data.get('direction')
        if direction not in {'payment','refund'}:
            raise Conflict('已记账报销资金方向无法确认，请保留原记录并核对。')
        expected={'expense_payable':(amount,ZERO) if direction=='payment' else (ZERO,amount),
                  'bank':(ZERO,amount) if direction=='payment' else (amount,ZERO)}
        expected_codes={purpose:self.settings()['data']['accounts'].get(purpose) for purpose in ('expense_payable',)}
        bank_account=data.get('bank_account')
        if accounts.get(bank_account)!='bank':
            raise Conflict('已记账报销资金指定的银行科目用途不一致，请保留原记录并核对。')
        actual={purpose:[ZERO,ZERO] for purpose in expected};bank_accounts=set()
        try:
            for entry in entries:
                entry_debit=decimal(entry.get('debit','0'));entry_credit=decimal(entry.get('credit','0'))
                if not entry_debit and not entry_credit:continue
                purpose=accounts.get(entry.get('account'))
                if purpose not in expected:
                    raise Conflict('已记账报销资金的总账科目结构与业务登记不一致，请保留原记录并核对。')
                if purpose=='expense_payable' and entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账报销资金的应付款控制科目与原单不一致，请保留原记录并核对。')
                actual[purpose][0]+=entry_debit;actual[purpose][1]+=entry_credit
                if purpose=='bank':bank_accounts.add(entry.get('account'))
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账报销资金的总账科目结构不可读，请保留原记录并核对。') from None
        if bank_accounts!={bank_account}:
            raise Conflict('已记账报销资金的实际银行科目与原单指定科目不一致，请保留原记录并核对。')
        for purpose,(debit_expected,credit_expected) in expected.items():
            if tuple(actual[purpose])!=(debit_expected,credit_expected):
                raise Conflict('已记账报销资金的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_expense_document_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required={
            'expense_accrual':('code','status','native_claim_id','native_claim_version','native_basis','title','claimant','posting_date','lines','total','references','budget_commitment_id','business_participants'),
            'expense_settlement':('code','status','native_claim_id','native_allocation_id','native_allocation_version','native_cash_id','native_basis','accrual_id','direction','total','posting_date','references','business_participants'),
        }.get(actual,())
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(data.get(key) is None for key in required):
            raise Conflict('历史报销财务单缺少原申请、资金、金额、归属或版本快照，请保留原记录并核对。')
        if (data['status'] not in {'draft','returned','pending','posted','cancelled'}
                or actual=='expense_accrual' and not isinstance(data.get('lines'),list)
                or not isinstance(data['references'],dict) or not isinstance(data['business_participants'],list)):
            raise Conflict('历史报销财务单状态或明细结构无法确认，请保留原记录并核对。')
        if type(data['native_claim_version']) is not int or (actual=='expense_settlement' and type(data['native_allocation_version']) is not int):
            raise Conflict('历史报销财务单来源版本无法确认，请保留原记录并核对。')
        if data['status']=='posted' and (not data.get('journal_id') or not isinstance(data.get('approval'),dict)):
            raise Conflict('已记账报销财务单缺少审批或总账凭证，不能冲销或继续结算。')
        return data

    def expense_commitment(self,claim_id):
        raw=self.db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(PREFIX+'expense_commitment','expense-budget:'+claim_id)).fetchone()
        if not raw:return None
        row=self.store.row(raw)
        if row['data']['tenant_id']!=self.tenant:raise Conflict('原报销预算不属于当前公司，请核对原记录。')
        return row

    def expense_accrual_values(self,body,*,exclude=None):
        v=fields(body,('source_id','source_version','posting_date','references'),('source_id','source_version','posting_date'))
        snapshot=self.expense_snapshot('expense_accrual',v['source_id']);claim=snapshot['claim'];d=claim['data'];f=d['facts']
        if type(v['source_version']) is not int or v['source_version']!=claim['version']:
            raise Conflict('原报销申请已有更新，请重新选择当前来源。')
        when=day(v['posting_date']);self.period(when);self.chronology(when,f['submitted_on'])
        if when>self.finance_service.today().isoformat():raise Conflict('记账日期不能晚于今天，请核对实际业务日期。')
        self.chronology(when,d['approval']['occurred_on'])
        active=(snapshot['accrual_binding'] or {}).get('data') or {}
        if active.get('active') and active.get('document_id')!=exclude:
            raise Conflict('本报销已计入费用，请查看原入账凭证。')
        for row in self.rows('expense_accrual'):
            if row['id']==exclude or row['data']['native_claim_id']!=claim['id']:continue
            if row['data']['status'] in {'pending','posted'}:
                raise Conflict('本报销已有入账或待审批申请，请先处理原记录。')
            if row['data']['status']=='cancelled' and row['data'].get('void_request_id'):
                self.chronology(when,self.get(row['data']['void_request_id'],'void_request')['data']['posting_date'])
        approved={x['key']:x for x in d['approval']['amounts']};commitment=self.expense_commitment(claim['id'])
        if not commitment:raise Conflict('原报销尚未核对预算，请先在原申请执行“核对预算”，再登记费用。')
        if commitment['data']['status']!='reserved':raise Conflict('原申请预算预留尚未恢复，请先在原报销申请核对预算。')
        if commitment['data']['status']=='reserved':
            c=commitment['data'];refs=deepcopy(c['references'])
            if c['native_facts_sha256']!=sha256(encoded(f).encode()).hexdigest():
                raise Conflict('原报销预算依据尚未更新，请先在原申请核对预算后再入账。')
            requested=v.get('references')
            if requested is not None:requested=fields(requested,DIMENSIONS)
            if requested is not None and any((requested.get(k) or None)!=(refs[k] or {}).get('id') for k in refs):
                raise Conflict('入账归属与原报销预算预留不同，请先按原流程退回并核对归属，再重新审批。')
        lines=[]
        for original in f['lines']:
            decision=approved.get(original['key'])
            if decision is None:raise Conflict('核准费用明细不完整，请先核对原审批。')
            amount=decimal(decision['amount'])
            if amount<ZERO:raise Conflict('核准费用金额不能为负数，请先更正原报销审批。')
            if amount:
                lines.append({'id':original['key'],'category':original['category'],'description':original['description'],
                    'expense_on':original['expense_on'],'merchant':original['merchant'],
                    'receipt_id':original.get('receipt_id'),'amount':money(amount),
                    'approval_reason':decision.get('reason',''),'references':deepcopy(refs)})
        total=money(sum((decimal(x['amount']) for x in lines),ZERO))
        decimal(total,positive=True)
        if commitment['data']['total']!=total or commitment['data']['source_status'] not in {'approved','closed'}:
            raise Conflict('原报销预算与当前核准金额不一致，请先在原申请核对预算，再登记费用。')
        return {'budget_commitment_id':commitment['id'],'budget_month':commitment['data']['month'],
            'native_claim_id':claim['id'],'native_claim_version':claim['version'],
            'native_claim_code':f['code'],'native_basis':snapshot['basis'],'native_originals':deepcopy(d.get('originals',[])),
            # Duplicate-review internals may reference another claimant's
            # private drafts. Retain only this approval's own signed facts;
            # the full original remains in the native record behind its ACL.
            'native_approval':{k:deepcopy(d['approval'][k]) for k in ('actor','actor_identity','at','occurred_on',
                'note','amounts','evidence_ids','source_version','check_fingerprint') if k in d['approval']},
            'title':f['title'],'claimant':f['claimant'],
            'posting_date':when,'lines':lines,'total':total,'references':refs,
            'business_participants':sorted({owner(claim),d.get('submission',{}).get('actor')}-{None}),
            'source_owner':owner(claim)}

    def create_expense_accrual(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('expense_accrual',{**self.expense_accrual_values(body),'status':'draft','reason':reason})

    def validate_expense_accrual(self,row):
        d=self._require_expense_document_shape(row,'expense_accrual')
        self._require_expense_accrual_journal_shape(row)
        actual=self.expense_accrual_values({'source_id':d['native_claim_id'],'source_version':d['native_claim_version'],
            'posting_date':d['posting_date'],'references':{k:v['id'] if v else None for k,v in d['references'].items()}},exclude=row['id'])
        if any(d[k]!=actual[k] for k in actual):
            raise Conflict('报销来源、核准金额或归属已有变化，请重新保存草稿后审批。')

    def approve_expense_accrual(self,row,reason):
        self._require_expense_document_shape(row,'expense_accrual')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交费用入账审批。')
        self.validate_expense_accrual(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        entries=[self.entry('expense',x['amount'],summary='报销费用：'+x['description'][:70],dimensions=x['references']) for x in d['lines']]
        entries.append(self.entry('expense_payable',d['total'],debit=False,summary='确认报销应付款',dimensions=d['references']))
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        _,native=self.expense_finance();claim=native.get(d['native_claim_id'])
        self.bind_expense_accrual(claim,source,journal,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def expense_settlement_values(self,body,*,exclude=None):
        v=fields(body,('source_id','source_version','posting_date','bank_account'),('source_id','source_version','posting_date','bank_account'))
        snapshot=self.expense_snapshot('expense_settlement',v['source_id']);allocation=snapshot['allocation'];claim=snapshot['claim'];cash=snapshot['cash'];ad=allocation['data']
        if type(v['source_version']) is not int or v['source_version']!=allocation['version']:
            raise Conflict('报销资金归属已有更新，请重新选择当前记录。')
        pointer=(snapshot['accrual_binding'] or {}).get('data') or {}
        if not pointer.get('active') or pointer.get('tenant_id')!=self.tenant:
            raise Conflict('请先完成本报销的费用入账，再登记资金凭证。')
        accrual=self.get(pointer['document_id'],'expense_accrual')
        if accrual['data']['status']!='posted' or accrual['data']['native_basis']!=snapshot['basis']:
            raise Conflict('费用凭证与当前报销审批不相符，请先核对费用更正。')
        when=day(v['posting_date']);self.period(when)
        if when>self.finance_service.today().isoformat():raise Conflict('记账日期不能晚于今天，请核对实际资金日期。')
        self.chronology(when,accrual['data']['posting_date']);self.chronology(when,cash['data']['facts']['occurred_on'])
        self.chronology(when,ad['occurred_on'])
        self.account(v['bank_account'],purpose='bank')
        self.check_cash_reference(cash['data']['facts']['reference'],v['bank_account'],when,'expense_settlement',
            exclude=exclude,native_cash_id=cash['id'])
        pointer=(snapshot['binding'] or {}).get('data') or {}
        if pointer.get('active') and pointer.get('document_id')!=exclude:raise Conflict('该资金归属已有记账凭证，请查看原记录。')
        for row in self.rows('expense_settlement'):
            if row['id']==exclude or row['data']['native_allocation_id']!=allocation['id']:continue
            if row['data']['status'] in {'pending','posted'}:raise Conflict('该资金归属已有入账或待审批申请。')
            if row['data']['status']=='cancelled' and row['data'].get('void_request_id'):
                self.chronology(when,self.get(row['data']['void_request_id'],'void_request')['data']['posting_date'])
        direction={'payment':'payment','refund_in':'refund'}.get(ad['direction']);amount=decimal(ad['amount'],positive=True)
        self.check_native_cash_capacity(cash['id'],cash['data']['facts']['amount'],v['bank_account'],amount,exclude=exclude)
        if direction is None:raise Conflict('资金归属方向不正确，请核对原记录。')
        paid=sum((decimal(r['data']['total'])*(1 if r['data']['direction']=='payment' else -1)
            for r in self.rows('expense_settlement',status='posted') if r['data']['accrual_id']==accrual['id']),ZERO)
        pending=sum((decimal(r['data']['total']) for r in self.rows('expense_settlement',status='pending')
            if r['id']!=exclude and r['data']['accrual_id']==accrual['id'] and r['data']['direction']==direction),ZERO)
        if direction=='payment' and paid+pending+amount>decimal(accrual['data']['total']) or direction=='refund' and amount+pending>paid:
            raise Conflict('累计资金入账会超过核准报销或已付金额，请先核对原付款和退款。')
        self.check_expense_timeline(accrual,extra=(when,amount if direction=='payment' else -amount))
        return {'native_claim_id':claim['id'],'native_claim_code':claim['data']['facts']['code'],
            'native_allocation_id':allocation['id'],'native_allocation_version':allocation['version'],
            'native_cash_id':cash['id'],'native_cash_version':cash['version'],'native_basis':snapshot['basis'],
            'native_cash_reference':cash['data']['facts']['reference'],'native_cash_account':cash['data']['facts']['account'],
            'native_cash_amount':cash['data']['facts']['amount'],'native_allocation':deepcopy(ad),
            'accrual_id':accrual['id'],'accrual_code':accrual['data']['code'],'bank_account':v['bank_account'],
            'direction':direction,'total':money(amount),'posting_date':when,'title':accrual['data']['title'],
            'claimant':accrual['data']['claimant'],'references':deepcopy(accrual['data']['references']),
            'business_participants':deepcopy(accrual['data']['business_participants'])}

    def create_expense_settlement(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('expense_settlement',{**self.expense_settlement_values(body),'status':'draft','reason':reason})

    def validate_expense_settlement(self,row):
        d=self._require_expense_document_shape(row,'expense_settlement');actual=self.expense_settlement_values({'source_id':d['native_allocation_id'],'source_version':d['native_allocation_version'],
            'posting_date':d['posting_date'],'bank_account':d['bank_account']},exclude=row['id'])
        self._require_expense_settlement_journal_shape(row)
        if any(d[k]!=actual[k] for k in actual):raise Conflict('报销资金依据已改变，请重新保存草稿。')

    def approve_expense_settlement(self,row,reason):
        self._require_expense_document_shape(row,'expense_settlement')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交报销资金入账审批。')
        self.validate_expense_settlement(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        payment=d['direction']=='payment'
        entries=[self.entry('expense_payable',d['total'],debit=payment,summary='报销付款归属' if payment else '报销退款归属',dimensions=d['references']),
            {'id':str(uuid4()),'account':d['bank_account'],'summary':'登记报销实际资金结果',
             'debit':'0.00' if payment else d['total'],'credit':d['total'] if payment else '0.00','dimensions':deepcopy(d['references'])}]
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        _,native=self.expense_finance();allocation=native.get(d['native_allocation_id'])
        self.bind_expense_settlement(allocation,source,journal,reason)
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id']},'post',reason)

    def reverse_expense_posting(self,target,source,when,reason):
        kind=target['kind'].removeprefix(PREFIX);d=self._require_expense_document_shape(target,kind);_,native=self.expense_finance()
        if kind=='expense_accrual':self._require_expense_accrual_journal_shape(target)
        elif kind=='expense_settlement':self._require_expense_settlement_journal_shape(target)
        if target['kind']==PREFIX+'expense_accrual':
            if any(x['data']['accrual_id']==target['id'] and x['data']['status'] in {'pending','posted'} for x in self.rows('expense_settlement')):
                raise Conflict('请先处理待审批资金记录并冲销已入账付款、退款，再更正费用。')
            binding=self.expense_accrual_binding(d['native_claim_id']);data=deepcopy(binding['data']) if binding else {};pointer=data
            if not pointer.get('active') or pointer.get('document_id')!=target['id']:
                raise Conflict('原报销的费用入账关联已变化，请保留资料并核对。')
            data.update(active=False,reversal_id=source['id'],reversed_on=when)
            self.native_expense_event(native,binding,data,'erp.expense.reverse_accrual',reason,source)
        else:
            if d['direction']=='payment' and any(r['data']['status'] in {'pending','posted'}
                and r['data']['direction']=='refund' and r['data']['native_allocation'].get('parent_id')==d['native_cash_id']
                for r in self.rows('expense_settlement')):
                raise Conflict('原付款已有退款入账或待审批申请，请先处理对应退款。')
            self.check_expense_timeline(self.get(d['accrual_id'],'expense_accrual'),
                extra=(when,-decimal(d['total'])*(1 if d['direction']=='payment' else -1)))
            binding=self.expense_posting_binding(d['native_allocation_id'])
            data=deepcopy(binding['data']) if binding else {};pointer=data
            if not pointer.get('active') or pointer.get('document_id')!=target['id']:
                raise Conflict('原资金归属的记账关联已变化，请保留资料并核对。')
            data.update(active=False,reversal_id=source['id'],reversed_on=when)
            self.native_expense_event(native,binding,data,'erp.expense.reverse_settlement',reason,source)

    def check_expense_timeline(self,accrual,*,extra):
        timeline=defaultdict(lambda:ZERO)
        for row in self.rows('expense_settlement'):
            d=row['data']
            if d['accrual_id']!=accrual['id'] or d['status'] not in {'posted','cancelled'}:continue
            # Cancelled drafts have no journal and must never become money.
            if not d.get('journal_id'):continue
            amount=decimal(d['total'])*(1 if d['direction']=='payment' else -1)
            timeline[d['posting_date']]+=amount
            if d['status']=='cancelled' and d.get('void_request_id'):
                timeline[self.get(d['void_request_id'],'void_request')['data']['posting_date']]-=amount
        timeline[extra[0]]+=extra[1];net=ZERO
        for _,delta in sorted(timeline.items()):
            net+=delta
            if net<0 or net>decimal(accrual['data']['total']):
                raise Conflict('该日期会使已入账付款或退款超过可用金额，请核对办理顺序。')

    def expenses_at(self,as_of,filters=None):
        result=[]
        for row in self.rows('expense_accrual'):
            d=row['data']
            references=d.get('references') or {}
            if not self.active_at(row,as_of):continue
            if filters:
                groups=[references];groups.extend(line.get('references') or {} for line in d.get('lines',[]))
                if not any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups):continue
            paid=sum((decimal(s['data']['total'])*(1 if s['data']['direction']=='payment' else -1)
                for s in self.rows('expense_settlement') if s['data']['accrual_id']==row['id'] and self.active_at(s,as_of)),ZERO)
            result.append({'id':row['id'],'code':d['code'],'native_claim_id':d['native_claim_id'],'native_claim_code':d['native_claim_code'],
                'title':d['title'],'claimant':d['claimant'],'total':d['total'],'paid':money(paid),
                'outstanding':money(decimal(d['total'])-paid),'references':deepcopy(references)})
        return result
