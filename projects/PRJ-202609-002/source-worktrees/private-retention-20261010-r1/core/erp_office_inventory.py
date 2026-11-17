"""Shared stock catalog plus source-scoped procurement asset/lot observations."""
from copy import deepcopy
from typing import Literal
from urllib.parse import quote,unquote
from uuid import UUID

from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core.record_evidence import EvidenceUpload
from core.store import Conflict
from core.write_authority import protected_write

PUBLIC_STOCK=('code','title','specification','unit','location','minimum','target','status')
PUBLIC_ASSET=('code','title','status','location','serial','condition')


def public_event(event):
    return {key:deepcopy(event[key]) for key in ('action','actor','actor_identity','occurred_on','at','note',
            'quantity','reference','receipt_id','line_id','lot_id','return_id') if key in event}


class OfficeInventory:
    def __init__(self,office):
        self.office=office;self.stock=office.people.stock;self.policy=office.policy;auth=office.auth
        if self.policy.active() and getattr(getattr(self.stock,'office_policy',None),'auth',None) is not auth:
            raise ValueError('platform inventory requires the account-bound native stock override')
        self.router=APIRouter(prefix='/api/erp/office',dependencies=[Depends(auth.read)])
        router=self.router

        @router.get('/inventory/items')
        def items(q:str=Query(default='',max_length=160),before:UUID|None=None,
                  limit:int=Query(default=25,ge=1,le=100),identity=Depends(auth.read)):
            office.require();self.policy.principal(identity)
            scope="kind='stock_item' AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?)"
            args=[identity['tenant_id']]
            with office.lock,self.stock.store.connect() as db:
                if before:
                    cursor=db.execute('SELECT rowid FROM records WHERE id=? AND '+scope,[str(before),*args]).fetchone()
                    if cursor is None:raise HTTPException(404,'列表位置已失效，请重新查询。')
                    scope+=' AND rowid<?';args.append(cursor['rowid'])
                if q.strip():
                    scope+=" AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.title')||' '||json_extract(data,'$.specification')),lower(?))>0";args.append(q.strip())
                rows=[self.stock.store.row(row) for row in db.execute('SELECT * FROM records WHERE '+scope+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
                return {'items':[self.stock_summary(row) for row in rows[:limit]],'next':rows[limit-1]['id'] if len(rows)>limit else None,
                        'can_manage':'ADMIN' in identity['roles']}

        from people_domain.stock import Create,Configure

        @router.post('/inventory/items')
        def create(body:Create,request:Request,identity=Depends(auth.write)):
            office.require();self.policy.catalog(identity)
            return protected_write(auth,office.lock,request,identity,lambda guard:
                self.stock.create(body,identity['username'],guard=guard,office_identity=identity))

        @router.get('/inventory/items/{record_id}')
        def detail(record_id:UUID,identity=Depends(auth.read)):
            office.require();self.policy.catalog(identity)
            with office.lock,self.stock.store.connect() as db:
                row=self.stock.files.owner(str(record_id),db);self.stock.scope(row)
                return {'item':row,'quantity':self.stock.total(row['data']),'originals':self.stock.files.metadata(row,db)}

        @router.post('/inventory/items/{record_id}/configure')
        def configure(record_id:UUID,body:Configure,request:Request,identity=Depends(auth.write)):
            office.require();self.policy.catalog(identity)
            return protected_write(auth,office.lock,request,identity,lambda guard:
                self.stock.change(str(record_id),'configure',body,identity['username'],guard=guard,office_identity=identity))

        @router.post('/inventory/items/{record_id}/originals')
        async def upload(record_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),
                         x_file_name:str=Header(),x_change_reason:str=Header(),identity=Depends(auth.write)):
            office.require();self.policy.catalog(identity)
            if request.headers.get('content-type')!='application/octet-stream':
                raise HTTPException(415,'请选择库存目录原件后上传。')
            try:
                body=EvidenceUpload(key=x_command_key,version=x_record_version,
                    filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):
                raise HTTPException(422,'请核对文件名和上传说明。') from None
            raw=await request.body()
            return await run_in_threadpool(lambda:protected_write(auth,office.lock,request,identity,lambda guard:
                self.stock.files.upload(str(record_id),body,raw,identity['username'],
                    guard=self.policy.guarded_catalog(identity,identity['username'],guard))))

        @router.get('/inventory/items/{record_id}/originals/{original_id}')
        def original(record_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            office.require();self.policy.catalog(identity)
            with office.lock,self.stock.store.connect() as db:
                row=self.stock.files.owner(str(record_id),db);self.stock.scope(row)
                meta,raw=self.stock.files.read(str(record_id),str(original_id),db)
            auth.read(request);self.policy.catalog(identity)
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        @router.get('/purchase/{record_id}/resources')
        def resources(record_id:UUID,receipt_id:UUID|None=None,q:str=Query(default='',max_length=160),
                      before:UUID|None=None,limit:int=Query(default=100,ge=1,le=100),identity=Depends(auth.read)):
            office.require()
            with office.lock,self.stock.store.connect() as db:
                row=office.people.purchases.files.owner(str(record_id),db);self.policy.read(row,identity)
                p=row['data'].get('procurement') or {}
                where="kind='asset' AND json_extract(data,'$.purchase_source.purchase_id')=?";args=[str(record_id)]
                if receipt_id:
                    receipt=next((item for item in p.get('receipts',[]) if item['id']==str(receipt_id)),None)
                    if not receipt:raise HTTPException(404,'验收批次不属于本申请，请重新选择。')
                    ids=list(dict.fromkeys(asset for line in receipt['lines'] for asset in line.get('asset_ids',[])))
                    if len(ids)>200:raise HTTPException(409,'原验收资产数量超出单批范围，请保留记录并联系维护人员。')
                    where+=' AND id IN ('+','.join('?' for _ in ids)+')' if ids else ' AND 0=1'
                    args.extend(ids)
                if q.strip():
                    where+=" AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.title')),lower(?))>0";args.append(q.strip())
                if before:
                    cursor=db.execute('SELECT rowid FROM records WHERE id=? AND '+where,[str(before),*args]).fetchone()
                    if cursor is None:raise HTTPException(404,'资产列表位置已失效，请重新查询。')
                    where+=' AND rowid<?';args.append(cursor['rowid'])
                rows=[self.stock.store.row(item) for item in db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
                assets=[]
                for asset in rows[:limit]:
                    data=asset['data']
                    assets.append({'id':asset['id'],'version':asset['version'],'fields':{k:deepcopy(data.get(k)) for k in PUBLIC_ASSET},
                        'purchase_source':{k:deepcopy(data.get('purchase_source',{}).get(k)) for k in ('purchase_id','line_id','receipt_id')},
                        'history':[public_event(event) for event in data.get('asset_history',[]) if event.get('purchase_id')==str(record_id)]})
                stock_ids=set(p.get('stock_bindings',{}).values())|{posting['stock_id'] for posting in p.get('stock_postings',[])}
                stocks=[]
                for stock_id in sorted(stock_ids):
                    item=self.stock.files.owner(stock_id,db);self.stock.scope(item);data=item['data']
                    lots=[{k:deepcopy(lot.get(k)) for k in ('id','initial','remaining','receipt_id','line_id','reference')} for lot in data['lots']
                          if lot.get('source')=={'type':'purchase','id':str(record_id)} and (not receipt_id or lot.get('receipt_id')==str(receipt_id))]
                    events=[public_event(event) for event in data.get('history',[])
                        if event.get('evidence_owner')=={'type':'purchase','id':str(record_id)} and (not receipt_id or event.get('receipt_id')==str(receipt_id))]
                    stocks.append({**self.stock_summary(item),'case_lots':lots,'case_history':events})
                return {'purchase_id':str(record_id),'assets':assets,'next':rows[limit-1]['id'] if len(rows)>limit else None,'stocks':stocks}

    def stock_summary(self,row):
        self.stock.scope(row);data=row['data']
        return {'id':row['id'],'version':row['version'],'fields':{key:deepcopy(data.get(key)) for key in PUBLIC_STOCK},
                'quantity':self.stock.total(data),'count_pending':(data.get('count') or {}).get('status')=='pending'}

    def report_assets(self,record_id):
        """Minimal projection; no employee custody data or another purchase's history."""
        with self.office.lock,self.stock.store.connect() as db:
            rows=[self.stock.store.row(row) for row in db.execute(
                "SELECT * FROM records WHERE kind='asset' AND json_extract(data,'$.purchase_source.purchase_id')=? ORDER BY rowid LIMIT 40001",(record_id,))]
            # Native limit: 200 receipt rounds, at most 200 assets per round.
            if len(rows)>40000:raise Conflict('本采购的资产记录超出原生单据范围，请保留资料并联系维护人员。')
            return [{'id':row['id'],'version':row['version'],**{key:deepcopy(row['data'].get(key)) for key in PUBLIC_ASSET},
                'source_receipt_id':row['data']['purchase_source'].get('receipt_id'),
                'source_line_id':row['data']['purchase_source'].get('line_id')} for row in rows]
