"""Retained appraisals in the existing office account and people Store."""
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
from core import performance_rules as rules
from core.attached_store import AttachedStore
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core.function_access import PRINCIPAL,ASSIGNMENT
from core.performance_models import Cycle,Assignment,Plan,Progress,ProgressSelection,Assessment,RecordedSelf,Calibration,Acknowledgement,RecordedAcknowledgement
from core.performance_sources import PerformanceSources,PREFIX,CYCLE,CASE,CHECKIN,digest
from core.record_evidence import RecordEvidence,EvidenceUpload
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import validate_file,MAX_FILE_BYTES,MAX_CASE_BYTES
from core.write_authority import protected_write

CYCLE_ACTIONS={'edit','submit','withdraw','approve','return','close','request_reopen','approve_reopen','reject_reopen','cancel'}
FINAL_ACTIONS={'plan_approve','plan_return','publish','manager_return','approve_revision','reject_revision','approve_cancel','reject_cancel','close'}
MANAGER_ACTIONS={'manager_edit','manager_submit','manager_withdraw'}
OPERATOR_ACTIONS={'reassign','record_self','calibrate','clear_calibration','record_ack','request_revision','request_cancel','cancel'}
CASE_ACTIONS=FINAL_ACTIONS|MANAGER_ACTIONS|OPERATOR_ACTIONS|{'plan_edit','plan_submit','plan_withdraw','checkin','select_progress','self_review','acknowledge','dispute','upload'}
EDITABLE={'tracking','self_submitted','manager_draft'}
FINAL_STATES={'published','acknowledged','closed','disputed'}


