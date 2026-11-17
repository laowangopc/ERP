"""Current-account salary-slip publication, self service and retained correction.

Cwork's pinned payroll.service.ts was reviewed as a reference. Its markPaid,
bulk mutations and paidAt inference are not used; payment remains in finance.
"""
from copy import deepcopy
import json
from uuid import UUID,uuid4
from fastapi import Depends,Query,Request
from pydantic import Field,ValidationError
from core import people_authority as access
from core.contracts import Input
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core.salary_slip_sources import KIND,digest,source,publication,ancestors
from core.store import Conflict,Missing,encoded
from core.write_authority import protected_write

MONTH=r'^20[0-9]{2}-(0[1-9]|1[0-2])$'
REVIEW={'approve','return','approve_void','reject_void'}
PERSONAL={'acknowledge','question'}
ACTION_STATES={'edit':{'draft','returned'},'submit':{'draft','returned'},'withdraw':{'pending'},'approve':{'pending'},'return':{'pending'},
    'cancel':{'draft','returned'},'request_void':{'published'},'approve_void':{'void_pending'},'reject_void':{'void_pending'},
    'acknowledge':{'published','void_pending'},'question':{'published','void_pending','voided'},'respond':{'published','void_pending','voided'}}


class Draft(Input):
    batch_id:UUID
    batch_version:int=Field(ge=1,strict=True)
    employee_id:UUID
    employee_explanation:str=Field(min_length=4,max_length=1000)
    replaces_id:UUID|None=None


class PublicNote(Input):
    employee_explanation:str=Field(min_length=4,max_length=1000)


class EmployeeQuestion(Input):
    message:str=Field(min_length=4,max_length=1000)


class Reply(Input):
    question_id:UUID
    message:str=Field(min_length=4,max_length=1000)


