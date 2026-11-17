"""Evidence-backed money facts and procurement reconciliation, never bank execution.

Cashbook data belongs to finance/operations, separate from receipt truth and admin.
The integration's shared core supplies authentication, storage and original validation.
"""
from copy import deepcopy
from datetime import date,datetime,timezone
from decimal import Decimal
from hashlib import sha256
from typing import Annotated,Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends
from pydantic import Field,model_validator
from core.contracts import Input,Command
from core.store import Store,Conflict,Missing,encoded
from core.record_evidence import RecordEvidence
from core.attached_store import AttachedStore
from core.finance_accounts import FinanceAccounts, selection_payload, selection_facts, paired_selection
from core import cash_attribution
from core.erp_office_policy import OfficePolicy, actor_snapshot

Amount=Annotated[Decimal,Field(gt=0,max_digits=14,decimal_places=2)]
def money(value):return format(Decimal(value).quantize(Decimal('.01')),'.2f')
def digest(value):return sha256(encoded(value).encode('utf-8')).hexdigest()
def now():return datetime.now(timezone.utc).isoformat()


class CashFacts(Input):
    direction:Literal['payment','receipt','refund_in','refund_out']
    account:str=Field(min_length=2,max_length=80)
    account_id:UUID|None=None
    account_version:int|None=Field(default=None,ge=1,strict=True)
    reference:str=Field(min_length=2,max_length=120)
    party:str=Field(min_length=2,max_length=160)
    occurred_on:date
    amount:Amount
    currency:Literal['CNY']='CNY'
    purpose:str=Field(min_length=2,max_length=500)
    parent_id:UUID|None=None

    @model_validator(mode='after')
    def refund_parent(self):
        paired_selection(self.account_id,self.account_version)
        if self.direction.startswith('refund_') != bool(self.parent_id):
            raise ValueError('退款必须指定原收付款；普通收付款不要指定退款来源。')
        return self


class CashInput(CashFacts):
    key:str=Field(min_length=8,max_length=128)
    synthetic:bool=False


class Action(Command):
    note:str=Field(min_length=2,max_length=1000)
    occurred_on:date
    evidence_ids:list[UUID]=Field(min_length=1,max_length=10)
    confirmed:Literal[True]


class Correction(Action):
    facts:CashFacts


class Allocation(Action):
    purchase_id:UUID
    purchase_version:int=Field(ge=1)
    amount:Amount
    party_exception:str=Field(default='',max_length=1000)


class Release(Action):
    allocation_id:UUID


class Reconcile(Action):
    check_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')
    contract_exception:str=Field(default='',max_length=1000)
    invoice_exception:str=Field(default='',max_length=1000)


class DeliveryReopen(Action):
    approval_reference:str=Field(min_length=2,max_length=300)


