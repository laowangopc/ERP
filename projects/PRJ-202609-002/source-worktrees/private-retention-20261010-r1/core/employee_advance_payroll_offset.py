"""Explicit employee-level payroll other-deduction offsets for native loans."""
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4
from core.employee_advance_funding import FinanceRead
from core.employee_advance_return_rules import MARKER
from core.store import Conflict,Missing,Store,encoded
from core.erp_business.repository import PREFIX, fields
from core.erp_business.upstream_rules import ZERO,decimal,money
from core.obligation_noncash import KIND as NONCASH_KIND


KIND='employee_advance_payroll_offset'


class EmployeeAdvancePayrollOffset:
    def payroll_offset_options(self,funding_id,q='',before=None,limit=50):
        """Return approved payroll releases with a unique employee allocation."""
        self.advance_authority('operator')
        participant=StoreParticipant(self.db,self.finance_service.store)
        funding_context=self.advance_return_context(funding_id,participant)
        actor=self.identity()
        if not self.payroll_sources:
            raise Conflict('薪资来源暂不可用，请稍后重试。')
        choices=self.payroll_sources.choices(actor,q=q,before=before,limit=limit)
        items=[]
        for release_public in choices.get('items',[]):
            release_id=release_public['id']
            accruals=[row for row in self.rows('payroll_accrual',status='posted') if row['data'].get('release_id')==release_id]
            if len(accruals)!=1:
                continue
            accrual=accruals[0]
            try:
                snapshot=self.payroll_sources.load(release_id,actor)
                context=self.payroll_offset_context(accrual['id'],funding_id,participant,snapshot=snapshot)
            except (Conflict,Missing):
                continue
            allocation=context['allocation'];public=context['public']
            items.append({'source_id':accrual['id'],'source_version':accrual['version'],'code':accrual['data']['code'],
                'payroll_accrual_id':accrual['id'],'payroll_release_id':context['release']['id'],'payroll_release_version':context['release']['version'],
                'payroll_period':public['period'],'employee_id':context['employee_id'],'employee_allocation':deepcopy(allocation),
                'amount':allocation['amount'],'references':deepcopy(accrual['data'].get('references') or {}),
                'source_basis':context['native_basis'],'employee_advance_funding_id':funding_context['funding']['id'],
                'employee_advance_loan_id':funding_context['loan']['id'],'employee_advance_loan_basis':self.advance_loan_basis(context['loan'],participant),
                'remaining_loan':money(context['detail']['remaining'])})
        return {'items':items,'next':choices.get('next'),'funding':{'id':funding_context['funding']['id'],
            'code':funding_context['funding']['data']['code'],'loan_id':funding_context['loan']['id'],
            'loan_basis':funding_context['detail']['fingerprint'],'remaining':money(funding_context['detail']['remaining'])}}

    def _require_payroll_offset_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','source_id','source_version','payroll_accrual_id','payroll_release_id','payroll_period',
                  'employee_advance_funding_id','employee_advance_loan_id','employee_advance_loan_basis','employee_id',
                  'employee_allocation','employee_advance_native_basis','amount','posting_date','references','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+KIND or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史工资抵扣缺少工资批次、员工借款、分配、金额、归属或版本快照，请保留原记录并核对。')
        if data.get('status') not in {'draft','returned','pending','posted','cancelled'} or type(data.get('source_version')) is not int or not isinstance(data.get('employee_allocation'),dict) or not isinstance(data.get('references'),dict):
            raise Conflict('历史工资抵扣状态、版本、员工分配或归属结构无法确认，请保留原记录并核对。')
        if data.get('status') in {'posted','cancelled'} and (not isinstance(data.get('approval'),dict) or not data.get('journal_id')):
            raise Conflict('已记账工资抵扣缺少审批或总账凭证，请保留原记录并核对。')
        if data.get('status')=='posted' and not data.get('employee_advance_clearance_id'):
            raise Conflict('已记账工资抵扣缺少原生非现金绑定，请保留原记录并核对。')
        return data

    def payroll_offset_context(self,accrual_id,funding_id,participant,*,snapshot=None):
        accrual=self.get(accrual_id,'payroll_accrual');d=accrual['data'];snapshot=snapshot or self.payroll_snapshot(d['release_id']);release=snapshot['release'];public=snapshot['public']
        if d.get('release_id')!=release['id'] or d.get('release_version')!=release['version'] or d['status']!='posted' or not snapshot['binding'] or not snapshot['binding']['data'].get('active'):
            raise Conflict('工资费用入账尚未生效，不能抵扣员工借款。')
        total=decimal(public.get('other_deductions','0.00'))
        allocations=release['data'].get('other_deduction_allocations')
        if not isinstance(allocations,list) or not allocations:
            raise Conflict('工资汇总没有员工维度的其他扣款分配，不能按总额猜测借款归属。')
        valid=[];sum_allocated=ZERO
        for item in allocations:
            if not isinstance(item,dict) or not isinstance(item.get('employee_id'),str):raise Conflict('工资其他扣款员工分配格式待核对。')
            amount=decimal(item.get('amount','0'),positive=True);sum_allocated+=amount;valid.append({'employee_id':item['employee_id'],'amount':money(amount),'basis':item.get('basis')})
        if sum_allocated!=total:raise Conflict('工资其他扣款员工分配合计与核准总额不一致。')
        context=self.advance_return_context(funding_id,participant);loan=context['loan'];lf=loan['data']['facts']
        match=[x for x in valid if x['employee_id']==lf.get('employee_id')]
        if len(match)!=1:raise Conflict('工资其他扣款没有唯一匹配当前员工借款的员工分配，请先核对工资来源。')
        detail=self.finance_service.obligations.detail(loan,FinanceRead(self.db,participant.alias))
        if detail['problems']:raise Conflict('原员工借款存在来源或核销问题，请先核对原往来。')
        native_basis=sha256(encoded({k:loan['data'][k] for k in ('facts','basis','confirmation')}).encode()).hexdigest()
        return {'snapshot':snapshot,'accrual':accrual,'release':release,'public':public,'loan':loan,'funding_id':funding_id,'detail':detail,'allocation':match[0],'native_basis':native_basis,'employee_id':lf['employee_id']}

    def payroll_offset_values(self,body,*,exclude=None):
        v=fields(body,('source_id','source_version','posting_date','employee_advance_funding_id','employee_advance_loan_basis','amount','references'),('source_id','source_version','posting_date','employee_advance_funding_id','employee_advance_loan_basis','amount'))
        participant=StoreParticipant(self.db,self.finance_service.store);context=self.payroll_offset_context(v['source_id'],v['employee_advance_funding_id'],participant)
        if type(v['source_version']) is not int or v['source_version']!=context['accrual']['version']:raise Conflict('工资费用入账版本已有变化，请重新读取当前来源。')
        if v['employee_advance_loan_basis']!=self.advance_loan_basis(context['loan'],participant):raise Conflict('原员工借款事实已有变化，请重新核对。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,context['accrual']['data']['posting_date']);self.chronology(when,context['loan']['data']['facts']['booked_on'])
        amount=decimal(v['amount'],positive=True);refs=deepcopy(context['accrual']['data']['references'])
        if v.get('references') is not None and self.references(v['references'])!=refs:raise Conflict('工资抵扣沿用原工资归属，请先更正工资入账来源。')
        used=ZERO
        for row in self.rows(KIND):
            d=row['data']
            if row['id']==exclude or d.get('status') not in {'pending','posted'} or d.get('source_id')!=context['accrual']['id'] or d.get('employee_advance_funding_id')!=context['funding_id']:continue
            used+=decimal(d['amount'])
        if amount+used>decimal(context['allocation']['amount']) or amount+used>decimal(context['detail']['remaining']):raise Conflict('本次工资抵扣超过员工维度扣款分配或员工借款余额。')
        return {'source_id':context['accrual']['id'],'source_version':context['accrual']['version'],'payroll_accrual_id':context['accrual']['id'],'payroll_period':context['public']['period'],
            'payroll_release_id':context['release']['id'],'employee_advance_funding_id':context['funding_id'],'employee_advance_loan_id':context['loan']['id'],
            'employee_advance_loan_basis':self.advance_loan_basis(context['loan'],participant),'employee_id':context['employee_id'],'employee_allocation':deepcopy(context['allocation']),
            'employee_advance_native_basis':context['native_basis'],'amount':money(amount),'posting_date':when,'references':refs,
            'business_participants':deepcopy(context['accrual']['data'].get('business_participants',[]))}

    def create_employee_advance_payroll_offset(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new(KIND,{**self.payroll_offset_values(body),'status':'draft','reason':reason})

    def validate_employee_advance_payroll_offset(self,row):
        self._require_payroll_offset_shape(row)
        d=row['data'];actual=self.payroll_offset_values({k:d[k] for k in ('source_id','source_version','posting_date','employee_advance_funding_id','employee_advance_loan_basis','amount','references')},exclude=row['id'])
        if any(d[k]!=actual[k] for k in actual):raise Conflict('工资来源、员工分配或借款依据已有变化，请重新保存草稿。')

    def approve_employee_advance_payroll_offset(self,row,reason):
        self._require_payroll_offset_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交工资抵扣审批。')
        self.validate_employee_advance_payroll_offset(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        entries=[self.entry('payroll_other_deductions',d['amount'],summary='工资其他扣款抵减员工借款',dimensions=d['references']),
            self.entry('employee_advance_receivable',d['amount'],debit=False,summary='工资抵扣员工借款',dimensions=d['references'])]
        journal=self.post_journal(source,d['posting_date'],entries,reason);participant=StoreParticipant(self.db,self.finance_service.store)
        value={'schema':'office-obligation-noncash/1','tenant_id':self.tenant,'active':True,'direction':'reduce_due','domain':'employee_advance',
            'document_id':row['id'],'accrual_id':d['payroll_accrual_id'],'obligation_id':d['employee_advance_loan_id'],'employee_advance_funding_id':d['employee_advance_funding_id'],
            'employee_id':d['employee_id'],'native_basis':d['employee_advance_native_basis'],'total':d['amount'],
            'source_kind':row['kind'],'source_code':d['code'],'source_posting_date':d['posting_date'],'journal_id':journal['id'],
            'lines':[{'term_key':'principal','source_line_id':row['id'],'amount':d['amount']}],'posting_date':d['posting_date'],
            'prepared_by':self.username,'submitted_by':d.get('submitted_by',{}).get('username'),'business_participants':d.get('business_participants',[]),'fact_editors':d.get('fact_editors',[]),
            'approval':self.identity(),'approval_reason':reason,'history':[{'action':'payroll-offset','at':self.finance_service.today().isoformat(),'actor':self.identity(),'journal_id':journal['id'],'reason':reason}]}
        noncash=participant.insert(str(uuid4()),NONCASH_KIND,value,dedupe='employee-advance-payroll-offset:'+row['id'])
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id'],'employee_advance_clearance_id':noncash['id']},'post',reason)

    def reverse_employee_advance_payroll_offset(self,target,source,when,reason):
        self._require_payroll_offset_shape(target)
        d=target['data'];participant=StoreParticipant(self.db,self.finance_service.store);context=self.payroll_offset_context(d['source_id'],d['employee_advance_funding_id'],participant)
        raw=self.db.execute('SELECT * FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',(NONCASH_KIND,'employee-advance-payroll-offset:'+target['id'])).fetchone();noncash=Store.row(raw) if raw else None
        if (not noncash or not noncash['data'].get('active') or noncash['data'].get('document_id')!=target['id']
                or (noncash['data'].get('source_kind') is not None and noncash['data'].get('source_kind')!=target['kind'])
                or (noncash['data'].get('source_code') is not None and noncash['data'].get('source_code')!=d.get('code'))
                or (noncash['data'].get('source_posting_date') is not None and noncash['data'].get('source_posting_date')!=d.get('posting_date'))
                or (noncash['data'].get('journal_id') is not None and noncash['data'].get('journal_id')!=d.get('journal_id'))):
            raise Conflict('工资抵扣关联已变化，请保留原记录核对。')
        for allocation in self.db.execute('SELECT * FROM '+participant.alias+".records WHERE kind='obligation_settlement' AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.status')='active'",(context['loan']['id'],)).fetchall():
            if Store.row(allocation)['data'].get(MARKER):raise Conflict('工资抵扣后已有现金归还，请先处理后续归还再冲销。')
        value=deepcopy(noncash['data']);value.update(active=False,reversal_id=source['id'],reversed_on=when);value.setdefault('history',[]).append({'action':'reverse','at':self.finance_service.today().isoformat(),'actor':self.identity(),'request_id':source['id'],'reason':reason});participant.change(noncash,value,'employee-advance.payroll-offset-reverse')


class StoreParticipant:
    def __init__(self,db,store):
        from core.attached_store import AttachedStore
        self._attached=AttachedStore(db,store);self.alias=self._attached.alias;self.store=store;self.db=db
    def __getattr__(self,name):return getattr(self._attached,name)