class OfficeSalarySlips:
    def __init__(self,office):
        self.o,self.p,self.store,self.auth=office,office.office.people_office,office.store,office.auth
        self.functions=office.functions;router=office.router;auth=self.auth
        office.slips=self

        @router.get('/slips/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                value=self.audience(identity,db)
                employee=access.public_employee(access.employee(self.store,value['employee_id'],identity['tenant_id'],db)) if value['employee_id'] else None
                result={**value,'employee':employee}
            self.guard(request,identity,value);return result

        @router.get('/slips')
        def listing(request:Request,period:str|None=Query(default=None,pattern=MONTH),q:str=Query(default='',max_length=160),employee_id:UUID|None=None,before:UUID|None=None,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                audience=self.audience(identity,db)
                where="kind=? AND json_extract(data,'$.tenant_id')=?";args=[KIND,identity['tenant_id']]
                if not audience['staff']:
                    where+=" AND json_extract(data,'$.employee_id')=? AND json_type(data,'$.published')='object' AND json_extract(data,'$.status') IN ('published','void_pending','voided')";args.append(audience['employee_id'] or '')
                if employee_id:
                    if not audience['staff'] and str(employee_id)!=audience['employee_id']:raise Missing('请查询本人已发布工资条。')
                    access.employee(self.store,str(employee_id),identity['tenant_id'],db)
                    where+=" AND json_extract(data,'$.employee_id')=?";args.append(str(employee_id))
                if period:where+=" AND json_extract(data,'$.period')=?";args.append(period)
                if q.strip():where+=" AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.source.snapshot.employee.code')||' '||json_extract(data,'$.source.snapshot.employee.name')),lower(?))>0";args.append(q.strip())
                if before:
                    cursor=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not cursor:raise Missing('查询位置已变化，请从最新工资条重新查询。')
                    where+=' AND rowid<?';args.append(cursor['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,version,json_extract(data,'$.code') AS code,json_extract(data,'$.period') AS period,json_extract(data,'$.status') AS status,json_extract(data,'$.source.snapshot.employee') AS employee,json_extract(data,'$.source.snapshot.totals') AS totals,json_extract(data,'$.published.at') AS published_at FROM records WHERE "+where+' ORDER BY rowid DESC LIMIT 101',args)]
                items=[]
                for row in rows[:100]:
                    mode=self.authority(row['id'],identity,db)
                    try:employee=json.loads(row['employee']);totals=json.loads(row['totals'])
                    except (ValueError,TypeError):raise Conflict('工资条摘要待核对，请保留原记录并联系薪资经办。') from None
                    items.append({**row,'employee':employee,'totals':totals,'mode':mode['mode']})
                result={'items':items,'next':rows[99]['id'] if len(rows)>100 else None}
            self.guard(request,identity,audience);return result

        @router.get('/slips/source')
        def source_options(batch_id:UUID,employee_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity,'operator')
            with self.store.readonly() as db:
                row=self.o.batch(str(batch_id),identity,db)
                value=source(self.o,row['id'],row['version'],str(employee_id),identity,db)
                result={'batch_id':row['id'],'batch_version':row['version'],'snapshot':value['snapshot']}
            self.p.read_guard(request,identity);self.require(identity,'operator');return result

        @router.post('/slips')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(None,'create',body,request,identity)

        @router.get('/slips/replacement-options')
        def replacement_options(employee_id:UUID,request:Request,period:str=Query(pattern=MONTH),identity=Depends(auth.read)):
            self.require(identity,'operator')
            with self.store.readonly() as db:
                access.employee(self.store,str(employee_id),identity['tenant_id'],db)
                rows=self.history_for(identity['tenant_id'],str(employee_id),period,db)
                shadowed=set()
                for row in rows:shadowed|=ancestors(self.o,row,db)
                items=[{'id':row['id'],'code':row['data']['code'],'status':row['data']['status']} for row in rows if row['id'] not in shadowed]
            self.p.read_guard(request,identity);self.require(identity,'operator');return {'items':items}

        @router.get('/slips/{slip_id}')
        def detail(slip_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                audience=self.audience(identity,db);row=self.get(str(slip_id),identity,db);result=self.present(row,identity,db)
            self.guard(request,identity,audience,str(slip_id),result['mode']);return result

        @router.get('/slips/{slip_id}/access')
        def record_access(slip_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                audience=self.audience(identity,db);row=self.get(str(slip_id),identity,db);mode=self.authority(row['id'],identity,db)
                result={'mode':mode['mode'],'is_self':mode['is_self'],'version':row['version'],'status':row['data']['status'],'actions':self.actions(row,identity,db)}
            self.guard(request,identity,audience,row['id'],mode['mode']);return result

        @router.post('/slips/{slip_id}/actions/{action}')
        def action(slip_id:UUID,action:str,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(str(slip_id),action,body,request,identity)

        from core.erp_office_salary_slip_reports import SalarySlipReports
        self.reports=SalarySlipReports(self)

    def require(self,identity,level,db=None):
        self.p.basic(identity);self.functions.require(identity,'payroll',level,db)

    def audience(self,identity,db):
        self.p.basic(identity);own=access.mine(db,identity)
        employee_id=own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else None
        if employee_id:access.employee(self.store,employee_id,identity['tenant_id'],db)
        operator=self.functions.allows(identity,'payroll','operator',db);reviewer=self.functions.allows(identity,'payroll','reviewer',db)
        return {'staff':operator or reviewer,'operator':operator,'reviewer':reviewer,'employee_id':employee_id,'binding_version':own['version'] if own and employee_id else None}

    def authority(self,slip_id,identity,db):
        a=self.audience(identity,db)
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.employee_id') AS employee,json_extract(data,'$.status') AS status,json_type(data,'$.published') AS published FROM records WHERE id=?",(slip_id,)).fetchone()
        if not meta or meta['kind']!=KIND or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前账号可查看的工资条。')
        is_self=bool(a['employee_id'] and meta['employee']==a['employee_id'])
        if not a['staff'] and not(is_self and meta['published']=='object' and meta['status'] in {'published','void_pending','voided'}):raise Missing('请查看本人已经发布的工资条。')
        access.employee(self.store,meta['employee'],identity['tenant_id'],db)
        return {'mode':'payroll' if a['staff'] else 'self','is_self':is_self}

    def get(self,slip_id,identity,db):
        self.authority(slip_id,identity,db)
        row=self.store.get(slip_id,db);publication(row);return row

    def guard(self,request,identity,audience,slip_id=None,mode=None):
        self.p.read_guard(request,identity)
        with self.store.readonly() as db:
            if self.audience(identity,db)!=audience:raise Conflict('薪资岗位或员工关联已有变化，请重新打开当前可见工资条。')
            if slip_id and self.authority(slip_id,identity,db)['mode']!=mode:raise Conflict('工资条可见范围已有变化，请重新打开。')

    @staticmethod
    def parse(model,value):
        try:return model.model_validate(value).model_dump(mode='json')
        except (ValidationError,ValueError,TypeError):raise Conflict('请核对工资批次、员工、说明和原工资条后再保存。') from None

    def role(self,row,action,identity,db):
        mode=self.authority(row['id'],identity,db)
        if action in PERSONAL:
            if not mode['is_self'] or not publication(row):raise Missing('请由工资条对应员工本人核对或反馈。')
            return
        self.require(identity,'reviewer' if action in REVIEW else 'operator',db)
        if action in REVIEW:
            d=row['data'];authors=set(d['fact_editors'])|set(d['source']['contributors'])|access.subject_actors(db,d['employee_id'])
            authors|={d['created_by']['username'],(d.get('submitted_by') or {}).get('username'),(d.get('void_request') or {}).get('actor',{}).get('username')}
            if identity['username'] in authors:raise Conflict('不能审批本人工资条或本人经办、提交的工资条，请交由其他薪资审批人。')

    def actions(self,row,identity,db):
        result=[]
        for action,states in ACTION_STATES.items():
            if row['data']['status'] not in states:continue
            if action=='acknowledge' and any(x['published_version']==publication(row)['version'] for x in row['data']['acknowledgements']):continue
            try:self.role(row,action,identity,db);result.append(action)
            except (Conflict,Missing):pass
        return result

    def public(self,row,identity,db):
        p=publication(row);d=row['data'];mode=self.authority(row['id'],identity,db)
        if mode['mode']=='self' and p is None:raise Missing('本人工资条尚未发布。')
        result={k:deepcopy(d[k]) for k in ('code','period','status','replaces_id','employee_explanation','acknowledgements','questions')}
        result['snapshot']=deepcopy(d['source']['snapshot'])
        result['published']={k:deepcopy(p[k]) for k in ('version','at')} if p else None
        result['void_explanation']=(d.get('void_approval') or {}).get('employee_explanation')
        result['void_requested_explanation']=(d.get('void_request') or {}).get('employee_explanation') if d['status']=='void_pending' else None
        # Personal messages are explicit employee-facing content. Internal audit
        # reasons, principal IDs and batch-level material never enter this view.
        for question in result['questions']:
            question.pop('actor',None)
            for reply in question['replies']:reply.pop('actor',None)
        result['acknowledgements']=[{k:x[k] for k in ('published_version','at')} for x in result['acknowledgements']]
        result['snapshot'].pop('calculation',None)
        return result

    def present(self,row,identity,db):
        mode=self.authority(row['id'],identity,db);d=row['data']
        state={'needs_recheck':None,'personal_projection_only':True,'message':'查看批准发布时的原工资条，后续更正以新版本为准。'}
        if mode['mode']=='payroll':
            state['personal_projection_only']=False
            try:state['needs_recheck']=source(self.o,d['batch_id'],d['source']['reference']['batch_version'],d['employee_id'],identity,db)!=d['source']
            except (Conflict,Missing,ValueError,KeyError,TypeError):state['needs_recheck']=True
            state['message']='原工资来源已有变化，请保留已发布内容并安排更正核对。' if state['needs_recheck'] else '当前原工资批次与核对来源一致。'
        successors=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.code') AS code,json_extract(data,'$.status') AS status FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? AND json_extract(data,'$.replaces_id')=?"+(" AND json_type(data,'$.published')='object'" if mode['mode']=='self' else '')+' ORDER BY rowid DESC LIMIT 101',(KIND,identity['tenant_id'],d['employee_id'],row['id']))]
        if len(successors)>100:raise Conflict('工资条更正分支较多，请先安排完整归档。')
        return {'id':row['id'],'version':row['version'],**mode,'view':self.public(row,identity,db),'actions':self.actions(row,identity,db),
            'management':deepcopy(d) if mode['mode']=='payroll' else None,'source_check':state,'successors':successors}

    def unique(self,row,db):
        d=row['data']
        if db.execute("SELECT 1 FROM records WHERE kind=? AND id<>? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? AND json_extract(data,'$.period')=? AND json_extract(data,'$.status') IN ('pending','published','void_pending') LIMIT 1",(KIND,row['id'],d['tenant_id'],d['employee_id'],d['period'])).fetchone():
            raise Conflict('本员工本月已有待发布或有效工资条，请先处理原发布审批或核准作废。')
        self.lineage(row,db)
        if d['replaces_id']:
            prior=self.store.get(d['replaces_id'],db)
            if prior['data']['status']!='voided':raise Conflict('请先核准作废原工资条，再提交更正版本发布；原记录继续保留。')

    def history_for(self,tenant,employee_id,period,db,exclude=None):
        rows=[self.store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? AND json_extract(data,'$.period')=? AND json_type(data,'$.published')='object' AND id<>? ORDER BY rowid LIMIT 101",(KIND,tenant,employee_id,period,exclude or ''))]
        if len(rows)>100:raise Conflict('本员工本月发布版本较多，请先安排完整归档。')
        for row in rows:publication(row)
        return rows

    def lineage(self,row,db):
        d=row['data'];ancestors(self.o,row,db)
        prior=self.history_for(d['tenant_id'],d['employee_id'],d['period'],db,row['id'])
        if not d['replaces_id']:
            if prior:raise Conflict('本员工本月已有发布历史，请选择原工资条作为更正来源，保留版本关系。')
            return
        shadowed=set()
        for other in prior:shadowed|=ancestors(self.o,other,db)
        if d['replaces_id'] in shadowed or d['replaces_id'] not in {x['id'] for x in prior}:
            raise Conflict('原工资条已有后续发布版本，请从当前最后版本继续更正，保留完整历史。')

    def save(self,row,data,action,body,identity,db):
        d=row['data'];history=deepcopy(d['history'])
        if len(history)>=500:raise Conflict('本工资条历史较多，请先安排完整归档。')
        previous={k:deepcopy(v) for k,v in d.items() if k!='history'}
        history.append({'action':action,'at':timestamp(),'actor':self.o.actor(identity),'reason':body.reason,'previous_version':row['version'],'previous':previous})
        data={**data,'history':history}
        if len(encoded(data).encode())>8*1024*1024:raise Conflict('本工资条资料较多，请先安排完整归档。')
        return self.o.native._replace(db,row,data,'salary-slip.'+action)

    def change(self,slip_id,action,body,request,identity):
        if action!='create' and action not in ACTION_STATES:raise Missing('请选择有效的工资条办理动作。')
        if action not in PERSONAL:self.require(identity,'reviewer' if action in REVIEW else 'operator')
        else:self.p.basic(identity)
        key='salary-slip:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            if action=='create':
                self.require(identity,'operator',db)
                if body.version!=0:raise Conflict('新工资条请从编制入口提交。')
                v=self.parse(Draft,body.fields);value=source(self.o,v['batch_id'],v['batch_version'],v['employee_id'],identity,db)
                object_id=str(uuid4());period=value['snapshot']['period']
                d={'tenant_id':identity['tenant_id'],'employee_id':v['employee_id'],'period':period,'batch_id':v['batch_id'],'source':value,
                    'code':('' if self.store.mode=='production' else 'TEST-')+'SL-'+period.replace('-','')+'-'+object_id[:8],
                    'status':'draft','employee_explanation':v['employee_explanation'],'replaces_id':v['replaces_id'],'created_by':self.o.actor(identity),
                    'created_at':timestamp(),'fact_editors':[identity['username']],'history':[],'published':None,'acknowledgements':[],'questions':[]}
                candidate={'id':object_id,'kind':KIND,'version':1,'data':d};self.lineage(candidate,db)
                db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(object_id,KIND,1,encoded(d)));self.store.event(db,object_id,'salary-slip.created',1)
                return candidate
            row=self.get(slip_id,identity,db);self.role(row,action,identity,db);d=deepcopy(row['data'])
            if row['version']!=body.version or d['status'] not in ACTION_STATES[action]:raise Conflict('原工资条状态或内容已有变化，请重新打开核对。')
            if action=='edit':
                v=self.parse(Draft,body.fields)
                if v['employee_id']!=d['employee_id'] or v['replaces_id']!=d['replaces_id']:raise Conflict('原员工与更正关系保留，请另编对应工资条。')
                value=source(self.o,v['batch_id'],v['batch_version'],d['employee_id'],identity,db)
                if value['snapshot']['period']!=d['period']:raise Conflict('更正保留原工资月份，请另编其他月份工资条。')
                d.update(batch_id=v['batch_id'],source=value,employee_explanation=v['employee_explanation'],status='draft')
            elif action in {'submit','approve'}:
                fields(body.fields,());current=source(self.o,d['batch_id'],d['source']['reference']['batch_version'],d['employee_id'],identity,db)
                if current!=d['source']:raise Conflict('原批次或工资依据已有变化，请先重新保存草稿并核对后提交。')
                self.unique(row,db);signature=digest([d['source']['sha256'],d['employee_explanation'],d['replaces_id']])
                if action=='submit':d.update(status='pending',submitted_by=self.o.actor(identity),submitted_sha256=signature)
                else:
                    if signature!=d['submitted_sha256']:raise Conflict('提交后的工资条内容已变化，请退回重新核对。')
                    value={k:deepcopy(d[k]) for k in ('tenant_id','employee_id','period','code','source','employee_explanation','replaces_id')}
                    value.update(slip_id=row['id'],version=row['version']+1,at=timestamp(),actor=self.o.actor(identity))
                    d.update(status='published',published={**value,'sha256':digest(value)})
            elif action in {'return','withdraw','cancel'}:
                fields(body.fields,());d['status']={'return':'returned','withdraw':'draft','cancel':'cancelled'}[action]
            elif action=='request_void':
                note=self.parse(PublicNote,body.fields)
                d.update(status='void_pending',void_request={**note,'actor':self.o.actor(identity),'at':timestamp(),'published_sha256':publication(row)['sha256']})
            elif action in {'approve_void','reject_void'}:
                fields(body.fields,())
                if d['void_request']['published_sha256']!=publication(row)['sha256']:raise Conflict('原发布内容已有变化，请重新核对作废申请。')
                d['status']='voided' if action=='approve_void' else 'published'
                if action=='approve_void':d['void_approval']={**deepcopy(d['void_request']),'approved_by':self.o.actor(identity),'approved_at':timestamp()}
            elif action=='acknowledge':
                fields(body.fields,());version=publication(row)['version']
                if any(x['published_version']==version for x in d['acknowledgements']):raise Conflict('本人已核对该发布版本，原核对记录继续保留。')
                d['acknowledgements'].append({'published_version':version,'at':timestamp(),'actor':self.o.actor(identity)})
            elif action=='question':
                v=self.parse(EmployeeQuestion,body.fields)
                if len(d['questions'])>=100:raise Conflict('本工资条核对反馈较多，请先联系薪资经办核对原反馈。')
                d['questions'].append({'id':str(uuid4()),'published_version':publication(row)['version'],'at':timestamp(),'actor':self.o.actor(identity),'message':v['message'],'replies':[]})
            elif action=='respond':
                v=self.parse(Reply,body.fields);question=next((x for x in d['questions'] if x['id']==v['question_id']),None)
                if not question:raise Missing('未找到本工资条的核对反馈，请重新打开。')
                if len(question['replies'])>=30:raise Conflict('本反馈回复较多，请先核对完整处理记录。')
                question['replies'].append({'at':timestamp(),'actor':self.o.actor(identity),'message':v['message']})
            if action in {'edit','submit','request_void'}:d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            return self.save(row,d,action,body,identity,db)
        def perform(guard):
            def checked():
                current=guard();self.p.basic(identity)
                with self.store.readonly() as db:
                    if slip_id:self.role(self.get(slip_id,identity,db),action,identity,db)
                    elif action=='create':self.require(identity,'operator',db)
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.authority(prior['id'],identity,db)
                return current
            def receipt(db):
                row=operation(db);return {k:row[k] for k in ('id','version','kind')}
            return self.store.command(key,['salary-slip/1',identity['tenant_id'],identity['username'],slip_id,action,body.model_dump(mode='json')],receipt,guard=checked)
        return protected_write(self.auth,self.o.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))
