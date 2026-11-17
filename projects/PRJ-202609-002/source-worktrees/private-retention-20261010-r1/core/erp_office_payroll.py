"""Account-bound native payroll preparation and private accounting releases.

Existing native calculation/evidence/transition routines are reused. Private
employee inputs require an explicit payroll function job; only approved aggregates can be
selected by the accounting service. This adapter never sends bank instructions.
"""
from copy import deepcopy
from hashlib import sha256
import re
from typing import Literal
from urllib.parse import quote,unquote
from uuid import UUID,uuid4

from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core.contracts import Completion
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,text,identifier,timestamp
from core.erp_business.upstream_rules import decimal,money
from core.erp_business.payroll_sources import RELEASE_KIND,native_values,posting,release_shape
from core.erp_office_people import iter_router_routes
from core.record_evidence import EvidenceUpload
from core.record_evidence import RecordEvidence
from core.store import Conflict,Missing,Store,encoded
from core import payroll_scope as scope
from core.erp_office_payroll_reports import OfficePayrollReports
from core.workflow_files import MAX_FILE_BYTES
from core.write_authority import protected_write
from people_domain.payroll import PayrollBatch,RealPayrollBatch,EmployeeInput,TimeInput,AttendanceInput,SettlementInput,SourceCommand,office_scope

NATIVE_ACTIONS={
    'create':('',None), 'refresh-sources':('/{batch_id}/refresh-sources',SourceCommand),
    'employee':('/{batch_id}/employees/{employee_id}',EmployeeInput),
    'time':('/{batch_id}/time-items/{item_id}',TimeInput),
    'attendance':('/{batch_id}/attendance-items/{attendance_id}',AttendanceInput),
    'statement':('/{batch_id}/statements/{employee_id}',SettlementInput),
    **{k:('/{batch_id}/'+k,SourceCommand) for k in ('prepare','reconcile','archive')},
    **{k:('/{batch_id}/'+k,Completion) for k in ('reopen','cancel')},
}


class PayrollEvidenceStore:
    def __init__(self,office):self.office=office
    def __getattr__(self,name):return getattr(self.office.store,name)
    def change(self,object_id,version,action,key,payload,callback,*,guard=None):
        def change(row,db):
            scope.before(action,row,db)
            return scope.after(action,row,callback(row,db),db)
        return self.office.store.change(object_id,version,action,key,payload,change,guard=guard)


