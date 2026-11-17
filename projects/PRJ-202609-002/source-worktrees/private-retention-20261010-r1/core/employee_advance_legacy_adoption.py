"""Explicit adoption of an existing native employee loan without creating debt."""
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4
from core import people_authority
from core.attached_store import AttachedStore
from core.employee_advance_sources import PeopleRead
from core.employee_advance_funding import BINDING,FinanceRead
from core.record_evidence import unpack_original
from core.store import Conflict,Missing,Store,encoded
from core.erp_business.repository import fields,timestamp,PREFIX
from core.erp_business.upstream_rules import decimal,money


KIND='employee_advance_legacy_adoption'
LEGACY_BINDING='erp_employee_advance_legacy'


class EmployeeAdvanceLegacyAdoption:
    def _require_legacy_adoption_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','source_id','source_version','loan_id','employee_id','basis_sha256','amount','remaining','originals','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+KIND or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史旧借款采用缺少原借款、员工、金额、原件或版本依据，请保留原记录并核对。')
        if data.get('status') not in {'draft','returned','pending','posted','cancelled'} or type(data.get('source_version')) is not int or not isinstance(data.get('originals'),list):
            raise Conflict('历史旧借款采用状态、版本或原件结构无法确认，请保留原记录并核对。')
        if data.get('status') in {'posted','cancelled'} and not isinstance(data.get('approval'),dict):
            raise Conflict('已采用旧借款记录缺少审批封存，请保留原记录并核对。')
        if data.get('status')=='posted' and not data.get('legacy_binding_id'):
            raise Conflict('已采用旧借款记录缺少原生采用绑定，请保留原记录并核对。')
        return data

    def legacy_adoptions(self,as_of):
        if not self.finance_service:return []
        finance=StoreParticipant(self.db,self.finance_service.store)
        rows=self.db.execute('SELECT * FROM '+finance.alias+".records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid LIMIT 5001",(LEGACY_BINDING,self.tenant)).fetchall()
        if len(rows)>5000:raise Conflict('旧员工借款采用记录较多，请先安排完整归档。')
        result=[]
        for raw in rows:
            row=Store.row(raw);d=row['data'];events=d.get('history',[]);adopted=next((x for x in events if x.get('action')=='adopt'),None);reversed_on=d.get('reversed_on')
            if adopted and adopted.get('at','')[:10]<=as_of and (not reversed_on or reversed_on>as_of):
                result.append({'id':row['id'],'adoption_id':d.get('adoption_id'),'loan_id':d['loan_id'],'employee_id':d['employee_id'],'amount':d['amount'],'remaining':d['remaining'],'basis_sha256':d['basis_sha256'],'status':'已采用，纳入历史核对'})
        return result

    def legacy_context(self,loan_id,participant):
        loan=participant.get(loan_id);facts=loan['data'].get('facts',{});link=loan['data'].get('office_employee_advance') or {}
        if loan['kind']!='obligation' or facts.get('employee_category')!='loan' or facts.get('direction')!='receivable' or not facts.get('employee_id') or facts.get('currency')!='CNY':
            raise Conflict('原记录不是可采用的人民币员工借款应收。')
        raw=self.db.execute("SELECT * FROM "+participant.alias+".records WHERE kind=? AND json_extract(data,'$.loan_id')=? AND json_extract(data,'$.active')=1 LIMIT 2",(LEGACY_BINDING,loan['id'])).fetchall()
        if raw:raise Conflict('这笔旧员工借款已有有效采用归属，请打开原采用记录。')
        funded=self.db.execute("SELECT 1 FROM "+participant.alias+".records WHERE kind=? AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.active')=1 LIMIT 1",(BINDING,loan['id'])).fetchone()
        if funded:raise Conflict('这笔员工借款已有实际发放归属，不应按旧借款再次采用。')
        people=AttachedStore(self.db,self.finance_service.people.people);view=PeopleRead(self.db,people.alias);employee=people_authority.employee(self.finance_service.people.people,facts['employee_id'],self.tenant,view)
        detail=self.finance_service.obligations.detail(loan,FinanceRead(self.db,participant.alias))
        if detail['problems']:raise Conflict('原员工借款存在来源、原件或往来核对问题，不能采用。')
        if not loan['data'].get('originals'):raise Conflict('原员工借款缺少原件依据，不能采用。')
        proofs=[unpack_original(participant.get(ref),loan['id'],self.finance_service.obligations.files.kind)[0] for ref in loan['data']['originals']]
        basis=sha256(encoded({'loan_id':loan['id'],'version':loan['version'],'facts':facts,'basis':loan['data'].get('basis'),'confirmation':loan['data'].get('confirmation'),'originals':proofs}).encode()).hexdigest()
        owner=(loan['data'].get('office_owner') or {}).get('tenant_id')
        if owner is not None and owner!=self.tenant:raise Conflict('原员工借款不属于当前公司，请保留原资料。')
        if owner is None and people_authority.scope(employee,view)!=self.tenant:raise Conflict('原员工借款无法通过员工资料确认公司归属，请先补归属依据。')
        return {'loan':loan,'employee':employee,'detail':detail,'basis':basis,'proofs':proofs}

    def legacy_options(self,loan_id):
        self.advance_authority('operator')
        participant=StoreParticipant(self.db,self.finance_service.store);c=self.legacy_context(loan_id,participant)
        return {'loan_id':c['loan']['id'],'loan_code':c['loan']['data']['facts']['code'],'loan_version':c['loan']['version'],'employee_id':c['employee']['id'],'employee_code':c['employee']['data']['code'],'employee_name':c['employee']['data']['name'],'amount':c['loan']['data']['facts']['amount'],'remaining':c['detail']['remaining'],'basis_sha256':c['basis']}

    def legacy_values(self,body,*,exclude=None):
        v=fields(body,('source_id','source_version','employee_id','basis_sha256'),('source_id','source_version','employee_id','basis_sha256'))
        participant=StoreParticipant(self.db,self.finance_service.store);c=self.legacy_context(v['source_id'],participant)
        if type(v['source_version']) is not int or v['source_version']!=c['loan']['version'] or v['employee_id']!=c['employee']['id'] or v['basis_sha256']!=c['basis']:raise Conflict('旧员工借款原始版本、员工或依据已变化，请刷新后重新采用。')
        return {'source_id':c['loan']['id'],'source_version':c['loan']['version'],'loan_id':c['loan']['id'],'loan_code':c['loan']['data']['facts']['code'],'employee_id':c['employee']['id'],'employee_code':c['employee']['data']['code'],'employee_name':c['employee']['data']['name'],'basis_sha256':c['basis'],'amount':c['loan']['data']['facts']['amount'],'remaining':c['detail']['remaining'],'originals':c['proofs'],'native_facts':deepcopy(c['loan']['data']['facts']),'native_basis':deepcopy(c['loan']['data'].get('basis'))}

    def create_employee_advance_legacy_adoption(self,body,reason):
        self.require('ADMIN','OPERATOR');return self.new(KIND,{**self.legacy_values(body),'status':'draft','reason':reason})

    def validate_employee_advance_legacy_adoption(self,row):
        self._require_legacy_adoption_shape(row)
        d=row['data'];actual=self.legacy_values({'source_id':d['source_id'],'source_version':d['source_version'],'employee_id':d['employee_id'],'basis_sha256':d['basis_sha256']},exclude=row['id'])
        if any(d[k]!=actual[k] for k in actual):raise Conflict('旧员工借款来源已有变化，请重新保存采用草稿。')

    def approve_employee_advance_legacy_adoption(self,row,reason):
        self._require_legacy_adoption_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交旧员工借款采用审批。')
        self.validate_employee_advance_legacy_adoption(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        participant=StoreParticipant(self.db,self.finance_service.store);c=self.legacy_context(d['source_id'],participant)
        value={'schema':'employee-advance-legacy/1','tenant_id':self.tenant,'active':True,'adoption_id':row['id'],'loan_id':c['loan']['id'],'loan_version':c['loan']['version'],'employee_id':c['employee']['id'],'basis_sha256':c['basis'],'amount':c['loan']['data']['facts']['amount'],'remaining':c['detail']['remaining'],'originals':c['proofs'],'approval':self.identity(),'reason':reason,'history':[{'action':'adopt','at':timestamp(),'actor':self.identity(),'reason':reason}]}
        binding=participant.insert(str(uuid4()),LEGACY_BINDING,value,dedupe='employee-advance-legacy:'+row['id'])
        return self.save(row,{**source['data'],'status':'posted','legacy_binding_id':binding['id']},'post',reason)

    def reverse_employee_advance_legacy_adoption(self,target,request,reason):
        self._require_legacy_adoption_shape(target)
        d=target['data'];participant=StoreParticipant(self.db,self.finance_service.store);raw=self.db.execute('SELECT * FROM '+participant.alias+'.records WHERE kind=? AND dedupe=?',(LEGACY_BINDING,'employee-advance-legacy:'+target['id'])).fetchone();binding=Store.row(raw) if raw else None
        if not binding or not binding['data'].get('active') or binding['data'].get('adoption_id')!=target['id']:raise Conflict('旧员工借款采用关联已变化，请保留原记录。')
        loan=participant.get(binding['data']['loan_id']);detail=self.finance_service.obligations.detail(loan,FinanceRead(self.db,participant.alias))
        if detail['problems']:raise Conflict('原员工借款已有问题，请先核对后再撤销采用。')
        value=deepcopy(binding['data']);value.update(active=False,reversal_id=request['id'],reversed_on=request['data']['posting_date']);value['history'].append({'action':'reverse','at':timestamp(),'actor':self.identity(),'request_id':request['id'],'reason':reason});participant.change(binding,value,'employee-advance.legacy-reverse')


class StoreParticipant:
    def __init__(self,db,store):
        from core.attached_store import AttachedStore
        self._attached=AttachedStore(db,store);self.alias=self._attached.alias;self.store=store;self.db=db
    def __getattr__(self,name):return getattr(self._attached,name)
