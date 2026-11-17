"""Domain-local consumable lots and evidence-backed movements. No valuation or ordering."""
from copy import deepcopy
from datetime import date,datetime,timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends
from pydantic import Field,model_validator
from core.contracts import Input
from core.record_evidence import RecordEvidence
from core.store import Conflict,encoded
from core.erp_office_policy import OfficePolicy,actor_snapshot
from core.record_actor import recorded_actor
from people_domain.purchases import PurchaseCommand,Quantity,NonnegativeQuantity,Money,Plan,quantity,money


class Thresholds(Input):
    minimum:NonnegativeQuantity
    target:NonnegativeQuantity

    @model_validator(mode='after')
    def bounds(self):
        if self.target<self.minimum:raise ValueError('补货目标不能低于最低库存。')
        return self


class Create(Thresholds):
    key:str=Field(min_length=8,max_length=128)
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    title:str=Field(min_length=2,max_length=120)
    specification:str=Field(min_length=1,max_length=300)
    unit:str=Field(min_length=1,max_length=20)
    location:str=Field(min_length=1,max_length=160)
    synthetic:bool
    confirmed:Literal[True]


class Movement(PurchaseCommand):
    reference:str=Field(min_length=2,max_length=100)
    quantity:Quantity


class Opening(Movement):
    approval_reference:str=Field(min_length=2,max_length=300)


class Issue(Movement):
    lot_id:UUID
    recipient:str=Field(min_length=2,max_length=160)
    employee_id:UUID|None=None


class Return(Movement):
    issue_id:UUID


class Count(PurchaseCommand):
    reference:str=Field(min_length=2,max_length=100)
    lot_id:UUID
    counted:NonnegativeQuantity


class Approval(PurchaseCommand):
    approval_reference:str=Field(min_length=2,max_length=300)


class Configure(PurchaseCommand,Thresholds):
    location:str=Field(min_length=1,max_length=160)


class Replenish(Opening):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    due:date
    estimated_unit_price:Money


