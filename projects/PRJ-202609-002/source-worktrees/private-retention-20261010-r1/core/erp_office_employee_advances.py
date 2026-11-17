"""Private account-bound advance requests in the existing finance Store.

Approval is unpaid application authority only; no receivable or cash is posted.
Actual disbursement/clearance is a separate retained source workflow.
"""
import base64
from copy import deepcopy
from urllib.parse import quote,unquote
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from core import people_authority as people
from core.employee_advance_models import Application
from core.employee_advance_sources import EmployeeAdvanceSources,KIND,DOMAIN,STATES,ACTIONS,REVIEW,digest
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,text,timestamp
from core.record_evidence import RecordEvidence,EvidenceUpload
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import validate_file,MAX_FILE_BYTES,MAX_CASE_BYTES
from core.write_authority import protected_write


class OfficeEmployeeAdvances(EmployeeAdvanceSources):
    def __init__(self,office):
        self.office,self.p,self.auth,self.functions=office,office.people_office,office.auth,office.functions
        self.finance,self.store,self.lock=office.finance,office.finance.store,office.lock
        if self.store.mode!=office.erp.store.mode or self.store.mode!=office.people.people.mode:raise ValueError('employee advance participant modes differ')
        self.files=RecordEvidence(self.store,KIND,self.lock);office.employee_advances=self
        self.finance.employee_advance_office=self
        router=self.router=APIRouter(prefix='/api/erp/office/employee-advances',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                own=self.own(identity,db);person=self.employee(own,identity,db) if own else None
                result={'operator':self.op(identity,db),'reviewer':self.rv(identity,db),'employee':{'id':person['id'],'code':person['data']['code'],'name':person['data']['name']} if person else None,'data_mode':self.store.mode}
            self.read_guard(request,identity,{})
            with self.store.readonly() as db:
                if self.own(identity,db)!=own or (self.op(identity,db),self.rv(identity,db))!=(result['operator'],result['reviewer']):raise Conflict('员工关联或岗位已有变化，请重新打开借款申请。')
            return result

        @router.get('/employees')
        def employees(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.p.basic(identity);self.functions.require(identity,DOMAIN,'operator')
            with self.store.readonly() as db:
                view=self.people_view(db)
                rows=view.execute("SELECT id FROM records WHERE kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?)) AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0 ORDER BY id LIMIT 201",(identity['tenant_id'],people.SCOPE,identity['tenant_id'],q.strip())).fetchall()
                if len(rows)>200:raise Conflict('员工较多，请按工号或姓名缩小范围。')
                result=[]
                for item in rows:
                    row=self.employee(item['id'],identity,db);result.append({'id':row['id'],'code':row['data']['code'],'name':row['data']['name']})
            self.read_guard(request,identity,{});self.functions.require(identity,DOMAIN,'operator');return {'items':result}

        @router.get('')
        def listing(request:Request,q:str=Query(default='',max_length=160),status:str=Query(default='',max_length=30),before:UUID|None=None,identity=Depends(auth.read)):
            self.p.basic(identity)
            if status and status not in STATES:raise Conflict('请选择正确的申请状态。')
            with self.store.readonly() as db:
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND instr(lower(json_extract(data,'$.fields.code')||' '||json_extract(data,'$.fields.name')),lower(?))>0";args=[KIND,identity['tenant_id'],q.strip()]
                if not self.staff(identity,db):where+=" AND json_extract(data,'$.fields.employee_id')=?";args.append(self.own(identity,db) or '')
                if status:where+=" AND json_extract(data,'$.status')=?";args.append(status)
                if before:
                    previous=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not previous:raise Missing('查询位置已变化，请重新查询最新申请。')
                    where+=' AND rowid<?';args.append(previous['rowid'])
                rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 51',args)];modes={};items=[];source_issues=[];staff_view=self.staff(identity,db)
                for row in rows[:50]:
                    try:
                        modes[row['id']]=self.authority(row,identity,db,'read');d=row['data']
                        superseded=db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.replaces_id')=? AND json_type(data,'$.approved')='object' LIMIT 1",(KIND,identity['tenant_id'],row['id'])).fetchone() is not None
                        items.append({'id':row['id'],'version':row['version'],'fields':deepcopy(d['fields']),'status':d['status'],'status_label':self.status_label(row,self.funding_position(row,identity,db),superseded),'employee':deepcopy(d['employee']),'superseded':superseded})
                    except (Conflict,Missing,TypeError,KeyError,ValueError) as error:
                        if staff_view:
                            d=row.get('data') if isinstance(row.get('data'),dict) else {};f=d.get('fields') if isinstance(d.get('fields'),dict) else {};employee=d.get('employee') if isinstance(d.get('employee'),dict) else {}
                            source_issues.append({'id':row['id'],'code':f.get('code','历史申请'),'name':f.get('name',''),'status':d.get('status','待核对'),'employee':employee.get('name',''),'problem':str(error)})
            self.read_guard(request,identity,modes);return {'items':items,'source_issues':source_issues,'next':rows[49]['id'] if len(rows)>50 else None}

        @router.post('')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):return self.execute(None,'create',body,request,identity)

        @router.get('/{object_id}')
        def detail(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.present(self.get(str(object_id),identity,db),identity,db)
            self.read_guard(request,identity,{str(object_id):result['mode']});return result

        @router.get('/{object_id}/access')
        def current_access(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),identity,db);mode=self.authority(row,identity,db,'read');actions=[]
                superseded=self.shadowed(row,identity,db);position=self.funding_position(row,identity,db)
                for action in ACTIONS:
                    if not self.allowed(row,action):continue
                    if superseded and action in {'revise','request_revoke'}:continue
                    if position['reserved']+position['funded'] and action in {'request_revoke','approve_revoke'}:continue
                    try:self.authority(row,identity,db,action);actions.append(action)
                    except (Conflict,Missing):pass
            self.read_guard(request,identity,{row['id']:mode});return {'mode':mode,'version':row['version'],'actions':sorted(actions)}

        @router.get('/{object_id}/funding-options')
        def funding_options(object_id:UUID,request:Request,identity=Depends(auth.read)):
            self.functions.require(identity,DOMAIN,'operator')
            with self.store.readonly() as db:
                row=self.get(str(object_id),identity,db);mode=self.authority(row,identity,db,'read');approved=self.approved_current(row,identity,db);position=self.funding_position(row,identity,db)
                from core.erp_business.upstream_rules import money,decimal
                result={'request_id':row['id'],'approved_version':approved['version'],'code':row['data']['fields']['code'],'available':money(decimal(approved['fields']['amount'])-position['reserved']-position['funded'])}
            self.read_guard(request,identity,{row['id']:mode});self.functions.require(identity,DOMAIN,'operator');return result

        @router.get('/{object_id}/funding')
        def funding(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),identity,db);mode=self.authority(row,identity,db,'read');result=self.funding(row,identity,db,mode)
            self.read_guard(request,identity,{row['id']:mode});return result

        @router.post('/{object_id}/actions/{action}')
        def action(object_id:UUID,action:str,body:BusinessCommand,request:Request,identity=Depends(auth.write)):return self.execute(str(object_id),action,body,request,identity)

        @router.post('/{object_id}/originals')
        async def upload(object_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),x_employee_visible:bool=Header(default=False),identity=Depends(auth.write)):
            with self.store.readonly() as db:self.authority(self.get(str(object_id),identity,db),identity,db,'upload')
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请从本申请选择原件上传。')
            try:body=EvidenceUpload(key=x_command_key,version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对文件名、办理说明和原申请。') from None
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>MAX_FILE_BYTES:raise HTTPException(413,'请上传不超过八兆的原件。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload,str(object_id),body,bytes(raw),x_employee_visible,request,identity)

        @router.get('/{object_id}/originals/{original_id}')
        def original(object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                owner=self.get(str(object_id),identity,db);mode=self.authority(owner,identity,db,'read');meta,raw=self.files.read(owner['id'],str(original_id),db)
                if mode=='self' and meta.get('employee_visible') is not True:raise Missing('这份办理原件未向本人提供，请联系经办人核对。')
            self.read_guard(request,identity,{owner['id']:mode})
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':meta['sha256'],'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        from core.erp_office_employee_advance_reports import EmployeeAdvanceReports
        self.reports=EmployeeAdvanceReports(self)

    def read_guard(self,request,identity,modes):
        self.p.read_guard(request,identity)
        with self.store.readonly() as db:
            for object_id,mode in modes.items():
                if self.authority(self.get(object_id,identity,db),identity,db,'read')!=mode:raise Conflict('员工关联或岗位已有变化，请重新打开当前可见申请。')

    def insert(self,data,db,*,object_id=None):
        object_id=object_id or str(uuid4());key='employee-advance-code:'+digest([data['tenant_id'],data['fields']['code']])
        if db.execute('SELECT 1 FROM records WHERE dedupe=?',(key,)).fetchone():raise Conflict('本编号已使用，请打开原申请或填写新的更正编号。')
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id,KIND,1,encoded(data),key));self.store.event(db,object_id,'employee-advance.created',1);return self.store.get(object_id,db)

    def save(self,row,data,action,reason,identity,db):
        history=deepcopy(row['data']['history'])
        if len(history)>=500:raise Conflict('本申请历史较多，请先安排完整归档。')
        history.append({'action':action,'at':timestamp(),'actor':self.actor(identity),'reason':reason,'previous_version':row['version'],'previous':{k:deepcopy(v) for k,v in row['data'].items() if k!='history'}})
        data={**data,'history':history}
        if len(encoded(data).encode())>8*1024*1024:raise Conflict('本申请资料较多，请先核对完整归档安排。')
        if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(row['version']+1,encoded(data),row['id'],row['version'])).rowcount!=1:raise Conflict('原申请已有变化，请刷新后核对。')
        self.store.event(db,row['id'],'employee-advance.'+action,row['version']+1);return self.store.get(row['id'],db)

    def command(self,object_id,action,payload,key,request,identity,operation):
        self.p.basic(identity);dedupe='employee-advance:'+digest([identity['tenant_id'],identity['username'],key])
        def perform(guard):
            def checked():
                result=guard();self.p.basic(identity)
                with self.store.readonly() as db:
                    if object_id:self.authority(self.get(object_id,identity,db),identity,db,action)
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(dedupe,)).fetchone()
                    if prior:self.authority(self.get(prior['id'],identity,db),identity,db,'read')
                return result
            return self.store.command(dedupe,['employee-advance/1',identity['tenant_id'],identity['username'],object_id,action,payload],operation,guard=checked)
        return protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))

    def execute(self,object_id,action,body,request,identity):
        if action!='create' and action not in ACTIONS-{'upload'}:raise Missing('请选择正确的借款申请办理动作。')
        def operation(db):
            row=self.get(object_id,identity,db) if object_id else None
            if row:
                self.authority(row,identity,db,action)
                if row['version']!=body.version or not self.allowed(row,action):raise Conflict('原申请状态或内容已有变化，请刷新后核对。')
                if action in {'revise','request_revoke'} and self.shadowed(row,identity,db):raise Conflict('本申请已有后续核准版本，请从最新版本办理更正或撤销。')
            if action in {'create','edit','revise'}:
                try:value=Application.model_validate(body.fields).model_dump(mode='json')
                except (ValidationError,ValueError,TypeError):raise Conflict('请核对员工、金额、用途和申请、预计付款及归还日期。') from None
                person=self.employee(value['employee_id'],identity,db)
                if action=='create' and person['data']['status'] not in {'active','offboarding'}:raise Conflict('所选员工已不在可申请阶段，请核对档案或原借款记录。')
                if not self.op(identity,db) and self.own(identity,db)!=person['id']:raise Missing('请为本人登记借款或备用金申请。')
                if value['requested_on']>self.finance.today().isoformat():raise Conflict('申请日期不能晚于今天，请核对实际申请日期。')
                if self.store.mode!='production' and not value['code'].startswith('TEST-'):raise Conflict('演示申请编号请以 TEST- 开头。')
                if row and value['employee_id']!=row['data']['fields']['employee_id']:raise Conflict('修改或更正保留原员工，请另建其他员工的申请。')
            if action in {'create','revise'}:
                if not row and body.version!=0:raise Conflict('请从新建入口保存申请。')
                new_id=str(uuid4());data={'tenant_id':identity['tenant_id'],'fields':value,'employee':{'id':person['id'],'code':person['data']['code'],'name':person['data']['name']},
                    'status':'draft','created_by':self.actor(identity),'created_at':timestamp(),'creation_reason':text(body.reason,'办理说明',maximum=1000),'fact_editors':sorted(set(row['data']['fact_editors'] if row else [])|{identity['username']}),
                    'originals':[],'history':[],'approved':None,'root_id':row['data']['root_id'] if row else new_id,'replaces_id':row['id'] if row else None}
                candidate={'id':new_id,'kind':KIND,'version':1,'data':data};self.ancestors(candidate,identity,db)
                if row:
                    from core.employee_advance_funding import guard_application
                    guard_application(row,value['amount'],'revise',identity,db)
                    self.reservation(candidate,identity,db);mode=self.authority(row,identity,db,'read')
                    for ref in row['data']['originals']:
                        meta,raw=self.files.read(row['id'],ref,db)
                        if mode=='self' and meta.get('employee_visible') is not True:continue
                        copied=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(copied,self.files.kind,1,encoded({**{k:v for k,v in meta.items() if k!='id'},'owner_id':new_id,'source_application_id':row['id'],'source_original_id':ref,'copied_by':identity['username'],'content_base64':base64.b64encode(raw).decode('ascii')})));self.store.event(db,copied,'employee-advance.original-copied',1);data['originals'].append(copied)
                saved=self.insert(data,db,object_id=new_id)
            else:
                d=deepcopy(row['data']);reason=text(body.reason,'办理说明',maximum=1000)
                if action=='edit':
                    if value['code']!=d['fields']['code']:raise Conflict('编号保留，请从原申请创建新编号的更正版本。')
                    d.update(fields=value,status='draft')
                else:fields(body.fields,())
                candidate={**row,'data':d}
                from core.employee_advance_funding import guard_application
                guard_application(candidate,d['fields']['amount'],action,identity,db)
                if action in {'submit','approve'}:
                    source=self.source(candidate,identity,db);self.reservation(candidate,identity,db);source_sha=digest(source)
                    if action=='submit':d.update(status='pending',submitted_by=self.actor(identity),submitted_source_sha256=source_sha)
                    else:
                        if d['submitted_source_sha256']!=source_sha:raise Conflict('提交后依据已有变化，请退回重新核对。')
                        seal={**source,'id':row['id'],'tenant_id':identity['tenant_id'],'version':row['version']+1,'actor':self.actor(identity),'at':timestamp(),'reason':reason}
                        d.update(status='approved',approved={**seal,'sha256':digest(seal)})
                elif action in {'withdraw','return'}:d['status']='draft' if action=='withdraw' else 'returned'
                elif action=='cancel':d['status']='cancelled'
                elif action=='request_revoke':d.update(status='revocation_pending',revoke_by=self.actor(identity))
                elif action in {'approve_revoke','reject_revoke'}:d['status']='revoked' if action=='approve_revoke' else 'approved'
                if action not in REVIEW:d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
                saved=self.save(row,d,action,reason,identity,db)
                if action=='approve' and digest(self.source(saved,identity,db))!=d['submitted_source_sha256']:raise Conflict('核准前后材料不一致，本次未保存，请重新核对。')
            return {k:saved[k] for k in ('id','kind','version')}
        return self.command(object_id,action,body.model_dump(mode='json'),body.key,request,identity,operation)

    def upload(self,object_id,body,raw,visible,request,identity):
        meta=validate_file(body.filename,raw)
        def operation(db):
            row=self.get(object_id,identity,db);mode=self.authority(row,identity,db,'upload')
            if row['version']!=body.version or not self.allowed(row,'upload'):raise Conflict('原申请已有变化，请刷新后重新上传。')
            originals=[self.files.read(row['id'],ref,db)[0] for ref in row['data']['originals']]
            if len(originals)>=160 or sum(x['size'] for x in originals)+len(raw)>MAX_CASE_BYTES:raise Conflict('本申请原件较多，请先安排完整归档。')
            ref=str(uuid4());value={**meta,'owner_id':object_id,'employee_visible':mode=='self' or visible,'actor':identity['username'],'at':timestamp(),'reason':body.reason,'content_base64':base64.b64encode(raw).decode('ascii')}
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(ref,self.files.kind,1,encoded(value)));self.store.event(db,ref,'employee-advance.original-uploaded',1)
            d=deepcopy(row['data']);d['originals'].append(ref);d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            saved=self.save(row,d,'upload',body.reason,identity,db);return {k:saved[k] for k in ('id','kind','version')}
        return self.command(object_id,'upload',{**body.model_dump(mode='json'),'sha256':meta['sha256'],'employee_visible':visible},body.key,request,identity,operation)
