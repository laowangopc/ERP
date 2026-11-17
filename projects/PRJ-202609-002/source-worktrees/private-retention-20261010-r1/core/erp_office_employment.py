"""Account-scoped adapters over retained native employee lifecycle commands.

Native materials, labor, account, asset and financial gates stay authoritative.
This does not expose private-material/password, payroll or legal mutation APIs.
"""
import base64
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from types import SimpleNamespace
from urllib.parse import quote,unquote
from uuid import UUID,uuid4

from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core import people_authority as access
from core import recruitment_scope
from core.contracts import Completion
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,timestamp
from core.erp_attribution_documents import workbook
from core.erp_office_policy import actor_snapshot
from core.erp_office_people import iter_router_routes
from core.store import Conflict,Missing,Store,encoded
from core.write_authority import protected_write
from people_domain.service import TaskCheck,Departure
from people_domain.employment import ProbationDecision,AssignmentDecision,AssignmentCorrection,CancelDecision,OriginalUpload
from people_domain.employee_materials import Catalog,MaterialDecision,AssignmentMaterialPreparation,MaterialContextCancel,STAGES

REPORT='erp_employee_lifecycle_report'
MODELS={'task':TaskCheck,'activate':Completion,'depart':Departure,'finish':Completion,'probation':ProbationDecision,
    'assignment':AssignmentDecision,'assignment-correction':AssignmentCorrection,'assignment-cancel':CancelDecision,
    'catalog':Catalog,'material':MaterialDecision,'prepare-context':AssignmentMaterialPreparation,'cancel-context':MaterialContextCancel}
REVIEWS={'activate','finish','probation','assignment','assignment-correction','assignment-cancel'}
LABELS={'onboarding':'入职办理','active':'在职','offboarding':'离职交接','departed':'已离职','record':'在职资料','probation':'试用期','assignment':'任职变更'}
ACTIONS={'recruitment_handoff':'招聘转入职','plan_effect':'核准计划到期核对','task':'核对办理清单','activate':'确认入职','depart':'发起离职交接','finish':'确认离职完成','probation':'登记试用期决定',
    'assignment':'登记任职决定','assignment-correction':'更正任职记录','assignment-cancel':'撤销未生效任职计划','catalog':'核准材料清单',
    'material':'核对员工材料','prepare-context':'准备目标岗位材料','cancel-context':'取消目标材料准备','upload':'上传员工原件'}
PUBLIC=('code','name','role','department','location','start','probation_end','probation_status','status','end','confirmed_on','tasks')
HR_EXTRA=('employment_history','material_catalog','material_catalog_history','assignment_material_contexts','office_employment_history','assignment_revision')


