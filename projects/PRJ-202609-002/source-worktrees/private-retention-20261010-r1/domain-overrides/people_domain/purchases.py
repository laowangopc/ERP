"""Evidence-backed purchasing and delivery facts; no external ordering or payment."""
from copy import deepcopy
from datetime import date,datetime,timezone
from decimal import Decimal,ROUND_HALF_UP
from typing import Annotated,Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Query
from pydantic import Field,model_validator
from core.contracts import Input,Command
from core.record_evidence import RecordEvidence
from core.store import Conflict,encoded
from core.erp_office_policy import OfficePolicy, actor_snapshot, purchase_basis
from core.record_actor import record_actor
from core.office_spreadsheet import validate_business_original
from core.office_sheet_source import validate_source_import
from core.purchase_sources import require_same_receipt_basis,same_receipt_identity
from core.purchase_order_terms import (OrderTermsError, current_terms,
    effective_order_value, order_totals)

Quantity=Annotated[Decimal,Field(gt=0,le=10000,max_digits=8,decimal_places=3)]
NonnegativeQuantity=Annotated[Decimal,Field(ge=0,le=10000,max_digits=8,decimal_places=3)]
Money=Annotated[Decimal,Field(ge=0,max_digits=14,decimal_places=2)]


def money(value):
    value=Decimal(value).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
    if abs(value)>Decimal('999999999999.99'):raise ValueError('金额超过单笔采购上限，请分开核对。')
    return format(value,'.2f')


def quantity(value):
    return format(Decimal(value).normalize(),'f')


class PurchaseCommand(Command):
    note:str=Field(min_length=2,max_length=1000)
    occurred_on:date
    evidence_ids:list[UUID]=Field(min_length=1,max_length=10)
    confirmed:Literal[True]


class Line(Input):
    line_id:str=Field(pattern=r'^[a-zA-Z0-9_-]{1,32}$')
    description:str=Field(min_length=2,max_length=120)
    specification:str=Field(min_length=1,max_length=300)
    category:Literal['asset','consumable','service']
    quantity:Quantity
    unit:str=Field(min_length=1,max_length=20)
    estimated_unit_price:Money

    @model_validator(mode='after')
    def indivisible(self):
        if self.category=='asset' and self.quantity!=int(self.quantity):raise ValueError('单件资产的数量须为整数。')
        return self


class Plan(PurchaseCommand):
    purpose:str=Field(min_length=2,max_length=500)
    budget:Money
    currency:Literal['CNY']='CNY'
    lines:list[Line]=Field(min_length=1,max_length=50)


class Price(Input):
    line_id:str=Field(min_length=1,max_length=32)
    unit_price:Money


class Quote(PurchaseCommand):
    supplier:str=Field(min_length=2,max_length=160)
    reference:str=Field(min_length=2,max_length=100)
    valid_until:date
    prices:list[Price]=Field(min_length=1,max_length=50)


class Selection(PurchaseCommand):
    quote_id:UUID
    selection_reason:str=Field(min_length=2,max_length=1000)


class Approval(PurchaseCommand):
    approval_reference:str=Field(min_length=2,max_length=300)
    budget_exception:str=Field(default='',max_length=1000)


class Order(PurchaseCommand):
    reference:str=Field(min_length=2,max_length=100)
    due:date


