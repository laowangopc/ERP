"""Current-account employee association and native time-request business UI API.

Reuse native date/quantity/policy/actual/history transitions. No user/password
directory is created; no employee private-material unlock or salary batch is
exposed through these routes. Personal access follows the current employee link.
"""
import base64
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from urllib.parse import quote,unquote
from uuid import UUID,uuid4

from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core import people_authority as access
from core.attached_store import AttachedStore
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,text,timestamp
from core.erp_office_policy import actor_snapshot
from core.erp_attribution_documents import workbook
from core.function_access import FunctionAccess,public as public_actor
from core.record_evidence import RecordEvidence,EvidenceUpload
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import validate_file
from core.write_authority import protected_write
from people_domain.service import Employee,RealEmployee
from people_domain.time_requests import TimeRequest,RealTimeRequest,Decision,ActualResult,ActualCorrection,CancelRequest,ReopenRequest
from people_domain.time_policy import TimePolicyLinks,TimeMaterial,TimePolicyReview

REPORT='erp_people_time_report'
VISIBILITY='erp_people_original_visibility'
MODELS={'decision':Decision,'actual':ActualResult,'actual-correction':ActualCorrection,'cancel':CancelRequest,'reopen':ReopenRequest,
    'policies':TimePolicyLinks,'materials':TimeMaterial,'review':TimePolicyReview}
STATES={'requested':'待审批','approved':'已批准','rejected':'已退回','recorded':'已登记实际结果','cancelled':'已取消'}
CATEGORIES={'leave':'请假','overtime':'加班','attendance_correction':'考勤更正'}


def iter_router_routes(router):
    """Yield concrete routes, including routes nested by include_router()."""
    for route in getattr(router,'routes',()):
        # FastAPI 0.121+ stores an included router as _IncludedRouter and
        # exposes its prefix-expanded routes through effective_candidates.
        candidates=getattr(route,'effective_candidates',None)
        if callable(candidates):
            candidates=candidates()
        if candidates is not None:
            yield from candidates
            continue
        nested=getattr(route,'routes',None)
        if nested is not None:
            yield from iter_router_routes(route)
        elif getattr(route,'original_router',None) is not None:
            yield from iter_router_routes(route.original_router)
        else:
            yield route


class PeopleEvidenceStore:
    def __init__(self,service,identity):self.service,self.identity=service,identity
    def __getattr__(self,name):return getattr(self.service.store,name)
    def change(self,object_id,version,action,key,payload,change,*,guard=None):
        def mutate(row,db):
            self.service.time_authority(row,self.identity,db,'upload')
            data=change(row,db);data['office_fact_editors']=sorted(set(data.get('office_fact_editors',[]))|{self.identity['username']})
            added=set(data.get('originals',[]))-set(row['data'].get('originals',[]))
            for ref in added:
                meta=self.service.native.files.read(row['id'],ref,db)[0]
                data.setdefault('history',[]).append({'action':'original.uploaded','on':self.service.native.today().isoformat(),
                    'actor_identity':actor_snapshot(self.identity),'note':meta['reason'],'original_id':ref,
                    'office_employee_visible':meta.get('office_employee_visible') is True})
            return data
        return self.service.store.change(object_id,version,action,key,payload,mutate,guard=guard)