class OfficeEmployment:
    def __init__(self,people):
        self.p,self.office,self.auth,self.store=people,people.office,people.auth,people.store
        self.native,self.materials=people.people.employment,people.people.materials
        self.domain,self.lock=people.people,people.lock
        self.handlers={}
        for action in ('task','activate','depart','finish'):
            found=[r.endpoint for r in iter_router_routes(self.domain.router) if getattr(r,'path',None)=='/api/people/records/{object_id}/'+action and 'POST' in (getattr(r,'methods',None) or set())]
            if len(found)!=1:raise ValueError('native employee action missing or ambiguous: '+action)
            self.handlers[action]=found[0]
        router=self.router=APIRouter(prefix='/api/erp/office/people/employment',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/{employee_id}')
        def detail(employee_id:UUID,request:Request,stage:Literal['onboarding','record','probation','assignment','offboarding']|None=None,
                   context_id:UUID|None=None,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                row=access.employee(self.store,str(employee_id),identity['tenant_id'],db)
                result=self.present(row,identity,db,stage=stage,context_id=str(context_id) if context_id else None)
            self.read_guard(request,identity,row['id'],result['staff']);return result

        @router.post('/{employee_id}/actions/{action}')
        def change(employee_id:UUID,action:Literal['task','activate','depart','finish','probation','assignment','assignment-correction','assignment-cancel','catalog','material','prepare-context','cancel-context'],
                   body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(str(employee_id),action,body,request,identity)

        @router.post('/{employee_id}/originals')
        async def upload(employee_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),
                         x_change_reason:str=Header(),x_employee_visible:bool=Header(default=False),identity=Depends(auth.write)):
            self.p.basic(identity)
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请选择员工原件后上传。')
            try:body=OriginalUpload(key=self.key(identity,x_command_key),version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对员工原件名称和上传说明。') from None
            raw=await request.body()
            result=await run_in_threadpool(self.upload,str(employee_id),body,raw,x_employee_visible,request,identity)
            return {'id':result['id'],'version':result['version']}

        @router.get('/{employee_id}/originals/{original_id}')
        def download_original(employee_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                row=access.employee(self.store,str(employee_id),identity['tenant_id'],db);self.authority(row,identity,db,'read')
                if not self.file_visible(row,str(original_id),identity,db):raise Missing('该原件当前未向本人提供，请联系人事经办核对。')
                meta,raw=self.native.original(row['id'],str(original_id),db)
            self.read_guard(request,identity,row['id'])
            with self.store.readonly() as db:
                current=access.employee(self.store,row['id'],identity['tenant_id'],db)
                if not self.file_visible(current,str(original_id),identity,db):raise Missing('原件可见范围已有变化，请重新打开。')
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe=''),'X-Content-SHA256':meta['sha256']})

        @router.post('/{employee_id}/reports')
        def report(employee_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.report(str(employee_id),body,request,identity)

        @router.get('/{employee_id}/reports')
        def reports(employee_id:UUID,request:Request,identity=Depends(auth.read)):
            self.p.basic(identity);staff=self.p.staff(identity)
            with self.store.readonly() as db:
                row=access.employee(self.store,str(employee_id),identity['tenant_id'],db);self.authority(row,identity,db,'read')
                found=db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.audience') AS audience FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? ORDER BY rowid DESC LIMIT 201",(REPORT,identity['tenant_id'],row['id'])).fetchall()
                if len(found)>200:raise Conflict('员工报告较多，请联系人事经办安排归档。')
                result={'items':[dict(x) for x in found if staff or x['audience']=='self']}
            self.read_guard(request,identity,row['id'],staff);return result

        @router.get('/{employee_id}/reports/{report_id}/{format}')
        def report_download(employee_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                self.report_authority(str(report_id),str(employee_id),identity,db)
                value=self.store.get(str(report_id),db)['data']['files'][format]
                try:raw=base64.b64decode(value['content_base64'],validate=True)
                except (KeyError,TypeError,ValueError):raise Conflict('报告内容暂不可核对，请保留旧报告并重新生成。') from None
                if len(raw)!=value['size'] or sha256(raw).hexdigest()!=value['sha256']:raise Conflict('报告完整性无法确认，请保留旧报告并重新生成。')
            self.read_guard(request,identity,str(employee_id))
            with self.store.readonly() as db:self.report_authority(str(report_id),str(employee_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':value['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('员工办理报告-'+str(report_id)+'.'+format,safe='')})

    def key(self,identity,key):return 'office-employment:'+sha256(encoded([identity['tenant_id'],identity['username'],key]).encode()).hexdigest()

    def own(self,row,identity,db):
        linked=access.mine(db,identity)
        return bool('BUSINESS_USER' in identity['roles'] and linked and linked['data']['employee_id']==row['id'])

    def review(self,action,body=None):
        """Return whether the change needs a second HR reviewer.

        A material catalog is an approved control list, and accepting a
        submitted original is a factual confirmation.  Both must be kept out
        of the same operator's self-approval path.  Follow-up/reopen remain
        operator work because they do not assert a new fact; the existing
        lifecycle decisions in ``REVIEWS`` retain their independent review
        gate.
        """
        if action == 'catalog':
            return True
        if action == 'material':
            return bool(body and getattr(body, 'action', None) in {'accept', 'waive'})
        return action in REVIEWS

    def authority(self,row,identity,db,action,body=None,*,receipt=False):
        self.p.basic(identity)
        access.employee(self.store,row['id'],identity['tenant_id'],db)
        own=self.own(row,identity,db);staff=self.p.staff(identity,db)
        if not own and not staff:raise Missing('未找到当前账号可办理的员工档案。')
        if action=='read':return row
        if action=='upload' and own:return row
        level='reviewer' if self.review(action,body) else 'operator'
        self.p.functions.require(identity,'people',level,db)
        if not receipt and level=='reviewer':
            owners=access.subject_actors(db,row['id'])|set(row['data'].get('office_hr_fact_editors',[]))|{(row['data'].get('office_owner') or {}).get('actor')}
            if identity['username'] in owners:raise Conflict('本人档案或本人准备依据的决定，请交由其他人事审批人核对。')
        if not receipt and action in {'activate','finish'}:
            if self.domain.labor_contracts is None:raise Conflict('劳动合同核对尚未连接，请联系人事经办检查后再确认。')
            if action=='activate' and row['data']['start']>self.domain.today().isoformat():raise Conflict('尚未到实际入职日期，请先完成入职准备。')
            if action=='finish' and row['data'].get('end','')>self.domain.today().isoformat():raise Conflict('尚未到实际离职日期，请先完成交接准备。')
        closes=action=='finish' or action=='task' and body and body.task=='确认账号关闭' and body.done
        if not receipt and closes:
            linked=access.binding(db,row['id'])
            if linked and linked['data']['active']:raise Conflict('请管理员先解除该员工的工作台账号关联，再确认账号关闭和离职完成。')
        if not receipt and action=='depart' and body:
            latest=max([row['data']['start'],*self.native._fact_dates(row['data'])])
            if body.end.isoformat()<latest:raise Conflict('离职日期不能早于已有任职事实，请先核对批准依据。')
        return row

    def read_guard(self,request,identity,employee_id,staff=None):
        self.p.read_guard(request,identity)
        if staff is not None:self.p.audience_guard(identity,staff)
        with self.store.readonly() as db:self.authority(access.employee(self.store,employee_id,identity['tenant_id'],db),identity,db,'read')

    def object_guard(self,guard,employee_id,identity,action,body,key):
        def checked():
            guard()
            with self.store.readonly() as db:
                row=access.employee(self.store,employee_id,identity['tenant_id'],db)
                prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                if prior and prior['id']!=employee_id:raise Conflict('办理记录对应员工不同，请重新打开原档案。')
                self.authority(row,identity,db,action,body,receipt=bool(prior))
            return identity
        return checked

    def context(self,identity,guard,action,body,reason,*,visible=False,targets=None):
        def before(_action,row,db,data=None):
            guard();self.authority(row,identity,db,action,body)
        def after(_action,row,data,db):
            result=deepcopy(data)
            audit=result.setdefault('office_employment_history',[])
            if len(audit)>=2000:raise Conflict('员工办理记录较多，请先安排归档；原记录继续保留。')
            old_events={x['id']:x for x in row['data'].get('employment_history',[])}
            previous_events=[deepcopy(old_events[x['id']]) for x in result.get('employment_history',[]) if x['id'] in old_events and x!=old_events[x['id']]]
            for event in result.get('employment_history',[]):
                if event['id'] not in old_events:event.update(actor_identity=actor_snapshot(identity),office_employee_visible=True)
            shared=visible or self.own(row,identity,db)
            for ref in set(result.get('originals',[]))-set(row['data'].get('originals',[])):
                original=self.store.get(ref,db)
                if original['kind']!='employee_original' or original['data'].get('employee_id')!=row['id']:raise Conflict('新原件归属待核对，请重新上传。')
                metadata={**original['data'],'office_employee_visible':shared}
                db.execute('UPDATE records SET data=? WHERE id=? AND version=1',(encoded(metadata),ref))
            changes={k:{'before':deepcopy(row['data'].get(k)),'after':deepcopy(result.get(k))} for k in PUBLIC if row['data'].get(k)!=result.get(k)}
            audit.append({'id':str(uuid4()),'at':timestamp(),'action':action,'native_action':_action,'actor':actor_snapshot(identity),'note':reason,
                'decision':getattr(body,'action',None) or getattr(body,'decision',None),'targets':deepcopy(targets or {}),
                'approval_reference':getattr(body,'approval_reference',''),'evidence_ids':[str(x) for x in getattr(body,'evidence_ids',[])],
                'changes':changes,'previous_events':previous_events,'source_version':row['version']})
            if not self.review(action,body):result['office_hr_fact_editors']=sorted(set(result.get('office_hr_fact_editors',[]))|{identity['username']})
            return result
        return access.office_scope(guard,before,after)

    def change(self,employee_id,action,body,request,identity):
        self.p.basic(identity);v=deepcopy(body.fields)
        if set(v)&{'key','version','confirmed','note','synthetic','employee_id'}:raise Conflict('请重新打开员工办理表单后提交。')
        targets={}
        for name in ('event_id','material_key','context_id'):
            # context_id is also a native MaterialDecision field.
            if name=='context_id' and action=='material':continue
            if name in v:targets[name]=v.pop(name)
        required={'assignment-correction':'event_id','assignment-cancel':'event_id','material':'material_key','cancel-context':'context_id'}.get(action)
        if set(targets)!=(set() if required is None else {required}):raise Conflict('请选择本次需要办理的任职或材料记录。')
        if required in {'event_id','context_id'}:
            try:targets[required]=str(UUID(str(targets[required])))
            except (ValueError,TypeError):raise Conflict('所选办理记录不正确，请重新打开。') from None
        if required=='material_key' and (not isinstance(targets[required],str) or not 1<=len(targets[required])<=40):raise Conflict('请选择清单内的材料。')
        values={**v,'key':self.key(identity,body.key),'version':body.version}
        if action!='task':values['confirmed']=True
        if action not in {'task','depart'}:values['note']=body.reason
        try:parsed=MODELS[action].model_validate(values)
        except ValidationError:raise Conflict('请核对员工办理日期、材料、批准依据和当前记录。') from None
        def perform(guard):
            scoped=self.object_guard(guard,employee_id,identity,action,parsed,parsed.key)
            with self.context(identity,scoped,action,parsed,body.reason,targets=targets):
                if action in self.handlers:return self.handlers[action](object_id=employee_id,body=parsed)
                if action=='probation':return self.native.probation(employee_id,parsed,identity['username'])
                if action=='assignment':return self.native.assignment(employee_id,parsed,identity['username'])
                if action=='assignment-correction':return self.native.correct(employee_id,targets['event_id'],parsed,identity['username'])
                if action=='assignment-cancel':return self.native.cancel(employee_id,targets['event_id'],parsed,identity['username'])
                if action=='catalog':return self.materials.catalog(employee_id,parsed,identity['username'])
                if action=='prepare-context':return self.materials.prepare_context(employee_id,parsed,identity['username'])
                if action=='cancel-context':return self.materials.cancel_context(employee_id,targets['context_id'],parsed,identity['username'])
                return self.materials.decision(employee_id,targets['material_key'],parsed,identity['username'])
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))
        return {'id':result['id'],'version':result['version']}

    def upload(self,employee_id,body,raw,visible,request,identity):
        def perform(guard):
            scoped=self.object_guard(guard,employee_id,identity,'upload',body,body.key)
            with self.context(identity,scoped,'upload',body,body.reason,visible=visible):return self.native.upload(employee_id,body,raw,identity['username'])
        return protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))

    def file_visible(self,row,ref,identity,db):
        if ref not in row['data'].get('originals',[]):return False
        if self.p.staff(identity,db):return True
        value=db.execute("SELECT json_extract(data,'$.office_employee_visible') FROM records WHERE id=? AND kind='employee_original' AND json_extract(data,'$.employee_id')=?",(ref,row['id'])).fetchone()
        return bool(value and value[0]==1)

    def checks(self,row,db):
        stage=self.materials.current_stage(row['data']);result=[]
        material=self.materials.assessment(row,stage,db)
        result.append({'key':'materials','ready':material['ready'],'message':material['message']})
        if stage in {'onboarding','offboarding'}:
            if self.domain.labor_contracts is None:result.append({'key':'labor','ready':False,'message':'劳动合同核对尚未连接，请联系人事经办检查。'})
            else:
                try:
                    labor=self.domain.labor_contracts.assessment(row['id'],stage,db)
                    result.append({'key':'labor','ready':labor['ready'],'exception':labor['exception'],'message':labor['message']})
                except (Conflict,Missing) as error:result.append({'key':'labor','ready':False,'message':str(error)})
        if stage=='offboarding':
            for key,count in [('assets',self.domain.outstanding(row['id'],db=db)),('accounts',self.domain.account_outstanding(row['id'],db=db))]:
                result.append({'key':key,'ready':count==0,'message':('尚有 '+str(count)+' 项待核对。') if count else '已登记事项已核对。'})
            linked=access.binding(db,row['id'])
            result.append({'key':'workbench-account','ready':not linked or not linked['data']['active'],'message':'请管理员解除工作台账号关联。' if linked and linked['data']['active'] else '工作台账号关联已解除或未分配。'})
            for key,native in [('expenses',self.domain.offboarding_expenses),('settlement',self.domain.offboarding_settlement)]:
                if native is None:result.append({'key':key,'ready':False,'message':'请连接对应财务核对后再完成离职。'});continue
                try:
                    checked=native.assessment(row,db);result.append({'key':key,'ready':checked['ready'],'message':'已登记财务事项已核对。' if checked['ready'] else '尚有财务事项待核对，请交财务经办处理。'})
                except (Conflict,Missing) as error:result.append({'key':key,'ready':False,'message':str(error)})
        return result

    def present(self,row,identity,db,*,stage=None,context_id=None):
        self.authority(row,identity,db,'read');staff=self.p.staff(identity,db);d=row['data']
        data={k:deepcopy(d.get(k)) for k in PUBLIC}
        if staff:data.update({k:deepcopy(d[k]) for k in HR_EXTRA if k in d})
        else:
            data['office_employment_history']=[{**{k:deepcopy(x[k]) for k in ('id','at','action','actor','changes')},
                'decision':x.get('decision') if x['action']=='probation' else None} for x in d.get('office_employment_history',[])]
            data['employment_history']=[{k:deepcopy(x[k]) for k in ('id','kind','status','effective_on','before','after') if k in x}
                for x in d.get('employment_history',[]) if x.get('office_employee_visible') is True]
        originals=[]
        for ref in d.get('originals',[]):
            if not self.file_visible(row,ref,identity,db):continue
            try:originals.append(self.native.original(row['id'],ref,db)[0])
            except (Conflict,Missing) as error:originals.append({'id':ref,'error':str(error)})
        result={'employee':{'id':row['id'],'version':row['version'],'data':data},'staff':staff,'originals':originals,'actions':[]}
        if staff and d.get('recruitment_candidate_id'):
            try:
                candidate=recruitment_scope.candidate(self.store,d['recruitment_candidate_id'],identity['tenant_id'],db)
                if candidate['data'].get('employee_id')!=row['id'] or candidate['data']['status']!='handed_off':raise Conflict('原招聘交接关系待核对。')
                result['recruitment_source']={'id':candidate['id'],'version':candidate['version'],'code':candidate['data']['code']}
            except (Conflict,Missing):result['recruitment_source_pending']=True
        available={'task':{'onboarding','offboarding'},'activate':{'onboarding'},'depart':{'active'},'finish':{'offboarding'},'probation':{'active'},
            'assignment':{'active'},'assignment-correction':{'active','offboarding','departed'},'assignment-cancel':{'active','offboarding'},'catalog':{'onboarding','active','offboarding'},
            'material':{'onboarding','active','offboarding'},'prepare-context':{'active','offboarding','departed'},'cancel-context':{'active','offboarding','departed'},'upload':{'onboarding','active','offboarding','departed'}}
        for action,states in available.items():
            if d['status'] not in states:continue
            if action=='probation' and d.get('probation_status')=='confirmed':continue
            try:self.authority(row,identity,db,action);result['actions'].append(action)
            except (Conflict,Missing):pass
        if staff:
            stage=stage or ('assignment' if context_id else self.materials.current_stage(d))
            result.update(stage=stage,context_id=context_id,assessment=self.materials.assessment(row,stage,db,context_id=context_id),
                checks=self.checks(row,db),corrections=self.native.correction_contexts(d))
            try:self.authority(row,identity,db,'material',SimpleNamespace(action='waive'));result['can_waive']=True
            except (Conflict,Missing):result['can_waive']=False
        return result

    def report_authority(self,report_id,employee_id,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.employee_id') AS employee,json_extract(data,'$.audience') AS audience FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=REPORT or meta['tenant']!=identity['tenant_id'] or meta['employee']!=employee_id:raise Missing('未找到本员工的报告。')
        row=access.employee(self.store,employee_id,identity['tenant_id'],db);self.authority(row,identity,db,'read')
        if meta['audience']!='self' and not self.p.staff(identity,db):raise Missing('该报告供人事岗位核对，请生成本人可见报告。')

    @staticmethod
    def display_change(value,key):
        if value is None:return '尚未登记'
        if key=='tasks':return '；'.join(name+'：'+('已核对' if done else '待核对') for name,done in value.items())
        if key=='status':return LABELS.get(value,'待核对')
        if key=='probation_status':return {'pending':'待核对','confirmed':'已转正'}.get(value,'待核对')
        return str(value)

    @staticmethod
    def action_label(event):
        if event['action']=='material':return {'accept':'核对已补材料','waive':'批准不需补收','followup':'安排材料补收','reopen':'重新核对材料'}.get(event.get('decision'),'核对员工材料')
        if event['action']=='probation':return '延长试用期' if event.get('decision')=='extend' else '确认转正'
        return ACTIONS.get(event['action'],'员工办理')

    def report(self,employee_id,body,request,identity):
        self.p.basic(identity);fields(body.fields,());key=self.key(identity,body.key)
        def report_guard(guard):
            def checked():
                guard()
                with self.store.readonly() as db:
                    self.authority(access.employee(self.store,employee_id,identity['tenant_id'],db),identity,db,'read')
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.report_authority(prior['id'],employee_id,identity,db)
            return checked
        def operation(db):
            row=access.employee(self.store,employee_id,identity['tenant_id'],db)
            if row['version']!=body.version:raise Conflict('员工档案已有变化，请刷新后生成新报告。')
            snapshot=self.present(row,identity,db);d=snapshot['employee']['data']
            rows=[['项目','内容'],['员工',d['name']],['工号',d['code']],['状态',LABELS[d['status']]],['岗位',d['role']],['部门',d.get('department') or '尚未登记'],
                ['地点',d.get('location') or '尚未登记'],['入职日期',d['start']],['试用期结束',d['probation_end']],['离职日期',d.get('end') or '尚未登记'],['原档案ID',row['id']],['原档案版本',row['version']]]
            history=[['日期','办理事项','办理人','说明','批准依据','依据原件']]+[[x['at'],self.action_label(x),x['actor']['display_name'],x.get('note','本人进度未列内部意见'),
                x.get('approval_reference',''),'；'.join(x.get('evidence_ids',[]))] for x in d.get('office_employment_history',[])]
            changes=[['日期','办理事项','变更字段','原值','新值']]+[[x['at'],self.action_label(x),
                {'status':'员工状态','role':'岗位','department':'部门','location':'地点','start':'入职日期','probation_end':'试用期结束','probation_status':'试用期状态','end':'离职日期','confirmed_on':'转正日期','tasks':'办理清单','name':'姓名','code':'工号'}.get(k,'员工资料'),
                self.display_change(v['before'],k),self.display_change(v['after'],k)] for x in d.get('office_employment_history',[]) for k,v in x.get('changes',{}).items()]
            sheets=[('员工办理汇总',rows),('处理历史',history),('修改前后',changes)]
            if snapshot.get('recruitment_source'):
                source=snapshot['recruitment_source'];rows.extend([['原招聘编号',source['code']],['原招聘记录ID',source['id']],['原招聘记录版本',source['version']]])
            elif snapshot.get('recruitment_source_pending'):rows.append(['原招聘关联','原交接关系待核对，保留原记录'])
            fact_names={'role':'岗位','department':'部门','location':'地点','probation_end':'试用期结束','probation_status':'试用期状态'}
            sheets.append(('原任职决定及更正',[['事项','生效日期','当前状态','原资料','新资料','批准依据','依据原件']]+[[
                {'probation.confirm':'确认转正','probation.extend':'延长试用期','assignment':'任职变更','assignment.correction':'任职更正'}.get(x['kind'],'任职办理'),
                x['effective_on'],{'scheduled':'待生效','blocked':'需重新核对','applied':'已生效','cancelled':'已取消'}.get(x['status'],'待核对'),
                '；'.join(fact_names.get(k,'任职资料')+'：'+self.display_change(v,k) for k,v in x.get('before',{}).items()),
                '；'.join(fact_names.get(k,'任职资料')+'：'+self.display_change(v,k) for k,v in x.get('after',{}).items()),x.get('approval_reference',''),
                '；'.join(x.get('evidence_ids',[]))] for x in d.get('employment_history',[])]))
            if snapshot['staff']:
                sheets.append(('当前阶段核对',[['核对事项','当前结果','说明']]+[[{'materials':'材料','labor':'劳动合同','assets':'物品归还','accounts':'办公账号','workbench-account':'工作台关联','expenses':'员工报销','settlement':'员工结算'}[x['key']],
                    '已核对' if x['ready'] else '待处理',x['message']] for x in snapshot['checks']]))
                sheets.append(('材料核对',[['阶段','材料','是否必需','当前结果']]+[[LABELS[stage],x['label'],'是' if x['required'] else '否',
                    '已核对' if x['ready'] else '待补充或重新核对'] for stage in STAGES for x in self.materials.assessment(row,stage,db)['items']]))
                catalogs=[*d.get('material_catalog_history',[]),*([d['material_catalog']] if d.get('material_catalog') else [])]
                for c in catalogs:self.materials.validate_catalog({'material_catalog':c})
                sheets.append(('材料清单修订',[['修订次序','核对日期','核对账号','批准依据','材料及阶段','修订说明','不另补收说明']]+[[
                    c['revision'],c['at'],c['actor'],c['approval_reference'],'；'.join(r['label']+'（'+('、'.join(LABELS[s] for s in r['stages']))+'）' for r in c['requirements']),
                    c['note'],c['empty_reason']] for c in catalogs]))
                material_history=[['清单或目标岗位','材料','日期','办理','办理账号','说明','批准依据']]
                sources=[('清单第 '+str(c['revision'])+' 次修订',c) for c in catalogs]+[(c['after']['role']+' · '+c['effective_on'],c) for c in d.get('assignment_material_contexts',{}).values()]
                for title,c in sources:
                    labels={r['key']:r['label'] for r in c['requirements']}
                    for material_key,entry in c['entries'].items():
                        for event in entry['history']:
                            material_history.append([title,labels.get(material_key,'原清单材料'),event['at'],{'accept':'已核对材料','waive':'批准不需补收','followup':'安排补收','reopen':'重新核对','assignment_adopt':'随任职决定生效'}.get(event['action'],'材料办理'),
                                event['actor'],event['note'],event.get('approval_reference','')])
                            if len(material_history)>49000:raise Conflict('材料历史较多，请分阶段安排完整归档后生成报告；原记录继续保留。')
                sheets.append(('材料办理历史',material_history))
            contents={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','员工办理中文报告').replace('采购、库存、应付、付款与总账报告','员工办理中文报告').encode('utf-8')}
            return self.p.insert(REPORT,{'tenant_id':identity['tenant_id'],'employee_id':employee_id,'source_version':row['version'],'at':timestamp(),
                'audience':'staff' if snapshot['staff'] else 'self','actor':actor_snapshot(identity),'reason':body.reason,'snapshot':snapshot,
                'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in contents.items()}},db)
        result=protected_write(self.auth,self.lock,request,identity,lambda guard:self.store.command(key,['employee.report',identity['tenant_id'],identity['username'],employee_id,body.model_dump(mode='json')],operation,guard=report_guard(guard)),extra_guard=lambda:self.p.basic(identity))
        return {'id':result['id'],'at':result['data']['at'],'source_version':result['data']['source_version']}
