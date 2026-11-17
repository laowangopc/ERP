"""Owned confirmed-invoice choices, with global native financial occupation."""
from decimal import Decimal
from uuid import UUID
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Query,Request
from sqlalchemy import text
from sqlalchemy.orm import Session
from core.store import Conflict,Missing


def project_occupations(office,items,identity):
    visible={};hidden=False
    for item in items:
        if item['amount']==0:continue
        row=item['record'];kind=row['kind']
        if not office.policy.visible(row,identity):hidden=True;continue
        data=row['data'];facts=data.get('facts') or data
        key=(kind,row['id'])
        if key not in visible:
            visible[key]={'kind':kind,'id':row['id'],'code':facts['code'],'version':row['version'],'amount':Decimal(0),
                'basis':'当前原单保留的有效占用，付款与原核对过程见原单'}
        visible[key]['amount']+=item['amount']
    return [{**item,'amount':format(item['amount'],'.2f')} for item in visible.values()],hidden


class OfficeSources:
    def __init__(self,office):
        self.office=office;auth=office.auth
        self.router=APIRouter(prefix='/api/erp/office',dependencies=[Depends(auth.read)])

        @self.router.get('/purchase/{purchase_id}/reference-options')
        def choices(purchase_id:UUID,request:Request,q:str=Query(default='',max_length=160),
                    before:UUID|None=None,limit:int=Query(default=25,ge=1,le=100),reference_kind:Literal['receipt','contract']='receipt',identity=Depends(auth.read)):
            office.require();roles=tuple(sorted(identity['roles']))
            row=office.people.purchases.store.get(str(purchase_id))
            office.policy.authority('purchase',row,'link',identity)
            if reference_kind=='contract':
                with office.lock:result=office.contracts.choices(row,identity,q,before,limit)
                office.read_guard(request,identity,roles)
                return result
            receipts=office.receipts
            if not receipts.ready():return {'items':[],'next':None,'contract_available':True}
            with office.lock,Session(receipts.engine()) as session,office.people.admin.connect() as db,office.finance.store.connect() as financial_db:
                args={'tenant':identity['tenant_id'],'actor':identity['username'],'q':q.strip(),'limit':limit+1}
                scope='''tenant_id=:tenant AND actor=:actor AND (instr(lower(data),lower(:q))>0 OR EXISTS(
                    SELECT 1 FROM review_versions AS v WHERE v.receipt_id=office_receipt_owners.receipt_id
                    AND v.revision=(SELECT MAX(revision) FROM review_versions WHERE receipt_id=office_receipt_owners.receipt_id)
                    AND instr(lower(v.fields_json),lower(:q))>0))'''
                if before:
                    found=session.execute(text('SELECT rowid FROM office_receipt_owners WHERE receipt_id=:id AND '+scope),{**args,'id':str(before)}).first()
                    if found is None:raise HTTPException(404,'查询位置已失效，请重新查询。')
                    scope+=' AND rowid<:before';args['before']=found[0]
                found=session.execute(text('SELECT receipt_id FROM office_receipt_owners WHERE '+scope+' ORDER BY rowid DESC LIMIT :limit'),args).all()
                result=[]
                for item in found[:limit]:
                    identifier=item[0];metadata=receipts.metadata(session,identifier)
                    try:
                        office.policy.purchase_source('receipt',identifier,identity,row)
                        source=office.people.purchases.sources.receipt(identifier,integrity=False)
                        occupations=[*office.people.purchases.source_occupations(db,'receipt',identifier,source),
                            *office.finance.reimbursements.receipt_occupations(source,financial_db)]
                        used=sum((entry['amount'] for entry in occupations),Decimal(0))
                        available=Decimal(source['total'])-used
                        visible,hidden=project_occupations(office,occupations,identity)
                        result.append({**source,'filename':metadata['source_name'],'used':format(used,'.2f'),
                            'available':format(available,'.2f'),'can_select':available>0,
                            'occupations':visible,'hidden_occupation':hidden,
                            'notice':'全历史已占用金额仍保留，不能重复分配。' if available<=0 else ''})
                    except (Conflict,Missing) as exc:
                        result.append({'id':identifier,'filename':metadata['source_name'],'can_select':False,'notice':str(exc)})
            office.read_guard(request,identity,roles)
            return {'items':result,'next':found[limit-1][0] if len(found)>limit else None,'contract_available':True}
