"""Asset custody, physical counts, repairs and human-approved disposal facts."""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends
from pydantic import Field, model_validator
from core.contracts import Input, Command, Completion
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded
from core.record_actor import recorded_actor


ADMIN_KINDS = {'asset', 'purchase', 'certificate', 'meeting', 'seal', 'document', 'document_archive', 'renewal', 'service_request'}
LIVE_ASSET_STATES = {'available', 'loaned', 'repair', 'lost'}


def now():
    return datetime.now(timezone.utc).isoformat()


def facts(data):
    return {key: data.get(key, default) for key, default in
            [('status', None), ('employee_id', None), ('location', ''), ('condition', 'working')]}


class AssetAction(Command):
    action: Literal['locate', 'transfer', 'repair_start', 'repair_finish', 'resolve',
                    'dispose_request', 'dispose_approve', 'dispose_complete', 'dispose_cancel']
    note: str = Field(min_length=2, max_length=1000)
    occurred_on: date
    evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    confirmed: Literal[True]
    location: str | None = Field(default=None, min_length=1, max_length=160)
    employee_id: UUID | None = None
    approval_reference: str | None = Field(default=None, min_length=2, max_length=300)
    due: date | None = None
    vendor: str | None = Field(default=None, min_length=2, max_length=120)
    amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    outcome: Literal['working', 'damaged', 'lost'] | None = None

    @model_validator(mode='after')
    def action_fields(self):
        required = {'locate': {'location'}, 'transfer': {'location','employee_id'},
            'repair_start': {'due','vendor','approval_reference'}, 'repair_finish': {'outcome','amount'},
            'resolve': {'outcome','approval_reference'}, 'dispose_request': set(),
            'dispose_approve': {'approval_reference'}, 'dispose_complete': {'amount'}, 'dispose_cancel': set()}[self.action]
        allowed = required | ({'location','employee_id'} if self.action == 'resolve' else set())
        supplied = {k for k in ('location','employee_id','approval_reference','due','vendor','amount','outcome') if getattr(self,k) is not None}
        if not required <= supplied or not supplied <= allowed:
            raise ValueError('请核对本次办理所需内容，不要混入其他操作字段。')
        if self.action == 'repair_finish' and self.outcome == 'lost':
            raise ValueError('维修结果不可直接登记丢失，请通过盘点差异核对。')
        if self.action == 'resolve' and self.outcome != 'lost' and self.location is None:
            raise ValueError('已找到的资产需要登记核准的保管位置。')
        if self.action == 'resolve' and self.outcome == 'lost' and (self.location is not None or self.employee_id is not None):
            raise ValueError('丢失记录保留原保管责任，不填写新的保管人或位置。')
        return self


class InventoryCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    title: str = Field(min_length=2, max_length=100)
    asset_ids: list[UUID] = Field(min_length=1, max_length=200)
    due: date
    confirmed: Literal[True]


class InventoryCount(Command):
    asset_id: UUID
    asset_version: int = Field(ge=1)
    occurred_on: date
    observed: Literal['working', 'damaged', 'missing']
    location: str = Field(default='', max_length=160)
    employee_id: UUID | None = None
    note: str = Field(min_length=2, max_length=1000)
    evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    confirmed: Literal[True]

    @model_validator(mode='after')
    def observation(self):
        if self.observed == 'missing' and (self.location or self.employee_id):
            raise ValueError('未找到的资产请保留差异，不填写已见到的位置或人员。')
        if self.observed != 'missing' and not self.location:
            raise ValueError('请登记实际核对到的保管位置。')
        return self


