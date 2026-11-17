"""Expense claims, explicit approval and evidence-backed payment attribution."""
from copy import deepcopy
from contextlib import nullcontext
from datetime import date,timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile,ZIP_DEFLATED
from typing import Annotated,Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Query
from fastapi.responses import Response
from pydantic import Field,model_validator
from core.contracts import Input
from core.store import Conflict,Missing,encoded
from core.record_evidence import RecordEvidence
from .service import Action,Amount,money,digest,now

ApprovedAmount=Annotated[Decimal,Field(ge=0,max_digits=14,decimal_places=2)]
MAX_ARCHIVE_BYTES=64*1024*1024


def norm(value):return ''.join(value.split()).casefold()


class Line(Input):
    key:str=Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    category:str=Field(min_length=2,max_length=80)
    expense_on:date
    merchant:str=Field(min_length=2,max_length=160)
    description:str=Field(min_length=2,max_length=500)
    amount:Amount
    receipt_id:UUID|None=None
    exception_reason:str=Field(default='',max_length=1000)
    merchant_exception:str=Field(default='',max_length=1000)

    @model_validator(mode='after')
    def evidence(self):
        if self.receipt_id is None and len(self.exception_reason)<2:raise ValueError('没有关联发票时，请说明原因并在报销单上传其他原始依据。')
        return self


