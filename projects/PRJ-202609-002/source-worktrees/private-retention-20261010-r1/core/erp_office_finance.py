"""Account-bound bridge to the existing cashbook and atomic procurement reconciliation."""
from typing import Literal
from urllib.parse import quote, unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core.attached_store import AttachedStore
from core.finance_accounts import AccountCreate, AccountAction, AccountRename
from core.record_evidence import EvidenceUpload
from core.store import Conflict
from core.write_authority import protected_write


class OfficeFinance:
    def __init__(self, office):
        self.office=office;self.finance=office.finance;self.policy=office.policy;auth=office.auth
        self.router=APIRouter(prefix='/api/erp/office',dependencies=[Depends(auth.read)])
        router=self.router
        if self.policy.active() and any(getattr(getattr(native,'office_policy',None),'auth',None) is not auth
                                        for native in (self.finance,self.finance.accounts)):
            raise ValueError('platform finance mode requires account-bound cashbook/account implementations')

        @router.get('/finance/{collection}')
        def listing(collection:Literal['accounts','entries'],q:str=Query(default='',max_length=160),
                    before:UUID|None=None,limit:int=Query(default=25,ge=1,le=100),identity=Depends(auth.read)):
            self.require(identity)
            record_kind='finance_account' if collection=='accounts' else 'cash_entry'
            where="kind=? AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?)"
            args=[record_kind,identity['tenant_id']]
            with office.lock,self.finance.store.readonly() as db:
                if before:
                    row=db.execute('SELECT rowid FROM records WHERE id=? AND '+where,[str(before),*args]).fetchone()
                    if row is None:raise HTTPException(404,'列表位置已失效，请重新查询。')
                    where+=' AND rowid<?';args.append(row['rowid'])
                if q.strip():
                    fields=('$.code','$.name') if collection=='accounts' else ('$.facts.reference','$.facts.party','$.facts.account')
                    text="||' '||".join("coalesce(json_extract(data,'"+field+"'),'')" for field in fields)
                    where+=' AND instr(lower('+text+'),lower(?))>0';args.append(q.strip())
                rows=[self.finance.store.row(row) for row in db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
            return {'items':rows[:limit],'next':rows[limit-1]['id'] if len(rows)>limit else None,
                    'can_manage_accounts':'ADMIN' in identity['roles']}

        @router.post('/finance/accounts')
        def account_create(body:AccountCreate,request:Request,identity=Depends(auth.write)):
            self.require(identity,account_admin=True)
            return protected_write(auth,office.lock,request,identity,lambda guard:
                self.finance.accounts.create(body,identity['username'],guard=guard,office_identity=identity))

        @router.get('/finance/accounts/{record_id}')
        def account_detail(record_id:UUID,identity=Depends(auth.read)):
            self.require(identity)
            with office.lock,self.finance.store.readonly() as db:
                row=self.finance.accounts.account(str(record_id),db)
                self.policy.finance(identity,row=row)
                return {**row,'can_manage_accounts':'ADMIN' in identity['roles']}

        def account_action(action,model):
            @router.post('/finance/accounts/{record_id}/'+action)
            def change(record_id:UUID,body:model,request:Request,identity=Depends(auth.write)):
                self.require(identity,account_admin=True)
                return protected_write(auth,office.lock,request,identity,lambda guard:
                    self.finance.accounts.change(str(record_id),action,body,identity['username'],guard=guard,office_identity=identity))
        for action,model in [('rename',AccountRename),('pause',AccountAction),('resume',AccountAction)]:account_action(action,model)

        from finance_operations.service import CashInput, Action, Correction, Allocation, Release, Reconcile, DeliveryReopen

        @router.post('/finance/entries')
        def entry_create(body:CashInput,request:Request,identity=Depends(auth.write)):
            self.require(identity)
            return protected_write(auth,office.lock,request,identity,lambda guard:
                self.finance.create(body,identity['username'],guard=guard,office_identity=identity))

        @router.get('/finance/entries/{record_id}')
        def entry_detail(record_id:UUID,identity=Depends(auth.read)):
            return self.detail(str(record_id),identity)

        def cash_action(action,model):
            @router.post('/finance/entries/{record_id}/'+action)
            def change(record_id:UUID,body:model,request:Request,identity=Depends(auth.write)):
                self.require(identity)
                return protected_write(auth,office.lock,request,identity,lambda guard:
                    self.finance.change(str(record_id),action,body,identity['username'],guard=guard,office_identity=identity))
        for action,model in [('confirm',Action),('void',Action),('correct',Correction),('allocate',Allocation),('release',Release)]:cash_action(action,model)

        @router.post('/finance/entries/{record_id}/originals')
        async def upload(record_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),
                         x_file_name:str=Header(),x_change_reason:str=Header(),identity=Depends(auth.write)):
            self.require(identity)
            if request.headers.get('content-type')!='application/octet-stream':
                raise HTTPException(415,'请选择资金原件后上传。')
            try:
                body=EvidenceUpload(key=x_command_key,version=x_record_version,
                    filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):
                raise HTTPException(422,'请核对文件名和上传说明。') from None
            raw=await request.body()
            return await run_in_threadpool(lambda:protected_write(auth,office.lock,request,identity,lambda guard:
                self.finance.files.upload(str(record_id),body,raw,identity['username'],
                    guard=self.policy.guarded_finance(identity,identity['username'],guard))))

        @router.get('/finance/entries/{record_id}/originals/{original_id}')
        def original(record_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with office.lock,self.finance.store.readonly() as db:
                row=self.finance.entry(str(record_id),db);self.policy.finance(identity,row=row)
                meta,raw=self.finance.files.read(str(record_id),str(original_id),db)
            auth.read(request);self.require(identity)
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        @router.get('/reimbursement/{record_id}/payment-options')
        def reimbursement_candidates(record_id:UUID,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.require(identity)
            with office.lock,self.finance.store.readonly() as db:
                row=self.finance.reimbursements.row(str(record_id),db);self.policy.read(row,identity)
                return [item for item in self.finance.reimbursements.candidates(row,db,q)
                        if item['entry']['data'].get('office_tenant_id',identity['tenant_id'])==identity['tenant_id']]

        @router.get('/purchase/{record_id}/finance')
        def purchase_check(record_id:UUID,identity=Depends(auth.read)):
            self.require(identity)
            with office.lock,self.finance.store.connect() as db:
                business=AttachedStore(db,office.people.admin);row=self.finance.purchase(str(record_id),business)
                self.policy.finance_purchase(row,identity,identity['username'])
                return self.finance.check(row,db,business)

        @router.get('/purchase/{record_id}/payment-options')
        def purchase_candidates(record_id:UUID,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.require(identity)
            with office.lock,self.finance.store.connect() as db:
                business=AttachedStore(db,office.people.admin);row=self.finance.purchase(str(record_id),business)
                self.policy.finance_purchase(row,identity,identity['username'])
                records=db.execute("SELECT * FROM records WHERE kind='cash_entry' AND json_extract(data,'$.status')='confirmed' AND json_extract(data,'$.facts.direction') IN ('payment','refund_in') AND instr(lower(json_extract(data,'$.facts.reference')||' '||json_extract(data,'$.facts.party')),lower(?))>0 ORDER BY rowid DESC LIMIT 100",(q.strip(),))
                result=[]
                for raw in records:
                    cash=self.finance.store.row(raw)
                    try:
                        self.policy.finance(identity,row=cash);self.finance.source(cash,db)
                        available=self.finance.available(cash,db)
                        if available<=0:continue
                        result.append({'entry':cash,'available':format(available,'.2f')})
                    except (Conflict,ValueError):continue
                return result

        def purchase_action(action,model,handler):
            @router.post('/purchase/{record_id}/finance/'+action)
            def change(record_id:UUID,body:model,request:Request,identity=Depends(auth.write)):
                self.require(identity)
                with office.lock:
                    row=office.people.admin.get(str(record_id));self.policy.finance_purchase(row,identity,identity['username'])
                return protected_write(auth,office.lock,request,identity,lambda guard:
                    handler(str(record_id),body,identity['username'],guard=guard,office_identity=identity))
        for action,model,handler in [('reconcile',Reconcile,self.finance.reconcile),('reopen',Action,self.finance.reopen),
                                      ('reopen-delivery',DeliveryReopen,self.finance.reopen_delivery)]:
            purchase_action(action,model,handler)

    def require(self,identity,*,account_admin=False):
        self.office.require()
        self.policy.finance(identity,account_admin=account_admin)

    def detail(self,record_id,identity):
        self.require(identity)
        with self.office.lock,self.finance.store.readonly() as db:
            row=self.finance.entry(record_id,db);self.policy.finance(identity,row=row)
            return {'entry':row,'originals':self.finance.files.metadata(row,db),
                'purchase_allocations':self.finance.allocations(db,entry=record_id),
                'reimbursement_allocations':self.finance.reimbursements.allocations(db,entry=record_id,active=False),
                'available':format(self.finance.available(row,db),'.2f'),
                'can_upload':row['data']['status'] in {'draft','void'}}