class FinanceOperations:
    def __init__(self,root,auth,people,today,*,mode):
        self.office_policy=OfficePolicy(auth)
        self.store=Store(root,'finance',mode=mode,namespace='cashbook')
        self.people,self.purchases,self.today,self.lock=people,people.purchases,today,people.lock
        self.files=RecordEvidence(self.store,'cash_entry',self.lock)
        self.files.upload_guard=self.office_policy.cash_upload_state
        self.router=APIRouter(prefix='/api/finance-operations',dependencies=[Depends(auth.read)])
        self.accounts=FinanceAccounts(self,auth)
        self.router.include_router(self.accounts.router)
        from .bank import BankStatements
        self.bank=BankStatements(self,auth)
        self.router.include_router(self.bank.router)
        from .obligations import Obligations
        self.obligations=Obligations(self,auth)
        self.router.include_router(self.obligations.router)
        from .reimbursements import Reimbursements
        self.reimbursements=Reimbursements(self,auth)
        self.router.include_router(self.reimbursements.router)
        from .planning import FinancePlanning
        self.planning=FinancePlanning(self,auth)
        self.router.include_router(self.planning.router)
        from .handover_source import HandoverFollowup
        self.handovers=HandoverFollowup(self)
        self.router.include_router(self.handovers.router)
        cash=APIRouter(prefix='/entries',dependencies=[Depends(auth.read)])
        self.files.routes(cash,auth)
        @cash.get('')
        def entries():
            return [{'id':r['id'],'kind':r['kind'],'version':r['version'],'data':r['data']} for r in self.store.list('cash_entry')]
        @cash.post('')
        def create(body:CashInput,identity=Depends(auth.write)):return self.create(body,identity['username'])
        @cash.get('/{identifier}')
        def detail(identifier:str):
            with self.lock,self.store.connect() as db:
                row=self.entry(identifier,db)
                return {'entry':row,'originals':self.files.metadata(row,db),'allocations':self.allocations(db,entry=identifier)}
        def register(action,model):
            @cash.post('/{identifier}/'+action)
            def change(identifier:str,body:model,identity=Depends(auth.write)):
                return self.change(identifier,action,body,identity['username'])
        for action,model in [('confirm',Action),('void',Action),('correct',Correction),('allocate',Allocation),('release',Release)]:register(action,model)
        self.router.include_router(cash)
        @self.router.get('/export')
        def export():return self.store.export()
        @self.router.get('/purchases/{identifier}')
        def check(identifier:str):
            with self.lock,self.store.connect() as db:
                business=AttachedStore(db,people.admin);row=self.purchase(identifier,business)
                return self.check(row,db,business)
        @self.router.post('/purchases/{identifier}/reconcile')
        def reconcile(identifier:str,body:Reconcile,identity=Depends(auth.write)):
            return self.reconcile(identifier,body,identity['username'])
        @self.router.post('/purchases/{identifier}/reopen')
        def reopen(identifier:str,body:Action,identity=Depends(auth.write)):
            return self.reopen(identifier,body,identity['username'])
        @self.router.post('/purchases/{identifier}/reopen-delivery')
        def reopen_delivery(identifier:str,body:DeliveryReopen,identity=Depends(auth.write)):
            return self.reopen_delivery(identifier,body,identity['username'])

    def entry(self,identifier,db):return self.files.owner(identifier,db)
    @staticmethod
    def purchase(identifier,business):
        row=business.get(identifier)
        if row['kind']!='purchase' or not row['data'].get('procurement'):raise Missing('请先建立采购明细，再办理财务关联。')
        return row

    @staticmethod
    def all(db,kind):return [Store.row(r) for r in db.execute('SELECT * FROM records WHERE kind=?',(kind,))]

    def allocations(self,db,*,entry=None,purchase=None,active=False):
        return [r for r in self.all(db,'cash_allocation') if (entry is None or r['data']['entry_id']==entry)
            and (purchase is None or r['data']['purchase_id']==purchase) and (not active or r['data']['status']=='active')]

    def refunds(self,db,identifier):
        return [r for r in self.all(db,'cash_entry') if r['data']['facts'].get('parent_id')==identifier and r['data']['status']=='confirmed']

    def direct_usage(self,db,identifier):
        return self.obligations.direct_usage(db,identifier)+self.reimbursements.usage(db,identifier)+cash_attribution.usage(db,identifier)

    def available(self,cash,db):
        used=sum((Decimal(r['data']['amount']) for r in self.allocations(db,entry=cash['id'],active=True)),Decimal(0))
        return Decimal(cash['data']['facts']['amount'])-used-self.direct_usage(db,cash['id'])

    def source(self,row,db):
        d=row['data']
        if d['status']!='confirmed':raise Conflict('收付款尚未确认或已作更正作废，请先核对。')
        if not d.get('confirmation'):raise Conflict('缺少收付款确认依据，请先检查原记录。')
        self.accounts.check_snapshot(d.get('account_snapshot'),d['facts'])
        self.files.check(row['id'],d['confirmation']['evidence_ids'],db)
        return digest([d['facts'],d['status'],d['confirmation'],d.get('originals',[])])

    def date_check(self,value):
        if value>self.today():raise ValueError('日期不能晚于今天，请按实际发生日期登记。')

    @staticmethod
    def identity(facts):return digest([facts['account'].casefold(),facts['reference'].casefold()])

    def reserve_check(self,facts,db,exclude=None):
        identity=self.identity(facts)
        for row in self.all(db,'cash_entry'):
            if row['id']!=exclude and identity in {self.identity(row['data']['facts']),*row['data'].get('identity_keys',[])}:
                raise Conflict('该账户与流水编号已经登记，请查找原记录，不要重复建单。')
        return identity

    def create(self,b,actor,*,guard=None,office_identity=None):
        guard=self.office_policy.guarded_finance(office_identity,actor,guard)
        self.date_check(b.occurred_on)
        if self.store.mode=='synthetic-only' and (not b.synthetic or not b.party.startswith('测试')):
            raise ValueError('测试工作区只接收测试资料，对方名称请以“测试”开头。')
        if self.store.mode=='production' and b.synthetic:raise ValueError('当前为真实工作区，请勿混入测试资料。')
        selected=selection_payload(b.model_dump(mode='json',exclude={'key','synthetic'}));selected['amount']=money(b.amount)
        def operation(db):
            self.office_policy.finance(office_identity,actor=actor)
            if self.office_policy.active() and b.account_id is None:
                raise Conflict('请选择已登记的财务账户，再保存收付款。')
            snapshot=self.accounts.resolve(selected,db)
            facts=selection_facts(selected)
            identity=self.reserve_check(facts,db)
            if b.parent_id:self.parent_check(facts,db)
            identifier=str(uuid4());d={'facts':facts,'identity_keys':[identity],'status':'draft','originals':[],'created_by':actor,'created_at':now(),'history':[]}
            if self.office_policy.active():
                d.update(office_tenant_id=office_identity['tenant_id'],created_identity=actor_snapshot(office_identity))
            if snapshot is not None:d['account_snapshot']=snapshot
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(identifier,'cash_entry',1,encoded(d),identity));self.store.event(db,identifier,'created',1)
            return self.store.get(identifier,db)
        with self.lock:return self.store.command(b.key,['cash.create',selected,b.synthetic,actor],operation,guard=guard)

    def parent_check(self,f,db):
        parent=self.entry(f['parent_id'],db);pf=parent['data']['facts']
        if self.office_policy.active() and parent['data'].get('office_tenant_id',self.office_policy.auth.provider.tenant_id)!=self.office_policy.auth.provider.tenant_id:
            raise Conflict('原收付款不属于当前工作区，请返回列表重新选择。')
        self.source(parent,db)
        expected='payment' if f['direction']=='refund_in' else 'receipt'
        if pf['direction']!=expected or pf['party']!=f['party'] or pf['currency']!=f['currency'] or f['occurred_on']<pf['occurred_on']:
            raise Conflict('退款方向、对方、币种或日期与原收付款不一致，请先核对。')
        refunded=sum(Decimal(r['data']['facts']['amount']) for r in self.refunds(db,parent['id']))
        if refunded+Decimal(f['amount'])>Decimal(pf['amount']):raise Conflict('累计退款超过原收付款金额，请核对退款记录。')

    def change(self,identifier,action,b,actor,*,guard=None,office_identity=None):
        hint=None
        if self.office_policy.active():
            with self.lock,self.store.connect() as db:hint=self.entry(identifier,db)
        guard=self.office_policy.guarded_finance(office_identity,actor,guard,row=hint)
        self.date_check(b.occurred_on)
        def mutate(row,db):
            self.office_policy.finance(office_identity,actor=actor,row=row)
            self.entry(identifier,db);d=deepcopy(row['data']);f=d['facts']
            if b.occurred_on.isoformat()<f['occurred_on'] or any(h['occurred_on']>b.occurred_on.isoformat() for h in d['history']):
                raise ValueError('办理日期不能早于发生日期或已登记的办理结果。')
            proof=self.files.check(identifier,b.evidence_ids,db)
            before=d['status'];event={'action':action,'actor':actor,'at':now(),'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':proof}
            if self.office_policy.active():event['actor_identity']=actor_snapshot(office_identity)
            if len(d['history'])>=2000:raise Conflict('本记录办理历史已达上限，请先核对。')
            if action=='confirm':
                if d['status']!='draft':raise Conflict('此收付款已处理，请刷新后查看。')
                if f.get('parent_id'):self.parent_check(f,db)
                d['status']='confirmed';d['confirmation']=event
            elif action=='void':
                cash_attribution.assert_free(db,identifier)
                self.bank.assert_unmatched(identifier,db)
                self.obligations.assert_unallocated(identifier,db)
                self.reimbursements.assert_unallocated(identifier,db)
                if d['status'] not in {'draft','confirmed'}:raise Conflict('此记录已作更正作废，请勿重复操作。')
                if self.allocations(db,entry=identifier,active=True):raise Conflict('记录仍关联采购，请先重开财务核对并解除分配。')
                if self.refunds(db,identifier):raise Conflict('已有有效退款，请先核对和处理退款记录，不能直接作废原收付款。')
                d['status']='void';d['void']=event
            elif action=='correct':
                cash_attribution.assert_free(db,identifier)
                if self.office_policy.active() and b.facts.account_id is None:
                    raise Conflict('请选择已登记的财务账户，再保存更正。')
                self.bank.assert_unmatched(identifier,db)
                self.obligations.assert_unallocated(identifier,db)
                self.reimbursements.assert_unallocated(identifier,db)
                if d['status']!='void':raise Conflict('请先解除采购分配并更正作废，再补录正确事实。')
                selected=selection_payload(b.facts.model_dump(mode='json'));selected['amount']=money(b.facts.amount)
                snapshot=self.accounts.resolve(selected,db)
                facts=selection_facts(selected)
                self.date_check(b.facts.occurred_on)
                if b.facts.occurred_on>b.occurred_on:raise ValueError('更正办理日期不能早于更正后的资金发生日期。')
                if self.store.mode=='synthetic-only' and not facts['party'].startswith('测试'):
                    raise ValueError('测试工作区的对方名称请以“测试”开头。')
                if self.allocations(db,entry=identifier,active=True) or self.refunds(db,identifier):
                    raise Conflict('仍有有效采购分配或退款，请先核对并处理关联记录。')
                if facts.get('parent_id')==identifier:raise Conflict('退款不能关联自身，请选择原收付款。')
                if facts.get('parent_id'):self.parent_check(facts,db)
                reserved=self.reserve_check(facts,db,exclude=identifier)
                d.setdefault('corrections',[]).append({'facts':deepcopy(f),'confirmation':deepcopy(d.get('confirmation')),
                    'void':deepcopy(d.get('void')),'replacement':deepcopy(facts),'correction':deepcopy(event)})
                if d.get('account_snapshot') is not None:d['corrections'][-1]['account_snapshot']=deepcopy(d['account_snapshot'])
                if snapshot is None:d.pop('account_snapshot',None)
                else:d['account_snapshot']=snapshot
                d['identity_keys']=sorted({self.identity(f),reserved,*d.get('identity_keys',[])})
                d.update(facts=facts,status='draft',confirmation=None,void=None)
            elif action=='allocate':
                fingerprint=self.source(row,db)
                if f['direction'] not in {'payment','refund_in'}:raise Conflict('采购只关联向供应商付款或供应商退回的款项。')
                business=AttachedStore(db,self.people.admin);purchase=self.purchase(str(b.purchase_id),business);p=purchase['data']['procurement']
                self.office_policy.finance_purchase(purchase,office_identity,actor)
                if purchase['version']!=b.purchase_version:raise Conflict('采购记录已变化，请重新核对后关联。')
                if purchase['data']['status'] not in {'ordered','receiving','received'} or p['financial_status']=='settled':
                    raise Conflict('请先下单；已财务核对或归档的采购须先重开核对。')
                supplier=p['order']['supplier']
                if ''.join(supplier.split()).casefold()!=''.join(f['party'].split()).casefold() and len(b.party_exception)<2:
                    raise Conflict('收付款对方与采购供应商不同，请核对关系并填写例外依据。')
                used=self.allocations(db,entry=identifier,active=True)
                if any(r['data']['purchase_id']==purchase['id'] for r in used):raise Conflict('本流水已关联此采购，请先核对原分配或解除后重填。')
                if b.amount>self.available(row,db):raise Conflict('流水可分配金额不足，请核对其他采购、往来或报销占用。')
                if f['direction']=='refund_in':
                    parent_alloc=sum(Decimal(r['data']['amount']) for r in self.allocations(db,entry=f['parent_id'],purchase=purchase['id'],active=True))
                    all_refunds={r['id'] for r in self.refunds(db,f['parent_id'])}
                    used_refunds=sum(Decimal(r['data']['amount']) for r in self.allocations(db,purchase=purchase['id'],active=True) if r['data']['entry_id'] in all_refunds)
                    if used_refunds+b.amount>parent_alloc:raise Conflict('此采购退款分配超过原付款分配，请先核对原付款。')
                aid=str(uuid4());value={**event,'entry_id':identifier,'purchase_id':purchase['id'],'purchase_revision':p['revision'],
                    'source_fingerprint':fingerprint,'amount':money(b.amount),'status':'active','party_exception':b.party_exception}
                db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(aid,'cash_allocation',1,encoded(value)));self.store.event(db,aid,'created',1)
                event['allocation_id']=aid
            elif action=='release':
                allocation=self.store.get(str(b.allocation_id),db);v=deepcopy(allocation['data'])
                if allocation['kind']!='cash_allocation' or v.get('entry_id')!=identifier or v['status']!='active':raise Conflict('未找到本流水的有效分配，请刷新核对。')
                cash_attribution.assert_allocation_free(db,allocation['id'])
                self.obligations.assert_purchase_free(allocation['id'],db)
                business=AttachedStore(db,self.people.admin);purchase=self.purchase(v['purchase_id'],business)
                self.office_policy.finance_purchase(purchase,office_identity,actor)
                if purchase['data']['status']=='archived' or purchase['data']['procurement']['financial_status']=='settled':raise Conflict('采购已财务核对或归档，请先重开核对再解除分配。')
                if f['direction']=='payment':
                    refund_ids={r['id'] for r in self.refunds(db,identifier)}
                    if any(r['data']['entry_id'] in refund_ids for r in self.allocations(db,purchase=v['purchase_id'],active=True)):
                        raise Conflict('原付款仍有关联退款，请先解除退款分配。')
                v.update(status='released',release=event);self.replace(db,allocation,v,'allocation.release');event['allocation_id']=allocation['id']
            else:raise ValueError('不支持此收付款办理动作。')
            d['history'].append({**event,'before':before,'after':d['status']});return d
        payload=b.model_dump(mode='json')
        if action=='correct':payload['facts']=selection_payload(payload['facts'])
        with self.lock:return self.store.change(identifier,b.version,'cash.'+action,b.key,[payload,actor],mutate,guard=guard)

    def replace(self,db,row,data,action):
        version=row['version']+1
        changed=db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(version,encoded(data),row['id'],row['version']))
        if changed.rowcount!=1:raise Conflict('记录已变化，请刷新后重新核对。')
        self.store.event(db,row['id'],action,version)

    def purchase_order_context(self,row,business,db):
        from core.purchase_order_terms import applied_changes, recorded_change_context, OrderTermsError
        from core.record_evidence import unpack_original
        p=row['data']['procurement'];changes=applied_changes(p)
        if not changes:return None
        originals={}
        for change in changes:
            for name in ('proposal','approval','result'):
                refs=self.admin_evidence(row['id'],change[name]['evidence_ids'],business,db)
                for ref in refs:
                    originals[ref]=unpack_original(business.get(ref),row['id'],'purchase_original')[0]
        try:return recorded_change_context(p,originals)
        except OrderTermsError as exc:raise Conflict(str(exc)) from None

    def check(self,row,db,business):
        p=row['data']['procurement'];refs=self.allocations(db,purchase=row['id'],active=True);problems=[];paid=Decimal(0);refunded=Decimal(0);sources=[]
        try:order_context=self.purchase_order_context(row,business,db)
        except (Conflict,Missing,ValueError) as exc:
            problems.append(str(exc));order_context={'needs_source_review':str(exc)}
        if row['data']['status'] not in {'received','archived'}:problems.append('到货验收尚未结束，请先核对实收、退货和取消余量。')
        for h in p['history']:
            try:self.admin_evidence(row['id'],h['evidence_ids'],business,db)
            except (Conflict,Missing,ValueError) as exc:problems.append(str(exc))
        if p.get('reconciliation'):
            try:self.admin_evidence(row['id'],p['reconciliation']['evidence_ids'],business,db)
            except (Conflict,Missing,ValueError) as exc:problems.append(str(exc))
        for alloc in refs:
            v=alloc['data'];entry=self.entry(v['entry_id'],db);f=entry['data']['facts'];problem=''
            try:
                current=self.source(entry,db)
                self.files.check(entry['id'],v['evidence_ids'],db)
                if current!=v['source_fingerprint'] or v['purchase_revision']!=p['revision']:raise Conflict('采购或收付款依据已变化，请解除旧分配后重新核对。')
                if f['direction']=='payment':
                    paid+=Decimal(v['amount'])
                    for refund in self.refunds(db,entry['id']):
                        allocated=sum(Decimal(r['data']['amount']) for r in self.allocations(db,entry=refund['id'],active=True))
                        if allocated!=Decimal(refund['data']['facts']['amount']):raise Conflict('相关退款尚未分配完成，请先核对退款归属。')
                else:refunded+=Decimal(v['amount'])
            except (Conflict,Missing,ValueError) as exc:problem=str(exc);problems.append(problem)
            sources.append({'allocation_id':alloc['id'],'allocation_version':alloc['version'],'entry_id':entry['id'],'entry_version':entry['version'],
                'direction':f['direction'],'reference':f['reference'],'party':f['party'],'amount':v['amount'],'problem':problem})
        # Reference originals live in their source domains; no copies here.
        reference_checks=self.purchases.reference_checks(row)
        problems.extend(c['reason'] for c in reference_checks if not c['current'])
        expected=Decimal(self.purchases.totals(p)['accepted_value']);net=paid-refunded
        if net!=expected:problems.append('净付款与净验收金额不一致，请核对部分付款、退款和收退货。')
        amounts={kind:sum(Decimal(r['allocated_amount']) for r in p.get('references',[]) if r['status']=='active' and r['source']['kind']==kind) for kind in ('receipt','contract')}
        result={'purchase_id':row['id'],'purchase_version':row['version'],'status':row['data']['status'],'expected':money(expected),'paid':money(paid),'refunded':money(refunded),
            'net_paid':money(net),'difference':money(expected-net),'invoice_amount':money(amounts['receipt']),'contract_amount':money(amounts['contract']),
            'needs_invoice_exception':amounts['receipt']!=expected,'needs_contract_exception':amounts['contract']<expected,'problems':list(dict.fromkeys(problems)),
            'allocations':sources,'reference_checks':reference_checks}
        # Omit record version/status: reconciliation itself changes those. Include facts and allocation/source versions.
        basis=[p['revision'],p.get('order'),p.get('delivery_result'),p.get('references',[]),{k:v for k,v in result.items() if k not in {'purchase_version','status'}}]
        if order_context:basis.append(order_context)
        result['fingerprint']=digest(basis)
        last=p.get('reconciliation');result['settled_current']=bool(last and p['financial_status']=='settled' and last['fingerprint']==result['fingerprint'] and not problems)
        result['last_reconciliation']=last
        return result

    def summary(self,row,admin_db,*,read_only=False):
        service=self
        class AdminReader:
            def get(self,identifier):return service.people.admin.get(identifier,admin_db)
        connection=self.store.readonly if read_only else self.store.connect
        with self.lock,connection() as db:return self.check(row,db,AdminReader())

    def reconcile(self,identifier,b,actor,*,guard=None,office_identity=None):
        guard=self.office_policy.guarded_finance(office_identity,actor,guard)
        self.date_check(b.occurred_on)
        def operation(db):
            business=AttachedStore(db,self.people.admin);row=self.purchase(identifier,business);p=row['data']['procurement']
            self.office_policy.finance_purchase(row,office_identity,actor)
            if row['version']!=b.version:raise Conflict('采购记录已变化，请重新打开核对。')
            if row['data']['status']!='received' or p['financial_status']=='settled':raise Conflict('须在到货结束后核对；已经确认的结果请先重开。')
            check=self.check(row,db,business)
            if check['fingerprint']!=b.check_fingerprint:raise Conflict('核对依据已变化，请刷新金额和来源后再确认。')
            if check['problems']:raise Conflict(check['problems'][0])
            if check['needs_invoice_exception'] and len(b.invoice_exception)<2:raise Conflict('发票分配与净验收金额不一致，请补齐票据或记录本人核准的例外及依据。')
            if check['needs_contract_exception'] and len(b.contract_exception)<2:raise Conflict('合同分配未覆盖净验收金额，请关联或记录无需合同的核准依据。')
            dates=[h['occurred_on'] for h in p['history']]
            for allocation in self.allocations(db,purchase=identifier,active=True):
                entry=self.entry(allocation['data']['entry_id'],db)
                dates.extend(h['occurred_on'] for h in entry['data']['history'])
                dates.extend([entry['data']['facts']['occurred_on'],allocation['data']['occurred_on']])
            if max(dates,default=p['delivery_result']['occurred_on'])>b.occurred_on.isoformat():
                raise ValueError('财务核对日期不能早于采购、收付款或分配的办理结果。')
            # Access to the attached admin schema is restricted to validated purchase originals.
            original_ids=self.admin_evidence(identifier,b.evidence_ids,business,db)
            value={'id':str(uuid4()),'purchase_id':identifier,'fingerprint':check['fingerprint'],'totals':{k:check[k] for k in ('expected','paid','refunded','net_paid','invoice_amount','contract_amount')},
                'actor':actor,'at':now(),'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':original_ids,
                'contract_exception':b.contract_exception,'invoice_exception':b.invoice_exception,'status':'confirmed'}
            if self.office_policy.active():value['actor_identity']=actor_snapshot(office_identity)
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(value['id'],'purchase_reconciliation',1,encoded(value)));self.store.event(db,value['id'],'created',1)
            d=deepcopy(row['data']);d['procurement']['reconciliation']=value;d['procurement']['financial_status']='settled'
            business.change(row,d,'purchase.financial_reconcile');return self.store.get(value['id'],db)
        with self.lock:return self.store.command(b.key,['reconcile',identifier,b.model_dump(mode='json'),actor],operation,guard=guard)

    def admin_evidence(self,identifier,ids,business,db):
        # Reuse RecordEvidence validation while directing reads to the already attached participant.
        class Reader:
            def get(self,object_id,connection=None):return business.get(object_id)
        return RecordEvidence(Reader(),'purchase',self.lock).check(identifier,ids,db)

    def reopen_delivery(self,identifier,b,actor,*,guard=None,office_identity=None):
        guard=self.office_policy.guarded_finance(office_identity,actor,guard)
        self.date_check(b.occurred_on)
        def operation(db):
            business=AttachedStore(db,self.people.admin);row=self.purchase(identifier,business);p=row['data']['procurement']
            self.office_policy.finance_purchase(row,office_identity,actor)
            if row['version']!=b.version:raise Conflict('采购记录已变化，请重新打开核对。')
            proof=self.admin_evidence(identifier,b.evidence_ids,business,db)
            d=self.purchases.resume_delivery(row,b,actor,proof)
            event={'actor':actor,'at':now(),'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':proof,
                'approval_reference':b.approval_reference,'purchase_id':identifier,'previous_status':row['data']['status'],'status':'delivery_reopened'}
            if self.office_policy.active():event['actor_identity']=actor_snapshot(office_identity)
            if p['financial_status']=='settled':
                prior=self.store.get(p['reconciliation']['id'],db);value=deepcopy(prior['data'])
                if prior['kind']!='purchase_reconciliation' or value['status']!='confirmed' or value['purchase_id']!=identifier:
                    raise Conflict('此前核对记录不一致，请先检查财务记录。')
                value.update(status='reopened',reopen=event);self.replace(db,prior,value,'reconciliation.delivery_reopen')
                d['procurement'].setdefault('reconciliation_history',[]).append(value)
                event={**event,'previous_reconciliation_id':prior['id']}
            aid=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(aid,'purchase_amendment',1,encoded(event)))
            self.store.event(db,aid,'created',1);business.change(row,d,'purchase.delivery_reopen')
            return self.store.get(aid,db)
        with self.lock:return self.store.command(b.key,['reopen-delivery',identifier,b.model_dump(mode='json'),actor],operation,guard=guard)

    def reopen(self,identifier,b,actor,*,guard=None,office_identity=None):
        guard=self.office_policy.guarded_finance(office_identity,actor,guard)
        self.date_check(b.occurred_on)
        def operation(db):
            business=AttachedStore(db,self.people.admin);row=self.purchase(identifier,business);p=row['data']['procurement']
            self.office_policy.finance_purchase(row,office_identity,actor)
            if row['version']!=b.version:raise Conflict('采购记录已变化，请重新打开核对。')
            if p['financial_status']!='settled':raise Conflict('当前没有已确认的财务核对结果，无需重开。')
            prior=self.store.get(p['reconciliation']['id'],db);value=deepcopy(prior['data'])
            if b.occurred_on.isoformat()<max([value['occurred_on'],*[h['occurred_on'] for h in p['history']]]):
                raise ValueError('重开日期不能早于此前核对或归档结果。')
            value.update(status='reopened',reopen={'actor':actor,'at':now(),'occurred_on':b.occurred_on.isoformat(),'note':b.note,
                'evidence_ids':self.admin_evidence(identifier,b.evidence_ids,business,db)})
            if self.office_policy.active():value['reopen']['actor_identity']=actor_snapshot(office_identity)
            self.replace(db,prior,value,'reconciliation.reopen');d=deepcopy(row['data']);d['status']='received';d['procurement']['financial_status']='pending'
            d['procurement'].setdefault('reconciliation_history',[]).append(value);d['procurement']['reconciliation']=None
            business.change(row,d,'purchase.financial_reopen');return self.store.get(prior['id'],db)
        with self.lock:return self.store.command(b.key,['reopen',identifier,b.model_dump(mode='json'),actor],operation,guard=guard)