class IntakeAsset(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    location:str=Field(min_length=1,max_length=160)
    serial:str=Field(default='',max_length=100)
    reuse_id:UUID|None=None
    reuse_version:int|None=Field(default=None,ge=1)

    @model_validator(mode='after')
    def explicit_reuse(self):
        if bool(self.reuse_id)!=bool(self.reuse_version):raise ValueError('重新登记原资产须同时核对资产与当前记录。')
        return self


class ReceivedLine(Input):
    line_id:str=Field(min_length=1,max_length=32)
    accepted:NonnegativeQuantity
    rejected:NonnegativeQuantity=Decimal('0')
    rejection_reason:str=Field(default='',max_length=500)
    assets:list[IntakeAsset]=Field(default_factory=list,max_length=200)
    stock_id:UUID|None=None
    stock_version:int|None=Field(default=None,ge=1)

    @model_validator(mode='after')
    def meaningful(self):
        if self.accepted+self.rejected<=0:raise ValueError('请填写本次实收或拒收数量。')
        if self.rejected and len(self.rejection_reason)<2:raise ValueError('拒收请填写原因。')
        if bool(self.stock_id)!=bool(self.stock_version):raise ValueError('耗材入库须同时核对品目与当前记录。')
        return self


class Receipt(PurchaseCommand):
    reference:str=Field(min_length=2,max_length=100)
    lines:list[ReceivedLine]=Field(min_length=1,max_length=50)


class AssetRef(Input):
    id:UUID
    version:int=Field(ge=1)


class ReturnedLine(Input):
    line_id:str=Field(min_length=1,max_length=32)
    quantity:Quantity
    assets:list[AssetRef]=Field(default_factory=list,max_length=200)


class Return(PurchaseCommand):
    receipt_id:UUID
    reference:str=Field(min_length=2,max_length=100)
    lines:list[ReturnedLine]=Field(min_length=1,max_length=50)


class ReceiptCorrection(Return):
    approval_reference:str=Field(min_length=2,max_length=300)


class StockPosting(PurchaseCommand):
    receipt_id:UUID
    line_id:str=Field(min_length=1,max_length=32)
    stock_id:UUID
    stock_version:int=Field(ge=1)


class WaivedLine(Input):
    line_id:str=Field(min_length=1,max_length=32)
    quantity:Quantity


class Waive(PurchaseCommand):
    approval_reference:str=Field(min_length=2,max_length=300)
    lines:list[WaivedLine]=Field(min_length=1,max_length=50)


class Reference(PurchaseCommand):
    reference_kind:Literal['contract','receipt']
    reference_id:UUID
    source_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')
    allocated_amount:Money=Field(gt=0)
    party_exception:str=Field(default='',max_length=1000)


class Unlink(PurchaseCommand):
    link_id:UUID


class Purchases:
    def __init__(self,service,auth):
        self.service,self.store=service,service.admin
        self.office_policy=OfficePolicy(auth)
        self.sources=None  # Injected local, read-only domain adapter; never supplied by the browser.
        self.finance=None
        self.files=RecordEvidence(self.store,'purchase',service.lock,validator=validate_business_original)
        self.files.upload_guard=self.office_policy.upload_state
        from people_domain.order_changes import (OrderChanges, Proposal, Approval as ChangeApproval,
            Result as ChangeResult, Withdrawal)
        self.order_changes=OrderChanges(self)
        self.router=APIRouter(prefix='/api/admin/purchases',dependencies=[Depends(auth.read)])
        self.files.routes(self.router,auth)

        @self.router.get('/{object_id}')
        def detail(object_id:str):
            with self.service.lock,self.store.connect() as db:
                row=self.files.owner(object_id,db)
                return {'purchase':row,'originals':self.files.metadata(row,db),'totals':self.totals(row['data'].get('procurement')),
                    'current_order':self.current_order(row['data'].get('procurement')),
                    'reference_checks':self.reference_checks(row),
                    'finance':self.finance.summary(row,db) if self.finance and row['data'].get('procurement') else None}

        @self.router.get('/{object_id}/reference-options')
        def reference_options(object_id:str,kind:Literal['contract','receipt'],q:str=Query(default='',max_length=80)):
            with self.store.connect() as db:
                self.files.owner(object_id,db)
                if self.sources is None:raise Conflict('业务来源尚未接通，请先检查工作台配置。')
                result=self.sources.options(kind,q.strip())
                for item in result['items']:
                    external=self.finance.reimbursements.receipt_usage(item) if kind=='receipt' and self.finance else Decimal(0)
                    item['unallocated']=money(Decimal(item['total'])-self.allocated(db,kind,item['id'],item)-external)
                return result

        def register(action,model):
            @self.router.post('/{object_id}/'+action)
            def operation(object_id:str,body:model,identity=Depends(auth.write)):
                return self.change(object_id,action,body,identity['username'])
        for action,model in [('plan',Plan),('quotes',Quote),('select',Selection),('approve',Approval),('order',Order),
                             ('receive',Receipt),('post-stock',StockPosting),('return',Return),('correct-receipt',ReceiptCorrection),('waive',Waive),('finish',PurchaseCommand),
                             ('reopen',PurchaseCommand),('cancel',PurchaseCommand),('link',Reference),('unlink',Unlink),('archive',PurchaseCommand)]:
            register(action,model)
        for action,model in [('propose-order-change',Proposal),('approve-order-change',ChangeApproval),
                             ('record-order-change',ChangeResult),('withdraw-order-change',Withdrawal)]:
            register(action,model)

    @staticmethod
    def source_occupations(db,kind,identifier,source=None):
        bound=db.execute("SELECT count(*) AS count,COALESCE(sum(length(CAST(data AS BLOB))),0) AS bytes FROM records WHERE kind='purchase'").fetchone()
        if bound['count']>5000 or bound['bytes']>64*1024*1024:
            raise Conflict('采购来源全历史超出本次核对容量，请保留原单并联系维护人员分批核对。')
        for row in db.execute("SELECT id,version,data FROM records WHERE kind='purchase'"):
            import json
            data=json.loads(row['data'])
            for link in data.get('procurement',{}).get('references',[]):
                same=link['source']['id']==identifier
                if source and kind=='receipt':
                    same=same or same_receipt_identity(link['source'],source)
                if link['status']=='active' and link['source']['kind']==kind and same:
                    value=Decimal(link['allocated_amount'])
                    if not value.is_finite() or value<0 or value>Decimal('999999999999.99') or value!=value.quantize(Decimal('.01')):
                        raise Conflict('原采购来源占用金额异常，请保留原单并核对金额。')
                    if source and kind=='receipt' and value>0:require_same_receipt_basis(source,link['source'])
                    yield {'record':{'id':row['id'],'kind':'purchase','version':row['version'],'data':data},
                        'link_id':link.get('id'),'amount':value}

    @staticmethod
    def allocated(db,kind,identifier,source=None):
        return sum((item['amount'] for item in Purchases.source_occupations(db,kind,identifier,source)),Decimal(0))

    def reference_checks(self,row):
        p=row['data'].get('procurement') or {};result=[]
        for link in p.get('references',[]):
            if link['status']!='active':continue
            reason='';current=None
            try:
                if self.sources is None:raise Conflict('业务来源暂不可读取，请稍后重新核对。')
                current=self.sources.read(link['source']['kind'],link['source']['id'])
                if link['revision']!=p['revision']:reason='采购需求已修改，请解除旧关联并按新需求重新核对。'
                elif current['fingerprint']!=link['source']['fingerprint']:reason='来源记录已变化，请打开原记录核对后重新关联。'
            except (Conflict,ValueError) as exc:reason=str(exc)
            result.append({'id':link['id'],'current':not bool(reason),'reason':reason})
        return result

    def _link(self,ref,d,b,actor,evidence,db):
        p=d['procurement']
        if d['status'] not in {'approved','ordered','receiving','received'}:
            raise Conflict('请先选用报价并批准采购，再关联业务来源。')
        if self.sources is None:raise Conflict('业务来源尚未接通，请先检查工作台配置。')
        source=self.sources.read(b.reference_kind,str(b.reference_id))
        if source['fingerprint']!=b.source_fingerprint:raise Conflict('所选来源已有变化，请重新查询并核对。')
        supplier=(p.get('order') or next(q for q in p['quotes'] if q['id']==p['selection']['quote_id']))['supplier']
        normalize=lambda text:''.join(text.split()).casefold()
        if normalize(source['party'])!=normalize(supplier) and len(b.party_exception)<2:
            raise Conflict('来源对方与采购供应商不同，请核对关系并填写例外依据。')
        refs=p.setdefault('references',[])
        if len(refs)>=200:raise Conflict('本采购关联历史已达上限，请先核对记录。')
        active=[v for v in refs if v['status']=='active' and v['source']['kind']==b.reference_kind]
        if any(v['source']['id']==str(b.reference_id) for v in active):raise Conflict('此来源已关联本采购，请核对原记录或先解除旧关联。')
        if sum(Decimal(v['allocated_amount']) for v in active)+b.allocated_amount>Decimal(d['amount']):
            raise Conflict('本类来源分配金额超过采购金额，请先核对采购变更或分配。')
        external=self.finance.reimbursements.receipt_usage(source) if b.reference_kind=='receipt' and self.finance else Decimal(0)
        if self.allocated(db,b.reference_kind,str(b.reference_id),source)+external+b.allocated_amount>Decimal(source['total']):
            raise Conflict('来源可分配金额不足，请核对其他采购或报销占用，不能重复分配。')
        refs.append({'id':str(uuid4()),'status':'active','revision':p['revision'],'source':source,
            'allocated_amount':money(b.allocated_amount),'party_exception':b.party_exception,'actor':actor,
            'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':evidence})

    def _unlink(self,ref,d,b,actor,evidence,db):
        p=d['procurement'];link=next((v for v in p.get('references',[]) if v['id']==str(b.link_id)),None)
        if not link or link['status']!='active':raise Conflict('该关联不存在或已解除，请刷新后核对。')
        link.update(status='removed',removal={'actor':actor,'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':evidence})

    @staticmethod
    def unique(items,field='line_id'):
        refs=[getattr(item,field) for item in items]
        if len(set(refs))!=len(refs):raise ValueError('同一明细或资产不能重复填写。')

    def totals(self,p):
        if not p:return {'lines':{},'accepted_value':'0.00'}
        try:
            return order_totals(p,self._original_totals)
        except OrderTermsError as exc:
            raise Conflict(str(exc)) from None

    @staticmethod
    def _original_totals(p):
        lines={line['line_id']:{'ordered':Decimal(line['quantity']),'accepted':Decimal(0),'returned':Decimal(0),'corrected':Decimal(0),'waived':Decimal(0)} for line in p['lines']}
        for receipt in p['receipts']:
            for item in receipt['lines']:lines[item['line_id']]['accepted']+=Decimal(item['accepted'])
        for returned in p['returns']:
            for item in returned['lines']:lines[item['line_id']]['returned']+=Decimal(item['quantity'])
        for corrected in p.get('receipt_corrections',[]):
            for item in corrected['lines']:lines[item['line_id']]['corrected']+=Decimal(item['quantity'])
        for waiver in p['waivers']:
            for item in waiver['lines']:lines[item['line_id']]['waived']+=Decimal(item['quantity'])
        total=Decimal(0);prices=(p.get('order') or {}).get('prices',{})
        for ref,line in lines.items():
            line['net']=line['accepted']-line['returned']-line['corrected'];line['remaining']=line['ordered']-line['net']-line['waived']
            line['value']=money(line['net']*Decimal(prices.get(ref,'0')))
            total+=Decimal(line['value'])
        return {'lines':{ref:{k:quantity(v) if k!='value' else v for k,v in line.items()} for ref,line in lines.items()},'accepted_value':money(total)}

    @staticmethod
    def current_order(p):
        if not p or not p.get('order'):return None
        try:
            return {**current_terms(p),'anticipated_net_value':effective_order_value(p)}
        except OrderTermsError as exc:
            raise Conflict(str(exc)) from None

    def check_order_change_basis(self,ref,p,db):
        try:
            self.order_changes.verify_basis(ref,p,db)
        except OrderTermsError as exc:
            raise Conflict(str(exc)) from None

    def _order_change(self,name,*args):
        try:
            return getattr(self.order_changes,name)(*args)
        except OrderTermsError as exc:
            raise Conflict(str(exc)) from None

    def _propose_order_change(self,*args):return self._order_change('propose',*args)
    def _approve_order_change(self,*args):return self._order_change('approve',*args)
    def _record_order_change(self,*args):return self._order_change('record',*args)
    def _withdraw_order_change(self,*args):return self._order_change('withdraw',*args)

    def change(self,object_id,action,body,actor,*,guard=None,office_identity=None,office_import=None):
        if self.office_policy.active():
            with self.service.lock,self.store.connect() as db:
                hint=self.files.owner(object_id,db)
            guard=self.office_policy.guarded('purchase',hint,action,office_identity,actor,guard)
            if action=='link':
                base_guard=guard
                def source_guard():
                    base_guard()
                    self.office_policy.purchase_source(body.reference_kind,body.reference_id,office_identity,hint)
                guard=source_guard
        def mutate(row,db):
            self.office_policy.authority('purchase',row,action,office_identity,actor=actor)
            source_authorization=self.office_policy.purchase_source(body.reference_kind,body.reference_id,office_identity,row) if action=='link' else None
            self.files.owner(object_id,db)
            d=deepcopy(row['data']);p=d.get('procurement')
            if body.occurred_on>self.service.today() or (p and any(h['occurred_on']>body.occurred_on.isoformat() for h in p['history'])):
                raise ValueError('办理日期不能晚于今天或早于已登记事实，请重新核对。')
            evidence=self.files.check(object_id,body.evidence_ids,db)
            if office_import is not None and action!='plan':raise ValueError('Excel 导入只用于核对采购需求。')
            if not p and action!='plan':raise Conflict('请先补齐采购需求明细。')
            if p and (d['status']=='archived' or p['financial_status']=='settled') and action!='archive':
                raise Conflict('采购已财务核对或归档，请先重开财务核对，再继续办理。')
            if p and len(p['history'])>=2000:raise Conflict('本采购记录已达办理上限，请核对后另行建单。')
            before={'status':d['status'],'amount':d['amount'],'revision':p['revision'] if p else 0}
            if self.office_policy.active() and action=='approve':
                submission=(p or {}).get('office_submission') or {}
                if submission.get('state')!='submitted' or submission.get('basis')!=purchase_basis(d):
                    raise Conflict('采购材料已有变化或尚未提交，请经办人重新核对后提交审批。')
            if self.office_policy.active() and action=='order':
                approval=(p or {}).get('approval') or {}
                if (approval.get('office_basis')!=purchase_basis(d) or approval.get('actor')==d['office_owner']['actor'] or
                    'REVIEWER' not in (approval.get('actor_identity') or {}).get('roles',[])):
                    raise Conflict('采购批准依据已有变化，请重新提交并由其他审批人审核。')
            with record_actor(actor_snapshot(office_identity) if self.office_policy.active() else None):
                getattr(self,'_'+action.replace('-','_'))(object_id,d,body,actor,evidence,db)
            p=d['procurement']
            if office_import is not None:
                sheet_import=validate_source_import(self.files,row,db,office_import,p['lines'],'purchase',evidence)
            if self.office_policy.active():
                snapshot=actor_snapshot(office_identity)
                ledger={'receive':'receipts','return':'returns','correct-receipt':'receipt_corrections',
                        'waive':'waivers','post-stock':'stock_postings'}.get(action)
                if ledger and p.get(ledger):p[ledger][-1]['actor_identity']=snapshot
                if action=='link':
                    p['references'][-1]['actor_identity']=snapshot
                    p['references'][-1]['source_authorization']=source_authorization
                if action=='unlink':
                    next(item for item in p['references'] if item['id']==str(body.link_id))['removal']['actor_identity']=snapshot
                field={'propose-order-change':'proposal','approve-order-change':'approval',
                       'record-order-change':'result','withdraw-order-change':'withdrawal'}.get(action)
                if field:
                    changed=p['order_changes'][-1] if action=='propose-order-change' else next(value for value in p['order_changes'] if value['id']==str(body.change_id))
                    if changed.get(field):changed[field]['actor_identity']=snapshot
            if self.office_policy.active() and action=='approve':
                p['approval'].update(office_basis=purchase_basis(d), actor_identity=actor_snapshot(office_identity),
                    submission=deepcopy(p['office_submission']),source_version=row['version'],
                    occurred_on=body.occurred_on.isoformat(),note=body.note)
            p['history'].append({'action':action,'actor':actor,'at':datetime.now(timezone.utc).isoformat(),
                'occurred_on':body.occurred_on.isoformat(),'note':body.note,'evidence_ids':evidence,'before':before,
                'after':{'status':d['status'],'amount':d['amount'],'revision':p['revision']},
                'details':body.model_dump(mode='json',exclude={'key','version','confirmed','note','evidence_ids'})})
            if self.office_policy.active():p['history'][-1]['actor_identity']=actor_snapshot(office_identity)
            if office_import is not None:p['history'][-1]['sheet_import']=sheet_import
            if any('sheet_import' in event for event in p['history']) and len(encoded(d).encode('utf-8'))>8*1024*1024:
                raise Conflict('本采购的原表核对历史已达容量上限，请保留记录并核对归档安排。')
            return d
        with self.service.lock:
            signature=[body.model_dump(mode='json'),actor]
            if office_import is not None:signature.append({'office_sheet_import':office_import})
            return self.store.change(object_id,body.version,'purchase.'+action,body.key,signature,mutate,guard=guard)

    def _submit_review(self,ref,d,b,actor,evidence,db):
        if d['status']!='requested':raise Conflict('请先返回需求核对，再提交审批。')
        p=d['procurement'];self._selected_quote(ref,p,db,b.occurred_on)
        self.files.check(ref,p['plans'][-1]['evidence_ids'],db)
        self.files.check(ref,p['selection']['evidence_ids'],db)
        old=p.get('office_submission')
        if old:p.setdefault('office_submission_history',[]).append(deepcopy(old))
        p['office_submission']={'state':'submitted','actor':actor,'basis':purchase_basis(d),
            'note':b.note,'occurred_on':b.occurred_on.isoformat(),'evidence_ids':evidence}

    def _return_review(self,ref,d,b,actor,evidence,db):
        if d['status'] not in {'requested','approved'}:raise Conflict('已下单采购请通过订单更正流程办理。')
        p=d['procurement'];submission=p.get('office_submission')
        if not submission:raise Conflict('采购尚未提交审批，请先由经办人核对。')
        p.setdefault('office_submission_history',[]).append(deepcopy(submission))
        p['office_submission']={**submission,'state':'returned','return_actor':actor,'return_note':b.note,
            'return_on':b.occurred_on.isoformat(),'return_evidence_ids':evidence}
        if p.get('approval'):p['approval_history'].append(deepcopy(p['approval']))
        p['approval']=None;d['status']='requested'

    def _withdraw_review(self,ref,d,b,actor,evidence,db):
        return self._return_review(ref,d,b,actor,evidence,db)

    def resume_delivery(self,row,b,actor,evidence):
        """Pure domain mutation; finance coordinator atomically retires settlement."""
        d=deepcopy(row['data']);p=d['procurement']
        if d['status'] not in {'received','archived'} or not p.get('delivery_result'):
            raise Conflict('只有已结束验收的采购可以重开；请查看当前办理进度。')
        if len(p['history'])>=2000:raise Conflict('本采购办理历史已达上限，请先核对。')
        dates=[h['occurred_on'] for h in p['history']]
        dates.extend(v.get('reopen',{}).get('occurred_on',v['occurred_on']) for v in p.get('reconciliation_history',[]))
        if p.get('reconciliation'):dates.append(p['reconciliation']['occurred_on'])
        if max(dates,default=p['delivery_result']['occurred_on'])>b.occurred_on.isoformat():
            raise ValueError('重开日期不能早于此前验收、核对或归档结果。')
        event={'action':'resume-delivery','actor':actor,'at':datetime.now(timezone.utc).isoformat(),'occurred_on':b.occurred_on.isoformat(),
            'note':b.note,'evidence_ids':evidence,'approval_reference':b.approval_reference,
            'before':{'status':d['status'],'financial_status':p['financial_status']},'after':{'status':'receiving','financial_status':'pending'}}
        p.setdefault('delivery_history',[]).append({'result':deepcopy(p['delivery_result']),'archive':deepcopy(p.get('archive')),'reopen':event})
        p.update(delivery_result=None,archive=None,financial_status='pending',reconciliation=None)
        p['history'].append(event);d['status']='receiving'
        return d

    def _plan(self,ref,d,b,actor,evidence,db):
        if d['status'] not in {'requested','approved'}:raise Conflict('已下单的采购不能改写需求，请登记退货或取消余量。')
        self.unique(b.lines)
        p=d.get('procurement') or {'revision':0,'plans':[],'quotes':[],'receipts':[],'returns':[],'waivers':[],
            'history':[],'approval_history':[],'financial_status':'pending'}
        if len(p['plans'])>=50:raise Conflict('需求版本已达上限，请核对记录。')
        if p.get('approval'):p['approval_history'].append(p['approval'])
        p.update(revision=p['revision']+1,purpose=b.purpose,budget=money(b.budget),currency=b.currency,
            lines=[v.model_dump(mode='json') for v in b.lines],selection=None,approval=None,order=None,stock_bindings={})
        total=money(sum((line.quantity*line.estimated_unit_price).quantize(Decimal('.01'),rounding=ROUND_HALF_UP) for line in b.lines))
        p['plans'].append({'revision':p['revision'],'lines':deepcopy(p['lines']),'purpose':b.purpose,'budget':p['budget'],
            'estimated_total':total,'actor':actor,'evidence_ids':evidence})
        d.update(procurement=p,status='requested',amount=total)

    def _selected_quote(self,ref,p,db,day):
        quote=next((q for q in p['quotes'] if p.get('selection') and q['id']==p['selection']['quote_id']),None)
        if not quote or quote['revision']!=p['revision']:raise Conflict('请重新选择当前需求的有效报价。')
        if date.fromisoformat(quote['valid_until'])<day:raise Conflict('所选报价已过有效期，请重新确认报价。')
        self.files.check(ref,quote['evidence_ids'],db)
        return quote

    def _quotes(self,ref,d,b,actor,evidence,db):
        p=d['procurement']
        if d['status']!='requested':raise Conflict('请先撤回尚未执行的批准，再补充或更换报价。')
        self.unique(b.prices)
        if {v.line_id for v in b.prices}!={v['line_id'] for v in p['lines']}:raise ValueError('报价须逐项覆盖当前需求，不能缺项或多项。')
        if b.valid_until<b.occurred_on:raise ValueError('报价有效期不能早于报价日期。')
        if len(p['quotes'])>=100:raise Conflict('报价已达本单上限，请核对历史。')
        if any(q['reference']==b.reference and q['supplier']==b.supplier and q['revision']==p['revision'] for q in p['quotes']):
            raise Conflict('同一供应商报价编号已经登记，请查看原报价。')
        prices={v.line_id:money(v.unit_price) for v in b.prices}
        total=money(sum(Decimal(money(Decimal(v['quantity'])*Decimal(prices[v['line_id']]))) for v in p['lines']))
        p['quotes'].append({'id':str(uuid4()),'revision':p['revision'],'supplier':b.supplier,'reference':b.reference,
            'valid_until':b.valid_until.isoformat(),'prices':prices,'total':total,'evidence_ids':evidence,'actor':actor})

    def _select(self,ref,d,b,actor,evidence,db):
        if d['status']!='requested':raise Conflict('只有待批准采购可以选择报价。')
        p=d['procurement'];p['selection']={'quote_id':str(b.quote_id),'reason':b.selection_reason,'actor':actor,'evidence_ids':evidence}
        quote=self._selected_quote(ref,p,db,self.service.today());d['amount']=quote['total']

    def _approve(self,ref,d,b,actor,evidence,db):
        if d['status']!='requested':raise Conflict('采购已处理，请刷新后核对。')
        p=d['procurement'];quote=self._selected_quote(ref,p,db,self.service.today())
        if Decimal(quote['total'])>Decimal(p['budget']) and len(b.budget_exception)<2:
            raise Conflict('所选报价超过预算，请明确登记本人核准的追加依据。')
        self.files.check(ref,p['plans'][-1]['evidence_ids'],db)
        self.files.check(ref,p['selection']['evidence_ids'],db)
        p['approval']={'actor':actor,'reference':b.approval_reference,'budget_exception':b.budget_exception,
            'quote_id':quote['id'],'revision':p['revision'],'amount':quote['total'],'evidence_ids':evidence}
        d.update(status='approved',amount=quote['total'])

    def _order(self,ref,d,b,actor,evidence,db):
        p=d['procurement']
        if d['status']!='approved' or not p.get('approval'):raise Conflict('请先选择报价并确认批准。')
        quote=self._selected_quote(ref,p,db,b.occurred_on)
        if b.due<b.occurred_on:raise ValueError('到货期限不能早于下单日期。')
        self.files.check(ref,p['approval']['evidence_ids'],db)
        self.files.check(ref,p['plans'][-1]['evidence_ids'],db)
        self.files.check(ref,p['selection']['evidence_ids'],db)
        if p['approval']['revision']!=p['revision'] or p['approval']['quote_id']!=quote['id']:raise Conflict('需求或报价已变更，请重新批准。')
        p['order']={'reference':b.reference,'due':b.due.isoformat(),'occurred_on':b.occurred_on.isoformat(),'supplier':quote['supplier'],
            'quote_id':quote['id'],'prices':deepcopy(quote['prices']),'total':quote['total'],'evidence_ids':evidence,'actor':actor}
        d.update(status='ordered',due=b.due.isoformat())

    def _open_delivery(self,ref,d,db):
        if d['status'] not in {'ordered','receiving'}:raise Conflict('请核对下单和验收状态；已结束验收不能继续改写。')
        p=d['procurement'];self.files.check(ref,p['order']['evidence_ids'],db)
        if any(value['status']=='recorded' for value in p.get('order_changes',[])):
            self.check_order_change_basis(ref,p,db)
        return p,self.totals(p)['lines']

    def _receive(self,ref,d,b,actor,evidence,db):
        p,totals=self._open_delivery(ref,d,db);self.unique(b.lines)
        current=self.current_order(p)
        if any(r['reference']==b.reference for r in p['receipts']):raise Conflict('该到货凭据已登记，请查看原验收。')
        if len(p['receipts'])>=200:raise Conflict('本单到货批次已达上限。')
        assets=[a for line in b.lines for a in line.assets];self.unique(assets,'code')
        if len(assets)>200:raise ValueError('一次最多登记 200 件资产，请分批验收。')
        self.service.stock.validate_intakes(b.lines,db)
        receipt={'id':str(uuid4()),'reference':b.reference,'occurred_on':b.occurred_on.isoformat(),
            'actor':actor,'evidence_ids':evidence,'note':b.note,'lines':[]}
        for line in b.lines:
            source=next((v for v in p['lines'] if v['line_id']==line.line_id),None)
            if not source:raise ValueError('到货明细不属于当前采购。')
            if line.accepted+line.rejected>Decimal(totals[line.line_id]['remaining']):raise Conflict('本次到货超过未交数量，请核对分批收货、退货和取消记录。')
            if source['category']=='asset':
                if line.accepted!=int(line.accepted) or line.rejected!=int(line.rejected) or len(line.assets)!=line.accepted:
                    raise ValueError('资产须逐件登记编号与位置，数量应与实收一致。')
            elif line.assets:raise ValueError('耗材或服务验收不能作为单件资产登记。')
            if source['category']=='consumable' and line.accepted and not line.stock_id:
                raise ValueError('耗材验收须选择库存品目；请先建立品目，再登记实收。')
            if source['category']!='consumable' and line.stock_id:raise ValueError('只有耗材明细可以登记耗材库存。')
            price=current['lines'][line.line_id]['future_unit_price']
            item={**line.model_dump(mode='json',exclude={'assets'}),'asset_ids':[],
                'accepted_value':money(line.accepted*Decimal(price))}
            if current['change_id']:
                item.update(unit_price=price,order_change_id=current['change_id'])
            for asset in line.assets:
                if self.store.mode=='synthetic-only' and not asset.code.startswith('TEST-'):raise ValueError('测试资产编号须以 TEST- 开头。')
                existing=db.execute('SELECT * FROM records WHERE dedupe=?',(asset.code,)).fetchone()
                prior=self.store.row(existing) if existing else None
                if prior:
                    if not asset.reuse_id or str(asset.reuse_id)!=prior['id'] or asset.reuse_version!=prior['version'] or prior['kind']!='asset' or prior['data']['status']!='receipt_corrected' or prior['data'].get('purchase_source',{}).get('purchase_id')!=ref:
                        raise Conflict('资产编号已经存在；仅本采购已更正验收登记的资产可核对后重新登记。')
                    self.service.assets.date_check(prior['data'],b.occurred_on)
                elif asset.reuse_id:raise Conflict('未找到可重新登记的原资产，请刷新核对。')
                asset_id=prior['id'] if prior else str(uuid4());data={**(deepcopy(prior['data']) if prior else {}),'code':asset.code,'title':source['description'],'category':'asset','due':d['due'],
                    'amount':price,'note':p['purpose'],'status':'available','employee_id':None,
                    'result':b.note,'location':asset.location,'serial':asset.serial,'condition':prior['data'].get('condition','working') if prior else 'working',
                    'purchase_source':{'purchase_id':ref,'line_id':line.line_id,'receipt_id':receipt['id'],'evidence_ids':evidence}}
                if current['change_id']:
                    data['purchase_source'].update(unit_price=price,order_change_id=current['change_id'])
                if prior:data.setdefault('source_history',[]).append(deepcopy(prior['data']['purchase_source']))
                self.service.assets.event(data,'receipt_reentered' if prior else 'fulfill',actor,b.note,{'status':prior['data']['status'] if prior else 'approved','employee_id':None,'location':prior['data'].get('location','') if prior else '', 'condition':data['condition']},
                    occurred_on=b.occurred_on.isoformat(),purchase_id=ref,receipt_id=receipt['id'])
                if current['change_id']:
                    data['asset_history'][-1].update(intake_amount=price,order_change_id=current['change_id'])
                if prior:self.service.assets._replace(db,prior,data,'purchase.receipt_reentered')
                else:
                    db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(asset_id,'asset',1,encoded(data),asset.code))
                    self.store.event(db,asset_id,'created',1)
                item['asset_ids'].append(asset_id)
            if source['category']=='consumable' and line.accepted:
                self.service.stock.purchase_receive(ref,p,receipt,source,line.stock_id,line.accepted,b,actor,evidence,db)
            receipt['lines'].append(item)
        p['receipts'].append(receipt);d['status']='receiving'

    @staticmethod
    def receipt_net(p,receipt,line):
        reversed_quantity=sum(Decimal(v['quantity']) for r in p['returns']+p.get('receipt_corrections',[])
            if r['receipt_id']==receipt['id'] for v in r['lines'] if v['line_id']==line['line_id'])
        return Decimal(line['accepted'])-reversed_quantity

    def _post_stock(self,ref,d,b,actor,evidence,db):
        p,_=self._open_delivery(ref,d,db)
        receipt=next((r for r in p['receipts'] if r['id']==str(b.receipt_id)),None)
        if not receipt:raise ValueError('请从本采购选择需要补登记库存的旧验收。')
        line=next((v for v in receipt['lines'] if v['line_id']==b.line_id),None)
        source=next((v for v in p['lines'] if v['line_id']==b.line_id),None)
        if not line or not source or source['category']!='consumable':raise ValueError('只有本采购的耗材验收可补登记库存。')
        if any(v['receipt_id']==receipt['id'] and v['line_id']==b.line_id for v in p.get('stock_postings',[])):
            raise Conflict('此验收明细已登记库存，不能重复入库。')
        amount=self.receipt_net(p,receipt,line)
        if amount<=0:raise Conflict('此验收明细已全部退货或更正，无需补登记库存。')
        self.files.check(ref,receipt['evidence_ids'],db)
        self.service.stock.validate_intakes([b],db)
        self.service.stock.purchase_receive(ref,p,receipt,source,b.stock_id,amount,b,actor,evidence,db)

    def _return(self,ref,d,b,actor,evidence,db):
        return self._reverse_receipt(ref,d,b,actor,evidence,db,correction=False)

    def _correct_receipt(self,ref,d,b,actor,evidence,db):
        return self._reverse_receipt(ref,d,b,actor,evidence,db,correction=True)

    def _reverse_receipt(self,ref,d,b,actor,evidence,db,*,correction):
        p,_=self._open_delivery(ref,d,db);self.unique(b.lines)
        reversed_records=p['returns']+p.get('receipt_corrections',[])
        if any(r['reference']==b.reference for r in reversed_records):raise Conflict('该退货或更正凭据已登记，请查看原记录。')
        receipt=next((r for r in p['receipts'] if r['id']==str(b.receipt_id)),None)
        if not receipt:raise ValueError('请从本采购已验收批次选择退货或更正来源。')
        self.files.check(ref,receipt['evidence_ids'],db)
        result={'id':str(uuid4()),'reference':b.reference,'receipt_id':receipt['id'],'occurred_on':b.occurred_on.isoformat(),
            'actor':actor,'note':b.note,'evidence_ids':evidence,'lines':[]}
        if correction:result['approval_reference']=b.approval_reference
        for line in b.lines:
            original=next((v for v in receipt['lines'] if v['line_id']==line.line_id),None)
            if not original:raise ValueError('退货或更正明细不属于所选到货批次。')
            returned=sum(Decimal(v['quantity']) for r in reversed_records if r['receipt_id']==receipt['id'] for v in r['lines'] if v['line_id']==line.line_id)
            if line.quantity>Decimal(original['accepted'])-returned:raise Conflict('退货或更正数量超过本批次尚可办理的实收数量。')
            self.unique(line.assets,'id')
            category=next(v['category'] for v in p['lines'] if v['line_id']==line.line_id)
            if category=='asset' and (line.quantity!=int(line.quantity) or len(line.assets)!=line.quantity):raise ValueError('退货或更正资产须逐件选择，数量应一致。')
            if category!='asset' and line.assets:raise ValueError('非资产明细不应选择资产。')
            if category=='consumable':self.service.stock.purchase_reverse(ref,p,receipt,line,b,actor,evidence,db,correction)
            for link in line.assets:
                asset=self.service.assets.asset(str(link.id),db);value=deepcopy(asset['data'])
                if str(link.id) not in original['asset_ids'] or value.get('purchase_source',{}).get('purchase_id')!=ref or value.get('purchase_source',{}).get('receipt_id')!=receipt['id'] or value.get('purchase_source',{}).get('line_id')!=line.line_id:
                    raise Conflict('所选资产不属于本次采购验收。')
                if asset['version']!=link.version or value['status']!='available' or value.get('inventory_id') or value.get('inventory_issue',{}).get('status')=='open' or value.get('disposal',{}).get('status') in {'requested','approved'}:
                    raise Conflict('资产状态已变化或尚未收回，请先处理领还、盘点或报废事项。')
                self.service.assets.date_check(value,b.occurred_on);before={k:value.get(k) for k in ('status','employee_id','location','condition')}
                event_kind='receipt_corrected' if correction else 'supplier_return'
                value.update(status='receipt_corrected' if correction else 'returned_to_supplier')
                value[event_kind]={'purchase_id':ref,'return_id':result['id'],'evidence_ids':evidence}
                self.service.assets.event(value,event_kind,actor,b.note,before,occurred_on=b.occurred_on.isoformat(),purchase_id=ref,return_id=result['id'])
                self.service.assets._replace(db,asset,value,'purchase.'+event_kind)
            result['lines'].append({**line.model_dump(mode='json',exclude={'assets'}),'asset_ids':[str(a.id) for a in line.assets]})
        p.setdefault('receipt_corrections' if correction else 'returns',[]).append(result)

    def _waive(self,ref,d,b,actor,evidence,db):
        p,totals=self._open_delivery(ref,d,db);self.unique(b.lines)
        for line in b.lines:
            if line.line_id not in totals or line.quantity>Decimal(totals[line.line_id]['remaining']):raise Conflict('取消数量超过当前未交数量，请核对收退货记录。')
            source=next(v for v in p['lines'] if v['line_id']==line.line_id)
            if source['category']=='asset' and line.quantity!=int(line.quantity):raise ValueError('资产取消数量须为整数。')
        p['waivers'].append({'id':str(uuid4()),'lines':[v.model_dump(mode='json') for v in b.lines],
            'approval_reference':b.approval_reference,'actor':actor,'note':b.note,'evidence_ids':evidence,'occurred_on':b.occurred_on.isoformat()})

    def _finish(self,ref,d,b,actor,evidence,db):
        if any(value['status'] in {'proposed','approved'} for value in d['procurement'].get('order_changes',[])):
            raise Conflict('尚有未结束的订单变更，请先登记实际结果或明确撤回后结束验收。')
        p,totals=self._open_delivery(ref,d,db)
        if any(Decimal(v['remaining']) for v in totals.values()):raise Conflict('仍有未交数量，请补齐到货或登记已核准的取消结果。')
        quote=next(q for q in p['quotes'] if q['id']==p['order']['quote_id'])
        for item in [p['plans'][-1],quote,p['selection'],p['approval']]:
            self.files.check(ref,item['evidence_ids'],db)
        for item in p['receipts']+p['returns']+p.get('receipt_corrections',[])+p['waivers']:
            self.files.check(ref,item['evidence_ids'],db)
        for receipt in p['receipts']:
            for line in receipt['lines']:
                source=next(v for v in p['lines'] if v['line_id']==line['line_id'])
                if source['category']=='consumable' and self.receipt_net(p,receipt,line)>0 and not any(
                    v['receipt_id']==receipt['id'] and v['line_id']==line['line_id'] for v in p.get('stock_postings',[])):
                    raise Conflict('有旧耗材验收尚未登记库存，请核对并补登记后再结束验收。')
        p['delivery_result']={'actor':actor,'note':b.note,'evidence_ids':evidence,'totals':self.totals(p),'occurred_on':b.occurred_on.isoformat()}
        d['status']='received'  # Delivery ended; financial settlement remains pending.

    def _reopen(self,ref,d,b,actor,evidence,db):
        p=d['procurement']
        if d['status']!='approved':raise Conflict('仅未下单的批准可以撤回；已发生事实请另行办理退货或更正。')
        p['approval_history'].append(p['approval']);p['approval']=None;d['status']='requested'
        if self.office_policy.active() and p.get('office_submission'):
            p.setdefault('office_submission_history',[]).append(deepcopy(p['office_submission']))
            p['office_submission']={**p['office_submission'],'state':'returned','return_actor':actor,
                'return_note':b.note,'return_on':b.occurred_on.isoformat(),'return_evidence_ids':evidence}

    def _cancel(self,ref,d,b,actor,evidence,db):
        if d['status'] not in {'requested','approved'}:raise Conflict('已下单采购请按实际结果办理退货或取消余量。')
        d['status']='cancelled'

    def _archive(self,ref,d,b,actor,evidence,db):
        if d['status']!='received' or self.finance is None:
            raise Conflict('请先完成到货验收与财务核对。')
        if (d['procurement'].get('reconciliation') or {}).get('occurred_on','')>b.occurred_on.isoformat():
            raise ValueError('归档日期不能早于财务核对结果。')
        if not self.finance.summary(self.store.get(ref,db),db)['settled_current']:
            raise Conflict('财务核对尚未完成或依据已变化，请重新核对后归档。')
        d['status']='archived';d['procurement']['archive']={'actor':actor,'note':b.note,'evidence_ids':evidence,'occurred_on':b.occurred_on.isoformat()}
