"""Owner-recorded processing basis and per-original retention, not legal advice."""
from datetime import date,datetime,timezone
from typing import Literal
from pydantic import Field,ValidationError,model_validator
from fastapi import Depends,HTTPException,Request
from uuid import UUID
from core.contracts import Command,Input
from core.store import Conflict,encoded

class RetentionDetails(Input):
    purpose:str=Field(min_length=2,max_length=500)
    basis:Literal['consent','verified_other']
    basis_reference:str=Field(min_length=2,max_length=1000)
    retain_until:date
    consent_confirmed:bool
    confirmed:Literal[True]

    @model_validator(mode='after')
    def explicit_consent(self):
        if self.basis=='consent' and not self.consent_confirmed:
            raise ValueError('请先核对资料本人的同意范围和依据材料。')
        return self

class StoredRetention(RetentionDetails):
    actor:str=Field(min_length=1,max_length=80)
    at:datetime

    @model_validator(mode='after')
    def timestamp(self):
        if self.at.tzinfo is None:raise ValueError('保管核对时间不完整。')
        return self

class RetentionChange(Command):
    reason:str=Field(min_length=2,max_length=1000)
    retention:RetentionDetails

class StopUse(Command):
    reason:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]

def recorded(details,actor):
    return {**details.model_dump(mode='json'),'actor':actor,'at':datetime.now(timezone.utc).isoformat()}

def state(data,today):
    if data.get('use_stopped') is True:return 'stopped'
    if 'use_stopped' in data and type(data['use_stopped']) is not bool:return 'review_required'
    value=data.get('retention')
    if (not isinstance(value,dict) or type(value.get('confirmed')) is not bool
            or type(value.get('consent_confirmed')) is not bool
            or not isinstance(value.get('retain_until'),str) or not isinstance(value.get('at'),str)):
        return 'review_required'
    try:
        saved=StoredRetention.model_validate(data.get('retention'))
    except (ValidationError,TypeError,ValueError):return 'review_required'
    return 'expired' if saved.retain_until<today else 'active'

def ensure_usable(data,today):
    if state(data,today)!='active':
        raise Conflict('原件暂不能下载，请先核对保管依据、期限或停止使用记录；原件仍保留。')

def history(data):
    prior=data.get('retention_history',[])
    if not isinstance(prior,list) or len(prior)>=32:
        raise Conflict('保管设置的修订记录需要核对，请保留原件并整理保管方案。')
    previous=data.get('retention')
    return [*prior,{**(previous if isinstance(previous,dict) else {'legacy_unreviewed':True}),
        'use_stopped':data.get('use_stopped',False),
        **{name:data[name] for name in ('stop_reason','stop_actor','stop_at','retention_change_reason') if name in data}}]

def check_date(details,today):
    if details.retain_until<today:
        raise HTTPException(422,'保管日期已过去，请先核对当前用途、依据和新的保管期限。')

def register(private):
    """Use the exact same owner/session lease and database transaction as originals."""
    router,auth=private.router,private.auth

    @router.post('/{employee_id}/originals/{original_id}/retention')
    def revise(employee_id:UUID,original_id:UUID,body:RetentionChange,request:Request,identity=Depends(auth.write)):
        return change(private,str(employee_id),str(original_id),body,request,identity['username'],stop=False)

    @router.post('/{employee_id}/originals/{original_id}/retention/stop')
    def stop(employee_id:UUID,original_id:UUID,body:StopUse,request:Request,identity=Depends(auth.write)):
        return change(private,str(employee_id),str(original_id),body,request,identity['username'],stop=True)

def change(private,subject,original_id,body,request,actor,*,stop):
    with private.auth.lock:
        lease=private.require(request,subject)
        if not stop:check_date(body.retention,private.service.today())
        def operation(db):
            private.owner(subject,db)
            private.original(subject,original_id,db) # Validate owner, kind, bytes, name and hash before changing settings.
            row=private.store.get(original_id,db)
            if row['version']!=body.version:raise Conflict('原件或保管设置已更新，请重新打开资料后核对。')
            data={**row['data'],'retention_history':history(row['data'])}
            if stop:
                data.update(use_stopped=True,stop_reason=body.reason,stop_actor=actor,
                    stop_at=datetime.now(timezone.utc).isoformat())
            else:
                check_date(body.retention,private.service.today())
                data.update(retention=recorded(body.retention,actor),use_stopped=False,retention_change_reason=body.reason)
            db.execute('UPDATE records SET version=?,data=? WHERE id=?',(row['version']+1,encoded(data),original_id))
            private.store.event(db,original_id,'private.retention.stopped' if stop else 'private.retention.reviewed',row['version']+1)
            private._insert(db,private.access_kind,{private.subject_key:subject,'action':'stop_use' if stop else 'retention',
                'actor':actor,'original_id':original_id,'version':row['version']+1,'at':datetime.now(timezone.utc).isoformat()})
            return private.original(subject,original_id,db)[0]
        with private.service.lock:
            return private.store.command(body.key,['private-retention',private.kind,subject,original_id,
                body.model_dump(mode='json'),actor,stop],operation,guard=lambda:private.require(request,subject,lease))

def require_use(private,subject,original_id,db=None):
    if db is None:
        with private.store.connect() as connection:return require_use(private,subject,original_id,connection)
    row=private.store.get(original_id,db)
    if row['kind']!=private.kind or row['data'].get(private.subject_key)!=subject:
        # Preserve the existing Missing/404 contract through the original owner check.
        private.original(subject,original_id,db)
    ensure_usable(row['data'],private.service.today())
