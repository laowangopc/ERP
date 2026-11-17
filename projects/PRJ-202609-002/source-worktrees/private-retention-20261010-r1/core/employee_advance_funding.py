"""Approved private advances -> native cash classification and funded receivables.

Runs in the existing ERP coordinator transaction with the verified finance and
people participants. A request is never a receivable before a real cash source.
"""
import base64
from copy import deepcopy
from decimal import Decimal
import re
from uuid import uuid4
from pydantic import ValidationError
from core import cash_attribution,people_authority
from core.attached_store import AttachedStore
from core.employee_advance_sources import DOMAIN,PeopleRead,digest
from core.erp_business.repository import timestamp
from core.erp_business.upstream_rules import decimal,money
from core.erp_office_policy import actor_snapshot
from core.record_evidence import unpack_original
from core.store import Conflict,Missing,Store
from core.workflow_files import MAX_CASE_BYTES

PURPOSE='employee_advance_receivable'
BINDING='erp_employee_advance_receivable'
PUBLIC=('employee_advance_request_id','employee_advance_root_id','employee_advance_request_code','employee_advance_approved_version','employee_advance_approved_sha256')


def funding_binding_shape(row,*,strict=False):
    """Check the retained ERP-to-receivable binding before reusing it.

    Older bindings may lack the later source-kind/source-code additions and
    remain readable.  Any new reverse or posting path needs the complete
    binding and journal identity instead of reconstructing it from amount.
    """
    data=row.get('data') if isinstance(row,dict) else None
    required=(*PUBLIC,'tenant_id','obligation_id','document_id','document_code','total','actual_on','active','loan_basis_sha256','history')
    missing=not isinstance(data,dict) or row.get('kind')!=BINDING or any(data.get(key) is None for key in required)
    invalid=(not missing and (type(data.get('active')) is not bool or not isinstance(data.get('history'),list)
        or not isinstance(data.get('employee_advance_approved_version'),int) or not isinstance(data.get('total'),str)))
    strict_missing=not missing and strict and any(data.get(key) is None for key in ('journal_id','source_kind','source_code','posting_date'))
    if missing or invalid or strict_missing:
        if strict:raise Conflict('员工发放原生应收关联缺少完整原单、凭证或来源版本，请保留历史并重新核对。')
        return False
    return True


class FinanceRead:
    def __init__(self,db,alias):self.db,self.alias=db,alias
    def execute(self,sql,args=()):
        if self.alias!='business_finance' or not re.match(r'^\s*SELECT\b',sql,re.I) or re.search(r'\b(?:FROM|JOIN)\s+\w+\.',sql,re.I):raise ValueError('advance finance read query refused')
        sql=re.sub(r'\b(FROM|JOIN)\s+(records|events|commands)\b',lambda m:m[1]+' '+self.alias+'.'+m[2],sql,flags=re.I)
        return self.db.execute(sql,args)


def application_position(db,root_id,tenant,*,alias=None,exclude=None):
    if alias not in {None,'business_finance'}:raise ValueError('unexpected advance participant')
    table=(alias+'.' if alias else '')+'records'
    rows=[Store.row(x) for x in db.execute('SELECT * FROM '+table+" WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_advance_root_id')=? AND json_extract(data,'$.active')=1 LIMIT 2001",(cash_attribution.KIND,tenant,root_id))]
    if len(rows)>2000:raise Conflict('本申请的发放归属较多，请先安排完整归档。')
    rows=[x for x in rows if x['data']['document_id']!=exclude]
    return {'reserved':sum((decimal(x['data']['amount']) for x in rows if x['data']['state']=='reserved'),Decimal('0')),
        'funded':sum((decimal(x['data']['amount']) for x in rows if x['data']['state']=='posted'),Decimal('0'))}