class OfficePayroll:
    def __init__(self,office):
        self.office,self.auth=office,office.auth
        self.native=office.people.payroll;self.store=office.people.people;self.lock=office.people.lock
        self.functions=office.functions
        self.files=RecordEvidence(PayrollEvidenceStore(self),self.native.kind,self.lock,self.native.upload_guard)
        self.handlers={}
        for action,(path,_model) in NATIVE_ACTIONS.items():
            matches=[r.endpoint for r in iter_router_routes(self.native.router) if getattr(r,'path',None)=='/api/people/payroll'+path and 'POST' in (getattr(r,'methods',None) or set())]
            if len(matches)!=1:raise ValueError('native payroll action adapter is missing or ambiguous: '+action)
            self.handlers[action]=matches[0]
        router=self.router=APIRouter(prefix='/api/erp/office/payroll',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.require(identity);self.read_guard(request,identity)
            return {'mode':self.store.mode,'roles':sorted(identity['roles']),'private_payroll':True,
                'operator':self.functions.allows(identity,'payroll','operator'),'reviewer':self.functions.allows(identity,'payroll','reviewer'),
                'admin':'ADMIN' in identity['roles'],
                'roster_access':self.functions.allows(identity,'people','operator') or self.functions.allows(identity,'people','reviewer')}

        @router.get('/native')
        def batches(request:Request,q:str=Query(default='',max_length=160),before:UUID|None=None,
                    limit:int=Query(default=50,ge=1,le=100),legacy:bool=False,identity=Depends(auth.read)):
            self.require(identity)
            if legacy:self.functions.admin(identity)
            sql,args=self.batch_where(identity,legacy)
            with self.lock,self.store.connect() as db:
                if before:
                    row=db.execute('SELECT rowid FROM records WHERE id=? AND '+sql,[str(before),*args]).fetchone()
                    if not row:raise Conflict('查询位置已改变，请重新查询。')
                    sql+=' AND rowid<?';args.append(row['rowid'])
                if q.strip():sql+=" AND instr(json_extract(data,'$.code')||' '||json_extract(data,'$.period'),?)>0";args.append(q.strip())
                rows=[{'id':x['id'],'version':x['version'],'data':{k:x[k] for k in ('code','period','status','cutoff_on','due','office_tenant_id')}} for x in db.execute("SELECT id,version,json_extract(data,'$.office_tenant_id') AS office_tenant_id,json_extract(data,'$.code') AS code,json_extract(data,'$.period') AS period,json_extract(data,'$.status') AS status,json_extract(data,'$.cutoff_on') AS cutoff_on,json_extract(data,'$.due') AS due FROM records WHERE "+sql+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
                if not legacy:
                    for item in rows:
                        if scope.company(item,db)!=identity['tenant_id']:raise Conflict('工资批次公司归属已有变化，请重新查询。')
                result={'items':[{'id':r['id'],'version':r['version'],'code':r['data']['code'],'period':r['data']['period'],
                    'status':r['data']['status'],'cutoff_on':r['data']['cutoff_on'],'due':r['data']['due']} for r in rows[:limit]],
                    'next':rows[limit-1]['id'] if len(rows)>limit else None}
            self.read_guard(request,identity)
            if legacy:self.functions.admin(identity)
            return result

        @router.get('/native/{batch_id}')
        def batch(batch_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with self.lock,self.store.connect() as db:
                row=self.batch(str(batch_id),identity,db)
                result={'record':row,'originals':self.native.files.metadata(row,db),**self.native.inspect(row,db)}
                result['releases']=[self.store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.batch_id')=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC",
                    (RELEASE_KIND,row['id'],identity['tenant_id']))]
                result['salary_slips']=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.code') AS code,json_extract(data,'$.employee_id') AS employee_id,json_extract(data,'$.status') AS status FROM records WHERE kind='erp_salary_slip' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.batch_id')=? ORDER BY rowid DESC LIMIT 501",(identity['tenant_id'],row['id']))]
                if len(result['salary_slips'])>500:raise Conflict('本批工资条版本较多，请先在工资条页按员工核对完整历史。')
                result['salary_slip_lock']=any(x['status'] in {'pending','published','void_pending'} for x in result['salary_slips'])
            self.read_guard(request,identity)
            with self.store.readonly() as db:self.batch(str(batch_id),identity,db)
            return scope.public(result)

        @router.post('/native/{batch_id}/adopt')
        def adopt(batch_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.adopt(str(batch_id),body,request,identity)

        @router.post('/native')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.native_change('create',{},body,request,identity)

        @router.post('/native/{batch_id}/actions/{action}')
        def action(batch_id:UUID,action:Literal['refresh-sources','prepare','reconcile','archive','reopen','cancel'],
                   body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.native_change(action,{'batch_id':str(batch_id)},body,request,identity)

        @router.post('/native/{batch_id}/employees/{employee_id}')
        def employee(batch_id:UUID,employee_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.native_change('employee',{'batch_id':str(batch_id),'employee_id':str(employee_id)},body,request,identity)

        @router.post('/native/{batch_id}/statements/{employee_id}')
        def statement(batch_id:UUID,employee_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.native_change('statement',{'batch_id':str(batch_id),'employee_id':str(employee_id)},body,request,identity)

        @router.post('/native/{batch_id}/time-items/{item_id}')
        def time_item(batch_id:UUID,item_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.native_change('time',{'batch_id':str(batch_id),'item_id':str(item_id)},body,request,identity)

        @router.post('/native/{batch_id}/attendance-items/{attendance_id}')
        def attendance_item(batch_id:UUID,attendance_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.native_change('attendance',{'batch_id':str(batch_id),'attendance_id':str(attendance_id)},body,request,identity)

        @router.post('/native/{batch_id}/originals')
        async def upload(batch_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),
                         x_file_name:str=Header(),x_change_reason:str=Header(),identity=Depends(auth.write)):
            self.require(identity,write=True)
            with self.store.readonly() as db:self.batch(str(batch_id),identity,db)
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请先选择工资原件。')
            try:body=EvidenceUpload(key=self.key(identity,x_command_key),version=x_record_version,
                filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise HTTPException(422,'请核对原件名称和上传说明。') from None
            raw=bytearray()
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw)>MAX_FILE_BYTES:raise HTTPException(413,'文件较大，请选择不超过 8 MB 的工资原件。')
            return await run_in_threadpool(self.upload,str(batch_id),body,bytes(raw),request,identity)

        @router.get('/native/{batch_id}/originals/{original_id}')
        def original(batch_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with self.lock,self.store.connect() as db:
                self.batch(str(batch_id),identity,db)
                metadata,raw=self.native.files.read(str(batch_id),str(original_id),db)
            self.read_guard(request,identity)
            with self.store.readonly() as db:self.batch(str(batch_id),identity,db)
            return Response(raw,media_type=metadata['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(metadata['filename'],safe='')})

        @router.get('/releases')
        def releases(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.require(identity)
            with self.lock,self.store.connect() as db:
                rows=[self.store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND instr(json_extract(data,'$.code')||' '||json_extract(data,'$.period'),?)>0 ORDER BY rowid DESC LIMIT 501",(RELEASE_KIND,identity['tenant_id'],q.strip()))]
                if len(rows)>500:raise Conflict('汇总记录较多，请按编号或月份缩小范围。')
            self.read_guard(request,identity);return {'items':rows}

        @router.get('/releases/{release_id}')
        def release(release_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with self.lock,self.store.connect() as db:
                row=self.release(str(release_id),identity,db);binding=posting(db,row['id'])
            self.read_guard(request,identity);return {'record':row,'accounting':binding}

        @router.post('/releases')
        def create_release(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.release_change('create',None,body,request,identity)

        @router.post('/releases/{release_id}/actions/{action}')
        def release_action(release_id:UUID,action:Literal['edit','submit','withdraw','approve','return','cancel','request_revoke','approve_revoke','reject_revoke'],
                           body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.release_change(action,str(release_id),body,request,identity)

        self.reports=OfficePayrollReports(self)
        from core.payroll_compensation import PayrollCompensation
        self.compensation=PayrollCompensation(self)
        from core.erp_office_salary_slips import OfficeSalarySlips
        self.slips=OfficeSalarySlips(self)
        from core.erp_office_payroll_receipts import OfficePayrollReceipts
        self.receipts=OfficePayrollReceipts(self)
        self.router.include_router(self.receipts.router)

    def batch_where(self,identity,legacy=False):
        sql="kind='payroll_preparation'";args=[]
        if legacy:
            sql+=" AND json_extract(data,'$.office_tenant_id') IS NULL AND id NOT IN (SELECT json_extract(data,'$.batch_id') FROM records WHERE kind=?)"
            args.append(scope.SCOPE)
        else:
            sql+=" AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.batch_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?))"
            args.extend((identity['tenant_id'],scope.SCOPE,identity['tenant_id']))
        return sql,args

    def batch(self,batch_id,identity,db):
        self.require(identity)
        meta=db.execute("SELECT id,kind,json_extract(data,'$.office_tenant_id') AS tenant FROM records WHERE id=?",(identifier(batch_id),)).fetchone()
        if not meta or meta['kind']!=self.native.kind:
            raise Missing('未找到本公司的工资批次，请重新打开公司已核对的批次。')
        stub={'id':meta['id'],'data':{'office_tenant_id':meta['tenant']}}
        if scope.company(stub,db)!=identity['tenant_id']:
            raise Missing('工资批次尚未归属本公司，请由管理员核对原归属。')
        row=self.native.get(batch_id,db)
        self._require_company_batch_shape(row,identity['tenant_id'],db)
        scope.retained_scope(self.store,row,identity['tenant_id'],db)
        return row

    @staticmethod
    def _require_company_batch_shape(row,tenant,db):
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or data.get('status') not in {'draft','prepared','reconciled','archived','cancelled'}:
            raise Conflict('工资批次状态或来源结构无法确认，请保留原批次并核对。')
        if data.get('office_tenant_id') is not None:
            if data.get('office_tenant_id')!=tenant or data.get('office_payroll_source')!='company/1' or not isinstance(data.get('office_owner'),dict) or data['office_owner'].get('tenant_id')!=tenant:
                raise Conflict('工资批次公司归属或来源模式无法确认，请保留原批次并核对。')
            if not isinstance(data.get('office_history'),list):
                raise Conflict('工资批次公司办理历史缺失，请保留原记录并核对。')
        raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                       (scope.SCOPE,'office-payroll:'+row['id'])).fetchone()
        if raw:
            binding=Store.row(raw)['data']
            required=('tenant_id','batch_id','source_version','source_sha256','references','actor','reason','at')
            if any(binding.get(key) is None for key in required) or binding.get('tenant_id')!=tenant or binding.get('batch_id')!=row['id']:
                raise Conflict('旧工资批次归属记录缺少公司、版本或历史依据，请保留原记录并核对。')
            if type(binding.get('source_version')) is not int or binding['source_version']<1 or not re.fullmatch(r'[a-f0-9]{64}',str(binding.get('source_sha256'))):
                raise Conflict('旧工资批次归属版本或指纹无法确认，请保留原记录并核对。')
            if not isinstance(binding.get('references'),dict) or not isinstance(binding.get('actor'),dict):
                raise Conflict('旧工资批次归属快照无法确认，请保留原记录并核对。')

    def object_guard(self,guard,identity,batch_id,*,write=True):
        def check():
            current=guard();self.require(identity,write=write)
            if batch_id:
                with self.store.readonly() as db:self.batch(batch_id,identity,db)
            return current
        return check

    def context(self,identity,guard,reason):
        def before(action,row,db,data):
            self.require(identity,write=True)
            if row:self.batch(row['id'],identity,db)
            return data
        def after(action,row,data,db):
            self.require(identity,write=True)
            data=deepcopy(data)
            if row is None:
                # Do not create a second company batch with an adopted old code.
                sql,args=self.batch_where(identity)
                if db.execute("SELECT 1 FROM records WHERE "+sql+" AND json_extract(data,'$.code')=? LIMIT 1",[*args,data['code']]).fetchone():
                    raise Conflict('本公司已有相同工资批次编号，请打开原批次或更换编号。')
                data.update(office_tenant_id=identity['tenant_id'],office_payroll_source='company/1',
                    office_owner=self.actor(identity))
            else:self.batch(row['id'],identity,db)
            data['office_fact_editors']=sorted(set(data.get('office_fact_editors',[]))|{identity['username']})
            data.setdefault('office_history',[]).append({'at':timestamp(),'action':action,'actor':self.actor(identity),'reason':reason,
                'previous_version':row['version'] if row else 0})
            if len(data['office_history'])>2000:raise Conflict('工资办理历史较多，请先核对完整归档安排。')
            return data
        return office_scope(guard,tenant=identity['tenant_id'],before=before,after=after)

    def upload(self,batch_id,body,raw,request,identity):
        def perform(guard):
            scoped=self.object_guard(guard,identity,batch_id)
            with self.context(identity,scoped,body.reason):
                return self.files.upload(batch_id,body,raw,identity['username'],guard=scoped)
        result=protected_write(self.auth,self.lock,request,identity,perform,
            extra_guard=lambda:self.require(identity,write=True))
        return scope.public(result)

    def adopt(self,batch_id,body,request,identity):
        self.functions.admin(identity);fields(body.fields,())
        def operation(db):
            row=self.native.get(batch_id,db)
            if row['version']!=body.version:raise Conflict('原工资批次已有变化，请刷新后核对。')
            if scope.company(row,db) is not None:raise Conflict('本批已有公司归属，请保留原归属并打开原记录。')
            refs=scope.retained_scope(self.store,row,identity['tenant_id'],db)
            # This separate record preserves the exact old native batch bytes,
            # versions, cycles, release fingerprints and original audit chain.
            data={'tenant_id':identity['tenant_id'],'batch_id':batch_id,'source_version':row['version'],
                'source_sha256':sha256(encoded(row).encode()).hexdigest(),'references':refs,
                'actor':self.actor(identity),'reason':body.reason,'at':timestamp()}
            return self.native._insert(db,scope.SCOPE,data,'office-payroll:'+batch_id)
        return protected_write(self.auth,self.lock,request,identity,
            lambda guard:self.store.command(self.key(identity,body.key),
                ['payroll.company.adopt',identity['tenant_id'],identity['username'],batch_id,body.model_dump(mode='json')],operation,guard=guard),
            extra_guard=lambda:self.functions.admin(identity))

    def require(self,identity,*,review=False,write=False):
        self.office.require();self.office.policy.principal(identity)
        if review:self.functions.require(identity,'payroll','reviewer')
        elif write:self.functions.require(identity,'payroll','operator')
        elif not (self.functions.allows(identity,'payroll','operator') or self.functions.allows(identity,'payroll','reviewer')):
            raise HTTPException(403,'当前账号尚无薪资岗位，请联系管理员核对岗位分配。')

    def read_guard(self,request,identity):
        self.office.read_guard(request,identity,tuple(sorted(identity['roles'])));self.require(identity)

    @staticmethod
    def actor(identity):return {k:deepcopy(identity[k]) for k in ('tenant_id','username','display_name','roles')}

    @staticmethod
    def key(identity,original):
        text(original,'办理编号',maximum=128)
        if len(original)<8:raise Conflict('请刷新表单后重新办理。')
        return 'office-payroll:'+sha256(encoded([identity['tenant_id'],identity['username'],original]).encode()).hexdigest()

    def native_change(self,action,parameters,body,request,identity):
        self.require(identity,write=True)
        model=NATIVE_ACTIONS[action][1]
        if action=='create':
            values=fields(body.fields,('code','period','cutoff_on','due'),('code','period','cutoff_on','due'))
            model=RealPayrollBatch if self.store.mode=='production' else PayrollBatch
            payload={**values,'key':self.key(identity,body.key),'note':body.reason,'synthetic':self.store.mode!='production'}
        else:
            allowed={'employee':('included','lines','source_fingerprint'),'time':('included','source_fingerprint'),
                'attendance':('included','source_fingerprint'),
                'statement':('gross','deductions','net','original_id','reference','source_fingerprint')}.get(action,
                ('source_fingerprint',) if model is SourceCommand else ())
            values=fields(body.fields,allowed,allowed)
            payload={**values,'key':self.key(identity,body.key),'version':body.version,'note':body.reason,'confirmed':True}
        try:native_body=model.model_validate(payload)
        except ValidationError:raise Conflict('工资资料填写不完整，请核对日期、金额、人员及原件。') from None
        def perform(guard):
            scoped=self.object_guard(guard,identity,parameters.get('batch_id'))
            with self.context(identity,scoped,body.reason):return self.handlers[action](**parameters,body=native_body,identity=identity)
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.require(identity,write=True))
        with self.store.readonly() as db:self.batch(result['id'],identity,db)
        return scope.public(result)

    def release(self,release_id,identity,db):
        row=self.store.get(identifier(release_id),db)
        if row['kind']!=RELEASE_KIND or row['data'].get('tenant_id')!=identity['tenant_id']:raise Missing('未找到本工作区的工资财务汇总。')
        release_shape(row)
        return row

    def own(self,row,identity):
        if row['data']['created_by']['username']!=identity['username']:raise Conflict('请由原汇总经办人修改或提交；原业务记录继续保留。')

    def reviewer(self,row,identity):
        self.require(identity,review=True);d=row['data']
        # A payroll reviewer must be a currently authenticated platform actor
        # and must be independent from every private source contributor.  Keep
        # malformed historical releases readable, but stop them before a new
        # approval can turn an unverifiable private source into a financial
        # release.
        creator=d.get('created_by')
        submitted=d.get('submitted_by')
        revocation=d.get('revocation_requested_by')
        contributors=d.get('private_contributors')
        if (not isinstance(creator,dict) or not isinstance(creator.get('username'),str)
                or submitted is not None and (not isinstance(submitted,dict) or not isinstance(submitted.get('username'),str))
                or revocation is not None and (not isinstance(revocation,dict) or not isinstance(revocation.get('username'),str))
                or not isinstance(contributors,list)
                or any(not isinstance(actor,str) or not actor.startswith('platform:') for actor in contributors)):
            raise Conflict('工资汇总的私密来源参与人或统一账号快照无法确认，请保留原记录并重新核对。')
        participants={creator['username'],(submitted or {}).get('username'),
            (revocation or {}).get('username'),*contributors}
        if identity['username'] in participants:raise Conflict('不能审批本人准备、提交或发起撤销的工资汇总，请交由其他审批人。')

    def values(self,body,identity,db,*,new_use=False):
        from core.payroll_deduction_clearing import PRIVATE,EXTRA,classify
        v=fields(body,PRIVATE+EXTRA,PRIVATE)
        self.batch(identifier(v['batch_id']),identity,db)
        values,_batch,originals=native_values(self.native,v['batch_id'],v['batch_version'],db,tenant=identity['tenant_id'])
        from core.compensation_receipt_basis import fresh_batch
        fresh_batch(self.native,_batch,identity,db)
        # Legacy shared-owner decisions are kept, but cannot be presented as
        # independently prepared by a known platform actor for a new release.
        for stage in ('prepared','reconciled','archived'):
            event=_batch['data']['cycles'][-1].get(stage) or {}
            actor=event.get('actor_identity') or {}
            if (actor.get('tenant_id')!=identity['tenant_id'] or
                    not isinstance(actor.get('username'),str) or not actor['username'].startswith('platform:') or
                    actor['username']!=event.get('actor') or
                    not set(actor.get('roles',[]))&{'ADMIN','OPERATOR'}):
                raise Conflict('原工资准备或结算记录尚未对应统一账号，请重新打开本批，核对来源、明细和结算表后再编制新汇总；原记录继续保留。')
        withheld,reduction,employer=(decimal(v[k]) for k in ('withheld','expense_reduction','employer_contribution'))
        adopted=[x['compensation'] for x in _batch['data']['employees'].values() if x['included'] and x.get('compensation')]
        if adopted:
            known_tax=sum((decimal(x['withholding']) for x in adopted),decimal('0'))
            known_employer=sum((decimal(x['totals']['employer']) for x in adopted),decimal('0'))
            included=sum(bool(x['included']) for x in _batch['data']['employees'].values())
            if withheld<known_tax or employer<known_employer or len(adopted)==included and (employer!=known_employer or 'other_deductions' in v and withheld!=known_tax):
                raise Conflict('请按核准测算核对个税和单位承担；全部采用核准测算的新分类汇总，这两项须与原合计一致。')
        decimal(money(decimal(values['totals']['gross'])+employer))
        classification=classify(v,values['totals']['deductions'],originals,new_use=new_use)
        original=identifier(v['employer_original_id']) if v['employer_original_id'] else None
        if employer and original not in {x['id'] for x in originals}:raise Conflict('请为单位承担部分选择本批已有的独立缴费依据。')
        if not employer and original:raise Conflict('没有单位承担金额时无需选择缴费依据。')
        return {**values,**classification,'withheld':money(withheld),'expense_reduction':money(reduction),
            'employer_contribution':money(employer),'employer_original_id':original}

    def validate(self,row,identity,db):
        from core.payroll_deduction_clearing import fields_from
        values=self.values(fields_from(row['data']),identity,db)
        if any(values[k]!=row['data'][k] for k in values):raise Conflict('原工资批次已经变化，请重新保存汇总草稿。')

    def replace(self,row,data,identity,action,reason,db):
        previous={k:deepcopy(v) for k,v in row['data'].items() if k!='history'}
        history=deepcopy(row['data'].get('history',[]))
        if len(history)>=500:raise Conflict('工资汇总修改历史已达容量，请先核对归档。')
        history.append({'action':action,'at':timestamp(),'actor':self.actor(identity),'reason':reason,'previous':previous,'previous_version':row['version']})
        return self.native._replace(db,row,{**data,'history':history,'updated_at':timestamp()},'payroll.release.'+action)

    def release_change(self,action,release_id,body,request,identity):
        review=action in {'approve','return','approve_revoke','reject_revoke'};self.require(identity,review=review,write=not review)
        key=self.key(identity,body.key);reason=text(body.reason,'办理原因',maximum=1000)
        def change(db):
            if action=='create':
                values=self.values(body.fields,identity,db,new_use=True)
                count=db.execute('SELECT count(*) FROM records WHERE kind=?',(RELEASE_KIND,)).fetchone()[0]+1
                return self.native._insert(db,RELEASE_KIND,{**values,'schema':'payroll-release/1','tenant_id':identity['tenant_id'],
                    'code':'PR-'+str(count).zfill(7),'status':'draft','created_by':self.actor(identity),'created_at':timestamp(),'reason':reason,'history':[]})
            row=self.release(release_id,identity,db);d=deepcopy(row['data'])
            if type(body.version) is not int or row['version']!=body.version:raise Conflict('工资汇总已有更新，请刷新后核对。')
            if action!='edit':fields(body.fields,())
            if review:self.reviewer(row,identity)
            if action in {'edit','submit','withdraw','cancel'}:self.own(row,identity)
            if action=='edit':
                if d['status'] not in {'draft','returned'}:raise Conflict('请先退回工资汇总，再修改来源。')
                d.update(self.values(body.fields,identity,db,new_use=True));d['status']='draft'
            elif action=='submit':
                if d['status'] not in {'draft','returned'}:raise Conflict('本汇总当前不能提交。')
                self.validate(row,identity,db)
                if db.execute("SELECT 1 FROM records WHERE kind=? AND id<>? AND json_extract(data,'$.batch_id')=? AND json_extract(data,'$.status') IN ('pending','approved','revocation_pending') LIMIT 1",(RELEASE_KIND,row['id'],d['batch_id'])).fetchone():
                    raise Conflict('原工资批次已有待审批或已批准财务汇总，请核对原记录。')
                d.update(status='pending',submitted_by=self.actor(identity))
            elif action in {'withdraw','return'}:
                if d['status']!='pending':raise Conflict('本汇总当前不处于待审批阶段。')
                d['status']='draft' if action=='withdraw' else 'returned'
            elif action=='cancel':
                if d['status'] not in {'draft','returned'}:raise Conflict('已提交或批准汇总请先撤回或发起撤销。')
                d['status']='cancelled'
            elif action=='approve':
                if d['status']!='pending':raise Conflict('请先提交工资财务汇总审批。')
                self.validate(row,identity,db);d.update(status='approved',approval=self.actor(identity),approved_on=self.native.today().isoformat())
                summary={'schema':'payroll-accounting-summary/1','release_id':row['id'],'code':d['code'],'tenant_id':d['tenant_id'],
                    'period':d['period'],'totals':deepcopy(d['totals']),'currency':'CNY','approved_on':d['approved_on'],'approval':d['approval'],
                    'withheld':d['withheld'],'expense_reduction':d['expense_reduction'],'employer_contribution':d['employer_contribution'],
                    'participants':sorted({d['created_by']['username'],d['submitted_by']['username']}|{x for x in d['private_contributors'] if x.startswith('platform:')})}
                from core.payroll_deduction_clearing import public_extra
                summary.update(public_extra(d))
                d.update(approved_summary=summary,summary_sha256=sha256(encoded(summary).encode()).hexdigest())
            elif action in {'request_revoke','approve_revoke','reject_revoke'}:
                expected='approved' if action=='request_revoke' else 'revocation_pending'
                if d['status']!=expected:raise Conflict('汇总撤销状态已有变化，请重新核对。')
                binding=posting(db,row['id'])
                if binding and binding['data']['active']:raise Conflict('本汇总已有费用凭证，请先由财务冲销相关资金和费用凭证。')
                if action=='request_revoke':d.update(status='revocation_pending',revocation_requested_by=self.actor(identity))
                elif action=='approve_revoke':d.update(status='revoked',revoked_by=self.actor(identity))
                else:d.update(status='approved',revocation_rejected_by=self.actor(identity))
            else:raise Conflict('请选择正确的工资汇总办理入口。')
            return self.replace(row,d,identity,action,reason,db)
        return protected_write(self.auth,self.lock,request,identity,
            lambda guard:self.store.command(key,['office-payroll-release/1',identity['tenant_id'],identity['username'],action,release_id,body.model_dump(mode='json')],change,guard=guard),
            extra_guard=lambda:self.require(identity,review=review,write=not review))
