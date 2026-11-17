"""Approved employee expense claims clear an exact native employee loan."""
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4
from core.employee_advance_funding import FinanceRead
from core.employee_advance_return_rules import MARKER
from core.store import Conflict,Missing,Store,encoded
from core.erp_business.expense_sources import basis as expense_basis
from core.erp_business.repository import fields,day,text,timestamp,PREFIX
from core.erp_business.upstream_rules import ZERO,decimal,money
from core.obligation_noncash import KIND as NONCASH_KIND


KIND='employee_advance_expense_clearance'


class EmployeeAdvanceClearance:
    def clearance_options(self,funding_id,q='',before=None,limit=50):
        """Return approved employee expense claims that can be linked safely."""
        self.advance_authority('operator')
        participant=StoreParticipant(self.db,self.finance_service.store)
        funding_context=self.advance_return_context(funding_id,participant)
        actor=self.identity()
        if not self.expense_sources:
            raise Conflict('报销来源暂不可用，请稍后重试。')
        choices=self.expense_sources.choices(actor,q=q,before=before,limit=limit)
        items=[]
        for item in choices.get('items',[]):
            try:
                snapshot=self.expense_sources.load('expense_accrual',item['id'],actor)
                context=self.clearance_context(item['id'],funding_id,participant,snapshot=snapshot)
            except (Conflict,Missing):
                continue
            claim=context['claim'];facts=claim['data']['facts'];approved=context['approved']
            accrual=self.get(context['snapshot']['accrual_binding']['data']['document_id'],'expense_accrual')
            accrual_references=deepcopy(accrual['data'].get('references') or {})
            if not claim['data'].get('originals'):
                continue
            items.append({'source_id':claim['id'],'source_version':claim['version'],'code':facts['code'],
                'title':facts['title'],'claimant':facts['claimant'],'employee_id':context['employee_id'],
                'amount':money(approved),'approved_amount':money(approved),'posting_id':context['snapshot']['accrual_binding']['data']['document_id'],
                'references':accrual_references,'original_count':len(claim['data'].get('originals',[])),
                'source_basis':expense_basis(claim),'employee_advance_funding_id':funding_context['funding']['id'],
                'employee_advance_loan_id':funding_context['loan']['id'],'employee_advance_loan_basis':context['native_basis'],
                'remaining_loan':money(context['detail']['remaining'])})
        return {'items':items,'next':choices.get('next'),'funding':{'id':funding_context['funding']['id'],
            'code':funding_context['funding']['data']['code'],'loan_id':funding_context['loan']['id'],
            'loan_basis':funding_context['detail']['fingerprint'],'remaining':money(funding_context['detail']['remaining'])}}

    def _require_clearance_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','source_id','source_version','native_expense_accrual_id','employee_advance_funding_id',
                  'employee_advance_loan_id','employee_advance_loan_basis','employee_id','amount','posting_date','references','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+KIND or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史报销借款核销缺少原报销、员工借款、金额、归属或版本快照，请保留原记录并核对。')
        if data.get('status') not in {'draft','returned','pending','posted','cancelled'} or type(data.get('source_version')) is not int or not isinstance(data.get('references'),dict):
            raise Conflict('历史报销借款核销状态、版本或归属结构无法确认，请保留原记录并核对。')
        if data.get('status') in {'posted','cancelled'} and (not isinstance(data.get('approval'),dict) or not data.get('journal_id')):
            raise Conflict('已记账报销借款核销缺少审批或总账凭证，请保留原记录并核对。')
        if data.get('status')=='posted' and not data.get('employee_advance_clearance_id'):
            raise Conflict('已记账报销借款核销缺少原生非现金绑定，请保留原记录并核对。')
        return data

    def clearance_context(self,claim_id,funding_id,participant,*,snapshot=None):
        snapshot=snapshot or self.expense_snapshot('expense_accrual',claim_id);claim=snapshot['claim'];cd=claim['data'];facts=cd['facts'];binding=snapshot.get('accrual_binding')
        binding_data=binding.get('data') if isinstance(binding,dict) else None
        if (claim['version']!=snapshot['claim']['version'] or facts.get('claimant_kind')!='employee' or not facts.get('employee_id')
                or not isinstance(binding_data,dict) or not binding_data.get('active')
                or binding_data.get('tenant_id')!=self.tenant or binding_data.get('claim_id')!=claim['id']
                or binding_data.get('claim_version')!=claim['version'] or binding_data.get('basis')!=expense_basis(claim)):
            raise Conflict('报销必须先完成员工关联、审批和费用入账，再办理借款核销。')
        context=self.advance_return_context(funding_id,participant);loan=context['loan'];lf=loan['data']['facts']
        if facts['employee_id']!=lf.get('employee_id') or facts['currency']!='CNY' or lf.get('currency')!='CNY':
            raise Conflict('报销员工与原员工借款不一致，不按姓名或金额猜测归属。')
        if cd['status']!='posted' or snapshot['accrual_binding']['data']['document_id'] not in {x['id'] for x in self.rows('expense_accrual',status='posted')}:
            raise Conflict('原报销费用凭证尚未在当前工作区生效。')
        approved=sum((decimal(x['amount']) for x in facts.get('lines',[])),ZERO)
        if cd.get('approval'):
            approved=sum((decimal(x['amount']) for x in cd['approval'].get('amounts',[])),ZERO)
        if approved<=0:raise Conflict('原报销没有可核准的正金额。')
        detail=self.finance_service.obligations.detail(loan,FinanceRead(self.db,participant.alias))
        if detail['problems']:raise Conflict('原员工借款存在来源或核销问题，请先核对原往来。')
        native_basis=sha256(encoded({k:loan['data'][k] for k in ('facts','basis','confirmation')}).encode()).hexdigest()
        return {'snapshot':snapshot,'claim':claim,'loan':loan,'funding_id':funding_id,'detail':detail,'approved':approved,'native_basis':native_basis,'employee_id':facts['employee_id']}

    def clearance_values(self,body,*,exclude=None):
        v=fields(body,('source_id','source_version','posting_date','employee_advance_funding_id','employee_advance_loan_basis','amount','references'),('source_id','source_version','posting_date','employee_advance_funding_id','employee_advance_loan_basis','amount'))
        participant=StoreParticipant(self.db,self.finance_service.store)
        context=self.clearance_context(v['source_id'],v['employee_advance_funding_id'],participant)
        if type(v['source_version']) is not int or v['source_version']!=context['claim']['version']:raise Conflict('原报销版本已有变化，请重新读取批准来源。')
        if v['employee_advance_loan_basis']!=self.advance_loan_basis(context['loan'],participant):raise Conflict('原员工借款事实已有变化，请重新核对来源。')
        when=self.validate_posting_day(v['posting_date']);self.chronology(when,context['claim']['data']['facts']['submitted_on']);self.chronology(when,context['claim']['data']['approval']['occurred_on']);self.chronology(when,context['loan']['data']['facts']['booked_on'])
        amount=decimal(v['amount'],positive=True);accrual=self.get(context['snapshot']['accrual_binding']['data']['document_id'],'expense_accrual');refs=deepcopy(accrual['data'].get('references') or {})
        if v.get('references') is not None and self.references(v['references'])!=refs:raise Conflict('报销核销沿用原报销归属，请先更正原报销来源。')
        used=ZERO
        for row in self.rows(KIND):
            d=row['data']
            if row['id']==exclude or d.get('status') not in {'pending','posted'} or d.get('source_id')!=context['claim']['id'] or d.get('employee_advance_funding_id')!=context['funding_id']:continue
            used+=decimal(d['amount'])
        if amount+used>context['approved'] or amount+used>decimal(context['detail']['remaining']):raise Conflict('本次报销核销超过批准报销或原员工借款未结余额。')
        if len(context['snapshot']['claim']['data'].get('originals',[]))==0:raise Conflict('报销缺少批准原件，请先补齐并重新核对。')
        return {'source_id':context['claim']['id'],'source_version':context['claim']['version'],'native_claim_id':context['claim']['id'],'native_claim_code':context['claim']['data']['facts']['code'],
            'native_expense_accrual_id':context['snapshot']['accrual_binding']['data']['document_id'],'employee_advance_funding_id':context['funding_id'],
            'employee_advance_loan_id':context['loan']['id'],'employee_advance_loan_basis':self.advance_loan_basis(context['loan'],participant),
            'employee_id':context['employee_id'],'employee_advance_native_basis':context['native_basis'],'amount':money(amount),'posting_date':when,
            'references':refs,'claimant':context['claim']['data']['facts']['claimant'],'title':context['claim']['data']['facts']['title'],
            'native_originals':deepcopy(context['claim']['data'].get('originals',[])),'business_participants':sorted(set(context['claim']['data'].get('business_participants',[]))|{context['claim']['data'].get('created_by','')})}

    def create_employee_advance_clearance(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new(KIND,{**self.clearance_values(body),'status':'draft','reason':reason})

    def validate_employee_advance_clearance(self,row):
        self._require_clearance_shape(row)
        d=row['data'];actual=self.clearance_values({'source_id':d['source_id'],'source_version':d['source_version'],'posting_date':d['posting_date'],'employee_advance_funding_id':d['employee_advance_funding_id'],'employee_advance_loan_basis':d['employee_advance_loan_basis'],'amount':d['amount'],'references':{k:(d['references'].get(k) or {}).get('id') for k in d['references']}},exclude=row['id'])
        if any(d[k]!=actual[k] for k in actual):raise Conflict('报销、员工借款或核销依据已有变化，请重新保存草稿。')

    def approve_employee_advance_clearance(self,row,reason):
        self._require_clearance_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交报销借款核销审批。')
        self.validate_employee_advance_clearance(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        entries=[self.entry('expense_payable',d['amount'],summary='报销抵减员工借款',dimensions=d['references']),
            self.entry('employee_advance_receivable',d['amount'],debit=False,summary='员工借款核销报销',dimensions=d['references'])]
        journal=self.post_journal(source,d['posting_date'],entries,reason)
        participant=StoreParticipant(self.db,self.finance_service.store);context=self.clearance_context(d['source_id'],d['employee_advance_funding_id'],participant)
        value={'schema':'office-obligation-noncash/1','tenant_id':self.tenant,'active':True,'direction':'reduce_due','domain':'employee_advance',
            'document_id':row['id'],'accrual_id':d['native_expense_accrual_id'],'obligation_id':d['employee_advance_loan_id'],
            'employee_advance_funding_id':d['employee_advance_funding_id'],'employee_id':d['employee_id'],'native_basis':d['employee_advance_native_basis'],
            'source_kind':row['kind'],'source_code':d['code'],'source_posting_date':d['posting_date'],'journal_id':journal['id'],
            'total':d['amount'],'lines':[{'term_key':'principal','source_line_id':row['id'],'amount':d['amount']}],
            'posting_date':d['posting_date'],'prepared_by':self.username,'submitted_by':d.get('submitted_by',{}).get('username'),
            'business_participants':d.get('business_participants',[]),'fact_editors':d.get('fact_editors',[]),
            'approval':self.identity(),'approval_reason':reason,'history':[{'action':'reduce_due','at':timestamp(),'actor':self.identity(),'journal_id':journal['id'],'reason':reason}]}
        noncash=participant.insert(str(uuid4()),NONCASH_KIND,value,dedupe='employee-advance-clearance:'+row['id'])
        return self.save(row,{**source['data'],'status':'posted','journal_id':journal['id'],'employee_advance_clearance_id':noncash['id']},'post',reason)

    def reverse_employee_advance_clearance(self,target,request,reason):
        self._require_clearance_shape(target)
        d=target['data'];self.approve_actor(request);participant=StoreParticipant(self.db,self.finance_service.store)
        context=self.clearance_context(d['source_id'],d['employee_advance_funding_id'],participant)
        raw=self.db.execute('SELECT * FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',(NONCASH_KIND,'employee-advance-clearance:'+target['id'])).fetchone();noncash=Store.row(raw) if raw else None
        if (not noncash or not noncash['data'].get('active') or noncash['data'].get('document_id')!=target['id']
                or noncash['data'].get('obligation_id')!=context['loan']['id']
                or (noncash['data'].get('source_kind') is not None and noncash['data'].get('source_kind')!=target['kind'])
                or (noncash['data'].get('source_code') is not None and noncash['data'].get('source_code')!=d.get('code'))
                or (noncash['data'].get('source_posting_date') is not None and noncash['data'].get('source_posting_date')!=d.get('posting_date'))
                or (noncash['data'].get('journal_id') is not None and noncash['data'].get('journal_id')!=d.get('journal_id'))):
            raise Conflict('报销借款核销关联已变化，请保留原记录核对。')
        for allocation in self.db.execute('SELECT * FROM '+participant.alias+".records WHERE kind='obligation_settlement' AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.status')='active'",(context['loan']['id'],)).fetchall():
            if Store.row(allocation)['data'].get(MARKER):raise Conflict('核销后已有现金归还，请先处理后续归还再冲销。')
        value=deepcopy(noncash['data']);value.update(active=False,reversal_id=request['id'],reversed_on=request['data']['posting_date']);value.setdefault('history',[]).append({'action':'reverse','at':timestamp(),'actor':self.identity(),'request_id':request['id'],'reason':reason})
        participant.change(noncash,value,'employee-advance.clearance-reverse')
        return value


class StoreParticipant:
    def __init__(self,db,store):
        from core.attached_store import AttachedStore
        self._attached=AttachedStore(db,store);self.alias=self._attached.alias;self.store=store;self.db=db
    def __getattr__(self,name):return getattr(self._attached,name)
