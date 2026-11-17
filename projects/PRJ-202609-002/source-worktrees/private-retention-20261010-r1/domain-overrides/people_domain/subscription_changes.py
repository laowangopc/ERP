"""Human-approved midterm terms, distinct from provider actions and payments."""
from copy import deepcopy
from datetime import date,datetime,timezone
from decimal import Decimal
import json
from typing import Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Request
from pydantic import Field,model_validator
from core.contracts import Command
from core.store import Conflict,Missing,encoded

MAX_CHANGES=50

def stamp(actor,action,version,**values):
    return dict(actor=actor,action=action,at=datetime.now(timezone.utc).isoformat(),
                version=version,**values)

class Proposal(Command):
    plan:str=Field(min_length=2,max_length=80)
    seat_limit:int=Field(ge=1,le=1000)
    fee:Decimal=Field(ge=0,max_digits=14,decimal_places=2)
    effective_on:date
    note:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]

    @model_validator(mode='after')
    def nonblank(self):
        if len(self.plan.strip())<2 or len(self.note.strip())<2:
            raise ValueError('请填写套餐名称和变更原因。')
        return self

class Approval(Command):
    evidence_ids:list[UUID]=Field(min_length=1,max_length=20)
    approval_reference:str=Field(min_length=2,max_length=160)
    note:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]

class Result(Command):
    evidence_ids:list[UUID]=Field(min_length=1,max_length=20)
    effective_on:date
    result_reference:str=Field(min_length=2,max_length=160)
    note:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]

class Withdrawal(Command):
    note:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]

