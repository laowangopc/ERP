"""Reuse the existing native asset registry and action guards, in one commit.

Physical custody remains in people_domain.assets. Financial cards, approvals and
new evidence remain in the current ERP Store. No startup imports or data rewrite.
"""
from copy import deepcopy
from datetime import date
from uuid import uuid4

from core.attached_store import AttachedStore
from core.record_evidence import RecordEvidence, unpack_original
from core.store import Conflict, Missing
from core.workflow_files import MAX_CASE_BYTES
from .repository import PREFIX, timestamp


class AssetEvidence:
    """Retain native originals with ERP provenance for existing archive readers."""
    def __init__(self, unit, document, native, participant):
        self.unit, self.document, self.native = unit, document, native
        self.participant=participant
        self.originals=list(native['data'].get('originals',[]))

    def owner(self, object_id, db):
        if object_id != self.native['id']:
            raise Conflict('资产来源不一致，请重新打开记录。')
        return self.native

    def check(self, object_id, refs, db):
        self.owner(object_id, db)
        # Earlier disposal steps may refer to earlier ERP operation originals.
        result = []
        for ref in refs:
            try:
                original = self.unit.store.get(str(ref), db)
            except Missing:
                original=None
            if original is None:
                native_original=self.participant.get(str(ref))
                if native_original is None:raise Conflict('原办理依据缺失，请保留记录并联系维护人员。')
                unpack_original(native_original,self.native['id'],'asset_original')
                if native_original['id'] not in self.originals:
                    raise Conflict('该原件未列入本资产，请核对原办理记录。')
                result.append(native_original['id']);continue
            owner_id = original['data'].get('owner_id')
            owner = self.unit.get(owner_id, 'asset_operation')
            if owner['data']['asset_id'] != self.document['data']['asset_id']:
                raise Conflict('原件不属于同一资产，请重新核对。')
            RecordEvidence(self.unit.store, PREFIX+'asset_operation', None).read(owner_id, str(ref), db)
            dedupe='erp-asset-original:'+self.native['id']+':'+original['id']
            previous=db.execute(f'SELECT * FROM {self.participant.alias}.records WHERE dedupe=?',(dedupe,)).fetchone()
            if previous:
                retained=self.participant.store.row(previous)
                unpack_original(retained,self.native['id'],'asset_original')
                if retained['data']['sha256']!=original['data']['sha256']:
                    raise Conflict('留存依据与原件不一致，请保留资料并联系维护人员。')
            else:
                retained_bytes=sum(self.participant.get(item)['data']['size'] for item in self.originals)
                if len(self.originals)>=160 or retained_bytes+original['data']['size']>MAX_CASE_BYTES:
                    raise Conflict('该资产留存原件已达上限，请先核对归档方案。')
                retained=self.participant.insert(str(uuid4()),'asset_original',
                    {**deepcopy(original['data']),'owner_id':self.native['id'],
                     'erp_source':{'original_id':original['id'],'operation_id':owner_id,
                        'operation_code':owner['data']['code'],'tenant_id':self.unit.tenant}},dedupe=dedupe)
            if retained['id'] not in self.originals:self.originals.append(retained['id'])
            result.append(retained['id'])
        if not result or len(set(result)) != len(result):
            raise Conflict('请先上传并选择办理依据，同一原件无需重复选择。')
        return result


