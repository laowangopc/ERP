"""Daily attendance in the existing office, employee authority and people store."""
from copy import deepcopy
from datetime import date,datetime,timedelta,timezone
from typing import Literal
from urllib.parse import quote,unquote
from uuid import UUID,uuid4
import base64
from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from core import people_authority as access
from core.attendance_models import Day,Clock,Manual,Proposal,ISSUE_LABELS
from core.attendance_rules import instant,iso,zone
from core.attendance_sources import AttendanceSources,DAY,PUNCH,digest
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core.record_evidence import EvidenceUpload,RecordEvidence
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import validate_file,MAX_FILE_BYTES,MAX_CASE_BYTES
from core.write_authority import protected_write

STATES={'draft':'待核对','pending':'待独立审批','returned':'已退回','approved':'已核准'}
DEFAULT={'selected_ids':[],'exclusions':[],'break_mode':'recorded_only','leave_links':[],
    'extra_time_ids':[],'disposition':'normal','absence_original_id':None,'shortfall_reason':''}


class OfficeAttendance(AttendanceSources):
    def __init__(self,people,roster):
        self.p,self.roster,self.store,self.office,self.auth=people,roster,people.store,people.office,people.auth
        self.lock,self.functions=self.office.lock,people.functions
        self.office.attendance=self
        # Shared source provider for the existing native payroll preparation;
        # internal callers receive minimum facts, never original file bytes.
        self.p.people.office_attendance=self
        self.files=RecordEvidence(self.store,DAY,self.lock)
        router=self.router=APIRouter(prefix='/api/erp/office/people/attendance',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('')
        def listing(request:Request,starts_on:date,ends_on:date,employee_id:UUID|None=None,status:str='',q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.listing(identity,db,starts_on,ends_on,str(employee_id) if employee_id else None,status,q)
            self.read_guard(request,identity,[x['employee_id'] for x in result['items']],result['staff'])
            return result

        @router.post('')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,None,'create',body)

        # Reports precede the UUID detail route so /reports is never parsed as a day.
        from core.erp_office_attendance_reports import AttendanceReports
        self.reports=AttendanceReports(self)

        @router.get('/{object_id}')
        def detail(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.present(self.get(str(object_id),identity,db),identity,db)
            self.read_guard(request,identity,[result['record']['data']['employee_id']],result['staff'])
            return result

        @router.post('/{object_id}/actions/{action}')
        def action(object_id:UUID,action:Literal['clock','manual','edit','submit','withdraw','approve','return','reopen'],body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,str(object_id),action,body)

        @router.get('/{object_id}/time-sources')
        def time_sources(object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),identity,db);self.authority(row,identity,db,'read');d=row['data']
                found=db.execute("SELECT id,json_extract(data,'$.category') AS category FROM records WHERE kind='time_request' AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?) AND json_extract(data,'$.employee_id')=? AND json_extract(data,'$.status')='recorded' AND json_extract(data,'$.starts_on')<=? AND json_extract(data,'$.ends_on')>=? ORDER BY id LIMIT 201",(identity['tenant_id'],d['employee_id'],d['work_date'],d['work_date'])).fetchall()
                if len(found)>200:raise Conflict('本日已登记实际事项较多，请先核对重复申请或完整归档。')
                result=[];blocked=[]
                for source in found:
                    try:result.append(self.time_basis(row,source['id'],identity,db,{source['category']}))
                    except (Conflict,Missing) as error:blocked.append({'time_request_id':source['id'],'reason':str(error)})
            self.read_guard(request,identity,[d['employee_id']])
            return {'items':result,'blocked':blocked}

        @router.post('/{object_id}/originals')
        async def upload(object_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),identity=Depends(auth.write)):
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请从本考勤日的依据入口上传。')
            try:body=EvidenceUpload(key=x_command_key,version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对文件名、原记录版本和上传说明。') from None
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>MAX_FILE_BYTES:raise HTTPException(413,'请上传不超过八兆的考勤依据。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload,str(object_id),body,bytes(raw),request,identity)

        @router.get('/{object_id}/originals/{original_id}')
        def original(object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),identity,db);self.authority(row,identity,db,'read')
                meta,raw=self.files.read(row['id'],str(original_id),db)
            self.read_guard(request,identity,[row['data']['employee_id']])
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':meta['sha256'],
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

    @staticmethod
    def now():return datetime.now(timezone.utc)
    def today(self,row):return self.now().astimezone(zone(row['data']['timezone'])).date()
    def staff(self,identity):return self.roster.staff(identity)
    def audience(self,identity,ids,db,staff=None):return self.roster.audience(identity,ids,db,staff=staff)
    def actor(self,identity):return self.roster.actor(identity)

    def get(self,object_id,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=DAY or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前公司的考勤日记录。')
        return self.store.get(object_id,db)

    def own(self,employee_id,identity,db):
        linked=access.mine(db,identity)
        return 'BUSINESS_USER' in identity['roles'] and linked and linked['data']['employee_id']==employee_id

    def authority(self,row,identity,db,action):
        d=row['data'];self.audience(identity,[d['employee_id']],db)
        if action=='read':return
        if action in {'approve','return'}:
            self.functions.require(identity,'people','reviewer',db)
            participants=access.subject_actors(db,d['employee_id'])|set(d['fact_editors'])|{d['created_by']['username'],(d.get('submitted_by') or {}).get('username')}
            # All contributors, including excluded evidence, are independent of review.
            for object_id in d['proposal']['selected_ids']+[x['punch_id'] for x in d['proposal']['exclusions']]:
                pulse=db.execute("SELECT json_extract(data,'$.actor') AS actor,json_extract(data,'$.original_id') AS original_id,json_extract(data,'$.capture_day_id') AS capture_day_id FROM records WHERE id=? AND kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=?",(object_id,PUNCH,identity['tenant_id'],d['employee_id'])).fetchone()
                if not pulse:raise Missing('所选原始打卡的员工或公司归属待核对。')
                participants.add(pulse['actor'])
                if pulse['original_id']:participants.add(self.original_actor(pulse['capture_day_id'],pulse['original_id'],d['employee_id'],identity,db))
            for object_id in d.get('originals',[]):participants.add(self.original_actor(row['id'],object_id,d['employee_id'],identity,db))
            if identity['username'] in participants:raise Conflict('本人考勤或本人准备、补录、提交的事实，请交由其他人事审批人。')
        elif action=='manual':self.functions.require(identity,'people','operator',db)
        elif action=='clock':
            if not self.own(d['employee_id'],identity,db):raise Missing('只能以本人已关联员工账号登记当前打卡。')
        elif not self.own(d['employee_id'],identity,db):self.functions.require(identity,'people','operator',db)

    def original_actor(self,owner_id,object_id,employee_id,identity,db):
        owner=self.get(owner_id,identity,db)
        if owner['data']['employee_id']!=employee_id:raise Missing('原件所属员工不一致，请保留记录并核对原归属。')
        meta=db.execute("SELECT json_extract(data,'$.actor') AS actor FROM records WHERE id=? AND kind=? AND json_extract(data,'$.owner_id')=?",(object_id,self.files.kind,owner_id)).fetchone()
        if not meta:raise Missing('原件归属待核对，请保留记录并联系经办人。')
        # A damaged unused original must not prevent an independent return.
        # Selected proof bytes are separately verified by preview before approval.
        return meta['actor']

    def read_guard(self,request,identity,ids,staff=None):
        self.p.read_guard(request,identity)
        with self.store.readonly() as db:self.audience(identity,ids,db,staff=staff)

    @staticmethod
    def parse(model,value):
        try:return model.model_validate(value).model_dump(mode='json')
        except (ValidationError,ValueError,TypeError):raise Conflict('请核对考勤时间、关联依据、每日份额和排除说明。') from None

    def insert(self,kind,data,db,unique=None):
        object_id=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id,kind,1,encoded(data),unique))
        self.store.event(db,object_id,'created',1);return self.store.get(object_id,db)

    def save(self,row,data,identity,action,reason,db):
        history=deepcopy(row['data']['history'])
        if len(history)>=1000:raise Conflict('本日处理历史较多，请先安排完整归档核对。')
        history.append({'action':action,'actor':self.actor(identity),'at':timestamp(),'reason':reason,'previous_version':row['version'],
            'previous':{k:deepcopy(v) for k,v in row['data'].items() if k!='history'}})
        changed=db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(row['version']+1,encoded({**data,'history':history}),row['id'],row['version'])).rowcount
        if changed!=1:raise Conflict('考勤日记录刚被更新，请重新打开后核对。')
        self.store.event(db,row['id'],'attendance.'+action,row['version']+1)
        return self.store.get(row['id'],db)

    def assessment(self,row,identity,db):
        try:
            preview=self.preview(row,identity,db);approved=row['data'].get('approved')
            self.reservation(row,identity,db,preview)
            reviewer=(approved or {}).get('actor',{}).get('username')
            independent=not reviewer or reviewer not in access.subject_actors(db,row['data']['employee_id'])
            stale=bool(approved and (preview['basis_sha256']!=approved['basis_sha256'] or not independent))
            return {**preview,'needs_recheck':not approved or row['data']['status']!='approved' or stale,
                'stale_approved':stale,'source_error':None}
        except (Conflict,Missing) as error:
            return {'basis':None,'metrics':None,'usable':False,'needs_recheck':True,'stale_approved':bool(row['data'].get('approved')),'source_error':str(error)}

    def listing(self,identity,db,starts,ends,employee_id=None,status='',q=''):
        if not 0<=(ends-starts).days<=92:raise Conflict('请查询不超过 93 天的连续考勤日期。')
        self.p.basic(identity);staff=self.staff(identity)
        if status and status not in STATES:raise Conflict('请选择有效的考勤状态。')
        if employee_id:self.audience(identity,[employee_id],db)
        if not staff:
            own=access.mine(db,identity);employee_id=own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else ''
        where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.work_date') BETWEEN ? AND ?"
        args=[DAY,identity['tenant_id'],starts.isoformat(),ends.isoformat()]
        if employee_id is not None:where+=" AND json_extract(data,'$.employee_id')=?";args.append(employee_id)
        if status:where+=" AND json_extract(data,'$.status')=?";args.append(status)
        where+=" AND json_extract(data,'$.employee_id') IN (SELECT id FROM records WHERE kind='employee' AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0)";args.append(q.strip())
        rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE '+where+' ORDER BY json_extract(data,\'$.work_date\') DESC,id LIMIT 501',args)]
        if len(rows)>500:raise Conflict('考勤日较多，请缩小人员或日期范围。')
        items=[]
        for row in rows:
            self.authority(row,identity,db,'read');a=self.assessment(row,identity,db);d=row['data']
            person=access.public_employee(access.employee(self.store,d['employee_id'],identity['tenant_id'],db))
            items.append({'id':row['id'],'version':row['version'],'employee_id':d['employee_id'],'employee':person,'work_date':d['work_date'],
                'status':d['status'],'metrics':a['metrics'],'needs_recheck':a['needs_recheck'],'usable':a['usable'] and not a['needs_recheck'],
                'source_error':a['source_error'],'approved_version':(d.get('approved') or {}).get('version')})
        return {'items':items,'staff':staff,'starts_on':starts.isoformat(),'ends_on':ends.isoformat()}

    def present(self,row,identity,db):
        self.authority(row,identity,db,'read');d=deepcopy(row['data']);staff=self.staff(identity);actions=[]
        for action in ['clock','manual','edit','submit','withdraw','approve','return','reopen','upload']:
            state=d['status']
            allowed=(action in {'clock','upload'} or action in {'manual','edit','submit'} and state in {'draft','returned'} or
                action in {'withdraw','approve','return'} and state=='pending' or action=='reopen' and state=='approved')
            if not allowed:continue
            try:self.authority(row,identity,db,action);actions.append(action)
            except (Conflict,Missing):pass
        assessment=self.assessment(row,identity,db)
        candidate=self.candidates(row,identity,db);originals=self.files.metadata(row,db)
        if not staff:
            d['history']=[{**{k:deepcopy(x[k]) for k in ('action','at','previous_version')},
                'previous':{'status':x['previous']['status'],
                    'proposal':{k:deepcopy(x['previous']['proposal'][k]) for k in ('selected_ids','exclusions','break_mode','disposition')},
                    'approved':{k:deepcopy(x['previous']['approved'][k]) for k in ('version','at','metrics')} if x['previous'].get('approved') else None}} for x in d['history']]
            d.pop('fact_editors',None);d.pop('created_by',None);d.pop('submitted_by',None)
            d.pop('reason',None);d.pop('capture_receipts',None)
            for basis in [assessment.get('basis'),(d.get('approved') or {}).get('basis')]:
                if basis:
                    for pulse in basis['punches']+[x['punch'] for x in basis['exclusions']]:pulse.pop('reason',None)
            if d.get('approved'):d['approved'].pop('reason',None)
            for pulse in candidate:pulse.pop('reason',None)
            for meta in originals:meta.pop('reason',None)
        return {'record':{**row,'data':d},'staff':staff,'actions':actions,'assessment':assessment,
            'punches':candidate,'originals':originals,'employee':access.public_employee(access.employee(self.store,d['employee_id'],identity['tenant_id'],db))}

    def execute(self,request,identity,object_id,action,body):
        self.p.basic(identity)
        value=self.parse(Day,body.fields) if action=='create' else None
        key='office-attendance:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            if action=='create':
                if body.version!=0:raise Conflict('新考勤日请从新建入口登记。')
                self.audience(identity,[value['employee_id']],db)
                if not self.own(value['employee_id'],identity,db):self.functions.require(identity,'people','operator',db)
                if date.fromisoformat(value['work_date'])>self.now().astimezone(zone(value['timezone'])).date():raise Conflict('不能提前登记未来工作日的实际考勤。')
                unique='attendance-day:'+digest([identity['tenant_id'],value['employee_id'],value['work_date']])
                if db.execute('SELECT 1 FROM records WHERE dedupe=?',(unique,)).fetchone():raise Conflict('本员工本日已有记录，请打开原日记录核对，不能重复建日。')
                return self.insert(DAY,{'tenant_id':identity['tenant_id'],**value,'status':'draft','proposal':deepcopy(DEFAULT),'approved':None,
                    'created_by':self.actor(identity),'created_at':timestamp(),'fact_editors':[identity['username']],'reason':body.reason,'originals':[],'history':[]},db,unique)
            row=self.get(object_id,identity,db);self.authority(row,identity,db,action);d=deepcopy(row['data'])
            if action!='clock' and row['version']!=body.version:raise Conflict('考勤日已有新记录，请刷新后核对再办理。')
            state=d['status']
            if action in {'clock','manual'}:return self.capture(row,d,identity,action,body,db)
            if action=='edit':
                if state not in {'draft','returned'}:raise Conflict('请先撤回、退回或创建更正，再修改本日核对。')
                d.update(proposal=self.parse(Proposal,body.fields),status='draft')
                # Resolve typed references now; issues remain visible until submission.
                self.preview({**row,'data':d},identity,db)
                d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            else:fields(body.fields,())
            if action in {'submit','approve'}:
                if state not in ({'draft','returned'} if action=='submit' else {'pending'}):raise Conflict('当前考勤日不能提交或核准。')
                preview=self.preview({**row,'data':d},identity,db)
                if preview['metrics']['issues']:raise Conflict('仍有待核对事项：'+'、'.join(ISSUE_LABELS.get(x,'原始事实待核对') for x in preview['metrics']['issues']))
                self.reservation({**row,'data':d},identity,db,preview)
                if action=='submit':d.update(status='pending',submitted_by=self.actor(identity),submitted_basis_sha256=preview['basis_sha256'])
                else:
                    if d['submitted_basis_sha256']!=preview['basis_sha256']:raise Conflict('提交后排班、原始记录或关联依据已变化，请退回重新核对。')
                    d['approved']={'version':row['version']+1,'at':timestamp(),'actor':self.actor(identity),'reason':body.reason,
                        'proposal':deepcopy(d['proposal']),'basis':preview['basis'],'basis_sha256':preview['basis_sha256'],'metrics':preview['metrics'],'usable':preview['usable']}
                    d['status']='approved'
            elif action in {'withdraw','return'}:
                if state!='pending':raise Conflict('当前考勤日没有待审批核对。')
                d['status']='draft' if action=='withdraw' else 'returned'
            elif action=='reopen':
                if state!='approved':raise Conflict('请从已核准考勤日创建更正。')
                d['status']='draft';d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            elif action!='edit':raise Conflict('请选择有效的考勤办理动作。')
            return self.save(row,d,identity,action,body.reason,db)
        result=self.command(request,identity,key,[action,object_id,body.model_dump(mode='json')],operation,object_id,action,value)
        return {k:result[k] for k in ('id','version','kind')}

    def command(self,request,identity,key,payload,operation,object_id,action,value=None):
        def perform(guard):
            def scoped():
                current=guard();self.p.basic(identity)
                with self.store.readonly() as db:
                    if object_id:self.authority(self.get(object_id,identity,db),identity,db,action)
                    elif value:
                        self.audience(identity,[value['employee_id']],db)
                        if not self.own(value['employee_id'],identity,db):self.functions.require(identity,'people','operator',db)
                    old=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if old:self.authority(self.get(old['id'],identity,db),identity,db,'read')
                return current
            return self.store.command(key,['attendance/1',identity['tenant_id'],identity['username'],payload],operation,guard=scoped)
        return protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))

    def capture(self,row,d,identity,action,body,db):
        if action=='manual' and d['status'] not in {'draft','returned'}:raise Conflict('补录前请先撤回、退回或创建更正。')
        value=self.parse(Clock if action=='clock' else Manual,body.fields)
        at=self.now() if action=='clock' else instant(value['occurred_at'])
        if at>self.now():raise Conflict('不能补录未来打卡。')
        if action=='clock' and (self.today(row)-date.fromisoformat(d['work_date'])).days not in {0,1}:raise Conflict('当前打卡请归入今天或昨天的跨夜工作日。')
        self.pulse_window(row,at)
        original=value.get('original_id')
        if original:self.files.read(row['id'],original,db)
        unique='attendance-punch:'+digest([identity['tenant_id'],d['employee_id'],value['type'],iso(at)])
        prior=db.execute('SELECT id FROM records WHERE kind=? AND dedupe=?',(PUNCH,unique)).fetchone()
        if not prior:
            count=db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.capture_day_id')=?",(PUNCH,row['id'])).fetchone()[0]
            if count>=256:raise Conflict('本日原始打卡较多，请先安排完整核对归档。')
            fact={'tenant_id':identity['tenant_id'],'employee_id':d['employee_id'],'capture_day_id':row['id'],'type':value['type'],'occurred_at':iso(at),
                'submitted_occurred_at':value.get('occurred_at'),'declared_work_date':d['work_date'],'day_timezone':d['timezone'],
                'source':'account_clock' if action=='clock' else 'evidence_manual','source_ref':value.get('source_ref'),
                'original_id':original,'actor':identity['username'],'at':timestamp(),'reason':body.reason}
            pulse=self.insert(PUNCH,{**fact,'sha256':digest(fact)},db,unique)
            if len(d['proposal']['selected_ids'])>=256:raise Conflict('本日已选原始记录达到上限，请先核对排除。')
            d['proposal']['selected_ids'].append(pulse['id'])
        if not prior or d['status'] in {'pending','approved'}:d['status']='draft'
        if len(d.get('capture_receipts',[]))>=1000:raise Conflict('本日打卡提交回执较多，请先安排完整归档。')
        d.setdefault('capture_receipts',[]).append({'type':value['type'],'occurred_at':iso(at),'source_ref':value.get('source_ref'),
            'submitted_occurred_at':value.get('occurred_at'),
            'original_id':original,'duplicate_of':prior['id'] if prior else None,'actor':self.actor(identity),'at':timestamp(),'reason':body.reason})
        d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
        reason=body.reason+('；重复原始记录已保留，未再次计入：'+prior['id'] if prior else '')
        return self.save(row,d,identity,action,reason,db)

    def upload(self,object_id,body,raw,request,identity):
        meta=validate_file(body.filename,raw)
        key='office-attendance-file:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            row=self.get(object_id,identity,db);self.authority(row,identity,db,'upload')
            if row['version']!=body.version:raise Conflict('考勤日已有新记录，请刷新后上传。')
            if row['data']['status'] not in {'draft','returned'}:raise Conflict('请先创建更正或撤回后补充核对依据。')
            originals=self.files.metadata(row,db)
            if any(x.get('error') for x in originals):raise Conflict('旧依据完整性待核对，请先保留原件并安排修复。')
            if len(originals)>=160 or sum(x['size'] for x in originals)+len(raw)>MAX_CASE_BYTES:raise Conflict('本日依据容量已达上限，请先安排完整归档。')
            original=self.insert(self.files.kind,{**meta,'owner_id':object_id,'content_base64':base64.b64encode(raw).decode('ascii'),
                'actor':identity['username'],'at':timestamp(),'reason':body.reason},db)
            d=deepcopy(row['data']);d['originals'].append(original['id']);d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            return self.save(row,d,identity,'original.uploaded',body.reason,db)
        result=self.command(request,identity,key,[body.model_dump(mode='json'),meta],operation,object_id,'upload')
        return {k:result[k] for k in ('id','version','kind')}

    def payroll_sources(self,tenant,employees,period,cutoff_on,db):
        people={x['id']:x for x in employees}
        if not people:return []
        args=[DAY,tenant,period+'-01',cutoff_on,*sorted(people)]
        rows=db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.work_date') BETWEEN ? AND ? AND json_extract(data,'$.employee_id') IN ("+','.join('?' for _ in people)+') ORDER BY id LIMIT 6201',args).fetchall()
        if len(rows)>6200:raise Conflict('本月日考勤超过单批核对容量，请先安排来源拆分。')
        result=[]
        for raw in rows:
            row=Store.row(raw);d=row['data'];check=self.assessment(row,{'tenant_id':tenant},db)
            actual_after_cutoff=bool(check.get('basis') and any(x['actual_occurred_on']>cutoff_on for x in check['basis']['leave_links']+check['basis']['extra_time']))
            result.append({'attendance_id':row['id'],'version':row['version'],'employee_id':d['employee_id'],
                'code':people[d['employee_id']]['data']['code']+'@'+d['work_date'],'work_date':d['work_date'],'timezone':d['timezone'],
                'status':d['status'],'approved_version':(d.get('approved') or {}).get('version'),'basis_sha256':check.get('basis_sha256'),
                'needs_recheck':check['needs_recheck'],'usable':check['usable'] and not check['needs_recheck'] and not actual_after_cutoff,
                'metrics':{k:deepcopy(check['metrics'][k]) for k in ('status','worked_minutes','late_minutes','early_leave_minutes','short_seconds','candidate_overtime_seconds','leave_days','issues')} if check['metrics'] else None,
                'source_error':check['source_error'] or ('关联事项的实际结果晚于本批截止日期' if actual_after_cutoff else None),'payroll_entitlement_calculated':False})
        return result