class Stock:
    reminder_source_type='stock'
    reminder_kind='stock_reminder'

    def __init__(self,service,auth):
        self.service,self.store,self.domain,self.today=service,service.admin,'admin',service.today
        self.office_policy=OfficePolicy(auth)
        self.files=RecordEvidence(self.store,'stock_item',service.lock)
        self.files.upload_guard=lambda row,db:self.scope(row)
        r=self.router=APIRouter(prefix='/api/admin/stock',dependencies=[Depends(auth.read)])
        self.files.routes(r,auth)
        @r.get('')
        def records():
            return [{**row,'data':{k:v for k,v in row['data'].items() if k not in {'history','lots','count_history'}},
                'quantity':self.total(row['data'])} for row in self.store.list('stock_item')]
        @r.post('')
        def create(body:Create,identity=Depends(auth.write)):return self.create(body,identity['username'])
        @r.get('/{identifier}')
        def detail(identifier:str):
            with self.service.lock,self.store.connect() as db:
                row=self.files.owner(identifier,db);task=row['data'].get('replenishment') or {}
                purchases=[self.store.get(ref,db) for ref in task.get('purchase_ids',[])]
                return {'item':row,'quantity':self.total(row['data']),'originals':self.files.metadata(row,db),
                    'purchases':[{'id':p['id'],'code':p['data']['code'],'status':p['data']['status']} for p in purchases]}
        def register(action,model):
            @r.post('/{identifier}/'+action)
            def change(identifier:str,body:model,identity=Depends(auth.write)):
                return self.change(identifier,action,body,identity['username'])
        for action,model in [('opening',Opening),('issue',Issue),('return',Return),('count',Count),
                ('resolve-count',Approval),('cancel-count',Approval),('configure',Configure),('replenish',Replenish)]:register(action,model)

    @staticmethod
    def total(d):return quantity(sum((Decimal(l['remaining']) for l in d['lots']),Decimal(0)))

    def _insert(self,db,kind,data):
        ref=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(ref,kind,1,encoded(data)))
        self.store.event(db,ref,'created',1);return self.store.get(ref,db)

    def _replace(self,db,row,data,action):
        db.execute('UPDATE records SET version=?,data=? WHERE id=?',(row['version']+1,encoded(data),row['id']))
        self.store.event(db,row['id'],action,row['version']+1);return self.store.get(row['id'],db)

    def low_stock(self,d):
        low=Decimal(self.total(d))<Decimal(d['minimum']);task=d.get('replenishment')
        if low and (not task or task['status']=='closed'):
            if task:d.setdefault('replenishment_history',[]).append(deepcopy(task))
            task={'id':str(uuid4()),'status':'open','due':self.today().isoformat(),'purchase_ids':[]};d['replenishment']=task
        if task:
            task['needed']=quantity(max(Decimal(0),Decimal(d['target'])-Decimal(self.total(d))))
            if not low and task['status']=='open':task.update(status='closed',closed_on=self.today().isoformat())

    def create(self,b,actor,*,guard=None,office_identity=None):
        guard=self.office_policy.guarded_catalog(office_identity,actor,guard)
        if (self.store.mode=='synthetic-only')!=b.synthetic:raise ValueError('资料模式不一致，请回到对应工作区。')
        if b.synthetic and not b.code.startswith('TEST-'):raise ValueError('测试耗材编号须以 TEST- 开头。')
        d=b.model_dump(mode='json',exclude={'key','synthetic','confirmed'});d.update(lots=[],history=[],originals=[],status='active',created_by=actor)
        self.low_stock(d)
        def operation(db):
            self.office_policy.catalog(office_identity,actor=actor)
            if self.office_policy.active():
                d.update(office_tenant_id=office_identity['tenant_id'],created_identity=actor_snapshot(office_identity),
                         created_at=datetime.now(timezone.utc).isoformat())
            if db.execute('SELECT 1 FROM records WHERE dedupe=?',(b.code,)).fetchone():raise Conflict('该编号已经登记，请查看原记录。')
            ref=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(ref,'stock_item',1,encoded(d),b.code))
            self.store.event(db,ref,'created',1);return self.store.get(ref,db)
        with self.service.lock:return self.store.command(b.key,['stock.create',b.model_dump(mode='json'),actor],operation,guard=guard)

    def scope(self,row):
        if self.office_policy.active() and row['data'].get('office_tenant_id',self.office_policy.auth.provider.tenant_id)!=self.office_policy.auth.provider.tenant_id:
            raise Conflict('库存品目不属于当前工作区，请重新选择。')

    def date_check(self,d,day):
        if day>self.today() or any(h['occurred_on']>day.isoformat() for h in d['history']):
            raise ValueError('日期不能晚于今天或早于已登记的库存事实。')
        if len(d['history'])>=2000:raise Conflict('本品目流水已达上限，请先核对归档方案。')

    @staticmethod
    def ready(d):
        if d.get('count',{}).get('status')=='pending':raise Conflict('存在待核准的盘点结果，请先处理，再办理出入库。')

    def event(self,d,action,b,actor,proof,before,owner,**details):
        d['history'].append({'id':str(uuid4()),'action':action,'occurred_on':b.occurred_on.isoformat(),
            'at':datetime.now(timezone.utc).isoformat(),'actor':actor,'note':b.note,'evidence_ids':proof,
            'evidence_owner':owner,'before':before,'after':self.total(d),**details})
        snapshot=recorded_actor(actor)
        if snapshot is not None:d['history'][-1]['actor_identity']=snapshot
        self.low_stock(d)

    @staticmethod
    def lot(d,ref):
        value=next((v for v in d['lots'] if v['id']==str(ref)),None)
        if not value:raise Conflict('入库批次不属于本耗材，请重新选择。')
        return value

    @staticmethod
    def adjust(lot,delta):
        value=Decimal(lot['remaining'])+Decimal(delta)
        if value<0:raise Conflict('本批次可用库存不足，请核对已领用、退货或盘点记录。')
        if value>Decimal('999999999.999'):raise ValueError('库存数量超过上限。')
        lot['remaining']=quantity(value)

    def proof_check(self,owner,refs,db):
        kind='purchase' if owner['type']=='purchase' else 'stock_item'
        return RecordEvidence(self.store,kind,self.service.lock).check(owner['id'],refs,db)

    def change(self,ref,action,b,actor,*,guard=None,office_identity=None):
        request_guard=guard
        if self.office_policy.active():
            with self.service.lock,self.store.connect() as db:hint=self.files.owner(ref,db)
            def scoped():
                request_guard();self.scope(hint)
            guard=scoped if request_guard is not None else None
        guard=self.office_policy.guarded_catalog(office_identity,actor,guard)
        def mutate(row,db):
            self.office_policy.catalog(office_identity,actor=actor);self.scope(row)
            self.files.owner(ref,db);d=deepcopy(row['data']);self.date_check(d,b.occurred_on)
            proof=self.files.check(ref,b.evidence_ids,db);before=self.total(d);owner={'type':'stock','id':ref};details={}
            if action not in {'resolve-count','cancel-count'}:self.ready(d)
            if hasattr(b,'reference'):
                if any(h.get('reference')==b.reference for h in d['history']):raise Conflict('该库存凭据编号已登记，请查看历史。')
                details['reference']=b.reference
            if action=='opening':
                if d['lots']:raise Conflict('已有入库批次，不能再次登记期初库存；差异请办理盘点。')
                d['lots'].append({'id':str(uuid4()),'remaining':quantity(b.quantity),'initial':quantity(b.quantity),
                    'source':owner,'evidence_ids':proof,'reference':b.reference})
                details.update(quantity=quantity(b.quantity),approval_reference=b.approval_reference,lot_id=d['lots'][0]['id'])
            elif action=='issue':
                lot=self.lot(d,b.lot_id);self.proof_check(lot['source'],lot['evidence_ids'],db)
                if b.employee_id and not self.service.employee_eligible(str(b.employee_id)):raise Conflict('领用员工不在职，请核对人员或登记实际接收部门。')
                self.adjust(lot,-b.quantity);details.update(quantity=quantity(b.quantity),lot_id=lot['id'],recipient=b.recipient,employee_id=str(b.employee_id) if b.employee_id else None)
            elif action=='return':
                issue=next((h for h in d['history'] if h['id']==str(b.issue_id) and h['action']=='issue'),None)
                if not issue:raise Conflict('未找到本耗材的原领用记录。')
                self.proof_check(issue['evidence_owner'],issue['evidence_ids'],db)
                returned=sum(Decimal(h['quantity']) for h in d['history'] if h['action']=='return' and h['issue_id']==str(b.issue_id))
                if returned+b.quantity>Decimal(issue['quantity']):raise Conflict('累计退还数量超过原领用数量。')
                lot=self.lot(d,issue['lot_id']);self.proof_check(lot['source'],lot['evidence_ids'],db);self.adjust(lot,b.quantity)
                details.update(quantity=quantity(b.quantity),lot_id=lot['id'],issue_id=issue['id'])
            elif action=='count':
                lot=self.lot(d,b.lot_id);self.proof_check(lot['source'],lot['evidence_ids'],db)
                if d.get('count'):d.setdefault('count_history',[]).append(deepcopy(d['count']))
                d['count']={'id':str(uuid4()),'status':'pending','lot_id':lot['id'],'expected':lot['remaining'],'counted':quantity(b.counted),
                    'evidence_ids':proof,'occurred_on':b.occurred_on.isoformat(),'reference':b.reference,'actor':actor,'note':b.note}
                details.update(lot_id=lot['id'],counted=quantity(b.counted))
            elif action in {'resolve-count','cancel-count'}:
                count=d.get('count')
                if not count or count['status']!='pending':raise Conflict('没有待核准的盘点结果。')
                self.files.check(ref,count['evidence_ids'],db);lot=self.lot(d,count['lot_id'])
                if lot['remaining']!=count['expected']:raise Conflict('盘点后库存已变化，请重新核对。')
                if action=='resolve-count':lot['remaining']=count['counted']
                count.update(status='resolved' if action=='resolve-count' else 'cancelled',approval_reference=b.approval_reference,
                    approval_evidence=proof,result=b.note,resolved_on=b.occurred_on.isoformat(),approved_by=actor)
                details.update(approval_reference=b.approval_reference,lot_id=lot['id'])
            elif action=='configure':
                details['previous_settings']={k:d[k] for k in ('minimum','target','location')}
                d.update(minimum=quantity(b.minimum),target=quantity(b.target),location=b.location)
                details['settings']={k:d[k] for k in ('minimum','target','location')}
            elif action=='replenish':details.update(self.replenish(ref,d,b,actor,proof,db))
            self.event(d,action,b,actor,proof,before,owner,**details)
            if self.office_policy.active():d['history'][-1]['actor_identity']=actor_snapshot(office_identity)
            return d
        with self.service.lock:return self.store.change(ref,b.version,'stock.'+action,b.key,[b.model_dump(mode='json'),actor],mutate,guard=guard)

    def validate_intakes(self,lines,db):
        versions={}
        for line in lines:
            if not line.stock_id:continue
            ref=str(line.stock_id)
            if ref in versions and versions[ref]!=line.stock_version:raise ValueError('同一耗材的核对版本不一致，请刷新。')
            row=self.files.owner(ref,db)
            self.scope(row)
            if row['version']!=line.stock_version:raise Conflict('耗材记录已变化，请重新选择。')
            versions[ref]=line.stock_version

    def purchase_receive(self,ref,p,receipt,source,stock_id,amount,b,actor,proof,db):
        row=self.files.owner(str(stock_id),db);d=deepcopy(row['data']);self.ready(d);self.date_check(d,b.occurred_on)
        self.scope(row)
        if source['unit']!=d['unit']:raise Conflict('采购计量单位与耗材不一致，请先核对单位，不能自动换算。')
        bound=p.setdefault('stock_bindings',{}).get(source['line_id'])
        if bound and bound!=row['id']:raise Conflict('此采购明细已绑定另一耗材，请核对原来源。')
        if len(d['lots'])>=500:raise Conflict('本品目入库批次已达上限，请先核对归档方案。')
        before=self.total(d);lot_id=str(uuid4());owner={'type':'purchase','id':ref}
        d['lots'].append({'id':lot_id,'remaining':quantity(amount),'initial':quantity(amount),'source':owner,
            'receipt_id':receipt['id'],'line_id':source['line_id'],'reference':receipt['reference'],'evidence_ids':proof})
        self.event(d,'purchase_receive',b,actor,proof,before,owner,quantity=quantity(amount),lot_id=lot_id,
            receipt_id=receipt['id'],line_id=source['line_id'])
        self._replace(db,row,d,'stock.purchase_receive');p['stock_bindings'][source['line_id']]=row['id']
        p.setdefault('stock_postings',[]).append({'receipt_id':receipt['id'],'line_id':source['line_id'],
            'stock_id':row['id'],'lot_id':lot_id,'quantity':quantity(amount),'occurred_on':b.occurred_on.isoformat(),'evidence_ids':proof})

    def purchase_reverse(self,ref,p,receipt,line,b,actor,proof,db,correction):
        posting=next((v for v in p.get('stock_postings',[]) if v['receipt_id']==receipt['id'] and v['line_id']==line.line_id),None)
        if not posting:raise Conflict('旧验收尚未登记耗材库存，请先核对并补登记，再办理退货或更正。')
        row=self.files.owner(posting['stock_id'],db);d=deepcopy(row['data']);self.ready(d);self.date_check(d,b.occurred_on)
        self.scope(row)
        lot=self.lot(d,posting['lot_id']);self.proof_check(lot['source'],lot['evidence_ids'],db);before=self.total(d)
        if lot['source']!={'type':'purchase','id':ref} or lot.get('receipt_id')!=receipt['id'] or lot.get('line_id')!=line.line_id:
            raise Conflict('库存批次与原验收来源不一致，请核对后再办理。')
        self.adjust(lot,-line.quantity)
        self.event(d,'receipt_correction' if correction else 'supplier_return',b,actor,proof,before,{'type':'purchase','id':ref},
            quantity=quantity(line.quantity),lot_id=lot['id'],reference=b.reference,receipt_id=receipt['id'])
        self._replace(db,row,d,'stock.receipt_correction' if correction else 'stock.supplier_return')

    def replenish(self,ref,d,b,actor,proof,db):
        self.low_stock(d);task=d.get('replenishment')
        if not task or task['status']!='open':raise Conflict('当前库存已达到最低要求，无需从低库存任务补货。')
        for pid in task['purchase_ids']:
            if self.store.get(pid,db)['data']['status'] not in {'cancelled','received','archived'}:raise Conflict('已有在办补货采购，请先继续或明确取消原单。')
        if b.due<b.occurred_on:raise ValueError('采购跟进日期不能早于办理日期。')
        if self.store.mode=='synthetic-only' and not b.code.startswith('TEST-'):raise ValueError('测试采购编号须以 TEST- 开头。')
        if db.execute('SELECT 1 FROM records WHERE dedupe=?',(b.code,)).fetchone():raise Conflict('采购编号已存在，请换用新的编号。')
        pid=str(uuid4());copied=[]
        for original_id in proof:
            original=self.store.get(original_id,db);value=deepcopy(original['data'])
            value.update(owner_id=pid,reason=('补货建单依据：'+b.note)[:1000],actor=actor,copy_source={'stock_id':ref,'original_id':original_id})
            copied.append(self._insert(db,'purchase_original',value)['id'])
        data={'code':b.code,'title':d['title'][:118]+'补货','category':'purchase','due':b.due.isoformat(),'amount':'0.00',
            'note':b.note[:500],'status':'requested','employee_id':None,'result':None,'originals':copied}
        plan=Plan(key=b.key,version=1,occurred_on=b.occurred_on,note=b.note,evidence_ids=copied,confirmed=True,
            purpose=b.note[:500],budget=money(b.quantity*b.estimated_unit_price),lines=[{'line_id':'stock','description':d['title'],
                'specification':d['specification'],'category':'consumable','quantity':b.quantity,'unit':d['unit'],'estimated_unit_price':b.estimated_unit_price}])
        self.service.purchases._plan(pid,data,plan,actor,copied,db)
        data['procurement']['stock_bindings']={'stock':ref}
        data['procurement']['history'].append({'action':'plan','actor':actor,'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':copied,
            'replenishment_source':{'stock_id':ref,'task_id':task['id']}})
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(pid,'purchase',1,encoded(data),b.code));self.store.event(db,pid,'stock.replenishment_created',1)
        task['purchase_ids'].append(pid)
        return {'purchase_id':pid,'quantity':quantity(b.quantity),'approval_reference':b.approval_reference}

    def reminder_sources(self,db):
        result=[]
        for row in [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='stock_item'")]:
            d=row['data'];definitions=[];states={}
            for key,title,value in [('low_stock','核对耗材补货',d.get('replenishment')),('count','核准耗材盘点结果',d.get('count'))]:
                if not value:continue
                definitions.append({'key':key,'title':title})
                states[key]={'due':value.get('due',value.get('occurred_on')),'status':'pending' if value['status'] in {'open','pending'} else 'done','history':[],'cycle':value['id']}
            if definitions:result.append({'id':row['id'],'data':{'title':d['title']+' · '+d['code'],'status':'active','definition':{'steps':definitions},'steps':states,'history':[]}})
        return result