class Assets:
    reminder_source_type = 'asset'
    reminder_kind = 'asset_reminder'

    def __init__(self, service, auth):
        self.service, self.store, self.domain, self.today = service, service.admin, 'admin', service.today
        self.files = RecordEvidence(self.store, 'asset', service.lock)
        r = self.router = APIRouter(prefix='/api/admin/assets', dependencies=[Depends(auth.read)])
        self.files.routes(r, auth)

        @r.get('/inventories')
        def inventories():
            return self.store.list('asset_inventory')

        @r.post('/inventories')
        def start(body: InventoryCreate, identity=Depends(auth.write)):
            return self.start(body, identity['username'])

        @r.get('/inventories/{inventory_id}')
        def inventory(inventory_id: str):
            with self.store.connect() as db:
                return self.inventory(inventory_id, db)

        @r.post('/inventories/{inventory_id}/count')
        def count(inventory_id: str, body: InventoryCount, identity=Depends(auth.write)):
            return self.count(inventory_id, body, identity['username'])

        @r.post('/inventories/{inventory_id}/{action}')
        def finish(inventory_id: str, action: Literal['close','cancel'], body: Completion, identity=Depends(auth.write)):
            return self.finish(inventory_id, action, body, identity['username'])

        @r.get('/{object_id}')
        def detail(object_id: str):
            with self.store.connect() as db:
                row = self.asset(object_id, db)
                return {'asset': row, 'originals': self.files.metadata(row, db)}

        @r.post('/{object_id}/action')
        def act(object_id: str, body: AssetAction, identity=Depends(auth.write)):
            return self.act(object_id, body, identity['username'])

    def asset(self, object_id, db):
        return self.files.owner(object_id, db)

    def inventory(self, object_id, db):
        row = self.store.get(object_id, db)
        if row['kind'] != 'asset_inventory':
            raise Missing('未找到盘点批次，请重新打开。')
        return row

    def _insert(self, db, kind, data):
        ref = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (ref,kind,1,encoded(data)))
        self.store.event(db,ref,'created',1)
        return self.store.get(ref,db)

    def _replace(self, db, row, data, action):
        db.execute('UPDATE records SET version=?,data=? WHERE id=?',(row['version']+1,encoded(data),row['id']))
        self.store.event(db,row['id'],action,row['version']+1)
        return self.store.get(row['id'],db)

    def event(self, data, action, actor, note, before, **details):
        data.setdefault('asset_history',[]).append({'id':str(uuid4()),'action':action,'actor':actor,
            'at':now(),'note':note,'before':before,'after':facts(data),**details})
        snapshot=recorded_actor(actor)
        if snapshot is not None:data['asset_history'][-1]['actor_identity']=snapshot

    def date_check(self, data, day):
        if day > self.today() or any(h.get('occurred_on','') > day.isoformat() for h in data.get('asset_history', [])):
            raise ValueError('办理日期不能晚于今天或早于已经登记的资产事实，请重新核对。')

    def action_data(self, row, db, body, actor, *, files=None, employee_eligible=None, employee_reader=None):
        """Reuse native guards inside an owner-validated attached transaction."""
        object_id = row['id']
        files = files or self.files
        eligible = employee_eligible or self.service.employee_eligible
        files.owner(object_id, db)
        data = deepcopy(row['data']); before = facts(data); action = body.action
        if data['status'] not in LIVE_ASSET_STATES:
            raise Conflict('资产当前不能这样办理，请核对入库或处置状态。')
        self.date_check(data, body.occurred_on)
        evidence = files.check(object_id, body.evidence_ids, db)
        issue = data.get('inventory_issue')
        disposal = data.get('disposal')
        if data.get('inventory_id') and action != 'resolve':
            raise Conflict('资产正在盘点，请先处理差异并结束本批盘点。')
        if issue and issue['status'] == 'open' and action != 'resolve':
            raise Conflict('盘点差异尚未解决，请先核对资产去向。')
        if disposal and disposal['status'] in {'requested','approved'} and action not in {'dispose_approve','dispose_complete','dispose_cancel'}:
            raise Conflict('资产已有待处理的报废申请，请先完成或撤销申请。')
        if action == 'locate':
            if data['status'] not in {'available','loaned'}: raise Conflict('请先结束维修或处理丢失结果，再登记位置。')
            if data.get('location') == body.location: raise ValueError('保管位置没有变化，请重新核对。')
            data['location'] = body.location
        elif action == 'transfer':
            if data['status'] != 'loaned': raise Conflict('只有领用中的资产可以办理人员交接。')
            if str(body.employee_id) == data['employee_id']: raise ValueError('新旧保管人相同，请重新选择。')
            if not eligible(str(body.employee_id)): raise Conflict('新保管人不是在职员工，请核对名册。')
            data.update(employee_id=str(body.employee_id), location=body.location)
        elif action == 'repair_start':
            if data['status'] not in {'available','loaned'}: raise Conflict('资产当前不能开始维修，请核对状态。')
            if body.due < body.occurred_on: raise ValueError('预计完成日期不能早于送修日期。')
            data.update(status='repair',repair={'id':str(uuid4()),'status':'open','vendor':body.vendor,'due':body.due.isoformat(),
                'approval_reference':body.approval_reference,'opened_on':body.occurred_on.isoformat(),'evidence_ids':evidence})
        elif action == 'repair_finish':
            if data['status'] != 'repair': raise Conflict('资产没有正在办理的维修，请刷新记录。')
            data['repair'].update(status='closed',outcome=body.outcome,cost=str(body.amount),closed_on=body.occurred_on.isoformat(),result=body.note,evidence_ids=evidence)
            data.update(status='loaned' if data.get('employee_id') else 'available',condition=body.outcome)
        elif action == 'resolve':
            if not issue or issue['status'] != 'open': raise Conflict('没有待处理的盘点差异，请刷新记录。')
            if body.outcome == 'lost':
                data.update(status='lost',condition='lost')
                if data.get('repair',{}).get('status')=='open':
                    data['repair'].update(status='interrupted',result='盘点已核准丢失，原维修不再作为待办。',closed_on=body.occurred_on.isoformat())
            else:
                if body.employee_id and str(body.employee_id)!=data.get('employee_id') and not eligible(str(body.employee_id)):
                    raise Conflict('核准的保管人不是在职员工，请核对或登记收回。')
                if body.employee_id:
                    if employee_reader is not None:
                        employee_reader(str(body.employee_id))
                    else:
                        with self.service.people.connect() as people_db:
                            self.service.employment.employee(str(body.employee_id),people_db)
                if data['status'] == 'repair' and (str(body.employee_id) if body.employee_id else None) != data.get('employee_id'):
                    raise Conflict('维修中请保留原保管责任，结束维修后再交接。')
                data.update(location=body.location,employee_id=str(body.employee_id) if body.employee_id else None,condition=body.outcome)
                if data['status'] != 'repair': data['status'] = 'loaned' if body.employee_id else 'available'
            issue.update(status='resolved',resolution=body.outcome,actor=actor,at=now(),note=body.note,
                approval_reference=body.approval_reference,evidence_ids=evidence,resolved_facts=facts(data))
        elif action == 'dispose_request':
            if data['status'] == 'loaned' or (data.get('employee_id') and data['status'] != 'lost'):
                raise Conflict('请先收回资产；已核准丢失的资产可保留原责任另行申请处置。')
            if data['status'] == 'repair': raise Conflict('请先记录维修结果，再申请报废。')
            data['disposal'] = {'status':'requested','requested_by':actor,'requested_at':now(),'reason':body.note,
                'request_evidence':evidence,'before':before}
        elif action == 'dispose_approve':
            if not disposal or disposal['status'] != 'requested': raise Conflict('请先提交待核对的报废申请。')
            files.check(object_id,disposal['request_evidence'],db)
            disposal.update(status='approved',approved_by=actor,approved_at=now(),approval_reference=body.approval_reference,approval_evidence=evidence)
        elif action == 'dispose_complete':
            if not disposal or disposal['status'] != 'approved': raise Conflict('报废尚未批准，不能登记处置完成。')
            files.check(object_id,disposal['request_evidence']+list(set(disposal['approval_evidence'])-set(disposal['request_evidence'])),db)
            disposal.update(status='completed',completed_by=actor,completed_at=now(),result=body.note,recovery_amount=str(body.amount),result_evidence=evidence)
            data.update(status='disposed',employee_id=None)
        elif action == 'dispose_cancel':
            if not disposal or disposal['status'] not in {'requested','approved'}: raise Conflict('没有可撤销的报废申请。')
            disposal.update(status='cancelled',cancelled_by=actor,cancelled_at=now(),reason=body.note)
        self.event(data,action,actor,body.note,before,occurred_on=body.occurred_on.isoformat(),evidence_ids=evidence,
                   details=body.model_dump(mode='json',exclude={'key','version','confirmed','note','evidence_ids'}))
        return data

    def act(self, object_id, body, actor):
        with self.service.lock:
            return self.store.change(object_id,body.version,'asset.'+body.action,body.key,[body.model_dump(mode='json'),actor],
                lambda row, db: self.action_data(row, db, body, actor))

    def start(self, body, actor):
        def operation(db):
            if len(set(body.asset_ids)) != len(body.asset_ids): raise ValueError('同一资产无需重复选择。')
            assets = [self.asset(str(ref),db) for ref in body.asset_ids]
            for row in assets:
                d=row['data']
                if d['status'] not in LIVE_ASSET_STATES or d.get('inventory_id') or d.get('disposal',{}).get('status') in {'requested','approved'}:
                    raise Conflict('所选资产暂不能开始盘点，请先处理现有盘点或报废申请。')
                if d.get('inventory_issue',{}).get('status') == 'open': raise Conflict('所选资产还有未解决差异，请先处理。')
            inventory=self._insert(db,'asset_inventory',{'title':body.title,'due':body.due.isoformat(),'status':'open',
                'actor':actor,'at':now(),'items':{r['id']:{'title':r['data']['title'],'code':r['data']['code'],
                'initial':facts(r['data']),'counts':[]} for r in assets},'history':[]})
            for row in assets:
                data=deepcopy(row['data']);data['inventory_id']=inventory['id']
                self._replace(db,row,data,'inventory.started')
            return inventory
        with self.service.lock:
            return self.store.command(body.key,['inventory.start',body.model_dump(mode='json'),actor],operation)

    def count(self, inventory_id, body, actor):
        def change(row, db):
            self.inventory(inventory_id,db);data=deepcopy(row['data']);ref=str(body.asset_id)
            if data['status']!='open' or ref not in data['items']: raise Conflict('该资产不在当前待办盘点中，请重新选择。')
            asset=self.asset(ref,db);value=deepcopy(asset['data']);before=facts(value)
            if asset['version']!=body.asset_version or value.get('inventory_id')!=inventory_id: raise Conflict('资产记录已变化，请刷新后重新核对。')
            if value.get('inventory_issue',{}).get('status')=='open': raise Conflict('请先处理上次盘点差异，再登记复盘。')
            self.date_check(value,body.occurred_on)
            evidence=self.files.check(ref,body.evidence_ids,db)
            observed={'location':body.location,'employee_id':str(body.employee_id) if body.employee_id else None,'condition':body.observed}
            if body.employee_id:
                with self.service.people.connect() as people_db: self.service.employment.employee(str(body.employee_id),people_db)
            mismatch=body.observed=='missing' or any(before[k]!=v for k,v in observed.items())
            entry={'actor':actor,'at':now(),'occurred_on':body.occurred_on.isoformat(),'expected':before,'observed':observed,
                'mismatch':mismatch,'note':body.note,'evidence_ids':evidence}
            previous = data['items'][ref]['counts'][-1] if data['items'][ref]['counts'] else None
            if previous and previous['mismatch']:
                resolved = value.get('inventory_issue', {})
                if (resolved.get('status') != 'resolved' or resolved.get('inventory_id') != inventory_id
                        or resolved.get('expected') != previous['expected'] or resolved.get('observed') != previous['observed']):
                    raise Conflict('上次盘点差异的处理依据无法对应，请保留历史并重新核对。')
                if previous.get('resolution') is not None and previous['resolution'] != resolved:
                    raise Conflict('上次差异处理记录已经变化，请核对历史资料。')
                previous['resolution'] = deepcopy(resolved)
            data['items'][ref]['counts'].append(entry)
            if mismatch:
                value['inventory_issue']={'id':str(uuid4()),'inventory_id':inventory_id,'status':'open','expected':before,'observed':observed,'reported_at':now(),'reported_on':self.today().isoformat()}
            self.event(value,'inventory.count',actor,body.note,before,occurred_on=body.occurred_on.isoformat(),inventory_id=inventory_id,evidence_ids=evidence,observed=observed)
            self._replace(db,asset,value,'inventory.count')
            return data
        with self.service.lock:
            return self.store.change(inventory_id,body.version,'inventory.count',body.key,[body.model_dump(mode='json'),actor],change)

    def finish(self, inventory_id, action, body, actor):
        def change(row,db):
            self.inventory(inventory_id,db);data=deepcopy(row['data'])
            if data['status']!='open': raise Conflict('盘点已结束，请查看原记录。')
            assets=[self.asset(ref,db) for ref in data['items']]
            for asset in assets:
                d=asset['data'];item=data['items'][asset['id']];issue=d.get('inventory_issue',{})
                if d.get('inventory_id')!=inventory_id: raise Conflict('盘点关联已变化，请核对记录。')
                if action=='close':
                    if not item['counts'] or issue.get('status')=='open': raise Conflict('仍有未盘点资产或未解决差异，请先逐件处理。')
                    last=item['counts'][-1]
                    expected=issue.get('resolved_facts') if last['mismatch'] and issue.get('inventory_id')==inventory_id else last['expected']
                    if facts(d)!=expected: raise Conflict('资产事实已变化，请重新盘点后结束批次。')
                    self.files.check(asset['id'],last['evidence_ids'],db)
                    if last['mismatch']:
                        self.files.check(asset['id'],issue['evidence_ids'],db)
                        if last.get('resolution') is not None and last['resolution'] != issue:
                            raise Conflict('本次差异处理历史已经变化，请保留记录重新核对。')
                        last['resolution'] = deepcopy(issue)
                updated=deepcopy(d);updated.pop('inventory_id',None)
                self._replace(db,asset,updated,'inventory.'+action)
                item['final']=facts(updated)
                item['resolution']=deepcopy(issue) if issue.get('inventory_id')==inventory_id else None
            data.update(status='closed' if action=='close' else 'cancelled',finished_by=actor,finished_at=now(),result=body.note)
            data['history'].append({'action':action,'actor':actor,'at':now(),'note':body.note})
            return data
        with self.service.lock:
            return self.store.change(inventory_id,body.version,'inventory.'+action,body.key,[body.model_dump(mode='json'),actor],change)

    def reminder_sources(self,db):
        result=[]
        for row in [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind IN ('asset','asset_inventory')")]:
            d=row['data'];steps=[];states={}
            if row['kind']=='asset_inventory':
                steps=[{'key':'count','title':'完成资产盘点'}]
                states={'count':{'due':d['due'],'status':'pending' if d['status']=='open' else 'done','history':d['history']}}
            else:
                repair=d.get('repair');issue=d.get('inventory_issue')
                if repair:
                    steps.append({'key':'repair','title':'核对维修结果'})
                    states['repair']={'due':repair['due'],'status':'pending' if repair['status']=='open' else 'done','history':[],'cycle':repair['id']}
                if issue:
                    steps.append({'key':'difference','title':'处理资产盘点差异'})
                    states['difference']={'due':issue['reported_on'],'status':'pending' if issue['status']=='open' else 'done','history':[],'cycle':issue['id']}
            if steps: result.append({'id':row['id'],'data':{'title':d['title'],'status':'active','definition':{'steps':steps},'steps':states,'history':[]}})
        return result