class Facts(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{1,79}$')
    title:str=Field(min_length=2,max_length=160)
    claimant_kind:Literal['self','employee']
    claimant:str=Field(min_length=2,max_length=160)
    employee_id:UUID|None=None
    submitted_on:date
    due:date
    purpose:str=Field(min_length=2,max_length=1000)
    currency:Literal['CNY']='CNY'
    lines:list[Line]=Field(min_length=1,max_length=60)

    @model_validator(mode='after')
    def valid(self):
        if (self.claimant_kind=='employee')!=(self.employee_id is not None):raise ValueError('员工报销请选择员工；本人报销无需关联员工。')
        if len({v.key for v in self.lines})!=len(self.lines):raise ValueError('费用明细编号不能重复。')
        if any(v.expense_on>self.submitted_on for v in self.lines) or self.due<self.submitted_on:raise ValueError('报销日期不能早于费用发生日期，付款计划不能早于报销日期。')
        if sum(v.amount for v in self.lines)>Decimal('999999999999.99'):raise ValueError('报销总额超出范围，请核对金额。')
        return self


class Create(Input):
    key:str=Field(min_length=8,max_length=128)
    facts:Facts
    synthetic:bool=False


class Review(Action):
    check_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')


class Edit(Action):
    facts:Facts


class Decision(Input):
    key:str=Field(max_length=40)
    amount:ApprovedAmount
    reason:str=Field(default='',max_length=1000)


class Approval(Review):
    amounts:list[Decision]=Field(min_length=1,max_length=60)


class Settlement(Action):
    entry_id:UUID
    entry_version:int=Field(ge=1)
    amount:Amount
    party_exception:str=Field(default='',max_length=1000)


class Release(Action):
    allocation_id:UUID


class Reimbursements:
    domain='finance'
    reminder_kind='reimbursement_reminder'
    reminder_source_type='reimbursement'

    def _insert(self,db,kind,data):return self.finance.obligations._insert(db,kind,data)
    def _replace(self,db,row,data,action):return self.finance.replace(db,row,data,action)

    def reminder_sources(self,db):
        result=[]
        titles={'draft':'补齐报销材料','submitted':'核对并批准报销','returned':'补充退回的报销','approved':'核对报销付款','closed':'复核已办结报销','cancelled':'报销已取消'}
        for row in self.finance.all(db,'reimbursement'):
            d=row['data'];f=d['facts'];check=self.detail(row,db)
            pending=d['status']!='cancelled' and not check['closed_current']
            issue=bool(check['problems']) or d['status']=='closed' and not check['closed_current']
            result.append({'id':row['id'],'data':{'title':f['claimant']+' · '+f['code'],'status':'active',
                'definition':{'steps':[{'key':'_expense','title':'重新核对报销依据' if issue else titles[d['status']]}]},
                'steps':{'_expense':{'due':f['due'],'notify_on':self.today().isoformat() if issue else (date.fromisoformat(f['due'])-timedelta(days=3)).isoformat(),
                    'status':'pending' if pending else 'done','history':[],'cycle':digest([d['status'],check['fingerprint']])}},'history':[]}})
        return result
    def __init__(self,finance,auth):
        self.finance,self.store,self.lock,self.today=finance,finance.store,finance.lock,finance.today
        self.files=RecordEvidence(self.store,'reimbursement',self.lock)
        router=self.router=APIRouter(prefix='/reimbursements',dependencies=[Depends(auth.read)])
        self.files.routes(router,auth)
        @router.get('')
        def listing():
            with self.lock,self.store.connect() as db:return [self.detail(r,db) for r in self.finance.all(db,'reimbursement')]
        @router.post('')
        def create(body:Create,identity=Depends(auth.write)):return self.create(body,identity['username'])
        @router.get('/receipt-options')
        def options(query:str=Query(default='',max_length=80)):
            with self.lock,self.store.connect() as db:
                result=self.finance.purchases.sources.options('receipt',query)
                with self.finance.people.admin.connect() as admin_db:
                    for source in result['items']:
                        used=self.receipt_usage(source,db=db)+self.finance.purchases.allocated(admin_db,'receipt',source['id'],source)
                        source['unallocated']=money(max(Decimal(0),Decimal(source['total'])-used))
                return result
        @router.get('/employee-options')
        def employees():
            with self.lock:return [{'id':r['id'],'name':r['data']['name'],'code':r['data']['code']} for r in self.finance.people.people.list('employee')]
        @router.get('/{identifier}')
        def detail(identifier:str):
            with self.lock,self.store.connect() as db:return self.detail(self.row(identifier,db),db)
        @router.get('/{identifier}/candidates')
        def candidates(identifier:str,query:str=Query(default='',max_length=160)):
            with self.lock,self.store.connect() as db:return self.candidates(self.row(identifier,db),db,query)
        @router.get('/{identifier}/archive')
        def archive(identifier:str):
            with self.lock,self.store.connect() as db:
                row=self.row(identifier,db);raw=self.archive(row,db)
                return Response(raw,media_type='application/zip',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                    'Content-Disposition':'attachment; filename="reimbursement-'+row['data']['facts']['code']+'.zip"'})
        def register(action,model):
            @router.post('/{identifier}/'+action)
            def change(identifier:str,body:model,identity=Depends(auth.write)):return self.change(identifier,action,body,identity['username'])
        for action,model in [('edit',Edit),('submit',Review),('approve',Approval),('return',Action),('cancel',Action),
                             ('settle',Settlement),('release',Release),('close',Review),('reopen',Action)]:register(action,model)

    def row(self,identifier,db):return self.files.owner(identifier,db)

    @staticmethod
    def normalize(facts):
        value=facts.model_dump(mode='json')
        for line in value['lines']:line['amount']=money(line['amount'])
        return value

    def sources(self,f,*,employee=None):
        values={}
        if f['employee_id']:
            employee=employee if employee is not None else self.finance.people.people.get(f['employee_id'])
            if employee['id']!=f['employee_id']:raise Conflict('报销人与当前员工记录不一致，请重新选择员工。')
            if employee['kind']!='employee' or norm(employee['data']['name'])!=norm(f['claimant']):raise Conflict('报销人与员工名册不一致，请重新选择员工。')
            # A historical employee may claim incurred expenses; this does not change employment.
        for line in f['lines']:
            if line['receipt_id']:
                source=self.finance.purchases.sources.receipt(line['receipt_id'])
                if norm(source['party'])!=norm(line['merchant']) and len(line['merchant_exception'])<2:raise Conflict('费用商家与开票方不同，请填写关系依据。')
                values[line['key']]=source
        return values

    @staticmethod
    def same_receipt(a,b):
        return a['id']==b['id'] or (norm(a['label'])==norm(b['label']) and norm(a['party'])==norm(b['party']))

    def receipt_usage(self,source,*,db=None,exclude=None):
        if db is None:
            with self.lock,self.store.connect() as connection:return self.receipt_usage(source,db=connection,exclude=exclude)
        total=Decimal(0)
        for row in self.finance.all(db,'reimbursement'):
            d=row['data']
            if row['id']==exclude or d['status']=='cancelled':continue
            amounts={x['key']:x['amount'] for x in d['approval']['amounts']} if d.get('approval') else d.get('reserved_amounts',{})
            for line in d['facts']['lines']:
                old=d['sources'].get(line['key'])
                if old and self.same_receipt(source,old):total+=Decimal(amounts.get(line['key'],line['amount']))
        return total

    def claims(self,f,sources,db,exclude=None,amounts=None,*,admin_db=None):
        for row in self.finance.all(db,'reimbursement'):
            if row['id']!=exclude and norm(f['code'])==norm(row['data']['facts']['code']):raise Conflict('报销编号已登记，请打开原单。')
        # An offboarding workflow already holds the attached admin transaction.
        # Reuse its read participant; never open another BEGIN IMMEDIATE there.
        participant=nullcontext(admin_db) if admin_db is not None else self.finance.people.admin.connect()
        with participant as admin_db:
            for source in sources.values():
                requested=sum((Decimal((amounts or {}).get(line['key'],line['amount'])) for line in f['lines']
                    if line['key'] in sources and self.same_receipt(source,sources[line['key']])),Decimal(0))
                used=self.receipt_usage(source,db=db,exclude=exclude)+self.finance.purchases.allocated(admin_db,'receipt',source['id'],source)
                if used+requested>Decimal(source['total']):raise Conflict('发票可报销金额不足，请核对其他报销或采购占用，不要重复报销。')

    def create(self,b,actor):
        self.finance.date_check(b.facts.submitted_on);f=self.normalize(b.facts)
        if self.store.mode=='synthetic-only' and (not b.synthetic or not f['claimant'].startswith('测试')):raise ValueError('测试报销人请以“测试”开头，并确认使用虚构资料。')
        if self.store.mode=='production' and b.synthetic:raise ValueError('真实工作区不能混入测试资料。')
        def operation(db):
            sources=self.sources(f);self.claims(f,sources,db)
            identifier=str(uuid4());d={'facts':f,'sources':sources,'status':'draft','originals':[],'history':[],
                'approval':None,'approval_history':[],'created_by':actor,'created_at':now()}
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(identifier,'reimbursement',1,encoded(d),'reimbursement:'+norm(f['code'])))
            self.store.event(db,identifier,'created',1);return self.store.get(identifier,db)
        with self.lock:return self.store.command(b.key,['reimbursement.create',b.model_dump(mode='json'),actor],operation)

    def allocations(self,db,*,claim=None,entry=None,active=True):
        return [r for r in self.finance.all(db,'reimbursement_settlement') if (not active or r['data']['status']=='active')
            and (claim is None or r['data']['claim_id']==claim) and (entry is None or r['data']['entry_id']==entry)]

    def usage(self,db,identifier):return sum((Decimal(r['data']['amount']) for r in self.allocations(db,entry=identifier)),Decimal(0))

    def assert_unallocated(self,identifier,db):
        if self.allocations(db,entry=identifier):raise Conflict('收付款仍关联报销，请先重开报销并解除对应付款归属。')

    def detail(self,row,db,*,employee=None,admin_db=None):
        d=row['data'];f=d['facts'];problems=[];current={};allocations=self.allocations(db,claim=row['id'])
        amounts={x['key']:x['amount'] for x in d['approval']['amounts']} if d.get('approval') else None
        try:
            current=self.sources(f,employee=employee);self.claims(f,current,db,exclude=row['id'],amounts=amounts if amounts is not None else d.get('reserved_amounts'),admin_db=admin_db)
            if current!=d['sources']:raise Conflict('报销发票或员工资料已变化，请退回修改并重新核对批准。')
            if d.get('approval'):self.files.check(row['id'],d['approval']['evidence_ids'],db)
        except (Conflict,Missing,ValueError) as exc:problems.append(str(exc))
        paid=Decimal(0);refunded=Decimal(0);parents=set()
        for allocation in allocations:
            v=allocation['data']
            if v['direction']=='payment':paid+=Decimal(v['amount']);parents.add(v['entry_id'])
            else:refunded+=Decimal(v['amount'])
            try:
                cash=self.finance.entry(v['entry_id'],db)
                if self.finance.source(cash,db)!=v['source_fingerprint']:raise Conflict('报销付款依据已变化，请解除后重新核对。')
                self.files.check(row['id'],v['evidence_ids'],db)
                if self.finance.available(cash,db)<0:raise Conflict('收付款已重复分配，请核对其他占用。')
            except (Conflict,Missing,ValueError) as exc:problems.append(str(exc))
        for identifier in parents:
            for refund in self.finance.refunds(db,identifier):
                if self.finance.available(refund,db)>0:problems.append('报销原付款出现未分配退款，请核对退款归属。')
        requested=sum((Decimal(t['amount']) for t in f['lines']),Decimal(0))
        approved=sum((Decimal(t) for t in amounts.values()),Decimal(0)) if amounts is not None else None
        net=paid-refunded;remaining=approved-net if approved is not None else None
        result={'reimbursement':row,'originals':self.files.metadata(row,db),'sources':current,'problems':list(dict.fromkeys(problems)),
                'requested':money(requested),'approved':money(approved) if approved is not None else None,'paid':money(paid),
                'refunded':money(refunded),'net':money(net),'remaining':money(remaining) if remaining is not None else None,
                'settlements':self.allocations(db,claim=row['id'],active=False)}
        result['fingerprint']=digest([f,current,d.get('approval'),d.get('originals'),[(a['id'],a['version']) for a in allocations],result['problems']])
        result['closed_current']=d['status']=='closed' and not problems and remaining==0 and (d.get('closing') or {}).get('fingerprint')==result['fingerprint']
        return result

    def candidates(self,row,db,query=''):
        if row['data']['status'] in {'closed','cancelled'}:return []
        result=[];detail=self.detail(row,db);valid=row['data']['status']=='approved' and not detail['problems']
        parents={r['data']['entry_id'] for r in self.allocations(db,claim=row['id']) if r['data']['direction']=='payment'}
        for cash in self.finance.all(db,'cash_entry'):
            f=cash['data']['facts']
            if not ((f['direction']=='payment' and valid) or (f['direction']=='refund_in' and f.get('parent_id') in parents)):continue
            if norm(query) not in norm(f['reference']+' '+f['party']+' '+f['account']):continue
            try:self.finance.source(cash,db)
            except (Conflict,Missing,ValueError):continue
            available=self.finance.available(cash,db)
            if available>0:result.append({'entry':cash,'available':money(available),'party_difference':norm(f['party'])!=norm(row['data']['facts']['claimant'])})
        return result[:100]

    def archive(self,row,db):
        check=self.detail(row,db)
        if not check['closed_current']:raise Conflict('报销尚未办结或依据已变化，请重新核对后再下载结案包。')
        content={};total=0
        def add(name,raw):
            nonlocal total
            if name in content:return
            total+=len(raw)
            if total>MAX_ARCHIVE_BYTES:raise Conflict('结案材料超过单包容量，请保留原件并联系维护人员分包归档。')
            content[name]=raw
        add('claim.json',encoded(check).encode('utf-8'))
        def originals(owner,files):
            for original_id in owner['data'].get('originals',[]):
                meta,raw=files.read(owner['id'],original_id,db)
                suffix=PurePosixPath(meta['filename']).suffix.lower()
                add('originals/'+owner['id']+'/'+original_id+suffix,raw)
        originals(row,self.files)
        for identifier in sorted({a['data']['entry_id'] for a in check['settlements']}):
            cash=self.finance.entry(identifier,db);add('payments/'+identifier+'.json',encoded(cash).encode('utf-8'));originals(cash,self.finance.files)
        adapter=self.finance.purchases.sources
        for source in {v['id']:v for v in row['data']['sources'].values()}.values():
            with adapter.finance() as receipt_db:
                item=receipt_db.execute('SELECT * FROM receipts WHERE id=?',(source['id'],)).fetchone()
                if item is None:raise Conflict('发票来源不可读取，请先核对。')
                adapter.original(item)
                path=adapter.finance_root.joinpath(*PurePosixPath(item['evidence_path']).parts)
                with path.open('rb') as stream:raw=stream.read(32*1024*1024+1)
                if len(raw)!=item['byte_size'] or sha256(raw).hexdigest()!=item['sha256']:raise Conflict('原票在打包时发生变化，请重新核对后下载。')
                add('receipts/'+source['id']+path.suffix.lower(),raw)
        if self.detail(row,db)['fingerprint']!=check['fingerprint']:raise Conflict('报销依据在打包时发生变化，请重新打开核对。')
        manifest={'format':'reimbursement-archive/v1','claim_id':row['id'],'fingerprint':check['fingerprint'],
                  'files':{name:{'size':len(raw),'sha256':sha256(raw).hexdigest()} for name,raw in content.items()}}
        output=BytesIO()
        with ZipFile(output,'w',compression=ZIP_DEFLATED) as package:
            for name,raw in content.items():package.writestr(name,raw)
            package.writestr('manifest.json',encoded(manifest).encode('utf-8'))
        return output.getvalue()

    def change(self,identifier,action,b,actor):
        self.finance.date_check(b.occurred_on)
        def mutate(row,db):
            self.row(identifier,db);d=deepcopy(row['data']);f=d['facts'];before=d['status']
            if b.occurred_on.isoformat()<max([f['submitted_on'],*[h['occurred_on'] for h in d['history']]]):raise ValueError('办理日期不能早于报销日期或已有办理结果。')
            if len(d['history'])>=2000:raise Conflict('办理历史已达上限，请先核对归档安排。')
            evidence=self.files.check(identifier,b.evidence_ids,db)
            event={'action':action,'actor':actor,'at':now(),'occurred_on':b.occurred_on.isoformat(),'note':b.note,'evidence_ids':evidence}
            check=self.detail(row,db);allocations=self.allocations(db,claim=identifier)
            if action=='edit':
                if before not in {'draft','returned'}:raise Conflict('请先退回修改；已办结请先重新办理。')
                self.finance.date_check(b.facts.submitted_on);replacement=self.normalize(b.facts)
                if replacement['code']!=f['code']:raise Conflict('报销编号建立后不能更换，请保留原编号修改费用；错误申请可取消后另建。')
                if replacement['submitted_on']>b.occurred_on.isoformat():raise ValueError('更正办理日期不能早于新报销日期。')
                if self.store.mode=='synthetic-only' and not replacement['claimant'].startswith('测试'):raise ValueError('测试报销人请以“测试”开头。')
                if allocations and any(replacement[k]!=f[k] for k in ('claimant','claimant_kind','employee_id')):raise Conflict('已有付款归属，不能直接更换报销人，请先核对并解除资金归属。')
                sources=self.sources(replacement);self.claims(replacement,sources,db,exclude=identifier)
                event.update(before_facts=f,before_sources=d['sources']);d.update(facts=replacement,sources=sources,status='draft',approval=None)
                d.pop('reserved_amounts',None)
            elif action in {'submit','approve','close'}:
                expected={'submit':{'draft','returned'},'approve':{'submitted'},'close':{'approved'}}[action]
                if before not in expected:raise Conflict('当前报销状态不支持本操作，请刷新后按下一步办理。')
                if b.check_fingerprint!=check['fingerprint']:raise Conflict('报销依据已变化，请刷新后重新核对。')
                if check['problems']:raise Conflict(check['problems'][0])
                if action=='submit':
                    self.claims(f,d['sources'],db,exclude=identifier)
                    d.pop('reserved_amounts',None)
                    d.update(status='submitted',submission={**event,'fingerprint':check['fingerprint']})
                elif action=='approve':
                    amounts={v.key:money(v.amount) for v in b.amounts};reasons={v.key:v.reason for v in b.amounts}
                    if len(amounts)!=len(b.amounts) or set(amounts)!={v['key'] for v in f['lines']}:raise ValueError('请逐项核准所有费用，不要漏项或重复填写。')
                    for line in f['lines']:
                        amount=Decimal(amounts[line['key']])
                        if amount>Decimal(line['amount']):raise Conflict('核准金额不能超过申请金额，请退回修改原申请。')
                        if amount<Decimal(line['amount']) and len(reasons[line['key']])<2:raise ValueError('核减或不予报销的明细请说明原因。')
                    if sum(Decimal(v) for v in amounts.values())<=0:raise ValueError('没有核准费用，请退回补件或取消错误申请。')
                    self.claims(f,d['sources'],db,exclude=identifier,amounts=amounts)
                    d.update(status='approved',approval={**event,'amounts':[{'key':v.key,'amount':money(v.amount),'reason':v.reason} for v in b.amounts],
                        'facts':deepcopy(f),'sources':deepcopy(d['sources'])})
                else:
                    if check['remaining']!='0.00':raise Conflict('报销金额尚未结清，请核对部分付款、超付款或退款。')
                    d.update(status='closed',closing={**event,'fingerprint':check['fingerprint']})
            elif action=='return':
                if before not in {'submitted','approved'}:raise Conflict('仅待批准或待付款的报销可退回，已办结请先重新办理。')
                if d.get('approval'):
                    d['reserved_amounts']={v['key']:v['amount'] for v in d['approval']['amounts']}
                    d['approval_history'].append(d['approval'])
                d.update(status='returned',approval=None)
                # Returning invalidates approval, not allocations already released to another claim.
            elif action=='cancel':
                if before not in {'draft','returned','submitted','approved'} or allocations:raise Conflict('有付款归属或已办结的报销不能直接取消，请先重新办理并核对资金。')
                if d.get('approval'):d['approval_history'].append(d['approval'])
                d.update(status='cancelled',approval=None)
            elif action=='reopen':
                if before!='closed':raise Conflict('只有已办结的报销需要重新办理。')
                d['status']='approved'
            elif action=='settle':
                if before in {'closed','cancelled'}:raise Conflict('请先重新办理报销，再登记付款或退款归属。')
                cash=self.finance.entry(str(b.entry_id),db);g=cash['data']['facts'];fingerprint=self.finance.source(cash,db)
                if cash['version']!=b.entry_version:raise Conflict('收付款记录已变化，请重新选择。')
                if g['direction'] not in {'payment','refund_in'} or g['currency']!=f['currency']:raise Conflict('报销仅关联人民币付款或对应收到的退款。')
                if g['occurred_on']>b.occurred_on.isoformat():raise ValueError('办理日期不能早于实际收付款日期。')
                if norm(g['party'])!=norm(f['claimant']) and len(b.party_exception)<2:raise Conflict('收付款对方不是报销人，请填写代收付关系和核对依据。')
                if any(a['data']['entry_id']==cash['id'] for a in allocations):raise Conflict('本笔资金已关联此报销，请查看原分配或解除后重新登记。')
                if b.amount>self.finance.available(cash,db):raise Conflict('收付款可分配金额不足，请核对其他采购、往来或报销占用。')
                if g['direction']=='payment':
                    if before!='approved' or not d.get('approval'):raise Conflict('请先完成本人批准，再登记报销付款。')
                    if check['problems']:raise Conflict(check['problems'][0])
                    if b.amount>Decimal(check['remaining']):raise Conflict('本次付款超过核准未付金额，请核对实际归属。')
                else:
                    parent=sum((Decimal(a['data']['amount']) for a in allocations if a['data']['entry_id']==g['parent_id']),Decimal(0))
                    used=sum((Decimal(a['data']['amount']) for a in allocations if a['data'].get('parent_id')==g['parent_id']),Decimal(0))
                    if b.amount+used>parent:raise Conflict('退款超过本报销的原付款归属，请核对原款。')
                aid=str(uuid4());value={**event,'claim_id':identifier,'entry_id':cash['id'],'reference':g['reference'],'direction':g['direction'],
                    'parent_id':g.get('parent_id'),'source_fingerprint':fingerprint,'amount':money(b.amount),'party_exception':b.party_exception,'status':'active'}
                db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(aid,'reimbursement_settlement',1,encoded(value)));self.store.event(db,aid,'created',1);event['allocation_id']=aid
            elif action=='release':
                if before in {'closed','cancelled'}:raise Conflict('请先重新办理报销，再解除付款归属。')
                allocation=self.store.get(str(b.allocation_id),db);value=deepcopy(allocation['data'])
                if allocation['kind']!='reimbursement_settlement' or value.get('claim_id')!=identifier or value['status']!='active':raise Conflict('未找到本报销的有效付款归属，请刷新。')
                if value['direction']=='payment' and any(a['data'].get('parent_id')==value['entry_id'] for a in allocations):raise Conflict('原付款还关联退款，请先解除对应退款归属。')
                value.update(status='released',release=event);self.finance.replace(db,allocation,value,'reimbursement.release');event['allocation_id']=allocation['id']
            else:raise ValueError('不支持此报销动作。')
            d['history'].append({**event,'before':before,'after':d['status']});return d
        with self.lock:return self.store.change(identifier,b.version,'reimbursement.'+action,b.key,[b.model_dump(mode='json'),actor],mutate)
