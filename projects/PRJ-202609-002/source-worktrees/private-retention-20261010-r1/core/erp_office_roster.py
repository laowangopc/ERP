"""Current-account shifts, weekly schedules and retained roster approvals."""
from copy import deepcopy
from datetime import date,datetime,time,timedelta,timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID,uuid4

from fastapi import APIRouter,Depends,Query,Request
from pydantic import Field,ValidationError,model_validator
from core.contracts import Input
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core import people_authority as access
from core.roster_rules import DateRange,find_overlap,resolve_day
from core.roster_sources import check_plan_basis
from core.store import Conflict,Missing,Store,encoded
from core.write_authority import protected_write
from core.erp_office_roster_reports import RosterReports

PREFIX='erp_people_roster_'
DefinitionKind=Literal['shift','schedule']
PlanKind=Literal['assignment','override']
ACTIVE={'approved','cancellation_pending'}
RESERVED=ACTIVE|{'pending'}
STATES={'draft':'待完善','pending':'待审批','approved':'已核准','returned':'已退回','cancelled':'已取消','superseded':'已由新计划替代','cancellation_pending':'取消待审批'}


class Named(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    name:str=Field(min_length=2,max_length=100)


class Shift(Named):
    starts_at:str=Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')
    ends_at:str=Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')
    crosses_midnight:bool
    break_minutes:int=Field(ge=0,le=720,strict=True)
    standard_minutes:int=Field(ge=1,le=1440,strict=True)
    grace_in_minutes:int=Field(ge=0,le=180,strict=True)
    grace_out_minutes:int=Field(ge=0,le=180,strict=True)
    is_flexible:bool
    timezone:Literal['UTC+08:00','UTC']

    @model_validator(mode='after')
    def duration(self):
        def minutes(value):h,m=map(int,value.split(':'));return h*60+m
        span=minutes(self.ends_at)-minutes(self.starts_at)+(1440 if self.crosses_midnight else 0)
        if not 0<span<=1440 or self.break_minutes>=span or self.standard_minutes>span-self.break_minutes:
            raise ValueError('请核对跨夜、休息和标准工作分钟。')
        return self


class Schedule(Named):
    working_days:list[int]=Field(max_length=7)
    shift_id:UUID|None=None
    shift_version:int|None=Field(default=None,ge=1,strict=True)

    @model_validator(mode='after')
    def week(self):
        if (any(type(x) is not int or not 1<=x<=7 for x in self.working_days) or
            len(set(self.working_days))!=len(self.working_days) or
            (self.shift_id is None)!=(self.shift_version is None) or self.working_days and not self.shift_id):
            raise ValueError('请核对每周工作日及默认班次。')
        return self


class EmployeePlan(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    employee_id:UUID
    employee_version:int=Field(ge=1,strict=True)
    reference:str=Field(min_length=2,max_length=200)


class Assignment(EmployeePlan):
    starts_on:date
    ends_on:date
    schedule_id:UUID
    schedule_version:int=Field(ge=1,strict=True)

    @model_validator(mode='after')
    def period(self):
        if not 0<=(self.ends_on-self.starts_on).days<=365 or self.starts_on.year<1900 or self.ends_on.year>2199:raise ValueError('排班日期范围不正确。')
        return self


class Override(EmployeePlan):
    work_date:date
    is_day_off:bool
    holiday:bool
    shift_id:UUID|None=None
    shift_version:int|None=Field(default=None,ge=1,strict=True)

    @model_validator(mode='after')
    def shift(self):
        if not 1900<=self.work_date.year<=2199:raise ValueError('工作日超出支持的日期范围。')
        if ((self.shift_id is None)!=(self.shift_version is None) or
                self.is_day_off and self.shift_id is not None or not self.is_day_off and self.shift_id is None):
            raise ValueError('休息日不选班次；工作日请选择班次。')
        return self


MODELS={'shift':Shift,'schedule':Schedule,'assignment':Assignment,'override':Override}


def interval(day,shift):
    f=shift['data']['fields'];zone=timezone(timedelta(hours=8 if f['timezone']=='UTC+08:00' else 0))
    start=datetime.combine(day,time.fromisoformat(f['starts_at']),zone)
    end=datetime.combine(day+timedelta(days=int(f['crosses_midnight'])),time.fromisoformat(f['ends_at']),zone)
    return start,end


class OfficeRoster:
    def __init__(self,people):
        self.p,self.office,self.auth,self.store,self.functions=people,people.office,people.auth,people.store,people.functions
        self.lock=self.office.lock
        self.office.roster=self
        router=self.router=APIRouter(prefix='/api/erp/office/people/roster',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/employees')
        def employees(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.employees(identity,db,q)
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:self.audience(identity,[r['id'] for r in result],db)
            return {'items':result}

        @router.get('/definitions/{kind}')
        def definitions(kind:DefinitionKind,request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.staff_required(identity)
            with self.store.readonly() as db:
                rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND instr(lower(json_extract(data,'$.fields.code')||' '||json_extract(data,'$.fields.name')),lower(?))>0 ORDER BY rowid DESC LIMIT 501",(PREFIX+kind,identity['tenant_id'],q.strip()))]
                if len(rows)>500:raise Conflict('班次或周排班较多，请缩小查询范围。')
            self.p.read_guard(request,identity);self.staff_required(identity)
            return {'items':rows}

        @router.get('/definitions/{kind}/{record_id}')
        def definition(kind:DefinitionKind,record_id:UUID,request:Request,identity=Depends(auth.read)):
            self.staff_required(identity)
            with self.store.readonly() as db:row=self.get(str(record_id),kind,identity,db)
            self.p.read_guard(request,identity);self.staff_required(identity)
            return {'record':row,'operator':self.functions.allows(identity,'people','operator')}

        @router.post('/definitions/{kind}')
        def create_definition(kind:DefinitionKind,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,'definition.create',kind,None,body)

        @router.post('/definitions/{kind}/{record_id}/actions/{action}')
        def definition_action(kind:DefinitionKind,record_id:UUID,action:Literal['edit','activate','deactivate'],body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,'definition.'+action,kind,str(record_id),body)

        @router.get('/plans')
        def plans(request:Request,kind:PlanKind='assignment',employee_id:UUID|None=None,status:str='',q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            with self.store.readonly() as db:
                self.p.basic(identity);staff=self.staff(identity);selected=str(employee_id) if employee_id else None
                if selected:self.audience(identity,[selected],db)
                if not staff:
                    own=access.mine(db,identity)
                    selected=own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else ''
                if status and status not in STATES:raise Conflict('请选择有效的排班办理状态。')
                args=[PREFIX+kind,identity['tenant_id'],q.strip()]
                sql="kind=? AND json_extract(data,'$.tenant_id')=? AND instr(lower(json_extract(data,'$.fields.code')),lower(?))>0"
                if selected is not None:sql+=" AND json_extract(data,'$.fields.employee_id')=?";args.append(selected)
                if status:sql+=" AND json_extract(data,'$.status')=?";args.append(status)
                import json
                rows=[{'id':x['id'],'kind':x['kind'],'version':x['version'],'data':{'tenant_id':identity['tenant_id'],'fields':json.loads(x['fields']),'basis':json.loads(x['basis']),'status':x['status']}}
                    for x in db.execute("SELECT id,kind,version,json_extract(data,'$.fields') AS fields,json_extract(data,'$.basis') AS basis,json_extract(data,'$.status') AS status FROM records WHERE "+sql+' ORDER BY rowid DESC LIMIT 501',args)]
                if len(rows)>500:raise Conflict('排班计划较多，请按人员、编号或状态缩小范围。')
                result=[]
                for row in rows:
                    self.authority(row,identity,db)
                    result.append({'record':row,'staff':staff})
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:
                for item in result:self.audience(identity,[item['record']['data']['fields']['employee_id']],db,staff=item['staff'])
            return {'items':result}

        @router.get('/plans/{kind}/{record_id}')
        def plan(kind:PlanKind,record_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.present(self.get(str(record_id),kind,identity,db),identity,db)
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:self.audience(identity,[result['record']['data']['fields']['employee_id']],db,staff=result['staff'])
            return result

        @router.post('/plans/{kind}')
        def create_plan(kind:PlanKind,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,'plan.create',kind,None,body)

        @router.post('/plans/{kind}/{record_id}/actions/{action}')
        def plan_action(kind:PlanKind,record_id:UUID,action:Literal['edit','submit','withdraw','approve','return','cancel','revise','request_cancel','approve_cancel','reject_cancel'],body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(request,identity,action,kind,str(record_id),body)

        @router.get('/calendar')
        def calendar(request:Request,starts_on:date,ends_on:date,employee_id:UUID|None=None,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.calendar(identity,starts_on,ends_on,db,str(employee_id) if employee_id else None,q)
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:self.audience(identity,[r['employee']['id'] for r in result['employees']],db,staff=result['audience']=='hr')
            return result

        self.reports=RosterReports(self)

    def staff(self,identity):
        self.p.basic(identity)
        return self.functions.allows(identity,'people','operator') or self.functions.allows(identity,'people','reviewer')

    def staff_required(self,identity):
        if not self.staff(identity):raise Missing('请由人事经办或审批人维护公司班次与周排班。')

    def audience(self,identity,ids,db,staff=None):
        current=self.staff(identity)
        if staff is not None and current!=staff:raise Conflict('人事岗位已有变化，请重新打开当前可见的排班。')
        if current:
            for object_id in set(ids):access.employee(self.store,object_id,identity['tenant_id'],db)
            return
        own=access.mine(db,identity)
        if ('BUSINESS_USER' not in identity['roles'] or not own or any(x!=own['data']['employee_id'] for x in ids)):
            raise Missing('未找到本人可查看的排班，请联系管理员核对员工账号关联。')
        access.employee(self.store,own['data']['employee_id'],identity['tenant_id'],db)

    def employees(self,identity,db,q='',employee_id=None):
        self.p.basic(identity)
        sql="kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?))"
        args=[identity['tenant_id'],access.SCOPE,identity['tenant_id']]
        if not self.staff(identity):
            own=access.mine(db,identity);sql+=' AND id=?';args.append(own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else '')
        if employee_id:sql+=' AND id=?';args.append(employee_id)
        sql+=" AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0";args.append(q.strip())
        rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE '+sql+' ORDER BY rowid DESC LIMIT 201',args)]
        if len(rows)>200:raise Conflict('员工较多，请按工号或姓名缩小查询。')
        for row in rows:access.employee(self.store,row['id'],identity['tenant_id'],db)
        return [access.public_employee(row) for row in rows]

    def get(self,object_id,kind,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=PREFIX+kind or meta['tenant']!=identity['tenant_id']:raise Missing('未找到本公司的班次或排班记录。')
        return self.store.get(object_id,db)

    def snapshot(self,row):
        return {'id':row['id'],'version':row['version'],'kind':row['kind'],'data':{k:deepcopy(row['data'][k]) for k in ('tenant_id','fields','shift_snapshot') if k in row['data']}}

    def parsed(self,kind,value):
        try:return MODELS[kind].model_validate(value).model_dump(mode='json')
        except (ValidationError,ValueError,TypeError):raise Conflict('请核对班次、工作日、人员版本、日期和计划依据。') from None

    def check_code(self,identity,kind,value,db,exclude=None):
        if self.store.mode!='production' and not value['code'].startswith('TEST-'):raise Conflict('演示工作区的编号请以 TEST- 开头。')
        rows=db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.code')=?",(PREFIX+kind,identity['tenant_id'],value['code']))
        if any(x['id']!=exclude for x in rows):raise Conflict('编号已使用，请打开原记录或更换编号。')

    def shift(self,object_id,version,identity,db):
        row=self.get(object_id,'shift',identity,db)
        if not row['data']['active'] or row['version']!=version:raise Conflict('班次已调整或停用，请重新选择当前班次。')
        return self.snapshot(row)

    def schedule_basis(self,values,identity,db):
        return self.shift(values['shift_id'],values['shift_version'],identity,db) if values['shift_id'] else None

    def basis(self,kind,values,identity,db):
        employee=access.employee(self.store,values['employee_id'],identity['tenant_id'],db)
        if employee['version']!=values['employee_version']:raise Conflict('员工资料已调整，请刷新后重新核对本次排班。')
        starts,ends=self.period(kind,values)
        begin=date.fromisoformat(employee['data']['start']);end=date.fromisoformat(employee['data']['end']) if employee['data'].get('end') else None
        if starts<begin or end and ends>end:raise Conflict('计划超出已登记任职期间，请核对入职、离职和排班日期。')
        result={'employee':access.public_employee(employee)}
        if kind=='assignment':
            row=self.get(values['schedule_id'],'schedule',identity,db)
            if not row['data']['active'] or row['version']!=values['schedule_version']:raise Conflict('周排班已变化或停用，请重新选择。')
            pinned=row['data'].get('shift_snapshot')
            if pinned:self.shift(pinned['id'],pinned['version'],identity,db)
            result['schedule']=self.snapshot(row)
        else:result['shift']=self.shift(values['shift_id'],values['shift_version'],identity,db) if values['shift_id'] else None
        return result

    @staticmethod
    def period(kind,values):
        return (date.fromisoformat(values['starts_on']),date.fromisoformat(values['ends_on'])) if kind=='assignment' else (date.fromisoformat(values['work_date']),)*2

    def authority(self,row,identity,db,*,review=False):
        self.basis_scope(row)
        employee_id=row['data']['fields']['employee_id']
        self.audience(identity,[employee_id],db)
        if review:
            self.functions.require(identity,'people','reviewer')
            d=row['data'];participants={d['created_by']['username'],*d['fact_editors'],
                (d.get('submitted_by') or {}).get('username'),(d.get('cancel_requested_by') or {}).get('username')}
            participants|=access.subject_actors(db,employee_id)
            if identity['username'] in participants:raise Conflict('不能审批本人排班或本人提交、修改的计划，请交由其他人事审批人。')

    def present(self,row,identity,db):
        self.authority(row,identity,db);d=deepcopy(row['data']);staff=self.staff(identity)
        actions=[]
        if staff:
            operator=self.functions.allows(identity,'people','operator')
            if operator:
                if d['status'] in {'draft','returned'}:actions+=['edit','submit','cancel']
                if d['status']=='pending':actions+=['withdraw']
                if d['status']=='approved':actions+=['revise','request_cancel']
            try:
                self.authority(row,identity,db,review=True)
                if d['status']=='pending':actions+=['approve','return']
                if d['status']=='cancellation_pending':actions+=['approve_cancel','reject_cancel']
            except (Conflict,Missing):pass
        else:
            d={k:d[k] for k in ('fields','basis','status','replaces_id','replaced_by') if k in d}
            d['history']=[{**{k:x[k] for k in ('action','at') if k in x},
                'previous':{k:deepcopy(x['previous'][k]) for k in ('fields','basis','status') if k in x['previous']}} for x in row['data']['history']]
        return {'record':{**row,'data':d},'actions':actions,'staff':staff}

    def insert(self,kind,data,db):
        object_id=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(object_id,PREFIX+kind,1,encoded(data)));self.store.event(db,object_id,'created',1)
        return self.store.get(object_id,db)

    def save(self,row,data,identity,action,reason,db):
        prior={k:deepcopy(v) for k,v in row['data'].items() if k!='history'}
        history=deepcopy(row['data']['history'])
        if len(history)>=1000:raise Conflict('排班修改历史较多，请先核对归档安排。')
        history.append({'action':action,'actor':self.actor(identity),
            'at':timestamp(),'reason':reason,'previous_version':row['version'],'previous':prior})
        changed=db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(row['version']+1,encoded({**data,'history':history}),row['id'],row['version'])).rowcount
        if changed!=1:raise Conflict('排班记录刚被更新，请重新打开后核对。')
        self.store.event(db,row['id'],'roster.'+action,row['version']+1);return self.store.get(row['id'],db)

    @staticmethod
    def actor(identity):return {k:deepcopy(identity[k]) for k in ('tenant_id','username','display_name','roles')}

    def basis_scope(self,row):
        check_plan_basis(row)

    def plans_for(self,identity,employee_id,db,statuses=ACTIVE,starts=None,ends=None):
        args=[identity['tenant_id'],employee_id,*sorted(statuses)]
        sql="SELECT * FROM records WHERE kind IN ('"+PREFIX+"assignment','"+PREFIX+"override') AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_extract(data,'$.status') IN ("+','.join('?' for _ in statuses)+')'
        if starts is not None and ends is not None:
            sql+=" AND ((kind=? AND json_extract(data,'$.fields.starts_on')<=? AND json_extract(data,'$.fields.ends_on')>=?) OR (kind=? AND json_extract(data,'$.fields.work_date') BETWEEN ? AND ?))"
            args.extend((PREFIX+'assignment',ends.isoformat(),starts.isoformat(),PREFIX+'override',starts.isoformat(),ends.isoformat()))
        rows=[Store.row(x) for x in db.execute(sql+' ORDER BY id',args)]
        for row in rows:self.basis_scope(row)
        return rows

    def conflict(self,row,identity,db):
        d=row['data'];kind=row['kind'].removeprefix(PREFIX);start,end=self.period(kind,d['fields'])
        if d.get('replaces_id') and db.execute("SELECT 1 FROM records WHERE kind=? AND id<>? AND json_extract(data,'$.replaces_id')=? AND json_extract(data,'$.status')='pending' LIMIT 1",(row['kind'],row['id'],d['replaces_id'])).fetchone():
            raise Conflict('原计划已有待审批更正，请先处理该更正。')
        for prior in self.plans_for(identity,d['fields']['employee_id'],db,RESERVED,start,end):
            if prior['id'] in {row['id'],d.get('replaces_id')}:continue
            p=prior['data']
            if d.get('replaces_id') and p.get('replaces_id')==d['replaces_id']:raise Conflict('原计划已有待审批更正，请先处理原更正。')
            if prior['kind']!=row['kind']:continue
            a,b=self.period(kind,p['fields'])
            if find_overlap(DateRange(start,end),[DateRange(a,b)]):raise Conflict('该员工已有日期冲突的已核准或待审批计划，请先核对原计划。')
        plans=[x for x in self.plans_for(identity,d['fields']['employee_id'],db,starts=start-timedelta(days=2),ends=end+timedelta(days=2)) if x['id']!=d.get('replaces_id')]
        candidate={**row,'data':{**d,'status':'approved'}}
        plans=[x for x in plans if x['id']!=row['id']]+[candidate]
        intervals=[]
        day=start-timedelta(days=2)
        while day<=end+timedelta(days=2):
            cell=self.cell(day,plans)
            if cell['shift']:intervals.append(interval(day,cell['shift']))
            day+=timedelta(days=1)
        intervals.sort()
        if any(b[0]<a[1] for a,b in zip(intervals,intervals[1:])):
            raise Conflict('跨夜或调班后的实际时段发生冲突，请核对相邻日期的班次。')

    def cell(self,day,plans):
        weekly=[];daily=[]
        for row in plans:
            d=row['data'];kind=row['kind'].removeprefix(PREFIX);a,b=self.period(kind,d['fields'])
            if not a<=day<=b:continue
            (weekly if kind=='assignment' else daily).append(row)
        if len(weekly)>1 or len(daily)>1:raise Conflict('已核准排班存在重叠，请先核对并更正原计划。')
        override=None;schedule=None
        if daily:
            d=daily[0]['data'];override={'is_day_off':d['fields']['is_day_off'],'holiday':d['fields']['holiday'],'shift':d['basis']['shift']}
        if weekly:
            d=weekly[0]['data']['basis']['schedule']['data']
            schedule={'working_days':d['fields']['working_days'],'shift':d.get('shift_snapshot')}
        result=resolve_day(day.isoweekday(),override,schedule)
        basis=daily if result['source']=='override' else weekly if result['source']=='schedule' else []
        return {'work_date':day.isoformat(),**result,'plans':[{'id':x['id'],'version':x['data'].get('approved_version',x['version']),'code':x['data']['fields']['code']} for x in basis]}

    def calendar(self,identity,starts,ends,db,employee_id=None,q=''):
        if not 0<=(ends-starts).days<=61 or starts.year<1900 or ends.year>2199:raise Conflict('请查询 1900 至 2199 年内、不超过 62 天的连续排班。')
        people=self.employees(identity,db,q=q,employee_id=employee_id);result=[]
        for employee in people:
            plans=self.plans_for(identity,employee['id'],db,starts=starts,ends=ends)
            days=[];day=starts
            begin=date.fromisoformat(employee['data']['start']);end=date.fromisoformat(employee['data']['end']) if employee['data'].get('end') else None
            while day<=ends:
                if day<begin or end and day>end:days.append({'work_date':day.isoformat(),'shift':None,'is_day_off':False,'source':'outside_employment','holiday':False,'plans':[]})
                else:days.append(self.cell(day,plans))
                day+=timedelta(days=1)
            result.append({'employee':employee,'days':days})
        return {'starts_on':starts.isoformat(),'ends_on':ends.isoformat(),'employees':result,'audience':'hr' if self.staff(identity) else 'self'}

    def execute(self,request,identity,action,kind,object_id,body):
        self.p.basic(identity)
        review=action in {'approve','return','approve_cancel','reject_cancel'}
        self.functions.require(identity,'people','reviewer' if review else 'operator')
        key='office-roster:'+sha256(encoded([identity['tenant_id'],identity['username'],body.key]).encode()).hexdigest()
        def operation(db):
            self.p.basic(identity)
            if action=='definition.create':
                if body.version!=0:raise Conflict('新班次或周排班请从新建入口提交。')
                value=self.parsed(kind,body.fields);self.check_code(identity,kind,value,db)
                data={'tenant_id':identity['tenant_id'],'fields':value,'active':True,'created_by':self.actor(identity),'created_at':timestamp(),'reason':body.reason,'history':[]}
                if kind=='schedule':data['shift_snapshot']=self.schedule_basis(value,identity,db)
                return self.insert(kind,data,db)
            if action.startswith('definition.'):
                row=self.get(object_id,kind,identity,db);d=deepcopy(row['data'])
                if row['version']!=body.version:raise Conflict('班次或周排班刚被修改，请刷新后核对。')
                if action=='definition.edit':
                    value=self.parsed(kind,body.fields);self.check_code(identity,kind,value,db,object_id);d['fields']=value
                    if kind=='schedule':d['shift_snapshot']=self.schedule_basis(value,identity,db)
                else:fields(body.fields,());d['active']=action=='definition.activate'
                return self.save(row,d,identity,action,body.reason,db)
            row=self.get(object_id,kind,identity,db) if object_id else None
            if row:
                self.authority(row,identity,db,review=review)
                if row['version']!=body.version:raise Conflict('原计划已有变化，请刷新后核对。')
            if action in {'plan.create','revise'}:
                if action=='revise' and row['data']['status']!='approved':raise Conflict('请从已核准计划创建新更正，原计划继续保留。')
                if action=='plan.create' and body.version!=0:raise Conflict('新排班计划请从新建入口提交。')
                value=self.parsed(kind,body.fields);self.check_code(identity,kind,value,db)
                if row and value['employee_id']!=row['data']['fields']['employee_id']:raise Conflict('更正保留原员工，请为其他员工新建计划。')
                basis=self.basis(kind,value,identity,db)
                return self.insert(kind,{'tenant_id':identity['tenant_id'],'fields':value,'basis':basis,'status':'draft','created_by':self.actor(identity),'created_at':timestamp(),
                    'fact_editors':[identity['username']],'reason':body.reason,'history':[],
                    'replaces_id':row['id'] if row else None,'replaces_version':row['version'] if row else None},db)
            d=deepcopy(row['data']);state=d['status']
            if action=='edit':
                if state not in {'draft','returned'}:raise Conflict('请先撤回或退回计划，再修改。')
                value=self.parsed(kind,body.fields)
                if value['employee_id']!=d['fields']['employee_id']:raise Conflict('计划保留原员工，请为其他员工新建计划。')
                self.check_code(identity,kind,value,db,object_id);d.update(fields=value,basis=self.basis(kind,value,identity,db),status='draft')
                d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
                if d.get('replaces_id'):
                    prior=self.get(d['replaces_id'],kind,identity,db)
                    if prior['data']['status']!='approved':raise Conflict('原计划当前不能被替代，请先处理取消或其他更正。')
                    d['replaces_version']=prior['version']
            else:fields(body.fields,())
            if action in {'submit','approve'}:
                if state not in ({'draft','returned'} if action=='submit' else {'pending'}):raise Conflict('当前计划不能提交或审批，请刷新后核对。')
                if self.basis(kind,d['fields'],identity,db)!=d['basis']:raise Conflict('人员或班次依据已有变化，请重新保存计划后提交。')
                if d.get('replaces_id'):
                    prior=self.get(d['replaces_id'],kind,identity,db)
                    if prior['version']!=d['replaces_version'] or prior['data']['status']!='approved':raise Conflict('待替代的原计划已有变化，请重新核对更正。')
                self.conflict({**row,'data':d},identity,db)
                if action=='submit':d.update(status='pending',submitted_by=self.actor(identity))
                else:
                    if d.get('replaces_id'):self.save(prior,{**prior['data'],'status':'superseded','replaced_by':row['id']},identity,'superseded',body.reason,db)
                    d.update(status='approved',approved_by=self.actor(identity),approved_version=row['version']+1)
            elif action in {'withdraw','return'}:
                if state!='pending':raise Conflict('本计划当前不在待审批阶段。')
                d['status']='draft' if action=='withdraw' else 'returned'
            elif action=='cancel':
                if state not in {'draft','returned'}:raise Conflict('已核准计划请申请取消并交由其他审批人核对。')
                d['status']='cancelled'
            elif action=='request_cancel':
                if state!='approved':raise Conflict('请从当前已核准计划申请取消。')
                d.update(status='cancellation_pending',cancel_requested_by=self.actor(identity))
            elif action in {'approve_cancel','reject_cancel'}:
                if state!='cancellation_pending':raise Conflict('本计划当前没有待审批取消。')
                pending=db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.replaces_id')=? AND json_extract(data,'$.status')='pending' LIMIT 1",(row['kind'],row['id'])).fetchone()
                if action=='approve_cancel' and pending:raise Conflict('原计划还有待审批更正，请先撤回或处理该更正。')
                d['status']='cancelled' if action=='approve_cancel' else 'approved'
            elif action!='edit':raise Conflict('请选择有效的排班办理动作。')
            return self.save(row,d,identity,action,body.reason,db)
        def perform(guard):
            def scoped():
                current=guard();self.functions.require(identity,'people','reviewer' if review else 'operator')
                if object_id and kind in {'assignment','override'}:
                    with self.store.readonly() as db:self.authority(self.get(object_id,kind,identity,db),identity,db,review=review)
                return current
            return self.store.command(key,['office-roster/1',identity['tenant_id'],identity['username'],action,kind,object_id,body.model_dump(mode='json')],operation,guard=scoped)
        result=protected_write(self.auth,self.lock,request,identity,perform,
            extra_guard=lambda:self.functions.require(identity,'people','reviewer' if review else 'operator'))
        return {'id':result['id'],'version':result['version'],'kind':result['kind']}
