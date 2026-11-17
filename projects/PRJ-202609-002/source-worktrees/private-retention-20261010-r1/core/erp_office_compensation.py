"""Private salary structures, dated assignments, tax versions and calculations."""
import base64
from copy import deepcopy
from datetime import date,datetime,timezone
from typing import Literal
from urllib.parse import quote,unquote
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from core import people_authority as access
from core.compensation_models import MODELS,Kind,Inputs
from core.compensation_sources import CompensationSources,PREFIX,digest
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core.record_evidence import RecordEvidence,EvidenceUpload
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import validate_file,MAX_FILE_BYTES,MAX_CASE_BYTES
from core.write_authority import protected_write

REVIEWS={'approve','return','approve_deactivate','reject_deactivate'}
ACTIONS={'edit','submit','withdraw','approve','return','cancel','revise','request_deactivate','approve_deactivate','reject_deactivate','calculate','upload'}


class OfficeCompensation(CompensationSources):
    def __init__(self,people):
        self.p,self.office,self.auth,self.store,self.functions=people,people.office,people.auth,people.store,people.functions
        self.lock=self.office.lock;self.office.compensation=self;self.p.people.office_compensation=self
        self.files={kind:RecordEvidence(self.store,PREFIX+kind,self.lock) for kind in MODELS}
        router=self.router=APIRouter(prefix='/api/erp/office/compensation',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                own=access.mine(db,identity);employee=access.employee(self.store,own['data']['employee_id'],identity['tenant_id'],db) if own and 'BUSINESS_USER' in identity['roles'] else None
                result={'operator':self.op(identity),'reviewer':self.rv(identity),'employee':access.public_employee(employee) if employee else None}
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:
                own=access.mine(db,identity)
                if (own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else None)!=(employee['id'] if employee else None):raise Conflict('员工关联已有变化，请重新打开薪资资料。')
            if result['operator']!=self.op(identity) or result['reviewer']!=self.rv(identity):raise Conflict('薪资岗位已有变化，请重新打开。')
            return result

        @router.get('/employees')
        def employees(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.require(identity,'operator')
            with self.store.readonly() as db:
                rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?)) AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0 ORDER BY id LIMIT 201",(identity['tenant_id'],access.SCOPE,identity['tenant_id'],q.strip()))]
                if len(rows)>200:raise Conflict('员工较多，请按工号或姓名缩小范围。')
                result=[access.public_employee(access.employee(self.store,x['id'],identity['tenant_id'],db)) for x in rows]
            self.p.read_guard(request,identity);self.require(identity,'operator');return {'items':result}

        @router.get('/performance-options')
        def performance_options(request:Request,employee_id:UUID,period:str=Query(pattern=r'^(19|20|21)[0-9]{2}-(0[1-9]|1[0-2])$'),identity=Depends(auth.read)):
            self.require_staff(identity)
            from core.compensation_sources import month
            with self.store.readonly() as db:
                access.employee(self.store,str(employee_id),identity['tenant_id'],db);end=month(period)[1]
                rows=db.execute("SELECT id FROM records WHERE kind='erp_people_performance_case' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? AND json_type(data,'$.published')='object' ORDER BY rowid DESC LIMIT 201",(identity['tenant_id'],str(employee_id))).fetchall()
                if len(rows)>200:raise Conflict('绩效版本较多，请先核对完整归档。')
                result=[]
                for row in rows:
                    try:result.append(self.performance_source(row['id'],str(employee_id),end,identity,db))
                    except (Conflict,Missing):pass
            self.p.read_guard(request,identity);self.require_staff(identity);return {'items':result}

        @router.get('/calculation/{object_id}/prior-receipts')
        def prior_receipts(object_id:UUID,opening_id:UUID,income_on:date,request:Request,sequence:int=Query(ge=1,le=999),identity=Depends(auth.read)):
            self.require_staff(identity)
            from core.compensation_receipt_basis import preview
            with self.store.readonly() as db:
                row=self.get(str(object_id),'calculation',identity,db);mode=self.authority(row,identity,db,'read')
                result=preview(self,row,str(opening_id),income_on.isoformat(),sequence,identity,db)
            self.read_guard(request,identity,'calculation',{row['id']:mode});self.require_staff(identity)
            return result

        @router.get('/{kind}')
        def listing(kind:Kind,request:Request,q:str=Query(default='',max_length=160),employee_id:UUID|None=None,identity=Depends(auth.read)):
            self.p.basic(identity);staff=self.staff(identity)
            with self.store.readonly() as db:
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND instr(lower(json_extract(data,'$.fields.code')||' '||json_extract(data,'$.fields.name')),lower(?))>0";args=[PREFIX+kind,identity['tenant_id'],q.strip()]
                if not staff:
                    own=access.mine(db,identity)
                    if kind!='assignment':raise Missing('本入口只提供本人已核准的薪资方案。')
                    where+=" AND json_type(data,'$.approved')='object' AND json_extract(data,'$.fields.employee_id')=?";args.append(own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else '')
                if employee_id:
                    if kind not in {'assignment','calculation'}:raise Conflict('请选择按员工核对的薪资方案或测算。')
                    if not staff and (not own or own['data']['employee_id']!=str(employee_id)):raise Missing('请查询本人已核准的薪资方案。')
                    access.employee(self.store,str(employee_id),identity['tenant_id'],db)
                    where+=" AND json_extract(data,'$.fields.employee_id')=?";args.append(str(employee_id))
                rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 501',args)]
                if len(rows)>500:raise Conflict('薪资记录较多，请按编号或员工缩小范围。')
                result=[];modes={};source_issues=[]
                for row in rows:
                    try:
                        modes[row['id']]=self.authority(row,identity,db,'read')
                        result.append({'id':row['id'],'version':row['version'],'kind':kind,'data':{k:deepcopy(row['data'][k]) for k in ('fields','status','replaces_id')},
                            'approved_version':(row['data'].get('approved') or {}).get('version')})
                    except (Conflict,Missing,TypeError,KeyError,ValueError) as error:
                        if staff:
                            data=row.get('data') if isinstance(row.get('data'),dict) else {};fields_data=data.get('fields') if isinstance(data.get('fields'),dict) else {}
                            source_issues.append({'id':row['id'],'code':fields_data.get('code','历史薪资记录'),'name':fields_data.get('name',''),'status':data.get('status','待核对'),'problem':str(error)})
            self.read_guard(request,identity,kind,modes);return {'items':result,'source_issues':source_issues}

        @router.post('/{kind}')
        def create(kind:Kind,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,kind,None,'create',body)

        @router.get('/{kind}/{object_id}')
        def detail(kind:Kind,object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.present(self.get(str(object_id),kind,identity,db),identity,db)
            self.read_guard(request,identity,kind,{str(object_id):result['mode']});return result

        @router.get('/{kind}/{object_id}/access')
        def record_access(kind:Kind,object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),kind,identity,db);mode=self.authority(row,identity,db,'read');allowed=[]
                for action in ACTIONS:
                    try:self.authority(row,identity,db,action);allowed.append(action)
                    except (Conflict,Missing):pass
            self.read_guard(request,identity,kind,{row['id']:mode});return {'mode':mode,'actions':allowed}

        @router.post('/{kind}/{object_id}/actions/{action}')
        def action(kind:Kind,object_id:UUID,action:str,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,kind,str(object_id),action,body)

        @router.post('/{kind}/{object_id}/originals')
        async def upload(kind:Kind,object_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),x_employee_visible:bool=Header(default=False),identity=Depends(auth.write)):
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请从本薪资记录的依据入口上传。')
            try:body=EvidenceUpload(key=x_command_key,version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对文件名、办理说明和原记录。') from None
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>MAX_FILE_BYTES:raise HTTPException(413,'请上传不超过八兆的薪资依据。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload,kind,str(object_id),body,bytes(raw),x_employee_visible,request,identity)

        @router.get('/{kind}/{object_id}/originals/{original_id}')
        def original(kind:Kind,object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),kind,identity,db);mode=self.authority(row,identity,db,'read');self.file_authority(row,str(original_id),mode,db)
                meta,raw=self.evidence(kind).read(row['id'],str(original_id),db)
            self.read_guard(request,identity,kind,{row['id']:mode})
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':meta['sha256'],
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        from core.erp_office_compensation_reports import CompensationReports
        self.reports=CompensationReports(self)

    @staticmethod
    def today():return datetime.now(timezone.utc).astimezone().date()
    def op(self,identity,db=None):return self.functions.allows(identity,'payroll','operator',db)
    def rv(self,identity,db=None):return self.functions.allows(identity,'payroll','reviewer',db)
    def staff(self,identity,db=None):return self.op(identity,db) or self.rv(identity,db)
    def require(self,identity,level,db=None):self.p.basic(identity);self.functions.require(identity,'payroll',level,db)
    def require_staff(self,identity):
        self.p.basic(identity)
        if not self.staff(identity):raise Missing('请由已分配薪资岗位的经办或审批人核对。')
    def actor(self,identity):return {k:deepcopy(identity[k]) for k in ('tenant_id','username','display_name','roles')}
    def evidence(self,kind):return self.files[kind]

    def get(self,object_id,kind,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=PREFIX+kind or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前公司可查看的薪资记录。')
        return self.store.get(object_id,db)

    @staticmethod
    def parse(model,value):
        try:return model.model_validate(value).model_dump(mode='json')
        except (ValidationError,ValueError,TypeError):raise Conflict('请核对薪资项目、日期、金额、税务口径和原始依据。') from None

    def own(self,row,identity,db):
        own=access.mine(db,identity)
        return bool('BUSINESS_USER' in identity['roles'] and own and own['data']['employee_id']==row['data']['fields'].get('employee_id'))

    def authority(self,row,identity,db,action):
        self.p.basic(identity);d=self._require_compensation_shape(row);kind=row['kind'].removeprefix(PREFIX);employee=d['fields'].get('employee_id')
        if employee:access.employee(self.store,employee,identity['tenant_id'],db)
        staff=self.staff(identity,db)
        if not staff and not(kind=='assignment' and d.get('approved') and self.own(row,identity,db)):raise Missing('未找到本人可查看的核准薪资方案。')
        if action=='read':return 'payroll' if staff else 'self'
        self.require(identity,'reviewer' if action in REVIEWS else 'operator',db)
        if action in REVIEWS:
            authors=set(d['fact_editors'])|{d['created_by']['username'],(d.get('submitted_by') or {}).get('username'),(d.get('deactivate_by') or {}).get('username')}
            if employee:authors|=access.subject_actors(db,employee)
            if identity['username'] in authors:raise Conflict('不能核准本人薪资或本人填写、提交的依据，请交由其他薪资审批人。')

    def read_guard(self,request,identity,kind,modes):
        self.p.read_guard(request,identity)
        with self.store.readonly() as db:
            for object_id,mode in modes.items():
                if self.authority(self.get(object_id,kind,identity,db),identity,db,'read')!=mode:raise Conflict('薪资岗位或员工关联已有变化，请重新打开。')

    def file_authority(self,row,original_id,mode,db):
        meta=db.execute("SELECT json_extract(data,'$.employee_visible') AS visible FROM records WHERE id=? AND kind=? AND json_extract(data,'$.owner_id')=?",(original_id,row['kind']+'_original',row['id'])).fetchone()
        if not meta or mode=='self' and meta['visible']!=1:raise Missing('该原件未向本人提供，请联系薪资经办核对。')

    def insert(self,kind,data,db,unique=None):
        if unique and db.execute('SELECT 1 FROM records WHERE dedupe=?',(unique,)).fetchone():raise Conflict('薪资编号已使用，请打开原记录或填写新的更正编号。')
        object_id=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id,PREFIX+kind,1,encoded(data),unique));self.store.event(db,object_id,'created',1);return self.store.get(object_id,db)

    def save(self,row,data,identity,action,reason,db):
        history=deepcopy(row['data']['history'])
        if len(history)>=500:raise Conflict('本记录历史较多，请先安排完整归档。')
        history.append({'action':action,'at':timestamp(),'actor':self.actor(identity),'reason':reason,'previous_version':row['version'],'previous':{k:deepcopy(v) for k,v in row['data'].items() if k!='history'}})
        if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(row['version']+1,encoded({**data,'history':history}),row['id'],row['version'])).rowcount!=1:raise Conflict('原薪资记录已有变化，请重新打开核对。')
        self.store.event(db,row['id'],'compensation.'+action,row['version']+1);return self.store.get(row['id'],db)

    def source(self,row,identity,db):
        d=row['data'];kind=row['kind'].removeprefix(PREFIX)
        basis=self.basis(kind,d['fields'],identity,db,frozen_structure=d['basis'].get('structure') if d.get('approved') else None)
        calculated=self.checked_calculation(row,d['inputs'],identity,db) if kind=='calculation' and d['inputs'] else None
        if kind=='calculation' and calculated is None:raise Conflict('请先补齐本月分段、税规则和累计依据并保存测算。')
        proofs=self.proofs(row,db)
        if not proofs:raise Conflict('请先上传本记录的批准、制度或核对依据。')
        checked={**basis};checked.pop('employee',None)
        if calculated:
            checked['employment_start']=calculated['basis']['employment']['starts_on']
            checked['employment_end']=calculated['basis']['employment']['ends_on']
        values={'fields':d['fields'],'basis':checked,'proofs':proofs,'calculated':calculated,'replaces_id':d['replaces_id']}
        return {'basis':basis,'proofs':proofs,'calculated':calculated,'sha256':digest(values)}

    def checked_calculation(self,row,inputs,identity,db):
        try:return self.calculation(row,inputs,identity,db)
        except (Conflict,Missing):raise
        except (ValueError,ArithmeticError,KeyError,TypeError):raise Conflict('工资项目、扣除或累计依据不一致，请核对原件、单位和金额后重新保存。') from None

    def ready(self,row,identity,db):
        try:
            source=self.source(row,identity,db);d=row['data'];approved=self.approved(row) if d.get('approved') else None
            self_related=bool(approved and d['fields'].get('employee_id') and approved['actor']['username'] in access.subject_actors(db,d['fields']['employee_id']))
            stale=bool(approved and (approved['source_sha256']!=source['sha256'] or self_related))
            return {'source':source,'needs_recheck':not approved or stale,'error':None}
        except (Conflict,Missing,ValueError,ArithmeticError,KeyError,TypeError):return {'source':None,'needs_recheck':True,'error':'原方案、证明或测算依据待核对，请保留原记录并联系薪资经办。'}

    def allowed(self,row,action):
        s=row['data']['status'];kind=row['kind'].removeprefix(PREFIX)
        return (action in {'edit','submit','upload'} and s in {'draft','returned'} or action=='calculate' and kind=='calculation' and s in {'draft','returned'} or
            action in {'approve','return','withdraw'} and s=='pending' or action=='cancel' and s in {'draft','returned'} or
            action=='revise' and s in {'approved','inactive'} or action=='request_deactivate' and s=='approved' or action in {'approve_deactivate','reject_deactivate'} and s=='deactivation_pending')

    def present(self,row,identity,db):
        mode=self.authority(row,identity,db,'read');d=deepcopy(row['data']);kind=row['kind'].removeprefix(PREFIX);actions=[]
        for action in ACTIONS:
            if not self.allowed(row,action):continue
            try:self.authority(row,identity,db,action);actions.append(action)
            except (Conflict,Missing):pass
        originals=[]
        for object_id in d['originals']:
            try:self.file_authority(row,object_id,mode,db)
            except Missing:continue
            try:originals.append(self.evidence(kind).read(row['id'],object_id,db)[0])
            except (Conflict,Missing):originals.append({'id':object_id,'error':'原件完整性待核对，请保留原件。'})
        check=self.ready(row,identity,db) if mode=='payroll' else {'source':None,'needs_recheck':False,'error':None,'personal_projection_only':True}
        if mode=='payroll' and kind=='calculation' and (d.get('inputs') or {}).get('prior_basis')=='confirmed_receipts':
            from core.compensation_receipt_basis import require_current
            try:
                require_current(self,row,identity,db)
                check['prior_receipts_current']={'fresh':True,'message':'前期累计采用依据与当前核准台账一致。'}
            except (Conflict,Missing,ValueError,KeyError,TypeError,ArithmeticError):
                check['prior_receipts_current']={'fresh':False,'message':'前期累计来源已有变化或待核对。原测算和报告保留，新采用或财务汇总前须创建更正并重新核对。'}
        if mode=='self':
            approved=self.approved(row)
            d={k:deepcopy(d[k]) for k in ('fields','status','replaces_id','created_at')}
            d['approved']={k:deepcopy(approved[k]) for k in ('version','at','actor')}
            d['structure']=deepcopy(approved['basis']['structure']['approved']['fields'])
            d['history']=[{'action':x['action'],'at':x['at'],'previous_version':x['previous_version'],
                'previous':{'fields':deepcopy(x['previous']['fields']),'status':x['previous']['status']}} for x in row['data']['history']]
        successor_where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.replaces_id')=?";args=[row['kind'],identity['tenant_id'],row['id']]
        if row['data']['fields'].get('employee_id'):successor_where+=" AND json_extract(data,'$.fields.employee_id')=?";args.append(row['data']['fields']['employee_id'])
        if mode=='self':successor_where+=" AND json_type(data,'$.approved')='object'"
        successors=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.fields.code') AS code,json_extract(data,'$.fields.name') AS name,json_extract(data,'$.status') AS status FROM records WHERE "+successor_where+' ORDER BY rowid DESC LIMIT 101',args)]
        if len(successors)>100:raise Conflict('原方案的更正分支较多，请先安排完整版本归档。')
        return {'record':{**row,'data':d},'mode':mode,'actions':sorted(actions),'originals':originals,'check':check,'successors':successors}

    def execute(self,request,identity,kind,object_id,action,body):
        if action!='create' and action not in ACTIONS:raise Conflict('请选择有效的薪资办理动作。')
        self.require(identity,'reviewer' if action in REVIEWS else 'operator')
        key='office-compensation:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            row=self.get(object_id,kind,identity,db) if object_id else None
            if row:
                self.authority(row,identity,db,action)
                if row['version']!=body.version or not self.allowed(row,action):raise Conflict('原薪资记录状态或内容已有变化，请刷新后核对。')
            if action in {'create','revise'}:
                if action=='create' and body.version!=0:raise Conflict('新记录请从新建入口提交。')
                value=self.parse(MODELS[kind],body.fields)
                if self.store.mode!='production' and not value['code'].startswith('TEST-'):raise Conflict('演示薪资编号请以 TEST- 开头。')
                if row and value.get('employee_id')!=row['data']['fields'].get('employee_id'):raise Conflict('更正保留原员工，请另建其他员工方案。')
                if row and kind=='calculation' and value['period']!=row['data']['fields']['period']:raise Conflict('更正保留原工资月份，请另建其他月份测算。')
                data={'tenant_id':identity['tenant_id'],'fields':value,'basis':self.basis(kind,value,identity,db),'status':'draft','inputs':None,'calculated':None,'approved':None,
                    'created_by':self.actor(identity),'created_at':timestamp(),'fact_editors':[identity['username']],'reason':body.reason,'originals':[],'history':[],
                    'replaces_id':row['id'] if row else None}
                return self.insert(kind,data,db,'compensation-code:'+digest([identity['tenant_id'],kind,value['code']]))
            d=deepcopy(row['data'])
            if action=='edit':
                value=self.parse(MODELS[kind],body.fields)
                if any(value.get(k)!=d['fields'].get(k) for k in ('code','employee_id','period')):raise Conflict('编号、员工及工资月份保留，请新建相应记录。')
                d.update(fields=value,basis=self.basis(kind,value,identity,db),status='draft')
            elif action=='calculate':
                inputs=self.parse(Inputs,body.fields);d.update(inputs=inputs,calculated=self.checked_calculation(row,inputs,identity,db),status='draft')
            else:fields(body.fields,())
            candidate={**row,'data':d}
            if action in {'submit','approve'}:
                source=self.source(candidate,identity,db);self.reservation(candidate,identity,db)
                if kind=='calculation':
                    if source['calculated']['provisional']:raise Conflict('本月尚未结束，当前可保存试算，不能提交正式核准。')
                    if d['calculated']!=source['calculated']:raise Conflict('工资方案、税规则、绩效或月份状态已有变化，请先重新保存测算，再提交核准。')
                d.update(basis=source['basis'],calculated=source['calculated'])
                if action=='submit':d.update(status='pending',submitted_by=self.actor(identity),submitted_source_sha256=source['sha256'])
                else:
                    if d['submitted_source_sha256']!=source['sha256']:raise Conflict('提交后原方案或测算依据已有变化，请退回后重新核对。')
                    sealed={'record_id':row['id'],'kind':row['kind'],'tenant_id':identity['tenant_id'],'version':row['version']+1,'fields':deepcopy(d['fields']),
                        'basis':deepcopy(d['basis']),'calculated':deepcopy(d['calculated']),'proofs':source['proofs'],'source_sha256':source['sha256'],'replaces_id':d['replaces_id'],
                        'actor':self.actor(identity),'at':timestamp(),'reason':body.reason}
                    d.update(approved={**sealed,'sha256':digest(sealed)},status='approved')
            elif action in {'return','withdraw'}:d['status']='returned' if action=='return' else 'draft'
            elif action=='cancel':d['status']='cancelled'
            elif action=='request_deactivate':d.update(status='deactivation_pending',deactivate_by=self.actor(identity))
            elif action in {'approve_deactivate','reject_deactivate'}:d['status']='inactive' if action=='approve_deactivate' else 'approved'
            if action not in REVIEWS:d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            saved=self.save(row,d,identity,action,body.reason,db)
            if action in {'approve','request_deactivate','approve_deactivate'}:
                from core.payroll_compensation import assert_dependents
                assert_dependents(self,saved,db)
            return saved
        result=self.command(request,identity,key,[kind,object_id,action,body.model_dump(mode='json')],operation,kind,object_id,action)
        return result

    def command(self,request,identity,key,payload,operation,kind,object_id,action):
        def perform(guard):
            def checked():
                current=guard();self.require(identity,'reviewer' if action in REVIEWS else 'operator')
                with self.store.readonly() as db:
                    if object_id:self.authority(self.get(object_id,kind,identity,db),identity,db,action)
                    old=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if old:self.authority(self.get(old['id'],kind,identity,db),identity,db,'read')
                return current
            def receipt(db):
                result=operation(db);return {k:result[k] for k in ('id','version','kind')}
            return self.store.command(key,['compensation/1',identity['tenant_id'],identity['username'],payload],receipt,guard=checked)
        return protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))

    def upload(self,kind,object_id,body,raw,visible,request,identity):
        meta=validate_file(body.filename,raw);key='office-compensation-file:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            row=self.get(object_id,kind,identity,db);self.authority(row,identity,db,'upload')
            if row['version']!=body.version or not self.allowed(row,'upload'):raise Conflict('原记录已变化，请刷新或创建更正后补充依据。')
            originals=db.execute("SELECT json_extract(data,'$.size') AS size FROM records WHERE kind=? AND json_extract(data,'$.owner_id')=?",(row['kind']+'_original',object_id)).fetchall()
            if len(originals)>=160 or sum(x['size'] for x in originals)+len(raw)>MAX_CASE_BYTES:raise Conflict('本记录依据已达容量上限，请先安排完整归档。')
            original=self.insert(kind+'_original',{**meta,'owner_id':object_id,'content_base64':base64.b64encode(raw).decode('ascii'),'employee_visible':visible,
                'actor':identity['username'],'at':timestamp(),'reason':body.reason},db)
            d=deepcopy(row['data']);d['originals'].append(original['id']);d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            return self.save(row,d,identity,'original.uploaded',body.reason,db)
        return self.command(request,identity,key,[body.model_dump(mode='json'),meta,visible],operation,kind,object_id,'upload')
