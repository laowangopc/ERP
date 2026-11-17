"""Local receivables/payables and settlement attribution, never payment execution."""
from copy import deepcopy
from datetime import date,timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Query
from pydantic import Field,model_validator
from core.contracts import Input
from core.store import Conflict,Missing,encoded
from core.record_evidence import RecordEvidence
from core.attached_store import AttachedStore
from core import obligation_authority as office_access
from core import obligation_noncash,obligation_conclusion
from core import employee_advance_return_rules
from .service import Amount,Action,digest,money,now


class Term(Input):
    key:str=Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    title:str=Field(min_length=2,max_length=100)
    due:date
    amount:Amount


class Facts(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{1,79}$')
    title:str=Field(min_length=2,max_length=160)
    direction:Literal['receivable','payable']
    party:str=Field(min_length=2,max_length=160)
    amount:Amount
    currency:Literal['CNY']='CNY'
    booked_on:date
    basis_kind:Literal['manual','contract','purchase']
    basis_id:UUID|None=None
    basis_reference:str=Field(default='',max_length=200)
    party_exception:str=Field(default='',max_length=1000)
    purpose:str=Field(min_length=2,max_length=1000)
    terms:list[Term]=Field(min_length=1,max_length=36)
    employee_id:UUID|None=None
    employee_category:Literal['salary','compensation','loan']|None=None

    @model_validator(mode='after')
    def valid(self):
        if bool(self.employee_id) != bool(self.employee_category):
            raise ValueError('员工往来须同时选择员工和结算类别。')
        if self.employee_id and (self.basis_kind != 'manual' or self.direction != ('receivable' if self.employee_category == 'loan' else 'payable')):
            raise ValueError('工资补偿使用应付、员工借款归还使用应收，并选择人工确认的原件依据。')
        if len({t.key for t in self.terms})!=len(self.terms) or sum(t.amount for t in self.terms)!=self.amount:
            raise ValueError('分期编号不能重复，各期金额合计须等于往来总金额。')
        if any(t.due<self.booked_on for t in self.terms):raise ValueError('到期日期不能早于往来发生日期。')
        if (self.basis_kind=='manual') != (self.basis_id is None):raise ValueError('本地原件依据不要填写台账编号，合同或采购依据必须选择已有记录。')
        if self.basis_kind=='manual' and len(self.basis_reference)<2:raise ValueError('请填写本地合同或订单的依据编号。')
        if self.basis_kind=='purchase' and self.direction!='payable':raise ValueError('采购只能建立应付往来。')
        return self


class Create(Input):
    key:str=Field(min_length=8,max_length=128)
    facts:Facts
    synthetic:bool=False


class Confirm(Action):
    source_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')


class Amend(Confirm):
    facts:Facts


class Settle(Action):
    entry_id:UUID
    entry_version:int=Field(ge=1)
    amount:Amount
    term_key:str=Field(max_length=40)
    purchase_allocation_id:UUID|None=None
    party_exception:str=Field(default='',max_length=1000)


class Release(Action):
    allocation_id:UUID


class Followup(Action):
    contact:str=Field(min_length=2,max_length=160)
    outcome:str=Field(min_length=2,max_length=1000)
    next_followup:date|None=None


class Close(Action):
    check_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')


def norm(value):return ''.join(value.split()).casefold()


class Obligations:
    domain='finance'
    reminder_kind='obligation_reminder'
    reminder_source_type='obligation'

    def __init__(self,finance,auth):
        self.finance,self.store,self.lock,self.today=finance,finance.store,finance.lock,finance.today
        self.files=RecordEvidence(self.store,'obligation',self.lock)
        router=self.router=APIRouter(prefix='/obligations',dependencies=[Depends(auth.read)])
        self.files.routes(router,auth)
        @router.get('')
        def listing():
            with self.lock,self.store.connect() as db:
                rows=[self.detail(r,db) for r in self.finance.all(db,'obligation')]
                return rows
        @router.post('')
        def create(body:Create,identity=Depends(auth.write)):return self.create(body,identity['username'])
        @router.get('/basis-options')
        def options(kind:Literal['contract','purchase'],query:str=''):
            if len(query)>160:raise ValueError('请缩短搜索内容。')
            with self.lock,self.store.connect() as db:
                if kind=='contract':return self.finance.purchases.sources.options(kind,query)
                business=AttachedStore(db,self.finance.people.admin);result=[]
                for row in db.execute(f"SELECT id FROM {business.alias}.records WHERE kind='purchase' ORDER BY id"):
                    try:item=self.basis({'basis_kind':'purchase','basis_id':row['id']},db)
                    except (Conflict,Missing):continue
                    if norm(query) in norm(item['label']+item['party']):result.append(item)
                return {'items':result[:50],'notice':'最多显示 50 项，请按名称缩小范围。' if len(result)>50 else ''}
        @router.post('/basis-preview')
        def preview(body:Facts,identity=Depends(auth.write)):
            with self.lock,self.store.connect() as db:return self.basis(self.normalize(body),db)
        @router.get('/{identifier}')
        def detail(identifier:str):
            with self.lock,self.store.connect() as db:return self.detail(self.row(identifier,db),db)
        @router.get('/{identifier}/candidates')
        def candidates(identifier:str,query:str=Query(default='',max_length=160)):
            with self.lock,self.store.connect() as db:return self.candidates(self.row(identifier,db),db,query)
        def register(action,model):
            @router.post('/{identifier}/'+action)
            def change(identifier:str,body:model,identity=Depends(auth.write)):return self.change(identifier,action,body,identity['username'])
        for action,model in [('confirm',Confirm),('amend',Amend),('settle',Settle),('release',Release),('followup',Followup),('close',Close),('reopen',Action),('cancel',Action)]:register(action,model)

    def row(self,identifier,db):return self.files.owner(identifier,db)

    def _insert(self,db,kind,data,dedupe=None):
        if kind=='obligation':data=office_access.created(data,db)
        identifier=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(identifier,kind,1,encoded(data),dedupe))
        self.store.event(db,identifier,'created',1);return self.store.get(identifier,db)

    def _replace(self,db,row,data,action):self.finance.replace(db,row,data,action)

    @staticmethod
    def normalize(f):
        facts=f.model_dump(mode='json');facts['amount']=money(f.amount)
        for t in facts['terms']:t['amount']=money(t['amount'])
        return facts

    def basis(self,f,db,*,legal_db=None):
        kind=f['basis_kind']
        if kind=='contract':return self.finance.purchases.sources.contract(f['basis_id'],db=legal_db)
        if kind=='manual':
            return {'kind':'manual','id':None,'label':f['basis_reference'],'party':f['party'],'total':f['amount'],'currency':'CNY',
                'fingerprint':digest(['manual',norm(f['basis_reference']),norm(f['party']),f['direction']])}
        business=AttachedStore(db,self.finance.people.admin);row=self.finance.purchase(f['basis_id'],business);p=row['data']['procurement']
        if row['data']['status'] not in {'ordered','receiving','received','archived'} or not p.get('order'):
            raise Conflict('请先完成采购下单，再登记应付往来。')
        self.finance.admin_evidence(row['id'],p['order']['evidence_ids'],business,db)
        context=self.finance.purchase_order_context(row,business,db)
        current_total=context['current_order']['anticipated_net_value'] if context else p['order']['total']
        total=current_total if row['data']['status'] in {'ordered','receiving'} else self.finance.purchases.totals(p)['accepted_value']
        result={'kind':'purchase','id':row['id'],'version':p['revision'],'label':row['data']['code']+' · '+row['data']['title'],
            'party':p['order']['supplier'],'currency':'CNY','total':total}
        basis=[result,p['order'],p['returns'],p['waivers']]
        if context:basis.append(context)
        result['fingerprint']=digest(basis);return result

    def claims(self,f,basis,db,exclude=None):
        for row in self.finance.all(db,'obligation'):
            if row['id']==exclude:continue
            old=row['data'];of=old['facts']
            if norm(f['code'])==norm(of['code']):raise Conflict('往来编号已登记，请查看原记录。')
        related=[r for r in self.finance.all(db,'obligation') if r['id']!=exclude and r['data']['status']!='cancelled'
            and r['data']['facts']['basis_kind']==f['basis_kind'] and (r['data']['facts']['basis_id']==f['basis_id'] if f['basis_id'] else
                norm(r['data']['facts']['basis_reference'])==norm(f['basis_reference']) and norm(r['data']['facts']['party'])==norm(f['party']) and r['data']['facts']['direction']==f['direction'])]
        if f['basis_kind']=='manual':
            if related:raise Conflict('相同对方和依据编号已有往来，请修改原单分期，不要重复登记。')
        elif sum((Decimal(r['data']['facts']['amount']) for r in related),Decimal(0))+Decimal(f['amount'])>Decimal(basis['total']):
            raise Conflict('累计往来金额超过合同或采购依据，请先核对既有往来和源单金额。')
        if norm(f['party'])!=norm(basis['party']) and len(f['party_exception'])<2:
            raise Conflict('往来对方与依据主体不同，请记录主体关系并核对。')

    def create(self,b,actor):
        self.finance.date_check(b.facts.booked_on);f=self.normalize(b.facts)
        if self.store.mode=='synthetic-only' and (not b.synthetic or not f['party'].startswith('测试')):raise ValueError('测试工作区的虚构往来对方请以“测试”开头。')
        if self.store.mode=='production' and b.synthetic:raise ValueError('真实工作区不能混入测试资料。')
        def operation(db):
            if f.get('employee_id'):
                person=AttachedStore(db,self.finance.people.people).get(f['employee_id'])
                if person['kind']!='employee' or person['data']['status'] not in {'active','offboarding'} or norm(person['data']['name'])!=norm(f['party']):
                    raise Conflict('往来不属于所选员工，或员工不在可办理阶段，请核对员工资料。')
            source=self.basis(f,db);self.claims(f,source,db)
            return self._insert(db,'obligation',{'facts':f,'basis':source,'status':'draft','originals':[],'confirmation':None,
                'history':[],'followups':[],'created_at':now(),'created_by':actor},'obligation:'+norm(f['code']))
        payload=['obligation.create',b.model_dump(mode='json'),actor]
        if office_access.guard():payload.append(office_access.signature())
        with self.lock:return self.store.command(b.key,payload,operation,guard=office_access.guard())

    def allocations(self,db,*,obligation=None,entry=None,purchase_allocation=None,active=True):
        return [r for r in self.finance.all(db,'obligation_settlement') if (not active or r['data']['status']=='active')
            and (obligation is None or r['data']['obligation_id']==obligation) and (entry is None or r['data']['entry_id']==entry)
            and (purchase_allocation is None or r['data'].get('purchase_allocation_id')==purchase_allocation)]

    def direct_usage(self,db,identifier):
        return sum((Decimal(r['data']['amount']) for r in self.allocations(db,entry=identifier) if not r['data'].get('purchase_allocation_id')),Decimal(0))

    def assert_unallocated(self,identifier,db):
        if self.allocations(db,entry=identifier):raise Conflict('收付款仍关联应收应付，请先重开往来并解除结算分配。')

    def assert_purchase_free(self,identifier,db):
        if self.allocations(db,purchase_allocation=identifier):raise Conflict('采购资金分配仍关联应付往来，请先重开往来并解除对应结算。')

    def capacity(self,row,cash,db,purchase_id=None):
        f=row['data']['facts'];g=cash['data']['facts']
        if f['basis_kind']=='purchase':
            if not purchase_id:raise Conflict('采购应付请引用已经登记的采购资金分配，避免重复计算付款。')
            alloc=self.store.get(purchase_id,db);v=alloc['data']
            if alloc['kind']!='cash_allocation' or v['status']!='active' or v['entry_id']!=cash['id'] or v['purchase_id']!=f['basis_id']:
                raise Conflict('资金分配不属于本采购或已经解除，请重新核对。')
            if self.finance.source(cash,db)!=v['source_fingerprint']:raise Conflict('采购资金依据已变化，请先重新核对资金分配。')
            self.finance.files.check(cash['id'],v['evidence_ids'],db)
            purchase=self.finance.purchase(f['basis_id'],AttachedStore(db,self.finance.people.admin))
            if v['purchase_revision']!=purchase['data']['procurement']['revision']:raise Conflict('采购需求已变化，请重新核对原资金分配。')
            return Decimal(v['amount'])-sum((Decimal(a['data']['amount']) for a in self.allocations(db,purchase_allocation=purchase_id)),Decimal(0))
        if purchase_id:raise Conflict('只有采购来源的应付单可引用采购资金分配。')
        return self.finance.available(cash,db)

    def candidates(self,row,db,query=''):
        if row['data']['status']!='active':return []
        result=[];f=row['data']['facts'];allowed={'payment','refund_in'} if f['direction']=='payable' else {'receipt','refund_out'}
        for cash in self.finance.all(db,'cash_entry'):
            g=cash['data']['facts']
            if g['direction'] not in allowed or g['currency']!=f['currency']:continue
            if norm(query) not in norm(g['reference']+' '+g['party']+' '+g['account']):continue
            refs=[a['id'] for a in self.finance.allocations(db,entry=cash['id'],purchase=f['basis_id'],active=True)] if f['basis_kind']=='purchase' else [None]
            for ref in refs:
                try:self.finance.source(cash,db);available=self.capacity(row,cash,db,ref)
                except (Conflict,Missing):continue
                if available>0:result.append({'entry':cash,'available':money(available),'purchase_allocation_id':ref,
                    'party_difference':norm(g['party'])!=norm(f['party'])})
        return result[:100]

    def detail(self,row,db,*,legal_db=None):
        d=row['data'];f=d['facts'];problems=[];source={};allocations=self.allocations(db,obligation=row['id'])
        terms={t['key']:{**t,'net':Decimal(0)} for t in f['terms']};paid=Decimal(0);refunded=Decimal(0)
        try:
            source=self.basis(f,db,legal_db=legal_db);self.claims(f,source,db,exclude=row['id'])
            if d['status']!='draft' and d['status']!='cancelled':
                if not d['confirmation']:raise Conflict('往来缺少确认依据，请先核对。')
                self.files.check(row['id'],d['confirmation']['evidence_ids'],db)
                if source['fingerprint']!=d['basis']['fingerprint']:raise Conflict('合同或采购依据已变化，请核对后保存往来变更。')
        except (Conflict,Missing,ValueError) as exc:problems.append(str(exc));source={**d['basis'],'error':str(exc)}
        entries=set()
        for a in allocations:
            v=a['data'];amount=Decimal(v['amount']);refund=employee_advance_return_rules.refund(v,row) if f.get('employee_category')=='loan' else v['direction'].startswith('refund_');entries.add(v['entry_id'])
            if refund:refunded+=amount
            else:paid+=amount
            if v['term_key'] in terms:terms[v['term_key']]['net']+=-amount if refund else amount
            else:problems.append('结算引用了不存在的分期，请先解除并核对。')
            try:
                cash=self.finance.entry(v['entry_id'],db)
                if self.finance.source(cash,db)!=v['source_fingerprint']:raise Conflict('结算的收付款依据已变化，请解除后重新核对。')
                self.files.check(row['id'],v['evidence_ids'],db)
                if self.capacity(row,cash,db,v.get('purchase_allocation_id'))<0:raise Conflict('资金被重复分配，请先核对其他占用。')
            except (Conflict,Missing,ValueError) as exc:problems.append(str(exc))
        for entry_id in entries:
            for refund in self.finance.refunds(db,entry_id):
                if f['basis_kind']=='purchase':
                    attributed=sum((Decimal(a['data']['amount']) for a in self.allocations(db,entry=refund['id']) if a['data'].get('purchase_allocation_id')),Decimal(0))
                    used=sum((Decimal(a['data']['amount']) for a in self.finance.allocations(db,entry=refund['id'],active=True)),Decimal(0))
                    if attributed<used or self.finance.available(refund,db)>0:problems.append('原收付款出现尚未核对完整的退款，请先关联退款或处理其他往来归属。')
                elif self.finance.available(refund,db)>0:
                    problems.append('原收付款出现尚未分配的退款，请先核对退款归属。')
        net=paid-refunded;remaining=Decimal(f['amount'])-net
        for t in terms.values():
            if not 0<=t['net']<=Decimal(t['amount']):problems.append('分期结算金额超出应结范围，请先核对。')
            t['remaining']=money(Decimal(t['amount'])-t['net']);t['net']=money(t['net'])
        noncash=obligation_noncash.summary(row,db)
        parts=[f,d.get('confirmation'),d['basis'],d['originals'],[(a['id'],a['version'],a['data']) for a in allocations]]
        if noncash['records']:parts.append({'non_cash':noncash['fingerprint_parts']})
        fingerprint=digest(parts)
        result={'obligation':row,'basis':source,'originals':self.files.metadata(row,db),'terms':list(terms.values()),'settlements':self.allocations(db,obligation=row['id'],active=False),
            'paid':money(paid),'refunded':money(refunded),'net':money(net),'remaining':money(remaining),'problems':list(dict.fromkeys(problems)),
            'fingerprint':fingerprint}
        obligation_noncash.apply(row,result,noncash)
        obligation_conclusion.apply(row,result,obligation_conclusion.summary(row,db))
        fingerprint=result['fingerprint']
        result['problems']=list(dict.fromkeys(result['problems']))
        result['closed_current']=d['status']=='closed' and not result['problems'] and Decimal(result['remaining'])==0 and d.get('closing',{}).get('fingerprint')==fingerprint
        return result

    def change(self,identifier,action,b,actor):
        self.finance.date_check(b.occurred_on)
        rules=[None];base_guard=office_access.guard()
        def guarded():
            current=base_guard()
            if rules[0]:office_access.check_rules(rules[0],current)
            return current
        def mutate(row,db):
            office_access.before(self,row,action,b,db)
            office_access.assert_mutable(row,action,db,getattr(b,'allocation_id',None))
            obligation_conclusion.assert_mutable(row,action,db)
            if base_guard:rules[0]=office_access.action_rules(row,action,db)
            self.row(identifier,db);d=deepcopy(row['data']);f=d['facts'];allocations=self.allocations(db,obligation=identifier)
            if b.occurred_on.isoformat()<f['booked_on'] or any(h['occurred_on']>b.occurred_on.isoformat() for h in d['history']):raise ValueError('办理日期不能早于发生日期或已登记的办理结果。')
            last_related=max(obligation_noncash.summary(row,db)['last_date'],obligation_conclusion.summary(row,db)['last_date'])
            if b.occurred_on.isoformat()<last_related:raise Conflict('本次办理日期不能早于原减免、终结及其更正，请核对后填写。')
            if len(d['history'])>=2000:raise Conflict('办理历史已达上限，请先核对归档方案。')
            evidence=self.files.check(identifier,b.evidence_ids,db)
            event=office_access.event({'action':action,'actor':actor,'at':now(),'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':evidence})
            if action=='reopen':
                if d['status']!='closed':raise Conflict('只有已结清往来需要重开。')
                event['previous_closing']=deepcopy(d.get('closing'))
                d['status']='active'
            elif action=='cancel':
                if d['status'] not in {'draft','active'} or allocations:raise Conflict('请先重开并解除全部结算，再取消错误登记；历史和真实资金不删除。')
                d['status']='cancelled'
            elif action in {'confirm','amend'}:
                if d['status'] not in ({'draft'} if action=='confirm' else {'draft','active'}):raise Conflict('请先重开往来，再核对变更。')
                if action=='amend':
                    updated=self.normalize(b.facts);self.finance.date_check(b.facts.booked_on)
                    if any(updated.get(k)!=f.get(k) for k in ('employee_id','employee_category')):
                        raise Conflict('员工和结算类别保留不变；错误归属请取消后另行登记。')
                    if b.facts.booked_on>b.occurred_on:raise ValueError('新发生日期不能晚于本次办理日期。')
                    if updated['code']!=f['code']:raise Conflict('往来编号保留不变；错误单据请取消后另建。')
                    if self.store.mode=='synthetic-only' and not updated['party'].startswith('测试'):raise ValueError('测试往来对方请以“测试”开头。')
                    if allocations and any(updated[k]!=f[k] for k in ['direction','party','currency','basis_kind','basis_id','basis_reference','booked_on']):
                        raise Conflict('已有结算时不能更换往来主体、方向或依据，请先解除结算。')
                    check=self.detail(row,db);net={t['key']:Decimal(t['net']) for t in check['terms']};keys={t['key'] for t in updated['terms']}
                    if any(a['data']['term_key'] not in keys for a in allocations) or any(Decimal(t['amount'])<net.get(t['key'],0) for t in updated['terms']):
                        raise Conflict('新分期不能删除已结算项或低于实际净结算额，请先核对退款或分配。')
                    event['before']={'facts':deepcopy(f),'basis':deepcopy(d['basis']),'confirmation':deepcopy(d['confirmation'])};f=updated;d['facts']=f
                source=self.basis(f,db);self.claims(f,source,db,exclude=identifier)
                if source['fingerprint']!=b.source_fingerprint:raise Conflict('依据版本已变化，请重新查看并核对后保存。')
                d.update(status='active' if action=='confirm' or d['status']=='active' else 'draft',basis=source,confirmation=deepcopy(event))
            else:
                if d['status']!='active':raise Conflict('请先确认或重开往来，再办理结算和跟进。')
                if action=='settle':
                    cash=self.finance.entry(str(b.entry_id),db);g=cash['data']['facts'];fingerprint=self.finance.source(cash,db)
                    if cash['version']!=b.entry_version:raise Conflict('收付款已变化，请重新核对。')
                    if g['occurred_on']>b.occurred_on.isoformat():raise ValueError('结算办理不能早于实际收付款日期。')
                    allowed={'payment','refund_in'} if f['direction']=='payable' else {'receipt','refund_out'}
                    if g['direction'] not in allowed or g['currency']!=f['currency']:raise Conflict('收支方向或币种与往来不符，请选择正确资金。')
                    if norm(f['party'])!=norm(g['party']) and len(b.party_exception)<2:raise Conflict('收付款对方不同，请核对主体关系并记录依据。')
                    purchase_id=str(b.purchase_allocation_id) if b.purchase_allocation_id else None
                    if b.amount>self.capacity(row,cash,db,purchase_id):raise Conflict('收付款可用金额不足，请核对其他往来或采购占用。')
                    if any(a['data']['entry_id']==cash['id'] and a['data']['term_key']==b.term_key for a in allocations):raise Conflict('这笔资金已分配到本期，请先解除原项再调整。')
                    check=self.detail(row,db);term=next((t for t in check['terms'] if t['key']==b.term_key),None)
                    if term is None:raise Conflict('分期不存在，请刷新后选择。')
                    if g['direction'].startswith('refund_'):
                        original=sum((Decimal(a['data']['amount']) for a in allocations if a['data']['entry_id']==g['parent_id'] and a['data']['term_key']==b.term_key),Decimal(0))
                        prior=sum((Decimal(a['data']['amount']) for a in allocations if a['data'].get('parent_id')==g['parent_id'] and a['data']['term_key']==b.term_key),Decimal(0))
                        if b.amount+prior>original:raise Conflict('退款超过本期原收付款的分配，请先核对原款归属。')
                    else:
                        if check['basis'].get('error') or check['basis']['fingerprint']!=d['basis']['fingerprint']:raise Conflict('往来依据已变化，请先核对并保存变更。')
                        if b.amount>Decimal(term['remaining']):raise Conflict('结算金额超过本期未结金额，请核对分期或退款。')
                    allocation=self._insert(db,'obligation_settlement',{**event,'obligation_id':identifier,'term_key':b.term_key,'entry_id':cash['id'],
                        'reference':g['reference'],'direction':g['direction'],'parent_id':g.get('parent_id'),'amount':money(b.amount),
                        'source_fingerprint':fingerprint,'purchase_allocation_id':purchase_id,'party_exception':b.party_exception,'status':'active'})
                    event['allocation_id']=allocation['id']
                elif action=='release':
                    allocation=self.store.get(str(b.allocation_id),db);v=deepcopy(allocation['data'])
                    if allocation['kind']!='obligation_settlement' or v['obligation_id']!=identifier or v['status']!='active':raise Conflict('未找到本往来的有效结算项，请刷新。')
                    if any(a['data'].get('parent_id')==v['entry_id'] and a['data']['term_key']==v['term_key'] for a in allocations):raise Conflict('原结算仍有本期退款，请先解除退款分配。')
                    v.update(status='released',release=deepcopy(event));self._replace(db,allocation,v,'obligation.release');event['allocation_id']=allocation['id']
                elif action=='followup':
                    if b.next_followup and not self.today()<b.next_followup<=self.today()+timedelta(days=3650):raise ValueError('下次跟进日期须晚于今天且在十年内。')
                    d['followups'].append({**event,'contact':b.contact,'outcome':b.outcome,'next_followup':b.next_followup.isoformat() if b.next_followup else None})
                elif action=='close':
                    check=self.detail(row,db)
                    if check['problems'] or Decimal(check['remaining'])!=0:raise Conflict('仍有未结金额或依据需要核对，不能结清。')
                    obligation_conclusion.require_final(row,check,db)
                    if b.occurred_on.isoformat()<max(check['noncash_last_date'],check['conclusion_last_date']):raise Conflict('结清日期不能早于相关非现金差额及其冲销，请重新核对日期。')
                    if b.check_fingerprint!=check['fingerprint']:raise Conflict('结算检查结果已变化，请刷新后重新核对。')
                    event['settlement_summary']={k:check[k] for k in ('fingerprint','net','cash_remaining','non_cash','refund_waived','unperformed_cancelled','remaining','final_conclusion_id')}
                    d.update(status='closed',closing={**event,**event['settlement_summary']})
                else:raise ValueError('不支持此往来办理动作。')
            d['history'].append(event);result=office_access.after(self,row,d,action,db)
            if rules[0] and result.get('office_contract_basis')!=office_access.contract_grant(row,db) and result.get('office_contract_basis'):
                rules[0]['admin']=True
            return result
        payload=[b.model_dump(mode='json'),actor]
        if office_access.guard():payload.append(office_access.signature())
        with self.lock:return self.store.change(identifier,b.version,'obligation.'+action,b.key,payload,mutate,guard=guarded if base_guard else None)

    def reminder_sources(self,db):
        result=[]
        for row in self.finance.all(db,'obligation'):
            d=row['data'];f=d['facts'];check=self.detail(row,db);live=d['status']=='active' or (d['status']=='closed' and not check['closed_current'])
            definitions=[];steps={}
            for i,t in enumerate(check['terms']):
                pending=live and (Decimal(t['remaining'])>0 or (bool(check['problems']) and i==0))
                definitions.append({'key':t['key'],'title':('复核往来依据' if check['problems'] else '跟进应收款' if f['direction']=='receivable' else '跟进应付款')+' · '+t['title']})
                steps[t['key']]={'due':t['due'],'notify_on':self.today().isoformat() if check['problems'] else (date.fromisoformat(t['due'])-timedelta(days=3)).isoformat(),
                    'status':'pending' if pending else 'done','history':[],'cycle':digest([t['amount'],t['net'],check['basis'],check['problems']])}
            follow=d['followups'][-1] if d['followups'] else None;follow_due=follow.get('next_followup') if follow else None
            # User term keys start with a letter; internal follow-up cannot shadow a term.
            definitions.append({'key':'_next_contact','title':'继续跟进往来回应'})
            steps['_next_contact']={'due':follow_due or f['booked_on'],'status':'pending' if live and follow_due else 'done','history':d['followups']}
            result.append({'id':row['id'],'data':{'title':f['party']+' · '+f['code'],'status':'active','definition':{'steps':definitions},'steps':steps,'history':[]}})
        return result