class SubscriptionChanges:
    def __init__(self,renewals,auth):
        self.renewals,self.store,self.auth=renewals,renewals.store,auth
        router=self.router=APIRouter(prefix='/{object_id}/subscription-changes')

        @router.get('/export')
        def export(object_id:str,request:Request):
            with auth.lock,renewals.host.lock,self.store.connect() as db:
                auth.read(request)
                row=renewals._record(object_id,db);data=self._data(row,db)
                changes=deepcopy(data.get('subscription_changes',[]))
                pending=deepcopy(data.get('pending_subscription_change'))
                refs=set()
                for item in [*changes,*([pending] if pending else [])]:
                    self._frozen(row,item,db)
                    refs.update((item.get('approval') or {}).get('evidence_ids',[]))
                    refs.update((item.get('result') or {}).get('evidence_ids',[]))
                originals=[]
                for ref in sorted(refs):
                    metadata,raw=renewals.files.read(object_id,ref,db)
                    import base64
                    originals.append(dict(metadata=metadata,content_base64=base64.b64encode(raw).decode('ascii')))
                result=dict(record=row,current_terms=self.facts(data),changes=changes,pending=pending,originals=originals,
                    read_only=True,source_authenticity_verified=False,professional_approval_verified=False,
                    scope='Selected subscription changes and their directly referenced evidence; not all company files or payments')
                auth.read(request)
                return result

        @router.get('')
        def detail(object_id:str,request:Request):
            with auth.lock,renewals.host.lock,self.store.connect() as db:
                auth.read(request);row=renewals._record(object_id,db);data=self._data(row,db)
                result=dict(record=row,current_terms=self.facts(data),
                    pending=data.get('pending_subscription_change'),changes=data.get('subscription_changes',[]))
                auth.read(request)
                return result

        @router.post('',dependencies=[Depends(auth.write)])
        def propose(object_id:str,body:Proposal,request:Request):
            def change(row,db,actor):
                data=self._data(row,db);self._available(data)
                if data.get('pending_subscription_change') or data['pending']:
                    raise Conflict('已有套餐变更或续期正在办理，请先完成或撤回原事项。')
                if len(data.get('subscription_changes',[]))>=MAX_CHANGES:
                    raise Conflict('套餐变更记录已达保存上限，请保留历史并联系管理员核对归档方案。')
                before=self.facts(data)
                if not date.fromisoformat(before['valid_from'])<=body.effective_on<=date.fromisoformat(before['valid_until']):
                    raise Conflict('变更生效日须在当前订阅期限内；延期请使用续期办理。')
                proposed=dict(plan=body.plan,seat_limit=body.seat_limit,fee=format(body.fee,'.2f'),
                              effective_on=body.effective_on.isoformat())
                if (before['plan']==proposed['plan'] and before['seat_limit']==proposed['seat_limit']
                        and Decimal(before['fee'])==body.fee):
                    raise Conflict('套餐、账号数量和本期总费用都未改变，请核对需要变更的内容。')
                started=stamp(actor,'subscription-change-proposed',row['version']+1,note=body.note,
                              originals_before=list(data['originals']))
                pending=dict(schema=1,id=str(uuid4()),status='proposed',before=before,proposed=proposed,
                             started=started,approval=None,result=None,withdrawal=None)
                return {**data,'pending_subscription_change':pending,
                        'history':[*data['history'],started]}
            return self._mutate(object_id,body,request,'subscription-change.proposed',change)

        @router.post('/{change_id}/approve',dependencies=[Depends(auth.write)])
        def approve(object_id:str,change_id:str,body:Approval,request:Request):
            def change(row,db,actor):
                data,pending=self._pending(row,change_id,'proposed',db)
                refs,metadata=self._refs_after(row,body.evidence_ids,db,pending['started']['version'])
                decision=stamp(actor,'subscription-change-approved',row['version']+1,
                    evidence_ids=refs,evidence_metadata=metadata,
                    originals_before=list(data['originals']),
                    approval_reference=body.approval_reference,note=body.note)
                return {**data,'pending_subscription_change':{**pending,'status':'approved','approval':decision},
                        'history':[*data['history'],decision]}
            return self._mutate(object_id,body,request,'subscription-change.approved',change)

        @router.post('/{change_id}/result',dependencies=[Depends(auth.write)])
        def record_result(object_id:str,change_id:str,body:Result,request:Request):
            def change(row,db,actor):
                data,pending=self._pending(row,change_id,'approved',db)
                approved=pending['approval']
                if (body.effective_on.isoformat()!=pending['proposed']['effective_on']
                        or body.effective_on>renewals.today()):
                    raise Conflict('实际生效日须与已核准日期一致且不晚于今天；内容不同请撤回后重新核准。')
                if sum(item['status'] in {'requested','active'} for item in data.get('accounts',[]))>pending['proposed']['seat_limit']:
                    raise Conflict('待开通和使用中账号超过变更后的数量，请先取消申请或核对实际停用结果。')
                quote_refs,quote_meta=self._refs_after(row,approved['evidence_ids'],db,pending['started']['version'])
                if quote_meta!=approved['evidence_metadata']:
                    raise Conflict('已核准的原件资料发生变化，请保留历史并撤回后重新核对。')
                refs,metadata=self._refs_after(row,body.evidence_ids,db,approved['version'])
                forbidden={item['sha256'] for item in quote_meta}
                for previous in data.get('subscription_changes',[]):
                    if previous['status']=='applied':
                        for ref in previous['result']['evidence_ids']:
                            forbidden.add(renewals.files.read(object_id,ref,db)[0]['sha256'])
                for period in data['periods']:
                    for ref in period['renewal']['result']['evidence_ids']:
                        forbidden.add(renewals.files.read(object_id,ref,db)[0]['sha256'])
                if any(item['sha256'] in forbidden for item in metadata):
                    raise Conflict('实际结果不能复用报价、旧变更或旧续期凭证；改名重新上传也不能代替独立结果。')
                after={**pending['before'],**{key:pending['proposed'][key] for key in ('plan','seat_limit','fee')}}
                event=stamp(actor,'subscription-change-applied',row['version']+1,
                    effective_on=body.effective_on.isoformat(),evidence_ids=refs,evidence_metadata=metadata,
                    result_reference=body.result_reference,note=body.note,after=after,
                    recorded_fee_delta=format(Decimal(after['fee'])-Decimal(pending['before']['fee']),'.2f'),
                    payment_or_refund_executed=False)
                completed={**pending,'status':'applied','result':event}
                return {**data,**{key:after[key] for key in ('plan','seat_limit','fee')},
                    'pending_subscription_change':None,
                    'subscription_changes':[*data.get('subscription_changes',[]),completed],
                    'history':[*data['history'],event]}
            return self._mutate(object_id,body,request,'subscription-change.applied',change)

        @router.post('/{change_id}/withdraw',dependencies=[Depends(auth.write)])
        def withdraw(object_id:str,change_id:str,body:Withdrawal,request:Request):
            def change(row,db,actor):
                data=self._data(row,db);pending=data.get('pending_subscription_change')
                if not pending or pending['id']!=change_id:
                    raise Conflict('这条变更已结束或不是当前办理项，请重新打开订阅核对。')
                self._frozen(row,pending,db)
                event=stamp(actor,'subscription-change-withdrawn',row['version']+1,note=body.note)
                return {**data,'pending_subscription_change':None,
                    'subscription_changes':[*data.get('subscription_changes',[]),
                        {**pending,'status':'withdrawn','withdrawal':event}],
                    'history':[*data['history'],event]}
            return self._mutate(object_id,body,request,'subscription-change.withdrawn',change)

    @staticmethod
    def facts(data):
        return {key:data[key] for key in ('period_no','valid_from','valid_until','plan','seat_limit','fee')}

    def _data(self,row,db):
        data=self.renewals._subscription(row)
        try:
            history=data.get('subscription_changes',[])
            pending=data.get('pending_subscription_change')
            if not isinstance(history,list) or len(history)>MAX_CHANGES or (pending is not None and not isinstance(pending,dict)):
                raise ValueError()
            ids=[]
            for item in [*history,*([pending] if pending else [])]:
                if item['schema']!=1 or str(UUID(item['id']))!=item['id']:
                    raise ValueError()
                ids.append(item['id'])
                self._frozen(row,item,db)
            if len(ids)!=len(set(ids)) or any(item['status'] not in {'applied','withdrawn'} for item in history):
                raise ValueError()
            if pending and pending['status'] not in {'proposed','approved'}:
                raise ValueError()
            current=[item for item in history if item['status']=='applied'
                     and item['before']['period_no']==data['period_no']]
            if current and current[-1]['result']['after']!=self.facts(data):
                raise ValueError()
            return deepcopy(data)
        except (KeyError,TypeError,ValueError,IndexError):
            raise Conflict('套餐变更历史暂不能核对，请保留资料并联系管理员检查。') from None

    def _available(self,data):
        if (data['status']!='active' or not date.fromisoformat(data['valid_from'])<=self.renewals.today()<=date.fromisoformat(data['valid_until'])):
            raise Conflict('订阅未生效、已到期或已停用，请先核对当前期限。')

    def _pending(self,row,identifier,status,db):
        data=self._data(row,db);pending=data.get('pending_subscription_change')
        self._available(data)
        if not pending or pending['id']!=identifier or pending['status']!=status:
            raise Conflict('当前变更或办理步骤已改变，请刷新订阅并核对下一步。')
        if data['pending'] or self.facts(data)!=pending['before']:
            raise Conflict('订阅约定或当前周期已经改变，请保留原变更并重新核对。')
        return data,pending

    def _frozen(self,row,item,db):
        status=item['status']
        stage={'proposed':'started','approved':'approval','applied':'result','withdrawn':'withdrawal'}[status]
        action={'proposed':'proposed','approved':'approved','applied':'applied','withdrawn':'withdrawn'}[status]
        version=item[stage]['version']
        events=list(db.execute('SELECT * FROM events WHERE object_id=? AND version=?',(row['id'],version)))
        if len(events)!=1:
            raise Conflict('套餐变更的操作依据缺失，请保留资料并联系管理员检查。')
        event=self.renewals._checked_event(dict(events[0]))
        if event['action']!='subscription-change.'+action:
            raise Conflict('套餐变更与保存的操作不一致，请保留资料并重新核对。')
        reply=self.renewals._command_reply(db,row['id'],version)
        if status in {'proposed','approved'}:
            expected=reply['data'].get('pending_subscription_change')
        else:
            matches=[value for value in reply['data'].get('subscription_changes',[]) if value['id']==item['id']]
            expected=matches[0] if len(matches)==1 else None
        if expected!=item:
            raise Conflict('套餐变更内容与当时记录不一致，请保留历史并联系管理员检查。')

    def _refs_after(self,row,refs,db,cutoff_version):
        checked=self.renewals.files.check(row['id'],refs,db)
        owner=[self.renewals._checked_event(dict(event)) for event in
               db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq',(row['id'],))]
        if (len(owner)!=row['version'] or [value['version'] for value in owner]!=list(range(1,row['version']+1))
                or type(cutoff_version) is not int or not 1<=cutoff_version<=row['version']):
            raise Conflict('本次原件的办理顺序暂不能核对，请保留资料并重新打开记录。')
        cutoff=owner[cutoff_version-1]['seq'];metadata=[]
        for ref in checked:
            meta=self.renewals.files.read(row['id'],ref,db)[0]
            births=list(db.execute('SELECT * FROM events WHERE object_id=?',(ref,)))
            if ref not in row['data']['originals'] or len(births)!=1:
                raise Conflict('原件不在本订阅的完整记录中，请重新核对。')
            birth=self.renewals._checked_event(dict(births[0]))
            upload=next((value for value in owner if value['seq']==birth['seq']+1),None)
            if (birth['action']!='created' or birth['version']!=1 or birth['seq']<=cutoff
                    or not upload or upload['action']!='original.upload' or upload['previous']!=birth['digest']):
                raise Conflict('请上传本步骤之后取得的原件，不能复用之前的材料或结果。')
            reply=self.renewals._command_reply(db,row['id'],upload['version'])
            if reply['data']['originals'][-1]!=ref:
                raise Conflict('原件与保存的上传记录不一致，请保留资料并重新核对。')
            metadata.append(meta)
        if len({value['sha256'] for value in metadata})!=len(metadata):
            raise Conflict('所选原件有相同内容的副本，请只保留一份并核对。')
        return checked,metadata

    def _mutate(self,object_id,body,request,action,operation):
        with self.auth.lock:
            identity=self.auth.write(request)
            with self.renewals.host.lock:
                return self.store.change(object_id,body.version,action,body.key,
                    [body.model_dump(mode='json'),identity['username']],
                    lambda row,db:operation(row,db,identity['username']),
                    guard=lambda:self.auth.write(request))

    def period_before_changes(self,row,period,db):
        """Keep the committed renewal's fee distinct from later real adjustments."""
        data=self._data(row,db)
        number=period.get('number',data['period_no'])
        changes=[item for item in data.get('subscription_changes',[])
                 if item['status']=='applied' and item['before']['period_no']==number]
        if not changes:
            return period
        for previous,current in zip(changes,changes[1:]):
            if previous['result']['after']!=current['before']:
                raise Conflict('同周期套餐变更前后依据不连续，请检查历史记录。')
        first,last=changes[0]['before'],changes[-1]['result']['after']
        if any(period[key]!=last[key] for key in ('valid_from','valid_until','fee')):
            raise Conflict('当前周期与已登记变更结果不一致，请核对订阅原记录。')
        if number==data['period_no'] and any(data[key]!=last[key] for key in ('plan','seat_limit')):
            raise Conflict('当前套餐与已登记结果不一致，请核对历史。')
        return {**period,'fee':first['fee']}

    def checks(self):
        result=[]
        with self.store.connect() as db:
            for raw in db.execute("SELECT * FROM records WHERE kind='renewal'"):
                row=self.store.row(raw);data=row['data']
                if data.get('category')!='subscription' or not data.get('pending_subscription_change'):
                    continue
                pending=data['pending_subscription_change']
                title='核对套餐变更并登记实际结果。' if pending.get('status')=='approved' else '核对套餐变更报价并由本人决定。'
                result.append(dict(id=row['id'],kind='review',due=self.renewals.today().isoformat(),
                                   message=data['title']+'：'+title))
        return result