class OfficePerformance(PerformanceSources):
    def __init__(self,people):
        self.p,self.office,self.auth,self.store,self.functions=people,people.office,people.auth,people.store,people.functions
        self.lock=self.office.lock;self.office.performance=self;self.p.people.office_performance=self
        self.files=RecordEvidence(self.store,CASE,self.lock)
        router=self.router=APIRouter(prefix='/api/erp/office/people/performance',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                own=access.mine(db,identity);employee=access.employee(self.store,own['data']['employee_id'],identity['tenant_id'],db) if own else None
                result={'operator':self.op(identity),'reviewer':self.rv(identity),'employee':access.public_employee(employee) if employee else None}
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:
                current=access.mine(db,identity)
                if (current['data']['employee_id'] if current else None)!=(employee['id'] if employee else None):raise Conflict('员工关联已有变化，请重新打开绩效资料。')
            if result['operator']!=self.op(identity) or result['reviewer']!=self.rv(identity):raise Conflict('绩效岗位已有变化，请重新打开。')
            return result

        @router.get('/employees')
        def employees(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.require(identity,'operator')
            with self.store.readonly() as db:
                rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?)) AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0 ORDER BY id LIMIT 201",(identity['tenant_id'],access.SCOPE,identity['tenant_id'],q.strip()))]
                if len(rows)>200:raise Conflict('员工较多，请按工号或姓名缩小范围。')
                result=[access.public_employee(access.employee(self.store,x['id'],identity['tenant_id'],db)) for x in rows]
            self.p.read_guard(request,identity);self.require(identity,'operator');return {'items':result}

        @router.get('/assessors')
        def assessors(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.require(identity,'operator')
            with self.store.readonly() as db:
                table=AttachedStore(db,self.functions.store).alias+'.records'
                rows=db.execute("SELECT json_extract(data,'$.username') AS actor FROM "+table+" WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND instr(lower(json_extract(data,'$.username')||' '||json_extract(data,'$.display_name')),lower(?))>0 ORDER BY id LIMIT 201",(PRINCIPAL,identity['tenant_id'],q.strip())).fetchall()
                if len(rows)>200:raise Conflict('已登记账号较多，请输入账号或姓名缩小范围。')
                result=[]
                for row in rows:
                    try:result.append(self.assessor(row['actor'],identity,db))
                    except (Conflict,Missing):pass
            self.p.read_guard(request,identity);self.require(identity,'operator');return {'items':result}

        @router.get('/cycles')
        def cycles(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                sql="kind=? AND json_extract(data,'$.tenant_id')=? AND instr(lower(json_extract(data,'$.fields.code')||' '||json_extract(data,'$.fields.name')),lower(?))>0";args=[CYCLE,identity['tenant_id'],q.strip()]
                if not self.op(identity) and not self.rv(identity):
                    own=access.mine(db,identity);employee=own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else ''
                    sql+=" AND id IN (SELECT json_extract(data,'$.cycle_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=?)";args.extend((CASE,identity['tenant_id'],employee))
                rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE '+sql+' ORDER BY rowid DESC LIMIT 201',args)]
                if len(rows)>200:raise Conflict('绩效周期较多，请按编号或名称缩小范围。')
                result=[{'id':x['id'],'version':x['version'],'data':{k:deepcopy(x['data'][k]) for k in ('fields','status','approved_version') if k in x['data']}} for x in rows]
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:
                for row in rows:self.cycle_authority(row,identity,db,'read')
            return {'items':result}

        @router.get('/cycles/{object_id}')
        def cycle(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),CYCLE,identity,db);self.cycle_authority(row,identity,db,'read')
                mode=self.op(identity) or self.rv(identity)
                actions=[]
                for action in CYCLE_ACTIONS:
                    try:
                        self.cycle_authority(row,identity,db,action)
                        if self.cycle_action_allowed(row,action):actions.append(action)
                    except (Conflict,Missing):pass
                if not mode:row={**row,'data':{k:deepcopy(row['data'][k]) for k in ('fields','status','approved_version') if k in row['data']}}
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:
                self.cycle_authority(self.get(str(object_id),CYCLE,identity,db),identity,db,'read')
                if mode!=(self.op(identity) or self.rv(identity)):raise Conflict('绩效岗位已有变化，请重新打开周期。')
            return {'record':row,'actions':sorted(actions)}

        @router.post('/cycles')
        def create_cycle(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,CYCLE,None,'create',body)

        @router.post('/cycles/{object_id}/actions/{action}')
        def cycle_action(object_id:UUID,action:str,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,CYCLE,str(object_id),action,body)

        @router.get('/cases')
        def cases(request:Request,cycle_id:UUID|None=None,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            with self.store.readonly() as db:
                rows=self.case_list(identity,db,str(cycle_id) if cycle_id else None,q)
                result=[{'id':x['id'],'version':x['version'],'data':{k:deepcopy(x['data'][k]) for k in ('employee_id','cycle_id','round','status')},
                    'cycle_name':self.get(x['data']['cycle_id'],CYCLE,identity,db)['data']['fields']['name'],
                    'employee':access.public_employee(access.employee(self.store,x['data']['employee_id'],identity['tenant_id'],db)),
                    'published_grade':(x['data'].get('published') or {}).get('final_grade')} for x in rows]
                modes={x['id']:self.case_authority(x,identity,db,'read') for x in rows}
            self.read_guard(request,identity,modes);return {'items':result}

        @router.post('/cases')
        def create_case(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,CASE,None,'create',body)

        @router.get('/cases/{object_id}')
        def detail(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.present(self.get(str(object_id),CASE,identity,db),identity,db)
            self.read_guard(request,identity,{str(object_id):result['mode']});return result

        @router.post('/cases/{object_id}/actions/{action}')
        def case_action(object_id:UUID,action:str,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,CASE,str(object_id),action,body)

        @router.get('/cases/{object_id}/checkins')
        def checkins(object_id:UUID,request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),CASE,identity,db);mode=self.case_authority(row,identity,db,'read');args=[CHECKIN,row['id']]
                sql="kind=? AND json_extract(data,'$.case_id')=?"
                if before:
                    prior=db.execute('SELECT rowid FROM records WHERE '+sql+' AND id=?',[*args,str(before)]).fetchone()
                    if not prior:raise Missing('进度查询位置已变化，请从最新记录重新查询。')
                    sql+=' AND rowid<?';args.append(prior['rowid'])
                rows=db.execute('SELECT id FROM records WHERE '+sql+' ORDER BY rowid DESC LIMIT 201',args).fetchall()
                result=[self.observation(row,x['id'],db) for x in rows[:200]]
            self.read_guard(request,identity,{row['id']:mode});return {'items':result,'next':result[-1]['id'] if len(rows)>200 else None}

        @router.get('/cases/{object_id}/access')
        def case_access(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),CASE,identity,db);mode=self.case_authority(row,identity,db,'read');allowed=[]
                for action in CASE_ACTIONS:
                    try:self.case_authority(row,identity,db,action);allowed.append(action)
                    except (Conflict,Missing):pass
            self.read_guard(request,identity,{row['id']:mode});return {'mode':mode,'actions':sorted(allowed)}

        @router.post('/cases/{object_id}/originals')
        async def upload(object_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),x_employee_visible:bool=Header(default=False),identity=Depends(auth.write)):
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请从本绩效事项的依据入口上传。')
            try:body=EvidenceUpload(key=x_command_key,version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对文件名、办理说明和原记录。') from None
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>MAX_FILE_BYTES:raise HTTPException(413,'请上传不超过八兆的绩效依据。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload,str(object_id),body,bytes(raw),x_employee_visible,request,identity)

        @router.get('/cases/{object_id}/originals/{original_id}')
        def original(object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),CASE,identity,db);mode=self.case_authority(row,identity,db,'read')
                self.file_authority(row,str(original_id),mode,db);meta,raw=self.files.read(row['id'],str(original_id),db)
            self.read_guard(request,identity,{row['id']:mode})
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':meta['sha256'],
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        from core.erp_office_performance_reports import PerformanceReports
        self.reports=PerformanceReports(self)

    @staticmethod
    def today():return datetime.now(timezone.utc).astimezone().date()
    def op(self,identity,db=None):return self.functions.allows(identity,'performance','operator',db)
    def rv(self,identity,db=None):return self.functions.allows(identity,'performance','reviewer',db)
    def require(self,identity,level,db=None):
        self.p.basic(identity);self.functions.require(identity,'performance',level,db)
    def actor(self,identity):return {k:deepcopy(identity[k]) for k in ('tenant_id','username','display_name','roles')}

    def get(self,object_id,kind,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=kind or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前公司可查看的绩效资料。')
        return self.store.get(object_id,db)

    @staticmethod
    def parse(model,value):
        try:return model.model_validate(value).model_dump(mode='json')
        except (ValidationError,ValueError,TypeError):raise Conflict('请核对绩效日期、权重、目标、评价和原件依据。') from None

    def own(self,employee_id,identity,db):
        linked=access.mine(db,identity)
        return bool('BUSINESS_USER' in identity['roles'] and linked and linked['data']['employee_id']==employee_id)

    def assessor(self,actor,identity,db):
        table=AttachedStore(db,self.functions.store).alias+'.records'
        rows=db.execute("SELECT * FROM "+table+" WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.username')=? LIMIT 2",(PRINCIPAL,identity['tenant_id'],actor)).fetchall()
        if len(rows)!=1:raise Missing('评价账号尚未登记当前公司身份，请本人登录后重新选择。')
        principal=Store.row(rows[0]);roles=principal['data']['roles']
        assignment=self.functions.assignment({'tenant_id':identity['tenant_id'],'username':actor},'performance','reviewer',db)
        if 'REVIEWER' not in roles or 'ADMIN' not in roles and (not assignment or not assignment['data']['active']):raise Missing('该账号未登记可用的绩效审批岗位，请管理员核对岗位后再选择。')
        return {'actor':actor,'display_name':principal['data']['display_name']}

    def assigned(self,value,identity,db):
        person=access.employee(self.store,value['employee_id'],identity['tenant_id'],db)
        subjects=access.subject_actors(db,person['id'])
        if value['manager_actor'] in subjects or value['final_actor'] in subjects:raise Conflict('受评人当前或历史关联账号不能担任本人的主管评价人或最终核准人。')
        return {'manager':self.assessor(value['manager_actor'],identity,db),'final':self.assessor(value['final_actor'],identity,db)}

    def cycle_authority(self,row,identity,db,action):
        self.p.basic(identity)
        if action=='read':
            if self.op(identity,db) or self.rv(identity,db):return
            own=access.mine(db,identity)
            if not own or 'BUSINESS_USER' not in identity['roles'] or not db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.cycle_id')=? AND json_extract(data,'$.employee_id')=? AND json_extract(data,'$.tenant_id')=? LIMIT 1",(CASE,row['id'],own['data']['employee_id'],identity['tenant_id'])).fetchone():raise Missing('未找到本人参与的绩效周期。')
            access.employee(self.store,own['data']['employee_id'],identity['tenant_id'],db);return
        self.require(identity,'reviewer' if action in {'approve','return','close','approve_reopen','reject_reopen'} else 'operator',db)
        if action in {'approve','return','close','approve_reopen','reject_reopen'}:
            d=row['data'];authors=set(d['fact_editors'])|{d['created_by']['username'],(d.get('submitted_by') or {}).get('username'),(d.get('reopen_by') or {}).get('username')}
            if identity['username'] in authors:raise Conflict('本人创建、提交或修改的周期，请交由其他绩效审批人核准。')

    def case_authority(self,row,identity,db,action):
        self.p.basic(identity);d=row['data'];access.employee(self.store,d['employee_id'],identity['tenant_id'],db)
        own=self.own(d['employee_id'],identity,db);operator=self.op(identity,db)
        designated=identity['username'] in {d['manager_actor'],d['final_actor']} and self.rv(identity,db)
        if not own and not operator and not designated:raise Missing('未找到本人负责或参与的绩效事项。')
        if action=='read':return 'self' if own else 'management'
        subjects=access.subject_actors(db,d['employee_id'])
        if action in FINAL_ACTIONS:
            self.require(identity,'reviewer',db)
            if identity['username']!=d['final_actor']:raise Missing('请由本事项指定的最终核准人办理。')
            if identity['username'] in subjects|set(d['fact_editors'])|{d['created_by']['username'],d['manager_actor']}:
                raise Conflict('不能核准本人的绩效或本人填写、提交的事实，请调整为其他最终核准人。')
        elif action in MANAGER_ACTIONS:
            self.require(identity,'reviewer',db)
            if identity['username']!=d['manager_actor'] or identity['username'] in subjects:raise Missing('请由本事项指定的其他主管评价人办理。')
        elif action in {'self_review','acknowledge','dispute'}:
            if not own:raise Missing('本人的自评、知悉和异议请由当前关联员工账号办理。')
        elif action in OPERATOR_ACTIONS:self.require(identity,'operator',db)
        elif action in {'plan_edit','plan_submit','plan_withdraw','checkin','select_progress','upload'}:
            if not own and not operator and identity['username']!=d['manager_actor']:raise Missing('请由本人、绩效经办或指定主管准备本事项事实。')
        else:raise Conflict('请选择有效的绩效办理动作。')
        if action not in FINAL_ACTIONS and identity['username']==d['final_actor']:raise Conflict('最终核准人不填写受评事实，请交由经办、本人或主管准备。')
        if action=='calibrate' and identity['username'] in subjects:raise Conflict('本人绩效的等级校准请交由其他经办人准备。')

    def read_guard(self,request,identity,modes):
        self.p.read_guard(request,identity)
        with self.store.readonly() as db:
            for object_id,mode in modes.items():
                if self.case_authority(self.get(object_id,CASE,identity,db),identity,db,'read')!=mode:raise Conflict('绩效岗位或员工关联已变化，请重新打开当前可见的资料。')

    def case_list(self,identity,db,cycle_id=None,q=''):
        self.p.basic(identity);sql="kind=? AND json_extract(data,'$.tenant_id')=?";args=[CASE,identity['tenant_id']]
        if cycle_id:self.get(cycle_id,CYCLE,identity,db);sql+=" AND json_extract(data,'$.cycle_id')=?";args.append(cycle_id)
        if not self.op(identity,db):
            own=access.mine(db,identity);employee=own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else ''
            sql+=" AND (json_extract(data,'$.employee_id')=?";args.append(employee)
            if self.rv(identity,db):sql+=" OR json_extract(data,'$.manager_actor')=? OR json_extract(data,'$.final_actor')=?";args.extend((identity['username'],identity['username']))
            sql+=')'
        sql+=" AND json_extract(data,'$.employee_id') IN (SELECT id FROM records WHERE kind='employee' AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0)";args.append(q.strip())
        rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE '+sql+' ORDER BY rowid DESC LIMIT 501',args)]
        if len(rows)>500:raise Conflict('绩效事项较多，请按周期或员工缩小范围。')
        for row in rows:self.case_authority(row,identity,db,'read')
        return rows

    def insert(self,kind,data,db,unique=None):
        if unique and db.execute('SELECT 1 FROM records WHERE dedupe=?',(unique,)).fetchone():raise Conflict('原周期编号或本员工本周期事项已存在，请打开原记录办理，不能重复新建。')
        object_id=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id,kind,1,encoded(data),unique));self.store.event(db,object_id,'created',1)
        return self.store.get(object_id,db)

    def save(self,row,data,identity,action,reason,db):
        history=deepcopy(row['data']['history'])
        if len(history)>=1000:raise Conflict('本事项历史较多，请先安排完整归档。')
        history.append({'action':action,'at':timestamp(),'actor':self.actor(identity),'reason':reason,'previous_version':row['version'],'previous':{k:deepcopy(v) for k,v in row['data'].items() if k!='history'}})
        if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(row['version']+1,encoded({**data,'history':history}),row['id'],row['version'])).rowcount!=1:raise Conflict('绩效资料刚被更新，请重新打开核对。')
        self.store.event(db,row['id'],'performance.'+action,row['version']+1);return self.store.get(row['id'],db)

    def cycle_action_allowed(self,row,action):
        s=row['data']['status'];allowed={'edit':{'draft','returned'},'submit':{'draft','returned'},'withdraw':{'pending'},'approve':{'pending'},'return':{'pending'},'cancel':{'draft','returned'},'close':{'active'},'request_reopen':{'closed'},'approve_reopen':{'reopen_pending'},'reject_reopen':{'reopen_pending'}}
        return s in allowed.get(action,set())

    def case_action_allowed(self,row,action):
        d=row['data'];s=d['status']
        if action in {'plan_edit','plan_submit'}:return s=='draft'
        if action in {'plan_approve','plan_return','plan_withdraw'}:return s=='plan_pending'
        if action in {'checkin','select_progress','self_review','record_self','manager_edit'}:return s in EDITABLE
        if action=='manager_submit':return s=='manager_draft'
        if action in {'publish','manager_return','manager_withdraw'}:return s=='assessment_pending'
        if action in {'calibrate','clear_calibration'}:return s in {'manager_draft','assessment_pending'}
        if action in {'acknowledge','record_ack','dispute'}:return s=='published'
        if action=='close':return s=='acknowledged'
        if action=='request_revision':return s in FINAL_STATES|{'cancelled'}
        if action in {'approve_revision','reject_revision'}:return s=='revision_pending'
        if action=='request_cancel':return s not in {'cancelled','cancel_pending','revision_pending','closed'}
        if action in {'approve_cancel','reject_cancel'}:return s=='cancel_pending'
        if action=='cancel':return s=='draft' and not d.get('published')
        if action=='reassign':return s not in {'revision_pending','cancel_pending'}
        if action=='upload':return s in EDITABLE|{'draft'}
        return False

    def file_authority(self,row,original_id,mode,db):
        meta=db.execute("SELECT json_extract(data,'$.employee_visible') AS visible FROM records WHERE id=? AND kind=? AND json_extract(data,'$.owner_id')=?",(original_id,self.files.kind,row['id'])).fetchone()
        if not meta or mode=='self' and meta['visible']!=1:raise Missing('该依据未向本人提供，请联系绩效经办核对。')

    def file_list(self,row,mode,db):
        result=[]
        for object_id in row['data'].get('originals',[]):
            try:self.file_authority(row,object_id,mode,db)
            except Missing:continue
            try:result.append(self.files.read(row['id'],object_id,db)[0])
            except (Conflict,Missing):result.append({'id':object_id,'error':'原件完整性待核对，请保留原件并联系经办人。'})
        return result

    @staticmethod
    def public_published(value):
        if not value:return None
        result={k:deepcopy(value[k]) for k in ('version','round','at','score','final_grade','source_sha256','evaluation_sha256','actor','manager_actor')}
        result['score']={k:deepcopy(value['score'][k]) for k in ('kpi','competency','overall','raw_grade')}
        result['manager_input']={k:deepcopy(v) for k,v in value['manager_input'].items() if k!='original_ids'}
        result['calibration']={k:deepcopy(value['calibration'][k]) for k in ('grade','explanation')} if value.get('calibration') else None
        return result

    def present(self,row,identity,db):
        mode=self.case_authority(row,identity,db,'read');d=deepcopy(row['data']);check=self.published_ready(row,identity,db);actions=[]
        cycle=self.get(d['cycle_id'],CYCLE,identity,db)
        for action in CASE_ACTIONS:
            if not self.case_action_allowed(row,action) or cycle['data']['status']!='active':continue
            try:self.case_authority(row,identity,db,action);actions.append(action)
            except (Conflict,Missing):pass
        if mode=='self':
            d={k:deepcopy(d[k]) for k in ('employee_id','cycle_id','manager_actor','final_actor','assignment','round','status','goals','goal_exclusions','plan','progress','self_review','acknowledgement','created_at')}
            d['published']=self.public_published(row['data'].get('published'))
            d['history']=[{'action':x['action'],'at':x['at'],'previous_version':x['previous_version'],
                'previous':{'status':x['previous']['status'],'round':x['previous']['round'],'goals':deepcopy(x['previous']['goals']),
                    'published':self.public_published(x['previous'].get('published'))}} for x in row['data']['history']]
            check={k:deepcopy(check.get(k)) for k in ('basis','kpi','problems','published_ready','published_needs_recheck','stale_published','self_review_current')}
            check['score']=deepcopy((d['published'] or {}).get('score'))
        if check.get('source_error'):check['source_error']='原目标、进度或评价依据待核对，请保留原结果并联系经办人。'
        return {'record':{**row,'data':d},'mode':mode,'actions':sorted(actions),'check':check,'employee':access.public_employee(access.employee(self.store,d['employee_id'],identity['tenant_id'],db)),
            'cycle':{'id':cycle['id'],'fields':deepcopy(cycle['data']['fields']),'status':cycle['data']['status'],'approved_version':cycle['data'].get('approved_version')},'originals':self.file_list(row,mode,db)}

    def execute(self,request,identity,kind,object_id,action,body):
        self.p.basic(identity)
        if action!='create' and action not in (CYCLE_ACTIONS if kind==CYCLE else CASE_ACTIONS):raise Conflict('请选择有效的绩效办理动作。')
        key='office-performance:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            if not object_id:
                self.require(identity,'operator',db)
                if body.version!=0:raise Conflict('请从新建入口提交新的绩效资料。')
                if kind==CYCLE:
                    value=self.parse(Cycle,body.fields)
                    if self.store.mode!='production' and not value['code'].startswith('TEST-'):raise Conflict('演示周期编号请以 TEST- 开头。')
                    return self.insert(CYCLE,{'tenant_id':identity['tenant_id'],'fields':value,'status':'draft','created_by':self.actor(identity),'created_at':timestamp(),'fact_editors':[identity['username']],'history':[],'reason':body.reason},db,'performance-cycle:'+digest([identity['tenant_id'],value['code']]))
                value=self.parse(Assignment,body.fields);cycle=self.get(value['cycle_id'],CYCLE,identity,db)
                if cycle['data']['status']!='active':raise Conflict('请先选择已核准且正在进行的周期。')
                assignment=self.assigned(value,identity,db);person=access.employee(self.store,value['employee_id'],identity['tenant_id'],db)
                if person['data']['start']>cycle['data']['fields']['ends_on'] or person['data'].get('end') and person['data']['end']<cycle['data']['fields']['starts_on']:raise Conflict('员工任职日期与本周期不相交，请核对原档案。')
                if identity['username']==value['final_actor']:raise Conflict('请将最终核准人分配给其他绩效审批账号。')
                return self.insert(CASE,{'tenant_id':identity['tenant_id'],**value,'assignment':assignment,'round':1,'status':'draft','goals':[],'goal_exclusions':[],
                    'plan':None,'progress':{},'self_review':None,'manager_review':None,'calibration':None,'published':None,'acknowledgement':None,
                    'created_by':self.actor(identity),'created_at':timestamp(),'fact_editors':[identity['username']],'history':[],'originals':[],'reason':body.reason},db,'performance-case:'+digest([identity['tenant_id'],value['cycle_id'],value['employee_id']]))
            row=self.get(object_id,kind,identity,db)
            if row['version']!=body.version:raise Conflict('原绩效资料已有变化，请刷新后核对。')
            if kind==CYCLE:
                self.cycle_authority(row,identity,db,action);data=self.change_cycle(row,action,body,identity,db)
            else:
                self.case_authority(row,identity,db,action)
                if self.get(row['data']['cycle_id'],CYCLE,identity,db)['data']['status']!='active':raise Conflict('原周期已关闭或正在核对重开，请先处理原周期。')
                data=self.change_case(row,action,body,identity,db)
            saved=self.save(row,data,identity,action,body.reason,db)
            compensation=getattr(self.p.people,'office_compensation',None)
            if kind==CASE and compensation is not None:
                from core.payroll_compensation import assert_dependents
                assert_dependents(compensation,saved,db)
            return saved
        result=self.command(request,identity,key,[kind,object_id,action,body.model_dump(mode='json')],operation,kind,object_id,action)
        return {k:result[k] for k in ('id','version','kind')}

    def command(self,request,identity,key,payload,operation,kind,object_id,action):
        def perform(guard):
            def scoped():
                current=guard();self.p.basic(identity)
                with self.store.readonly() as db:
                    if object_id:
                        row=self.get(object_id,kind,identity,db)
                        if kind==CYCLE:self.cycle_authority(row,identity,db,action)
                        else:self.case_authority(row,identity,db,action)
                    else:self.require(identity,'operator',db)
                    old=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if old:
                        row=self.get(old['id'],kind,identity,db)
                        if kind==CYCLE:self.cycle_authority(row,identity,db,'read')
                        else:self.case_authority(row,identity,db,'read')
                return current
            def receipt(db):
                result=operation(db)
                # History stays once in its authoritative record, not repeatedly
                # copied into every command cache as the case grows.
                return {k:result[k] for k in ('id','version','kind')}
            return self.store.command(key,['performance/1',identity['tenant_id'],identity['username'],payload],receipt,guard=scoped)
        return protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))

    def change_cycle(self,row,action,body,identity,db):
        if not self.cycle_action_allowed(row,action):raise Conflict('当前周期不能这样办理，请刷新后核对。')
        d=deepcopy(row['data'])
        if action=='edit':
            value=self.parse(Cycle,body.fields)
            if value['code']!=d['fields']['code']:raise Conflict('原周期编号保留，请另建其他周期。')
            d['fields']=value;d['status']='draft';d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
        else:fields(body.fields,())
        if action=='submit':d.update(status='pending',submitted_by=self.actor(identity))
        elif action=='approve':d.update(status='active',approved_version=row['version']+1,approved_by=self.actor(identity))
        elif action in {'withdraw','return'}:d['status']='draft' if action=='withdraw' else 'returned'
        elif action=='cancel':d['status']='cancelled'
        elif action=='close':
            if db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.cycle_id')=? AND json_extract(data,'$.status') NOT IN ('closed','cancelled') LIMIT 1",(CASE,row['id'])).fetchone():raise Conflict('还有未结束或未核准取消的受评事项，请先处理。')
            d['status']='closed'
        elif action=='request_reopen':d.update(status='reopen_pending',reopen_by=self.actor(identity))
        elif action in {'approve_reopen','reject_reopen'}:d['status']='active' if action=='approve_reopen' else 'closed'
        return d

    def change_case(self,row,action,body,identity,db):
        if not self.case_action_allowed(row,action):raise Conflict('当前绩效事项不能这样办理，请刷新后核对。')
        d=deepcopy(row['data']);cycle=self.get(d['cycle_id'],CYCLE,identity,db);f=cycle['data']['fields']
        def current():return {**row,'data':d}
        if action=='reassign':
            value=self.parse(Assignment,body.fields)
            if value['employee_id']!=d['employee_id'] or value['cycle_id']!=d['cycle_id']:raise Conflict('原员工和周期保留，请另建其他受评事项。')
            if value['final_actor'] in set(d['fact_editors'])|{identity['username']}:raise Conflict('请将最终核准人调整为未填写本事项事实的其他绩效审批账号。')
            d.update(manager_actor=value['manager_actor'],final_actor=value['final_actor'],assignment=self.assigned(value,identity,db))
            if d['status']=='plan_pending':d['status']='draft'
            if d['status']=='assessment_pending':d['status']='manager_draft'
            # Former manager assessments stay retained but need a new manager's submission.
            if d.get('manager_review') and d['manager_review']['actor']['username']!=d['manager_actor']:d['manager_recheck_required']=True
        elif action=='plan_edit':
            value=self.parse(Plan,body.fields);ids={x['id'] for x in value['goals']};excluded={x['goal_id'] for x in value['exclusions']}
            known={x['id'] for x in d['goals']}|{x['id'] for event in d['history'] for x in event['previous']['goals']}
            if excluded-known:raise Conflict('排除项须来自本事项的原目标，请对照原方案核对。')
            if ({x['id'] for x in d['goals']}|{x['goal_id'] for x in d['goal_exclusions']})-ids-excluded:raise Conflict('移出的原目标请逐项填写排除原因，保留原事实。')
            if any(not f['starts_on']<=x['due_on']<=f['ends_on'] for x in value['goals']):raise Conflict('目标期限须落在本绩效周期内。')
            d.update(goals=value['goals'],goal_exclusions=value['exclusions'])
        elif action in {'plan_submit','plan_approve'}:
            fields(body.fields,());total=sum((rules.number(x['weight']) for x in d['goals']),rules.number(0))
            if bool(d['goals'])!=bool(f['kpi_weight']) or d['goals'] and total!=100:raise Conflict('请按本周期组成填写目标，目标权重合计必须为百分之百。')
            if action=='plan_submit':d.update(status='plan_pending',plan_submitter=self.actor(identity))
            else:d.update(status='tracking',plan={'version':row['version']+1,'at':timestamp(),'actor':self.actor(identity),'goal_sha256':digest(d['goals']),'cycle_approved_version':cycle['data']['approved_version']})
        elif action in {'plan_return','plan_withdraw'}:fields(body.fields,());d['status']='draft'
        elif action in {'checkin','select_progress'}:
            value=self.parse(Progress if action=='checkin' else ProgressSelection,body.fields)
            goal=next((x for x in d['goals'] if x['id']==value['goal_id']),None)
            if not goal:raise Missing('目标不在当前核准方案中，请重新打开原目标。')
            if action=='checkin':
                if not f['starts_on']<=value['occurred_on']<=min(f['ends_on'],self.today().isoformat()):raise Conflict('实际进度日期须在本周期内且不能晚于今天。')
                original=self.original(row,value['original_id'],db,shared=True)
                count=db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.case_id')=?",(CHECKIN,row['id'])).fetchone()[0]
                if count>=2000:raise Conflict('本事项原始进度较多，请先安排完整归档。')
                fact={'tenant_id':identity['tenant_id'],'case_id':row['id'],**value,'goal':deepcopy(goal),'original':original,'actor':self.actor(identity),'at':timestamp(),'reason':body.reason}
                observation=self.insert(CHECKIN,{**fact,'sha256':digest(fact)},db)
                checkin_id=observation['id']
            else:
                observed=self.observation(row,value['checkin_id'],db)
                if observed['goal_id']!=goal['id'] or observed['goal']['unit']!=goal['unit']:raise Conflict('原进度与当前目标或单位不同，不能直接采用，请凭原依据重新登记。')
                checkin_id=observed['id']
            d['progress'][goal['id']]={'checkin_id':checkin_id,'goal_sha256':digest(goal),'actor':self.actor(identity),'at':timestamp(),'reason':body.reason};d['status']='tracking'
        elif action in {'self_review','record_self','manager_edit'}:
            value=self.parse(RecordedSelf if action=='record_self' else Assessment,body.fields);base=self.base(current(),identity,db)
            if base['problems']:raise Conflict('；'.join(base['problems']))
            if action=='record_self':self.original(row,value['signed_original_id'],db,shared=True)
            score=self.assessment_input(row,value,base,db,shared=action!='manager_edit')
            if action=='manager_edit':
                if f['include_self_review'] and (not d['self_review'] or d['self_review']['source_sha256']!=base['sha256']):raise Conflict('请先完成本轮实际进度及相同依据的自评核对。')
                d.update(manager_review={'input':value,'source_sha256':base['sha256'],'actor':self.actor(identity),'at':timestamp(),'score':score},status='manager_draft',manager_recheck_required=False)
            else:d.update(self_review={'input':{k:v for k,v in value.items() if k!='signed_original_id'},'signed_original_id':value.get('signed_original_id'),
                'source_sha256':base['sha256'],'actor':self.actor(identity),'mode':'employee' if action=='self_review' else 'recorded_from_signed_proof','at':timestamp(),'score':score},status='self_submitted')
        elif action in {'manager_submit','publish','calibrate','clear_calibration'}:
            if action in {'manager_submit','publish'}:fields(body.fields,())
            if action=='clear_calibration':fields(body.fields,());d['calibration']=None;d['status']='manager_draft'
            else:
                check=self.evaluate(current(),identity,db)
                if action!='calibrate' and check['problems']:raise Conflict('；'.join(check['problems']))
                if d.get('manager_recheck_required'):raise Conflict('主管责任人已有变化，请由当前主管重新填写并提交评价。')
                if action=='calibrate':
                    value=self.parse(Calibration,body.fields)
                    if not check['evaluation_sha256'] or not check['score'] or check['score']['overall'] is None:raise Conflict('请先完成主管评价及实际进度，再提出等级校准。')
                    if value['grade'] not in {x['grade'] for x in f['bands']}:raise Conflict('请选择本周期核准量表内的等级。')
                    self.original(row,value['original_id'],db)
                    d.update(calibration={**value,'evaluation_sha256':check['evaluation_sha256'],'actor':self.actor(identity),'at':timestamp()},status='manager_draft')
                elif action=='manager_submit':
                    if d['manager_review']['actor']['username']!=identity['username']:raise Conflict('请由当前主管重新填写本轮评价后提交。')
                    d.update(status='assessment_pending',submitted_evaluation_sha256=check['evaluation_sha256'])
                else:
                    if d['submitted_evaluation_sha256']!=check['evaluation_sha256']:raise Conflict('提交后评价依据已有变化，请退回当前主管重核。')
                    d['published']={'version':row['version']+1,'round':d['round'],'at':timestamp(),'actor':self.actor(identity),
                        'manager_actor':deepcopy(d['manager_review']['actor']),'manager_input':deepcopy(d['manager_review']['input']),
                        'calibration':deepcopy(d['calibration']),'score':check['score'],'final_grade':check['final_grade'],
                        'source_sha256':check['sha256'],'evaluation_sha256':check['evaluation_sha256'],'basis':check['basis'],'reason':body.reason}
                    d['published']['sha256']=digest(d['published'])
                    d['status']='published'
        elif action in {'manager_return','manager_withdraw'}:fields(body.fields,());d['status']='manager_draft'
        elif action in {'acknowledge','record_ack','dispute'}:
            value=self.parse(RecordedAcknowledgement if action=='record_ack' else Acknowledgement,body.fields)
            if action=='record_ack':self.original(row,value['signed_original_id'],db,shared=True)
            if action!='dispute' and not self.published_ready(row,identity,db)['published_ready']:raise Conflict('原发布结果或依据待重核，请先申请更正。')
            d['acknowledgement']={**value,'published_version':d['published']['version'],'actor':self.actor(identity),'mode':action,'at':timestamp()}
            d['status']='disputed' if action=='dispute' else 'acknowledged'
        elif action=='close':
            fields(body.fields,())
            if not self.published_ready(row,identity,db)['published_ready'] or d['acknowledgement']['published_version']!=d['published']['version']:raise Conflict('请先处理本轮知悉、异议和依据重核。')
            d['status']='closed'
        elif action in {'request_revision','request_cancel'}:
            fields(body.fields,());d['pending_from']=d['status'];d['pending_requester']=self.actor(identity)
            d['status']='revision_pending' if action=='request_revision' else 'cancel_pending'
        elif action in {'approve_revision','reject_revision','approve_cancel','reject_cancel'}:
            fields(body.fields,())
            if identity['username']==d['pending_requester']['username']:raise Conflict('本次更正或取消申请请交由其他最终核准人。')
            if action=='approve_revision':
                d.update(status='draft',round=d['round']+1,plan=None,progress={},self_review=None,manager_review=None,calibration=None,acknowledgement=None,manager_recheck_required=False)
            elif action=='approve_cancel':d['status']='cancelled'
            else:d['status']=d['pending_from']
        elif action=='cancel':fields(body.fields,());d['status']='cancelled'
        else:raise Conflict('请选择有效的绩效办理动作。')
        if action not in FINAL_ACTIONS|{'acknowledge','dispute','record_ack'}:d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
        return d

    def upload(self,object_id,body,raw,visible,request,identity):
        meta=validate_file(body.filename,raw);key='office-performance-file:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            row=self.get(object_id,CASE,identity,db);self.case_authority(row,identity,db,'upload')
            if row['version']!=body.version or not self.case_action_allowed(row,'upload'):raise Conflict('原绩效事项已变化，请刷新或申请更正后补充依据。')
            if self.get(row['data']['cycle_id'],CYCLE,identity,db)['data']['status']!='active':raise Conflict('原周期已关闭，请先处理原周期。')
            originals=db.execute("SELECT json_extract(data,'$.size') AS size FROM records WHERE kind=? AND json_extract(data,'$.owner_id')=?",(self.files.kind,object_id)).fetchall()
            if len(originals)>=160 or sum(x['size'] for x in originals)+len(raw)>MAX_CASE_BYTES:raise Conflict('本事项依据已达容量上限，请先安排完整归档。')
            shared=True if self.own(row['data']['employee_id'],identity,db) else visible
            original=self.insert(self.files.kind,{**meta,'owner_id':object_id,'content_base64':base64.b64encode(raw).decode('ascii'),'employee_visible':shared,'actor':identity['username'],'at':timestamp(),'reason':body.reason},db)
            d=deepcopy(row['data']);d['originals'].append(original['id']);d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            return self.save(row,d,identity,'original.uploaded',body.reason,db)
        result=self.command(request,identity,key,[body.model_dump(mode='json'),meta,visible],operation,CASE,object_id,'upload')
        return {k:result[k] for k in ('id','version','kind')}