class AssetBridge:
    def employee_participant(self):
        native,_=self.native_assets()
        if native.service.people.mode!=self.store.mode:
            raise Conflict('人力名册与业务工作区不一致，请联系维护人员核对。')
        return AttachedStore(self.db,native.service.people)

    def asset_employee(self,employee_id,*,version=None):
        row=self.employee_participant().get(employee_id)
        if (row is None or row['kind']!='employee' or row['data'].get('status')!='active'
                or row['data'].get('office_tenant_id') not in {None,self.tenant}):
            raise Conflict('所选人员已离职或不属于本工作区，请重新选择在职人员。')
        if version is not None and row['version']!=version:
            raise Conflict('人员名册已有变动，请重新核对领用或交接申请。')
        return row

    def asset_employees(self,q='',before=None,limit=50):
        self.require('ADMIN','OPERATOR','REVIEWER')
        people=self.employee_participant()
        scope="kind='employee' AND json_extract(data,'$.status')='active' AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?)"
        args=[self.tenant]
        if before:
            cursor=self.db.execute(f'SELECT rowid FROM {people.alias}.records WHERE id=? AND '+scope,[before,*args]).fetchone()
            if cursor is None:raise Conflict('名册查询位置已改变，请重新查询。')
            scope+=' AND rowid<?';args.append(cursor['rowid'])
        if q.strip():
            scope+=" AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0";args.append(q.strip())
        rows=[people.store.row(x) for x in self.db.execute(f'SELECT * FROM {people.alias}.records WHERE '+scope+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
        return {'items':[{'id':x['id'],'version':x['version'],'code':x['data']['code'],'name':x['data']['name']} for x in rows[:limit]],
            'next':rows[limit-1]['id'] if len(rows)>limit else None}

    def native_assets(self):
        native = getattr(self, 'asset_service', None)
        if native is None or native.store.mode != self.store.mode:
            raise Conflict('资产台账暂不可用，请联系维护人员核对业务工作区。')
        return native, AttachedStore(self.db, native.store)

    def native_asset(self, card, *, version=None):
        native, participant = self.native_assets()
        row = participant.get(card['data']['native_asset_id'])
        if (row is None or row['kind'] != 'asset' or row['data'].get('office_tenant_id') != self.tenant
                or row['data'].get('office_erp_asset_id') != card['id']):
            raise Conflict('资产台账与财务卡片关联已改变，请保留记录并核对。')
        if version is not None and row['version'] != version:
            raise Conflict('资产保管或处置记录已有更新，请重新保存申请后审批。')
        return native, participant, row

    def create_native_asset(self, card, acquisition, reason):
        native, participant = self.native_assets()
        d = acquisition['data']; code = d['asset_code']
        if self.store.mode=='synthetic-only' and not code.startswith('TEST-'):
            raise Conflict('演示资产编号请以 TEST- 开头，避免与正式资料混淆。')
        if self.db.execute(f'SELECT 1 FROM {participant.alias}.records WHERE dedupe=? OR '
                           "(kind='asset' AND json_extract(data,'$.code')=?)", (code,code)).fetchone():
            raise Conflict('资产编号已存在，请核对原台账并使用其他编号。')
        ref = str(uuid4())
        data = {'code':code, 'title':d['title'], 'category':'asset', 'due':d['posting_date'],
            'amount':d['cost'], 'note':reason, 'result':reason, 'status':'available',
            'employee_id':None, 'location':d['location'], 'serial':d['serial'], 'condition':'working',
            'office_tenant_id':self.tenant, 'office_erp_asset_id':card['id'],
            'erp_acquisition_source':{'id':acquisition['id'],'code':d['code'],'lot_id':d['lot_id']},
            'created_by':deepcopy(d['created_by']), 'originals':[]}
        native.event(data,'fulfill',self.username,reason,
            {'status':'approved','employee_id':None,'location':'','condition':'working'},
            occurred_on=d['posting_date'], erp_source_id=acquisition['id'], erp_source_code=d['code'])
        data['asset_history'][-1]['actor_identity']=self.identity()
        return participant.insert(ref,'asset',data,dedupe=code)

    def apply_native_asset_operation(self, card, document, reason):
        from people_domain.assets import AssetAction
        d=document['data']
        native, participant, row=self.native_asset(card,version=d['native_version'])
        values=deepcopy(d['native_fields'])
        operation=values['action']; disposition=row['data'].get('disposal') or {}
        employee_version=values.pop('employee_version',None)
        if values.get('employee_id'):
            worker=self.asset_employee(values['employee_id'],version=employee_version)
        if operation=='dispose_approve' and self.username==disposition.get('requested_by'):
            raise Conflict('不能审批本人发起的资产处置，请由其他审批人办理。')
        if operation=='dispose_complete' and d['created_by']['username']==disposition.get('approved_by'):
            raise Conflict('处置结果请由审批人以外的经办人员登记。')
        actor=self.username if operation=='dispose_approve' else d['created_by']['username']
        files=AssetEvidence(self,document,row,participant)
        if operation in {'loan','return'}:
            from people_domain.transitions import admin
            retained=files.check(row['id'],d.get('originals',[]),self.db)
            native.date_check(row['data'],date.fromisoformat(values['occurred_on']))
            data=admin(row,operation,reason,employee_id=values.get('employee_id'),eligible=bool(values.get('employee_id')),
                occurred_on=date.fromisoformat(values['occurred_on']),actor=actor)
            if values.get('location'):
                data['location']=values['location'];data['asset_history'][-1]['after']['location']=values['location']
            data['asset_history'][-1]['evidence_ids']=retained
        else:
            body=AssetAction.model_validate({**values, 'key':'asset-operation-'+document['id'],
                'version':row['version'], 'note':reason, 'evidence_ids':d.get('originals',[]), 'confirmed':True})
            data=native.action_data(row,self.db,body,actor,files=files,
                employee_eligible=lambda ref:bool(self.asset_employee(ref)),employee_reader=self.asset_employee)
        data['asset_history'][-1].update(actor_identity=deepcopy(d['created_by']),
            approved_by_identity=self.identity(), erp_operation_id=document['id'],
            erp_operation_code=d['code'], erp_original_ids=deepcopy(d.get('originals',[])),
            evidence_location='native_asset_originals_with_erp_source')
        data['originals']=files.originals
        if operation=='dispose_approve':
            data['asset_history'][-1]['actor_identity']=self.identity()
        if data.get('employee_id') and values.get('employee_id'):
            data['office_custodian']={'id':worker['id'],'code':worker['data']['code'],'name':worker['data']['name'],'version':worker['version']}
            data['asset_history'][-1]['employee_summary']=deepcopy(data['office_custodian'])
        elif not data.get('employee_id'):
            data['office_custodian']=None
        return participant.change(row,data,'erp.asset.'+operation)