def guard_application(row,amount,action,identity,db):
    position=application_position(db,row['data']['root_id'],identity['tenant_id'])
    if action in {'request_revoke','approve_revoke'} and position['reserved']+position['funded']:
        raise Conflict('本申请已有待审批或已入账发放，请先撤回待办或核对资金更正，再申请撤销；原历史保留。')
    if action in {'submit','approve'} and row['data']['replaces_id'] and position['reserved']:
        raise Conflict('本申请仍有待审批发放，请先处理原资金待办，再提交申请更正。')
    if action in {'edit','revise','submit','approve'} and decimal(amount)<position['reserved']+position['funded']:
        raise Conflict('申请金额不能低于已发放及待审批占用，请先核对原资金和更正安排。')


class EmployeeAdvanceFunding:
    def advance_service(self):
        service=getattr(self.finance_service,'employee_advance_office',None)
        if service is None:raise Conflict('员工资金入口暂不可用，请保留原申请并重新核对。')
        return service

    def advance_authority(self,level):
        self.advance_service().functions.require(self.identity(),DOMAIN,level)

    def advance_context(self,values,snapshot,participant,*,exclude=None):
        request_id=values.get('employee_advance_request_id');version=values.get('employee_advance_approved_version')
        if not request_id:
            if version is not None:raise Conflict('请同时选择批准申请及其核准版本。')
            return None
        if type(version) is not int:raise Conflict('请重新选择当前批准申请。')
        service=self.advance_service();read=FinanceRead(self.db,participant.alias);identity=self.identity()
        if not service.op(identity) and not service.rv(identity):raise Conflict('请由员工资金经办或审批岗位核对发放来源。')
        request=service.get(str(request_id),identity,read);approved=service.approved(request)
        if request['data']['status']!='approved' or service.shadowed(request,identity,read) or approved['version']!=version:raise Conflict('请选择当前未撤销且未被更正的批准申请。')
        proofs=[service.files.read(request['id'],ref,self.db_view_finance(participant))[0] for ref in request['data']['originals']]
        if proofs!=approved['proofs']:raise Conflict('批准申请的原材料已变化，请重新核对原申请。')
        f=request['data']['fields'];cash=snapshot['cash'];cf=cash['data']['facts']
        if cash['data'].get('office_tenant_id')!=self.tenant or cf['direction']!='payment' or cf['currency']!='CNY' or cf.get('parent_id'):
            raise Conflict('员工发放须选择明确归属本公司的已确认人民币原付款。')
        if cf['occurred_on']<f['requested_on']:raise Conflict('原付款早于申请日期，请核对实际申请及原款归属。')
        if cf['occurred_on']>f['return_by']:raise Conflict('实际发放已超过批准的归还日期，请先更正申请并重新审批归还安排。')
        person_store=self.finance_service.people.people;person=AttachedStore(self.db,person_store);view=PeopleRead(self.db,person.alias)
        employee=people_authority.employee(person_store,f['employee_id'],self.tenant,view)
        if employee['data']['status'] not in {'active','offboarding'}:raise Conflict('员工已不在可办理借款阶段，请保留申请和原资金，先核对员工档案及历史发放。')
        norm=lambda s:''.join(str(s).split()).casefold()
        if norm(cf['party']) not in {norm(employee['data']['name']),norm(request['data']['employee']['name'])}:raise Conflict('原付款对方与申请员工不一致，请核对原资金及员工资料，不按金额猜测归属。')
        contributors=set(request['data']['fact_editors'])|{request['data']['created_by']['username'],(request['data'].get('submitted_by') or {}).get('username')}
        subjects=people_authority.subject_actors(view,f['employee_id'])
        if approved['actor']['username'] in subjects:raise Conflict('原申请审批账号与员工存在本人关联，请先保留原版本并重新审批。')
        contributors|=subjects
        return {'request':request,'approved':approved,'employee':employee,'contributors':sorted(x for x in contributors if x),'participant':participant,'service':service}

    def db_view_finance(self,participant):return FinanceRead(self.db,participant.alias)

    def advance_public(self,context):
        if context is None:return {}
        row=context['request'];a=context['approved']
        return {'employee_advance_request_id':row['id'],'employee_advance_root_id':row['data']['root_id'],'employee_advance_request_code':row['data']['fields']['code'],'employee_advance_approved_version':a['version'],'employee_advance_approved_sha256':a['sha256']}

    def advance_check_amount(self,context,slots,*,exclude=None):
        if context is None:return
        if len(slots)!=1 or self.account(slots[0]['account'])['data']['purpose']!=PURPOSE:raise Conflict('员工发放须单列员工借款应收科目，请先核对科目配置与本次金额。')
        position=application_position(self.db,context['request']['data']['root_id'],self.tenant,alias=context['participant'].alias,exclude=exclude)
        if position['reserved']+position['funded']+decimal(slots[0]['amount'])>decimal(context['approved']['fields']['amount']):raise Conflict('本次加上已发放及待审批金额超过批准申请额度，请核对原申请与逐笔发放。')

    def advance_actions(self,row,actions):
        try:target=self.get(row['data']['target_id']) if row['kind']=='erp_business_void_request' else row
        except Missing:return []
        if not target['data'].get('employee_advance_request_id') and not target['data'].get('employee_advance_return_of'):return actions
        try:service=self.advance_service()
        except Conflict:return []
        identity=self.identity()
        return [x for x in actions if service.functions.allows(identity,DOMAIN,'reviewer' if x in {'approve','return','reject'} else 'operator')]

    def advance_loan_basis(self,loan,participant):
        native=self.finance_service.obligations;proofs=[unpack_original(participant.get(ref),loan['id'],native.files.kind)[0] for ref in loan['data']['originals']]
        return digest({k:loan['data'][k] for k in ('facts','basis','confirmation','originals')}|{'proofs':proofs})

    def advance_post(self,row,journal,reason):
        d=row['data']
        if not d.get('employee_advance_request_id'):return None
        snapshot,participant=self.cash_snapshot(d['native_cash_id']);context=self.advance_context(d,snapshot,participant,exclude=row['id'])
        self.advance_check_amount(context,d['cash_slots'],exclude=row['id'])
        prior=self.db.execute('SELECT 1 FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',(BINDING,'employee-advance-funding:'+row['id'])).fetchone()
        if prior:raise Conflict('本次发放已有员工应收关联，请保留原资金并核对。')
        from finance_operations.obligations import Facts
        native=self.finance_service.obligations;application=context['approved']['fields'];employee=context['employee'];now=timestamp();loan_id=str(uuid4())
        if self.store.mode!='production' and not employee['data']['name'].startswith('测试'):raise Conflict('演示发放须对应明确的测试员工，请先核对演示档案。')
        try:facts=native.normalize(Facts.model_validate({'code':'EA-'+row['id'],'title':'员工实际发放 '+d['code'],'direction':'receivable','party':employee['data']['name'],'amount':d['total'],'currency':'CNY',
            'booked_on':d['native_occurred_on'],'basis_kind':'manual','basis_id':None,'basis_reference':'advance-funding:'+row['id'],'party_exception':'',
            'purpose':'原申请 '+application['code']+' 的实际发放；完整用途与审批见原申请及原件。',
            'terms':[{'key':'principal','title':'实际发放本金','due':application['return_by'],'amount':d['total']}],
            'employee_id':application['employee_id'],'employee_category':'loan'}))
        except ValidationError:raise Conflict('员工应收资料不符合原往来规则，请先核对员工名称、实际金额及归还日期；本次未入账。') from None
        basis=native.basis(facts,self.db);native.claims(facts,basis,self.db_view_finance(participant))
        originals=[];size=0
        inputs=[(context['service'].files.kind,context['request']['id'],ref) for ref in context['request']['data']['originals']]+[(self.finance_service.files.kind,snapshot['cash']['id'],x['id']) for x in snapshot['originals']]
        for kind,owner,ref in inputs:
            meta,raw=unpack_original(participant.get(ref),owner,kind);size+=len(raw)
            if len(originals)>=160 or size>MAX_CASE_BYTES:raise Conflict('发放和申请依据较多，请先安排完整原件归档。')
            copied=str(uuid4());participant.insert(copied,native.files.kind,{**{k:v for k,v in meta.items() if k!='id'},'owner_id':loan_id,'source_owner_id':owner,'source_original_id':ref,
                'employee_visible':meta.get('employee_visible') is True,'copied_by':self.username,'content_base64':base64.b64encode(raw).decode('ascii')});originals.append(copied)
        event={'action':'confirm','actor':self.username,'actor_identity':actor_snapshot(self.identity()),'at':now,'occurred_on':self.finance_service.today().isoformat(),'accounting_posted_on':d['posting_date'],'note':reason,'evidence_ids':originals}
        data={'facts':facts,'basis':basis,'status':'active','originals':originals,'confirmation':event,'history':[event],'followups':[],'created_at':now,'created_by':d['created_by']['username'],
            'office_schema':1,'office_owner':actor_snapshot(d['created_by']),'office_employee_advance':{**{k:d[k] for k in PUBLIC},'tenant_id':self.tenant,'document_id':row['id'],'journal_id':journal['id']}}
        loan=participant.insert(loan_id,'obligation',data,dedupe='obligation:'+facts['code'].casefold())
        value={'tenant_id':self.tenant,**{k:d[k] for k in PUBLIC},'obligation_id':loan_id,'document_id':row['id'],'document_code':d['code'],
            'source_kind':row['kind'],'source_code':d['code'],'posting_date':d['posting_date'],'journal_id':journal['id'],'total':d['total'],
            'actual_on':d['native_occurred_on'],'active':True,'loan_basis_sha256':self.advance_loan_basis(loan,participant),
            'history':[{'action':'fund','at':now,'actor':self.identity(),'reason':reason}]}
        return participant.insert(str(uuid4()),BINDING,value,dedupe='employee-advance-funding:'+row['id'])

    def advance_reverse(self,target,request,reason):
        d=target['data']
        if not d.get('employee_advance_request_id'):return
        self.advance_authority('reviewer');_snapshot,participant=self.cash_snapshot(d['native_cash_id'],correction=True)
        raw=self.db.execute('SELECT * FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',(BINDING,'employee-advance-funding:'+target['id'])).fetchone()
        binding=Store.row(raw) if raw else None
        if not binding:raise Conflict('原员工应收关联待核对，不能单独冲销资金凭证。')
        funding_binding_shape(binding,strict=True)
        if (not binding['data']['active'] or binding['data']['tenant_id']!=self.tenant
                or binding['data']['document_id']!=target['id']
                or (binding['data'].get('source_kind') is not None and binding['data'].get('source_kind')!=target['kind'])
                or (binding['data'].get('source_code') is not None and binding['data'].get('source_code')!=d.get('code'))
                or (binding['data'].get('posting_date') is not None and binding['data'].get('posting_date')!=d.get('posting_date'))
                or binding['data']['journal_id']!=d['journal_id'] or any(binding['data'][k]!=d[k] for k in PUBLIC)):
            raise Conflict('原员工应收关联待核对，不能单独冲销资金凭证。')
        loan=participant.get(binding['data']['obligation_id']);identity=self.identity();people=AttachedStore(self.db,self.finance_service.people.people)
        if self.username in people_authority.subject_actors(PeopleRead(self.db,people.alias),loan['data']['facts']['employee_id']):raise Conflict('不能核准本人借款发放的冲销，请交由其他审批人。')
        if loan['data']['status']!='active' or self.advance_loan_basis(loan,participant)!=binding['data']['loan_basis_sha256']:raise Conflict('原员工应收事实已变化，请先核对原往来及更正。')
        if len(loan['data']['history'])>=2000 or len(binding['data']['history'])>=2000:raise Conflict('原发放或员工应收历史较多，请先安排完整归档。')
        for kind in ('obligation_settlement','erp_obligation_noncash','erp_obligation_conclusion'):
            if self.db.execute('SELECT 1 FROM '+participant.alias+".records WHERE kind=? AND json_extract(data,'$.obligation_id')=? AND (json_extract(data,'$.status')='active' OR json_extract(data,'$.active')=1) LIMIT 1",(kind,loan['id'])).fetchone():raise Conflict('本员工应收已有归还、核销或终结，请先处理对应资金和会计关联，再更正发放。')
        event={'action':'cancel','actor':self.username,'actor_identity':actor_snapshot(identity),'at':timestamp(),'occurred_on':self.finance_service.today().isoformat(),'accounting_posted_on':request['data']['posting_date'],'note':reason,'evidence_ids':loan['data']['originals'],'funding_reversal_id':request['id']}
        participant.change(loan,{**loan['data'],'status':'cancelled','history':[*loan['data']['history'],event]},'employee-advance.funding-reversed')
        value=deepcopy(binding['data']);value.update(active=False,reversal_id=request['id'],reversed_on=request['data']['posting_date']);value['history'].append({'action':'reverse','at':timestamp(),'actor':identity,'reason':reason,'request_id':request['id']})
        participant.change(binding,value,'employee-advance.reverse')

    def employee_advance_positions(self,as_of,filters=None):
        result=[]
        for row in self.rows('native_cash_journal'):
            d=row['data']
            if not d.get('employee_advance_request_id') or not self.active_at(row,as_of):continue
            if filters and any((d['references'].get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            if not self.finance_service:raise Conflict('员工资金来源暂不可用，请核对原工作区。')
            participant=AttachedStore(self.db,self.finance_service.store);binding=self.db.execute('SELECT * FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',(BINDING,'employee-advance-funding:'+row['id'])).fetchone()
            if not binding:raise Conflict('员工发放缺少原应收关联，请先核对原资金和凭证。')
            binding=Store.row(binding);problems=[]
            if not funding_binding_shape(binding):
                result.append({'id':row['id'],'code':d.get('code',''),'request_id':d.get('employee_advance_request_id'),'request_root':d.get('employee_advance_root_id'),'request_code':d.get('employee_advance_request_code'),'approved_version':d.get('employee_advance_approved_version'),'approved_sha256':d.get('employee_advance_approved_sha256'),'obligation_id':binding['data'].get('obligation_id'),'actual_on':d.get('native_occurred_on'),'posting_date':d.get('posting_date'),'funded':d.get('total'),'book_balance':None,'journal_id':d.get('journal_id'),'journal_source_version':None,'source_problems':['员工发放原生应收关联历史字段不完整，待核对'],'basis':'保留原付款和原发放记录，不从缺失的员工应收绑定字段猜测余额。'})
                continue
            loan=participant.get(binding['data']['obligation_id'])
            if (binding['data']['document_id']!=row['id'] or binding['data']['tenant_id']!=self.tenant
                    or (binding['data'].get('source_kind') is not None and binding['data'].get('source_kind')!=row['kind'])
                    or (binding['data'].get('source_code') is not None and binding['data'].get('source_code')!=d.get('code'))
                    or (binding['data'].get('posting_date') is not None and binding['data'].get('posting_date')!=d.get('posting_date'))
                    or any(binding['data'][k]!=d[k] for k in PUBLIC)):
                raise Conflict('员工发放与原申请、应收关联不一致，请保留原凭证核对。')
            if self.advance_loan_basis(loan,participant)!=binding['data']['loan_basis_sha256']:problems.append('原员工应收事实或材料待重核')
            from core.employee_advance_return_rules import MARKER,covered
            detail=None
            for kind in ('obligation_settlement','erp_obligation_noncash','erp_obligation_conclusion'):
                entries=self.db.execute('SELECT * FROM '+participant.alias+".records WHERE kind=? AND json_extract(data,'$.obligation_id')=? AND (json_extract(data,'$.status')='active' OR json_extract(data,'$.active')=1) LIMIT 2001",(kind,loan['id'])).fetchall()
                if len(entries)>2000:raise Conflict('员工应收核销记录较多，请先安排完整归档。')
                for entry in entries:
                    allocation=Store.row(entry);event=allocation['data'];when=event.get('occurred_on') or event.get('posting_date')
                    if kind=='erp_obligation_noncash' and event.get('domain')=='employee_advance':
                        continue
                    if kind=='obligation_settlement' and event.get(MARKER):
                        try:covered(allocation,FinanceRead(self.db,participant.alias))
                        except (Conflict,Missing,ValueError):problems.append('员工借款归还分配与原资金或凭证待核对')
                    elif when is None or when<=as_of:problems.append('当前员工往来已有归还或核销待会计关联，请核对原日期和凭证')
            journal_source_version=None
            if d.get('journal_id'):
                try:journal_source_version=self.get(d['journal_id'],'journal')['data'].get('source_version')
                except (Conflict,Missing,TypeError,KeyError,ValueError):journal_source_version=None
            # Rebuild the current receivable position from the retained native
            # obligation.  The old projection exposed the original funding
            # amount as ``book_balance`` even after a return, expense
            # clearance, payroll offset or non-cash settlement.  That made
            # management summaries and the employee-advance chain overstate
            # the outstanding receivable.  Keep the original funding amount
            # intact, but expose the current native detail balance whenever
            # the source is healthy; malformed history remains diagnostic.
            try:
                # The employee-advance source lives in the attached finance
                # participant.  Qualify every native obligation read through
                # FinanceRead so allocations/returns/payroll offsets are not
                # accidentally read from the ERP coordinator's main records.
                detail=self.finance_service.obligations.detail(loan, FinanceRead(self.db,participant.alias))
                if detail.get('problems'):
                    problems.extend(detail['problems'])
            except (Conflict,Missing,TypeError,KeyError,ValueError) as error:
                problems.append('原员工应收归还、核销或分期明细待重新核对')
            current_balance=detail.get('remaining') if detail and not detail.get('problems') else None
            result.append({'id':row['id'],'code':d['code'],'request_id':d['employee_advance_request_id'],'request_root':d['employee_advance_root_id'],'request_code':d['employee_advance_request_code'],
                'approved_version':d['employee_advance_approved_version'],'approved_sha256':d['employee_advance_approved_sha256'],'obligation_id':loan['id'],
                'actual_on':d['native_occurred_on'],'posting_date':d['posting_date'],'funded':d['total'],'book_balance':current_balance,
                'paid':detail.get('paid') if detail else None,'refunded':detail.get('refunded') if detail else None,
                'non_cash':detail.get('non_cash') if detail else None,'cash_remaining':detail.get('cash_remaining') if detail else None,
                'journal_id':d.get('journal_id'),'journal_source_version':journal_source_version,
                'source_problems':list(dict.fromkeys(problems)),'basis':'按实际原付款及原发放凭证确认员工应收；申请金额不提前入账；归还及核销须另与原凭证关联'})
        return result

    def employee_advance_unmapped(self,as_of):
        if not self.finance_service:return []
        finance=AttachedStore(self.db,self.finance_service.store);people=AttachedStore(self.db,self.finance_service.people.people);view=PeopleRead(self.db,people.alias)
        from core.employee_advance_legacy_adoption import LEGACY_BINDING
        linked={x['obligation_id'] for x in self.db.execute('SELECT COALESCE(json_extract(data,\'$.obligation_id\'),json_extract(data,\'$.loan_id\')) AS obligation_id FROM '+finance.alias+".records WHERE kind IN (?,?) AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.active')=1",(BINDING,LEGACY_BINDING,self.tenant))}
        rows=self.db.execute('SELECT * FROM '+finance.alias+".records WHERE kind='obligation' AND json_extract(data,'$.status')='active' AND json_extract(data,'$.facts.employee_category')='loan' AND json_extract(data,'$.facts.booked_on')<=? ORDER BY rowid LIMIT 50001",(as_of,)).fetchall()
        if len(rows)>50000:raise Conflict('原员工借款记录较多，请先安排完整归档后核对来源。')
        result=[]
        for raw in rows:
            row=Store.row(raw);d=row['data'];f=d['facts']
            if row['id'] in linked:continue
            owner=(d.get('office_owner') or {}).get('tenant_id') if d.get('office_schema')==1 else None
            if owner is None:
                try:employee=people.get(f['employee_id'])
                except Missing:continue
                if employee['kind']!='employee' or people_authority.scope(employee,view)!=self.tenant:continue
            elif owner!=self.tenant:continue
            result.append({'id':row['id'],'code':f['code'],'booked_on':f['booked_on'],'issue':'原员工借款尚未明确关联实际发放及会计来源；请逐笔核对，不按同名或金额自动新增债权'})
        return result