class OfficePeople:
    def __init__(self,office):
        self.office,self.auth,self.people=office,office.auth,office.people
        self.store,self.native,self.lock=office.people.people,office.people.time_requests,office.lock
        if office.erp.store.mode!=self.store.mode:raise ValueError('HR and ERP workspace modes differ')
        self.functions=FunctionAccess(office)
        office.functions=self.functions;office.people_office=self
        self.handlers={}
        paths={'create':'','decision':'/{request_id}/decision','actual':'/{request_id}/actual','actual-correction':'/{request_id}/actual-correction',
            'cancel':'/{request_id}/cancel','reopen':'/{request_id}/reopen','policies':'/{request_id}/policies','materials':'/{request_id}/materials','review':'/{request_id}/review'}
        for action,path in paths.items():
            found=[r.endpoint for r in iter_router_routes(self.native.router) if getattr(r,'path',None)=='/api/people/time-requests'+path and 'POST' in (getattr(r,'methods',None) or set())]
            if len(found)!=1:raise ValueError('native HR time action missing or ambiguous: '+action)
            self.handlers[action]=found[0]
        roster=[r.endpoint for r in iter_router_routes(office.people.router) if getattr(r,'path',None)=='/api/people/records' and 'POST' in (getattr(r,'methods',None) or set())]
        if len(roster)!=1:raise ValueError('native employee creation missing or ambiguous')
        self.employee_create=roster[0]
        router=self.router=APIRouter(prefix='/api/erp/office/people',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.post('/directory/self')
        def record_self(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            self.basic(identity);fields(body.fields,())
            result=protected_write(auth,self.lock,request,identity,lambda guard:self.functions.record_self(identity,body.key,guard=guard),extra_guard=lambda:self.basic(identity))
            return {'username':result['data']['username'],'display_name':result['data']['display_name']}

        @router.get('/directory')
        def directory(request:Request,identity=Depends(auth.read)):
            rows=self.functions.principals(identity)
            if len(rows)>5000:raise Conflict('已登记账号较多，请先核对分期归档。')
            result={'items':[{'actor':r['data']['username'],'display_name':r['data']['display_name'],'last_seen':r['data']['last_seen']} for r in rows]}
            self.read_guard(request,identity);self.functions.admin(identity);return result

        @router.get('/assignments')
        def assignments(request:Request,identity=Depends(auth.read)):
            result={'items':self.functions.assignments(identity)};self.read_guard(request,identity);self.functions.admin(identity);return result

        @router.post('/assignments')
        def assignment(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return protected_write(auth,self.lock,request,identity,lambda guard:self.functions.change(identity,body,guard=guard),extra_guard=lambda:self.functions.admin(identity))

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.basic(identity)
            with self.store.readonly() as db:
                linked=access.mine(db,identity);employee=access.employee(self.store,linked['data']['employee_id'],identity['tenant_id'],db) if linked else None
                result={'mode':self.store.mode,'roles':sorted(identity['roles']),'display_name':identity['display_name'],'admin':'ADMIN' in identity['roles'],
                    'operator':self.functions.allows(identity,'people','operator'),'reviewer':self.functions.allows(identity,'people','reviewer'),
                    'employee':access.public_employee(employee) if employee else None,'binding_version':linked['version'] if linked else None}
            self.read_guard(request,identity)
            with self.store.readonly() as db:
                current=access.mine(db,identity)
                if (current['version'] if current else None)!=result['binding_version'] or (current['data']['employee_id'] if current else None)!=(result['employee']['id'] if result['employee'] else None):raise Conflict('员工关联已有变化，请重新打开。')
            if result['operator']!=self.functions.allows(identity,'people','operator') or result['reviewer']!=self.functions.allows(identity,'people','reviewer'):raise Conflict('人事岗位已有变化，请重新打开。')
            return result

        @router.get('/employees')
        def employees(request:Request,q:str=Query(default='',max_length=160),legacy:bool=False,identity=Depends(auth.read)):
            self.basic(identity)
            if legacy:self.functions.admin(identity)
            result=[]
            with self.store.readonly() as db:
                staff=self.staff(identity);mine=access.mine(db,identity)
                where="kind='employee' AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0";args=[q.strip()]
                if legacy:
                    where+=" AND json_extract(data,'$.office_tenant_id') IS NULL AND id NOT IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=?)";args.append(access.SCOPE)
                else:
                    where+=" AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?))";args.extend((identity['tenant_id'],access.SCOPE,identity['tenant_id']))
                    if not staff:where+=' AND id=?';args.append(mine['data']['employee_id'] if mine else '')
                rows=db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 5001',args).fetchall()
                if len(rows)>5000:raise Conflict('员工较多，请按工号或姓名缩小查询。')
                for raw in rows:
                    row=Store.row(raw);tenant=access.scope(row,db)
                    if legacy and tenant is None or not legacy and tenant==identity['tenant_id'] and (staff or mine and mine['data']['employee_id']==row['id']):
                        result.append({**access.public_employee(row),'binding':access.binding(db,row['id']) if 'ADMIN' in identity['roles'] else None})
            self.read_guard(request,identity)
            with self.store.readonly() as db:
                if legacy:self.functions.admin(identity)
                elif not self.staff(identity):
                    current=access.mine(db,identity)
                    if any(not current or r['id']!=current['data']['employee_id'] for r in result):raise Missing('员工关联已变化，请重新打开。')
            return {'items':result}

        @router.post('/employees')
        def create_employee(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            self.basic(identity);self.functions.require(identity,'people','operator')
            v=fields(body.fields,('code','name','role','start','probation_end'),('code','name','role','start','probation_end'))
            model=RealEmployee if self.store.mode=='production' else Employee
            try:native_body=model.model_validate({**v,'key':self.key(identity,body.key),'synthetic':self.store.mode!='production'})
            except ValidationError:raise Conflict('请核对工号、姓名、岗位和入职、试用期日期。') from None
            def perform(guard):
                with self.context(identity,guard,'employee-create',reason=body.reason):return self.employee_create(body=native_body)
            return protected_write(auth,self.lock,request,identity,perform,extra_guard=lambda:self.functions.require(identity,'people','operator'))

        @router.post('/employees/{employee_id}/adopt')
        def adopt(employee_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            self.functions.admin(identity);fields(body.fields,())
            def operation(db):
                row=self.store.get(str(employee_id),db)
                if row['kind']!='employee' or row['version']!=body.version:raise Conflict('原员工档案已有变化，请刷新后核对。')
                if access.scope(row,db) is not None:raise Conflict('员工已有公司分配，请保留原归属并打开现有档案。')
                return self.insert(access.SCOPE,{'tenant_id':identity['tenant_id'],'employee_id':row['id'],'source_version':row['version'],
                    'source_sha256':sha256(encoded(row).encode()).hexdigest(),'actor':public_actor(identity),'at':timestamp(),'reason':body.reason},db,'office-employee:'+row['id'])
            return protected_write(auth,self.lock,request,identity,lambda guard:self.store.command(self.key(identity,body.key),['people.adopt',public_actor(identity),str(employee_id),body.model_dump(mode='json')],operation,guard=guard),extra_guard=lambda:self.functions.admin(identity))

        @router.post('/employees/{employee_id}/account')
        def bind(employee_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.bind(str(employee_id),body,request,identity)

        @router.get('/policies')
        def policies(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.basic(identity)
            if not self.staff(identity):raise Missing('请由已分配人事岗位的人员核对制度。')
            native=self.people.policies;result=[]
            with self.store.readonly() as db:
                rows=db.execute("SELECT * FROM records WHERE kind='hr_policy' AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?) AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.title')),lower(?))>0 ORDER BY rowid DESC LIMIT 501",(identity['tenant_id'],q.strip())).fetchall()
                if len(rows)>500:raise Conflict('制度较多，请按编号或名称缩小查询。')
                for raw in rows:
                    row=Store.row(raw)
                    if row['data'].get('office_tenant_id') not in {None,identity['tenant_id']} or not native.is_current(row):continue
                    check=native.source_check(row,db)
                    if not check['ready']:continue
                    result.append({'id':row['id'],'version':row['version'],'code':row['data']['code'],'title':row['data']['title'],
                        'clauses':[{'number':i,'heading':x['heading'],'text':x['text'],'materials':x['materials']} for i,x in enumerate(row['data']['clauses'],1)]})
            self.read_guard(request,identity)
            if not self.staff(identity):raise Missing('人事岗位已变化，请重新打开。')
            return {'items':result}

        @router.get('/time')
        def times(request:Request,q:str=Query(default='',max_length=160),employee_id:UUID|None=None,status:str='',identity=Depends(auth.read)):
            self.basic(identity);result=[];staff=self.staff(identity)
            with self.store.readonly() as db:
                where="kind='time_request' AND instr(lower(json_extract(data,'$.code')),lower(?))>0 AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?)";args=[q.strip(),identity['tenant_id']]
                if staff:
                    where+=" AND json_extract(data,'$.employee_id') IN (SELECT id FROM records WHERE kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?)))";args.extend((identity['tenant_id'],access.SCOPE,identity['tenant_id']))
                else:
                    own=access.mine(db,identity);where+=" AND json_extract(data,'$.employee_id')=?";args.append(own['data']['employee_id'] if own else '')
                if employee_id:where+=" AND json_extract(data,'$.employee_id')=?";args.append(str(employee_id))
                if status:
                    if status not in STATES:raise Conflict('请选择有效的人事事项状态。')
                    where+=" AND json_extract(data,'$.status')=?";args.append(status)
                rows=db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 5001',args).fetchall()
                if len(rows)>5000:raise Conflict('人事事项较多，请用完整编号缩小查询。')
                for raw in rows:
                    row=Store.row(raw)
                    if employee_id and row['data']['employee_id']!=str(employee_id) or status and row['data']['status']!=status:continue
                    if self.visible(row,identity,db):result.append(self.present(row,identity,db))
            self.read_guard(request,identity)
            self.audience_guard(identity,staff)
            for item in result:self.check_time_read(item['record']['id'],identity)
            return {'items':result}

        @router.get('/time/{request_id}')
        def time(request_id:UUID,request:Request,identity=Depends(auth.read)):
            self.basic(identity)
            with self.store.readonly() as db:
                row=self.native.get(str(request_id),db);self.time_authority(row,identity,db,'read');result=self.present(row,identity,db,detail=True)
            self.read_guard(request,identity);self.audience_guard(identity,result['staff']);self.check_time_read(str(request_id),identity);return result

        @router.post('/time')
        def create_time(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change_time('create',None,body,request,identity)

        @router.post('/time/{request_id}/actions/{action}')
        def time_action(request_id:UUID,action:Literal['decision','actual','actual-correction','cancel','reopen','revise','policies','materials','review'],body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change_time(action,str(request_id),body,request,identity)

        @router.post('/time/{request_id}/originals')
        async def upload(request_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),
                         x_employee_visible:bool=Header(default=False),identity=Depends(auth.write)):
            self.basic(identity)
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请选择本事项的原件后上传。')
            try:body=EvidenceUpload(key=self.key(identity,x_command_key),version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对原件名称及上传说明。') from None
            visible=x_employee_visible or not self.staff(identity)
            files=self.evidence(identity,visible)
            raw=await request.body()
            return await self.upload_bytes(request_id,body,raw,files,request,identity)

        @router.get('/time/{request_id}/originals/{original_id}')
        def original(request_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.basic(identity);staff=self.staff(identity)
            with self.store.readonly() as db:
                row=self.native.get(str(request_id),db);self.time_authority(row,identity,db,'read')
                if str(original_id) not in row['data'].get('originals',[]) or not self.file_visible(row,str(original_id),identity,db):raise Missing('原件当前未向本人提供，请联系人事经办核对。')
                meta,raw=self.native.files.read(row['id'],str(original_id),db)
            self.read_guard(request,identity);self.audience_guard(identity,staff)
            with self.store.readonly() as db:
                current=self.native.get(str(request_id),db);self.time_authority(current,identity,db,'read')
                if str(original_id) not in current['data'].get('originals',[]) or not self.file_visible(current,str(original_id),identity,db):raise Missing('原件可见范围已变化，请重新打开。')
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        @router.post('/time/{request_id}/reports')
        def report(request_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.report(str(request_id),body,request,identity)

        @router.get('/time/{request_id}/reports')
        def reports(request_id:UUID,request:Request,identity=Depends(auth.read)):
            self.basic(identity);staff=self.staff(identity)
            with self.store.readonly() as db:
                self.time_authority(self.native.get(str(request_id),db),identity,db,'read')
                records=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE kind=? AND json_extract(data,\'$.request_id\')=? AND json_extract(data,\'$.tenant_id\')=? ORDER BY rowid DESC LIMIT 201',(REPORT,str(request_id),identity['tenant_id']))]
                if len(records)>200:raise Conflict('本事项报告较多，请联系经办人核对归档。')
                result={'items':[{'id':r['id'],'at':r['data']['at'],'source_version':r['data']['source_version'],'audience':r['data']['audience']} for r in records if staff or r['data']['audience']=='self']}
            self.read_guard(request,identity);self.audience_guard(identity,staff);self.check_time_read(str(request_id),identity);return result

        @router.get('/time/{request_id}/reports/{report_id}/{format}')
        def download(request_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            self.basic(identity)
            with self.store.readonly() as db:
                self.report_authority(str(report_id),str(request_id),identity,db)
                row=self.store.get(str(report_id),db);file=row['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (ValueError,TypeError,KeyError):raise Conflict('报告内容无法核对，请保留旧报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('报告完整性无法确认，请保留原报告并重新生成。')
            self.read_guard(request,identity)
            with self.store.readonly() as db:self.report_authority(str(report_id),str(request_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],'Content-Disposition':"attachment; filename*=UTF-8''"+quote('人事事项报告-'+str(report_id)+'.'+format,safe='')})

    def basic(self,identity):self.office.require();self.office.policy.principal(identity)
    def staff(self,identity,db=None):return self.functions.allows(identity,'people','operator',db) or self.functions.allows(identity,'people','reviewer',db)
    def read_guard(self,request,identity):self.office.read_guard(request,identity,tuple(sorted(identity['roles'])))
    def audience_guard(self,identity,staff):
        if staff!=self.staff(identity):raise Conflict('人事岗位已有变化，请重新打开当前可见资料。')
    def key(self,identity,key):return 'office-people:'+sha256(encoded([identity['tenant_id'],identity['username'],key]).encode()).hexdigest()

    def insert(self,kind,data,db,dedupe=None):
        object_id=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id,kind,1,encoded(data),dedupe));self.store.event(db,object_id,'created',1)
        return self.store.get(object_id,db)

    def bind(self,employee_id,body,request,identity):
        self.functions.admin(identity);v=fields(body.fields,('actor','active','employee_version'),('actor','active','employee_version'))
        if type(v['active']) is not bool or not isinstance(v['actor'],str) or type(v['employee_version']) is not int or v['employee_version']<1:raise Conflict('请核对所选账号、员工版本和关联状态。')
        with self.functions.store.readonly() as view:principal=self.functions.known(v['actor'],identity['tenant_id'],view)
        def operation(db):
            employee=access.employee(self.store,employee_id,identity['tenant_id'],db)
            if employee['version']!=v['employee_version']:raise Conflict('员工档案刚被更新，请刷新后再关联。')
            erp=AttachedStore(db,self.functions.store)
            if erp.get(principal['id'])!=principal:raise Conflict('所选账号资料已更新，请重新选择。')
            prior=access.binding(db,employee_id)
            if (prior['version'] if prior else 0)!=body.version:raise Conflict('员工账号关联刚被更新，请刷新后核对。')
            if v['active']:
                other=access.mine(db,{'tenant_id':identity['tenant_id'],'username':v['actor']})
                if other and other['data']['employee_id']!=employee_id:raise Conflict('该账号已关联其他员工，请先核对并解除原关联。')
            elif not prior or prior['data']['actor']!=v['actor'] or not prior['data']['active']:raise Conflict('未找到该账号的有效关联，请刷新。')
            event={'at':timestamp(),'actor':public_actor(identity),'reason':body.reason,'previous_actor':prior['data']['actor'] if prior else None,'subject_actor':v['actor'],'active':v['active'],
                'source_version':employee['version'],'source_sha256':sha256(encoded(employee).encode()).hexdigest()}
            data={'tenant_id':identity['tenant_id'],'employee_id':employee_id,'actor':v['actor'],'display_name':principal['data']['display_name'],'active':v['active'],
                'history':[*prior['data']['history'],event] if prior else [event]}
            if len(data['history'])>2000:raise Conflict('员工账号关联历史较多，请先核对归档安排。')
            if prior:
                changed=db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(prior['version']+1,encoded(data),prior['id'],prior['version'])).rowcount
                if changed!=1:raise Conflict('员工账号关联刚被更新，请刷新后核对。')
                self.store.event(db,prior['id'],'employee.account.change',prior['version']+1)
                return self.store.get(prior['id'],db)
            return self.insert(access.BINDING,data,db,'office-employee-account:'+employee_id)
        return protected_write(self.auth,self.lock,request,identity,lambda guard:self.store.command(self.key(identity,body.key),['people.account',public_actor(identity),employee_id,body.model_dump(mode='json')],operation,guard=guard),extra_guard=lambda:self.functions.admin(identity))

    def visible(self,row,identity,db):
        try:self.time_authority(row,identity,db,'read');return True
        except (Conflict,Missing):return False

    def time_authority(self,row,identity,db,action):
        self.basic(identity);d=row['data'];employee=access.employee(self.store,d['employee_id'],identity['tenant_id'],db)
        if d.get('office_tenant_id') not in {None,identity['tenant_id']}:raise Missing('未找到当前公司的该事项。')
        bound=access.mine(db,identity);own=bool('BUSINESS_USER' in identity['roles'] and bound and bound['data']['employee_id']==employee['id'])
        staff=self.staff(identity,db)
        if not own and not staff:raise Missing('未找到本人可办理的人事事项。')
        if action=='read':return employee
        if action in {'decision','actual','actual-correction','review'}:self.policy_scope(d.get('policy_links',[]),identity,db)
        owners=access.subject_actors(db,employee['id'])|{(d.get('office_owner') or {}).get('actor'),d.get('office_subject_actor')}
        if action in {'decision','actual-correction','reopen','review'}:
            self.functions.require(identity,'people','reviewer',db)
            if identity['username'] in owners|set(d.get('office_fact_editors',[])):raise Conflict('不能审批本人申请、本人档案或本人提供依据的事项，请交由其他审批人。')
        elif action=='actual':
            self.functions.require(identity,'people','operator',db)
            if identity['username'] in owners:raise Conflict('本人事项的实际结果请交由其他人事经办登记。')
        elif action=='cancel':
            if d['status']=='approved':
                self.functions.require(identity,'people','reviewer',db)
                if identity['username'] in owners|set(d.get('office_fact_editors',[])):raise Conflict('已批准事项的取消请交由其他审批人核对。')
            elif not own:self.functions.require(identity,'people','operator',db)
        elif action=='revise':
            if not own:self.functions.require(identity,'people','operator',db)
        elif action in {'policies','materials'}:self.functions.require(identity,'people','operator',db)
        elif action=='upload':
            if not own:self.functions.require(identity,'people','operator',db)
        else:raise Conflict('人事办理入口不正确，请刷新后重试。')
        return employee

    def policy_scope(self,links,identity,db):
        for link in links:
            policy=self.people.policies.get(str(link['policy_id']),db)
            if policy['data'].get('office_tenant_id') not in {None,identity['tenant_id']}:raise Conflict('关联制度公司归属不一致，请由人事经办核对原制度关联。')

    def context(self,identity,guard,action,*,employee_id=None,request_id=None,reason='',policy_links=()):
        def before(_action,row,db,data=None):
            guard()
            if action=='employee-create':
                self.functions.require(identity,'people','operator',db)
                return {**deepcopy(data),'office_tenant_id':identity['tenant_id'],'office_owner':actor_snapshot(identity),'office_creation_reason':reason}
            if row is None:
                employee=access.employee(self.store,employee_id,identity['tenant_id'],db);linked=access.mine(db,identity)
                if not ('BUSINESS_USER' in identity['roles'] and linked and linked['data']['employee_id']==employee_id):self.functions.require(identity,'people','operator',db)
                subject=access.binding(db,employee_id)
                result={**deepcopy(data),'office_schema':1,'office_tenant_id':identity['tenant_id'],'office_owner':actor_snapshot(identity),
                    'office_subject_actor':subject['data']['actor'] if subject and subject['data']['active'] else None,'office_fact_editors':[identity['username']]}
                result['history'][-1].update(actor_identity=actor_snapshot(identity),office_employee_visible=True)
                return result
            self.time_authority(row,identity,db,'read' if _action=='time-reuse' else action)
            if action=='policies':self.policy_scope(policy_links,identity,db)
        def after(_action,row,data,db):
            result=deepcopy(data)
            if not row['data'].get('office_schema'):result['office_legacy_source']=True
            result.update(office_schema=1,office_tenant_id=identity['tenant_id'])
            if action not in {'decision','review','reopen'}:result['office_fact_editors']=sorted(set(result.get('office_fact_editors',[]))|{identity['username']})
            if result.get('history'):result['history'][-1].update(actor_identity=actor_snapshot(identity),office_employee_visible=True)
            return result
        return access.office_scope(guard,before,after)

    def receipt_authority(self,row,identity,db,action):
        """A retained command receipt is not a second mutation of its facts."""
        self.time_authority(row,identity,db,'read')
        if action in {'decision','actual-correction','reopen','review'}:self.functions.require(identity,'people','reviewer',db)
        elif action in {'actual','policies','materials'}:self.functions.require(identity,'people','operator',db)
        else:
            linked=access.mine(db,identity)
            own='BUSINESS_USER' in identity['roles'] and linked and linked['data']['employee_id']==row['data']['employee_id']
            if not own and not self.functions.allows(identity,'people','operator',db):
                if action!='cancel':raise Missing('当前账号无权回看本次办理回执。')
                self.functions.require(identity,'people','reviewer',db)

    def object_guard(self,guard,request_id,identity,action,command_key):
        def scoped():
            guard()
            with self.store.readonly() as view:
                row=self.native.get(request_id,view)
                prior=view.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(command_key,)).fetchone()
                if prior:
                    if prior['id']!=request_id:raise Conflict('办理回执对应事项不同，请重新打开原事项。')
                    self.receipt_authority(row,identity,view,action)
                else:self.time_authority(row,identity,view,action)
            return identity
        return scoped

    def change_time(self,action,request_id,body,request,identity):
        if action=='revise':return self.revise_time(request_id,body,request,identity)
        self.basic(identity);values=deepcopy(body.fields)
        if set(values)&{'key','version','synthetic','confirmed','note','reason'}:raise Conflict('请刷新人事表单后重新提交。')
        if action=='create':model=RealTimeRequest if self.store.mode=='production' else TimeRequest
        else:model=MODELS[action]
        payload={**values,'key':self.key(identity,body.key),'note':body.reason}
        if action=='create':payload['synthetic']=self.store.mode!='production'
        else:
            payload.update(version=body.version,confirmed=True)
            if action in {'cancel','reopen','policies','materials'}:payload['reason']=payload.pop('note')
        try:native_body=model.model_validate(payload)
        except ValidationError:raise Conflict('请核对事项日期、数量、审核依据和办理内容。') from None
        employee_id=str(native_body.employee_id) if action=='create' else None
        def perform(guard):
            scoped=guard if action=='create' else self.object_guard(guard,request_id,identity,action,native_body.key)
            if action=='create':
                def checked():
                    guard()
                    with self.store.readonly() as db:
                        access.employee(self.store,employee_id,identity['tenant_id'],db);linked=access.mine(db,identity)
                        if not ('BUSINESS_USER' in identity['roles'] and linked and linked['data']['employee_id']==employee_id):self.functions.require(identity,'people','operator')
                    return identity
                scoped=checked
            with self.context(identity,scoped,action,employee_id=employee_id,request_id=request_id,reason=body.reason,
                policy_links=[x.model_dump(mode='json') for x in native_body.links] if action=='policies' else ()):
                args={'body':native_body,'identity':identity}
                if request_id:args['request_id']=request_id
                return self.handlers[action](**args)
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.basic(identity))
        with self.store.readonly() as db:self.time_authority(self.native.get(result['id'],db),identity,db,'read')
        return {'id':result['id'],'version':result['version']}

    def revise_time(self,request_id,body,request,identity):
        self.basic(identity)
        v=fields(body.fields,('category','starts_on','ends_on','quantity','unit','request_reference'),('category','starts_on','ends_on','quantity','unit','request_reference'))
        with self.store.readonly() as db:
            original=self.native.get(request_id,db);self.time_authority(original,identity,db,'revise')
        model=RealTimeRequest if self.store.mode=='production' else TimeRequest
        try:parsed=model.model_validate({**v,'code':original['data']['code'],'employee_id':original['data']['employee_id'],'key':self.key(identity,body.key),'note':body.reason,'synthetic':self.store.mode!='production'})
        except ValidationError:raise Conflict('请核对修改后的日期、数量、类别和申请依据。') from None
        def change(row,db):
            self.time_authority(row,identity,db,'revise');d=deepcopy(row['data'])
            if d['status'] not in {'rejected','cancelled'}:raise Conflict('请先由审批人取消已批准事项，或从未批准、已取消事项重新提交。')
            employee=self.native._employee(d['employee_id'],db)
            if employee['data']['status']!='active' or parsed.starts_on.isoformat()<employee['data']['start']:raise Conflict('请核对在职状态和原入职日期。')
            names=('category','starts_on','ends_on','quantity','unit','request_reference','note','status','policy_reviews')
            previous={k:deepcopy(d.get(k)) for k in names};updated=parsed.model_dump(mode='json',exclude={'key','synthetic','code','employee_id'})
            d.update(updated,status='requested',policy_reviews={},office_current_request_visible=True)
            d.pop('actual_quantity',None)
            d['history'].append(self.native._event('revised',identity['username'],self.native.today(),body.reason,previous=previous,reference=parsed.request_reference))
            return d
        def perform(guard):
            scoped=self.object_guard(guard,request_id,identity,'revise',self.key(identity,body.key))
            with self.context(identity,scoped,'revise',request_id=request_id,reason=body.reason):
                return self.store.change(request_id,body.version,'time-request.revised',self.key(identity,body.key),[body.model_dump(mode='json'),identity['tenant_id'],identity['username']],access.wrap_change(change,'time-request.revised'),guard=scoped)
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.basic(identity))
        return {'id':result['id'],'version':result['version']}

    def check_time_read(self,request_id,identity):
        with self.store.readonly() as view:self.time_authority(self.native.get(request_id,view),identity,view,'read')

    def file_visible(self,row,original_id,identity,db):
        if self.staff(identity,db):return True
        raw=db.execute('SELECT json_extract(data,\'$.office_employee_visible\') FROM records WHERE id=? AND kind=? AND json_extract(data,\'$.owner_id\')=?',
            (original_id,'time_request_original',row['id'])).fetchone()
        return bool(raw and raw[0]==1)

    def evidence(self,identity,employee_visible):
        def check(row,db):self.time_authority(row,identity,db,'upload');self.native.upload_guard(row,db)
        return RecordEvidence(PeopleEvidenceStore(self,identity),'time_request',self.lock,upload_guard=check,
            validator=lambda name,raw:{**validate_file(name,raw),'office_employee_visible':employee_visible})

    async def upload_bytes(self,request_id,body,raw,files,request,identity):
        result=await run_in_threadpool(lambda:protected_write(self.auth,self.lock,request,identity,
            lambda guard:files.upload(str(request_id),body,raw,identity['username'],guard=self.object_guard(guard,str(request_id),identity,'upload',body.key)),extra_guard=lambda:self.basic(identity)))
        return {'id':result['id'],'version':result['version']}

    def present(self,row,identity,db,*,detail=False):
        employee=self.time_authority(row,identity,db,'read');staff=self.staff(identity,db);d=row['data']
        if staff:self.policy_scope(d.get('policy_links',[]),identity,db)
        public_fields=('code','employee_id','category','starts_on','ends_on','quantity','unit','status','actual_quantity')
        data=deepcopy(d) if staff else {k:deepcopy(d.get(k)) for k in public_fields}
        if not staff:
            if d.get('office_schema')==1 and (not d.get('office_legacy_source') or d.get('office_current_request_visible')):data.update(note=d.get('note'),request_reference=d.get('request_reference'))
            data['history']=[{k:deepcopy(x[k]) for k in ('action','on','note','reference','actual_quantity','previous_actual_quantity','actor_identity') if k in x}
                for x in d.get('history',[]) if x.get('office_employee_visible') is True]
        result={'record':{**row,'data':data},'employee':access.public_employee(employee),'staff':staff,'actions':[]}
        stages={'revise':{'rejected','cancelled'},'decision':{'requested'},'actual':{'approved'},'actual-correction':{'recorded'},'cancel':{'requested','approved'},'reopen':{'cancelled'},'policies':{'requested','approved','recorded'},'materials':{'requested','approved','recorded'},'review':{'approved','recorded'},'upload':{'requested','approved','recorded'}}
        for action,states in stages.items():
            if d['status'] not in states:continue
            if action=='review' and not d.get('policy_links'):continue
            try:self.time_authority(row,identity,db,action);result['actions'].append(action)
            except (Conflict,Missing):pass
        if detail:
            originals=[]
            for ref in d.get('originals',[]):
                if self.file_visible(row,ref,identity,db):
                    try:originals.append(self.native.files.read(row['id'],ref,db)[0])
                    except (Conflict,Missing) as error:originals.append({'id':ref,'error':str(error)})
            result['originals']=originals
            if staff:result['policy']=self.native.policy_evidence.inspect(row,db)
        return result

    def report_authority(self,report_id,request_id,identity,db):
        raw=db.execute('SELECT kind,json_extract(data,\'$.tenant_id\') AS tenant,json_extract(data,\'$.request_id\') AS subject,json_extract(data,\'$.audience\') AS audience FROM records WHERE id=?',(report_id,)).fetchone()
        if not raw or raw['kind']!=REPORT or raw['tenant']!=identity['tenant_id'] or raw['subject']!=request_id:raise Missing('未找到本事项的报告。')
        self.time_authority(self.native.get(request_id,db),identity,db,'read')
        if raw['audience']!='self' and not self.staff(identity,db):raise Missing('该报告供人事办理人员核对，请生成本人可见报告。')

    def report(self,request_id,body,request,identity):
        self.basic(identity);fields(body.fields,());key=self.key(identity,body.key)
        def guard_report(guard):
            def checked():
                guard()
                with self.store.readonly() as db:
                    self.time_authority(self.native.get(request_id,db),identity,db,'read')
                    prior=db.execute('SELECT json_extract(result,\'$.id\') AS id FROM commands WHERE key=?',(key,)).fetchone()
                    if prior:self.report_authority(prior['id'],request_id,identity,db)
            return checked
        def operation(db):
            row=self.native.get(request_id,db)
            if row['version']!=body.version:raise Conflict('事项已有变化，请刷新后生成报告。')
            snapshot=self.present(row,identity,db,detail=False);d=snapshot['record']['data'];person=snapshot['employee']['data']
            rows=[['项目','内容'],['员工',person['name']],['工号',person['code']],['事项',d['code']],['原单ID',row['id']],['原单版本',row['version']],['类型',CATEGORIES[d['category']]],['状态',STATES[d['status']]],
                ['日期',d['starts_on']+' 至 '+d['ends_on']],['申请数量',d['quantity']],['实际数量',d.get('actual_quantity') or '尚未登记'],['办理说明',d.get('note') or '历史说明请联系人事核对'],
                ['统计口径','申请、批准与实际结果分别保留；工资及法定假额按本公司有效制度另行核对']]
            action_names={'requested':'提出申请','approved':'审批通过','rejected':'审批退回','recorded':'登记实际结果','actual.corrected':'更正实际结果',
                'cancelled':'取消事项','reopened':'恢复办理','revised':'修改后重新提交','policies.updated':'关联制度','material.compared':'核对材料','policy.reviewed':'重新核对制度','original.uploaded':'上传本事项原件'}
            history=[['日期','办理事项','办理账号','办理意见（人事范围）' if snapshot['staff'] else '本人可见办理意见','事实依据','原实际数量','本次实际数量']]+[
                [x.get('on',''),action_names.get(x.get('action'),'历史办理事项'),(x.get('actor_identity') or {}).get('display_name',x.get('actor','')),x.get('note',''),x.get('reference',''),
                    x.get('previous_actual_quantity',''),x.get('actual_quantity','')] for x in d.get('history',[])]
            sheets=[('中文汇总',rows),('修改与办理历史',history)]
            if snapshot['staff']:
                policy=self.native.policy_evidence.inspect(row,db) or {'sources':[],'requirements':[]}
                sheets.append(('制度依据', [['办理阶段','制度','条款','当前需处理事项']]+[[
                    '审批' if x['stage']=='decision' else '实际结果',x['citation']['title'],x['citation']['heading'],'；'.join(x['problems']) or '当前依据可核对'] for x in policy['sources']]))
                sheets.append(('所需材料', [['办理阶段','材料','当前状态']]+[[
                    '审批' if x['stage']=='decision' else '实际结果',x['material'],'已提供' if x['status']=='provided' else '待补充或重新核对'] for x in policy['requirements']]))
            contents={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','人事事项中文报告').replace('采购、库存、应付、付款与总账报告','人事事项中文报告').encode('utf-8')}
            return self.insert(REPORT,{'tenant_id':identity['tenant_id'],'request_id':request_id,'source_version':row['version'],'audience':'staff' if snapshot['staff'] else 'self',
                'at':timestamp(),'actor':public_actor(identity),'reason':body.reason,'snapshot':snapshot,
                'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in contents.items()}},db)
        result=protected_write(self.auth,self.lock,request,identity,lambda guard:self.store.command(key,['people.time-report',identity['tenant_id'],identity['username'],request_id,body.model_dump(mode='json')],operation,guard=guard_report(guard)),extra_guard=lambda:self.basic(identity))
        return {'id':result['id'],'source_version':result['data']['source_version'],'at':result['data']['at']}
