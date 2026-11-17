"""Current-account recruitment with retained native evidence and atomic handoff.

Ordinary decision evidence is distinct from the password-protected private HR
store. No offers/messages are sent and no employee is activated by handoff.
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

from core import people_authority as access,recruitment_scope as scope
from core.attached_store import AttachedStore
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,timestamp
from core.erp_attribution_documents import workbook
from core.erp_office_people import iter_router_routes
from core.erp_office_policy import actor_snapshot
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import MAX_FILE_BYTES
from core.write_authority import protected_write
from people_domain.recruitment import Candidate,RealCandidate,InterviewSchedule,InterviewResult,OfferResult,Handoff,CloseCandidate
from people_domain.recruitment_evidence import OriginalUpload,EvidenceReconfirmation

REPORT='erp_recruitment_report'
REVIEWS={'interview-result','offer-result','reconfirm'}
MODELS={'interview':InterviewSchedule,'interview-result':InterviewResult,'offer-result':OfferResult,'handoff':Handoff,'close':CloseCandidate,'reconfirm':EvidenceReconfirmation}
STATES={'applied':'待安排面试','interviewing':'待面试结果','offer_pending':'待录用与答复','accepted':'待入职交接','handed_off':'已转入职清单','closed':'已结束'}
EVENTS={'registered':'登记候选人','application_corrected':'更正候选人资料','interview_scheduled':'安排面试','interview_passed':'审核面试通过',
    'interview_rejected':'审核面试未通过','offer_accepted':'审核录用及接受答复','offer_declined':'登记未接受录用','evidence_reconfirmed':'重新核对录用依据',
    'onboarding_handoff':'转入员工入职清单','closed':'结束招聘办理','original_uploaded':'补充普通办理依据'}
PURPOSES={'interview_result':'面试结果','offer_approval':'录用批准','offer_response':'候选人答复'}


class OfficeRecruitment:
    def __init__(self,people):
        self.p,self.office,self.store,self.auth,self.lock=people,people.office,people.store,people.auth,people.lock
        self.native=people.people.recruitment;self.evidence=self.native.evidence;self.handlers={}
        paths={'create':'','interview':'/{candidate_id}/interview','interview-result':'/{candidate_id}/interview-result',
            'offer-result':'/{candidate_id}/offer-result','handoff':'/{candidate_id}/handoff','close':'/{candidate_id}/close','reconfirm':'/{candidate_id}/evidence/reconfirm'}
        for action,path in paths.items():
            found=[r.endpoint for r in iter_router_routes(self.native.router) if getattr(r,'path',None)=='/api/people/recruitment'+path and 'POST' in (getattr(r,'methods',None) or set())]
            if len(found)!=1:raise ValueError('native recruitment action missing or ambiguous: '+action)
            self.handlers[action]=found[0]
        router=self.router=APIRouter(prefix='/api/erp/office/people/recruitment',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('')
        def records(request:Request,q:str=Query(default='',max_length=160),status:str='',legacy:bool=False,identity=Depends(auth.read)):
            self.require(identity)
            if legacy:self.p.functions.admin(identity)
            with self.store.readonly() as db:
                where="kind=? AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')||' '||json_extract(data,'$.role')),lower(?))>0";args=[self.native.kind,q.strip()]
                if legacy:
                    where+=" AND json_extract(data,'$.office_tenant_id') IS NULL AND id NOT IN (SELECT json_extract(data,'$.candidate_id') FROM records WHERE kind=?)";args.append(scope.SCOPE)
                else:
                    where+=" AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.candidate_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?))";args.extend((identity['tenant_id'],scope.SCOPE,identity['tenant_id']))
                if status:
                    if status not in STATES:raise Conflict('请选择有效的招聘阶段。')
                    where+=" AND json_extract(data,'$.status')=?";args.append(status)
                rows=db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 501',args).fetchall()
                if len(rows)>500:raise Conflict('候选人较多，请按编号、姓名、岗位或阶段缩小查询。')
                result=[]
                for raw in rows:
                    row=Store.row(raw)
                    if legacy:
                        if scope.tenant(row,db) is None:result.append({'record':{'id':row['id'],'version':row['version'],'data':{k:row['data'][k] for k in ('code','name','role','status')}}})
                    else:result.append(self.present(row,identity,db,detail=False))
            self.read_guard(request,identity)
            if legacy:self.p.functions.admin(identity)
            return {'items':result,'legacy':legacy,'mode':self.store.mode}

        @router.post('')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):return self.change(None,'create',body,request,identity)

        @router.get('/{candidate_id}')
        def detail(candidate_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with self.store.readonly() as db:result=self.present(scope.candidate(self.store,str(candidate_id),identity['tenant_id'],db),identity,db)
            self.read_guard(request,identity,str(candidate_id));return result

        @router.post('/{candidate_id}/adopt')
        def adopt(candidate_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            self.p.functions.admin(identity);fields(body.fields,())
            def operation(db):
                row=self.native.get(str(candidate_id),db)
                if row['version']!=body.version:raise Conflict('候选人记录已有变化，请刷新后核对。')
                if scope.tenant(row,db) is not None:raise Conflict('候选人已有公司分配，请保留原归属。')
                return self.p.insert(scope.SCOPE,{'tenant_id':identity['tenant_id'],'candidate_id':row['id'],'source_version':row['version'],
                    'source_sha256':sha256(encoded(row).encode()).hexdigest(),'actor':actor_snapshot(identity),'at':timestamp(),'reason':body.reason},db,'office-candidate:'+row['id'])
            return protected_write(auth,self.lock,request,identity,lambda guard:self.store.command(self.key(identity,body.key),['recruitment.adopt',identity['tenant_id'],identity['username'],str(candidate_id),body.model_dump(mode='json')],operation,guard=guard),extra_guard=lambda:self.p.functions.admin(identity))

        @router.post('/{candidate_id}/account')
        def account(candidate_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.bind(str(candidate_id),body,request,identity)

        @router.post('/{candidate_id}/actions/{action}')
        def change(candidate_id:UUID,action:Literal['edit','interview','interview-result','offer-result','handoff','close','reconfirm'],body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(str(candidate_id),action,body,request,identity)

        @router.post('/{candidate_id}/originals')
        async def upload(candidate_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),
                         x_evidence_purpose:str=Header(),x_confirm_ordinary_evidence:str=Header(),identity=Depends(auth.write)):
            self.require(identity)
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请选择普通招聘办理依据后上传。')
            if x_confirm_ordinary_evidence!='true':raise Conflict('请确认只提交普通办理依据；简历、证件、薪酬和健康材料使用受保护的人事资料入口。')
            try:body=OriginalUpload(key=self.key(identity,x_command_key),version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'),purpose=x_evidence_purpose,ordinary_confirmed=True)
            except (ValidationError,UnicodeError):raise Conflict('请核对原件用途、名称和上传说明。') from None
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>MAX_FILE_BYTES:raise HTTPException(413,'请选择不超过八兆的普通办理原件。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload,str(candidate_id),body,bytes(raw),request,identity)

        @router.get('/{candidate_id}/originals/{original_id}')
        def original(candidate_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with self.store.readonly() as db:
                row=scope.candidate(self.store,str(candidate_id),identity['tenant_id'],db);self.authority(row,identity,db,'read')
                metadata,raw=self.evidence.original(row,str(original_id),db)
            self.read_guard(request,identity,str(candidate_id))
            return Response(raw,media_type=metadata['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':metadata['sha256'],
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(metadata['filename'],safe='')})

        @router.post('/{candidate_id}/reports')
        def report(candidate_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):return self.report(str(candidate_id),body,request,identity)

        @router.get('/{candidate_id}/reports')
        def reports(candidate_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with self.store.readonly() as db:
                scope.candidate(self.store,str(candidate_id),identity['tenant_id'],db)
                rows=db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.candidate_id')=? ORDER BY rowid DESC LIMIT 201",(REPORT,identity['tenant_id'],str(candidate_id))).fetchall()
                if len(rows)>200:raise Conflict('招聘报告较多，请安排完整归档。')
                result={'items':[dict(row) for row in rows]}
            self.read_guard(request,identity,str(candidate_id));return result

        @router.get('/{candidate_id}/reports/{report_id}/{format}')
        def download(candidate_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            self.require(identity)
            with self.store.readonly() as db:
                self.report_authority(str(report_id),str(candidate_id),identity,db);file=self.store.get(str(report_id),db)['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (ValueError,TypeError,KeyError):raise Conflict('报告暂不可核对，请保留旧报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('报告完整性无法确认，请保留旧报告并重新生成。')
            self.read_guard(request,identity,str(candidate_id))
            with self.store.readonly() as db:self.report_authority(str(report_id),str(candidate_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('招聘录用报告-'+str(report_id)+'.'+format,safe='')})

    def key(self,identity,key):return 'office-recruitment:'+sha256(encoded([identity['tenant_id'],identity['username'],key]).encode()).hexdigest()
    def require(self,identity):
        self.p.basic(identity)
        if not self.p.staff(identity):raise Missing('请由已分配人事岗位的人员办理招聘。')

    def authority(self,row,identity,db,action,*,receipt=False):
        self.require(identity);scope.candidate(self.store,row['id'],identity['tenant_id'],db)
        if action=='read':return row
        previous=next((x.get('previous_status') for x in reversed(row['data']['history']) if x['action']=='closed'),None)
        review=action in REVIEWS or action=='close' and (row['data']['status']=='accepted' or row['data']['status']=='closed' and previous=='accepted')
        self.p.functions.require(identity,'people','reviewer' if review else 'operator',db)
        if review and not receipt:
            actors=scope.subjects(db,row['id'])|set(row['data'].get('office_fact_editors',[]))|{(row['data'].get('office_owner') or {}).get('actor')}
            if identity['username'] in actors:raise Conflict('本人对应候选人或本人准备依据的决定，请交由其他人事审批人核对。')
        linked=scope.binding(db,row['id'],identity['tenant_id'])
        if not receipt and linked and linked['data']['active'] and linked['data']['identity_fingerprint']!=scope.identity_fingerprint(row):raise Conflict('候选人姓名资料已更正，请管理员重核账号关联。')
        if action=='handoff' and not receipt:
            self.strict_basis(row,identity,db)
            if linked and linked['data']['active']:
                existing=access.mine(db,{'tenant_id':identity['tenant_id'],'username':linked['data']['actor']})
                if existing:raise Conflict('该账号已关联员工档案，请先由管理员核对原任职和账号关系，不重复建立员工关联。')
        return row

    def read_guard(self,request,identity,candidate_id=None):
        self.p.read_guard(request,identity);self.require(identity)
        if candidate_id:
            with self.store.readonly() as db:self.authority(scope.candidate(self.store,candidate_id,identity['tenant_id'],db),identity,db,'read')

    def object_guard(self,guard,candidate_id,identity,action,key):
        def checked():
            guard()
            with self.store.readonly() as db:
                prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                if candidate_id:
                    if prior and prior['id']!=candidate_id:raise Conflict('办理回执对应候选人不同，请打开原记录。')
                    self.authority(scope.candidate(self.store,candidate_id,identity['tenant_id'],db),identity,db,action,receipt=bool(prior))
                else:
                    self.require(identity);self.p.functions.require(identity,'people','operator',db)
                    if prior:self.authority(scope.candidate(self.store,prior['id'],identity['tenant_id'],db),identity,db,'read')
            return identity
        return checked

    def strict_basis(self,row,identity,db):
        basis=self.evidence.basis(row,db)
        if not all(basis['proofs'][purpose] for purpose in PURPOSES):raise Conflict('请补齐面试结果、录用批准和候选人答复原件，再由其他审批人重核录用依据。')
        source=self.evidence.source_event(row)
        decisions=[source]
        if source['action']!='evidence_reconfirmed':
            decisions.append(next(x for x in reversed(row['data']['history']) if x['action']=='interview_passed'))
        actors=scope.subjects(db,row['id'])|set(row['data'].get('office_fact_editors',[]))|{(row['data'].get('office_owner') or {}).get('actor')}
        for event in decisions:
            saved=event.get('actor_identity') or {}
            if event.get('office_reviewed') is not True or saved.get('actor')!=event.get('actor') or saved.get('tenant_id')!=identity['tenant_id'] or 'REVIEWER' not in saved.get('roles',[]):raise Conflict('原录用决定尚无当前账号下的独立核对记录，请由其他人事审批人重新核对三类依据。')
            if saved['actor'] in actors:raise Conflict('原核对人与候选人账号或事实提供人重合，请由其他审批人重新核对录用依据。')
        return basis

    def context(self,identity,guard,action,reason):
        def before(native_action,row,db,data=None):
            guard()
            if row is None:
                self.require(identity);self.p.functions.require(identity,'people','operator',db)
                result={**deepcopy(data),'office_schema':1,'office_tenant_id':identity['tenant_id'],'office_owner':actor_snapshot(identity),'office_fact_editors':[identity['username']]}
                result['history']=[{'action':'registered','actor':identity['username'],'actor_identity':actor_snapshot(identity),'on':self.native.today().isoformat(),'note':reason}]
                return result
            self.authority(row,identity,db,'read' if native_action=='recruitment-reuse' else action)
            if native_action=='recruitment-employee':
                return {**deepcopy(data),'office_tenant_id':identity['tenant_id'],'office_owner':actor_snapshot(identity),
                    'office_hr_fact_editors':sorted(set(row['data'].get('office_fact_editors',[]))|{identity['username']}|scope.subjects(db,row['id'])),
                    'office_employment_history':[{'id':str(uuid4()),'at':timestamp(),'action':'recruitment_handoff','actor':actor_snapshot(identity),'note':reason,
                        'changes':{'status':{'before':None,'after':'onboarding'}},'source_version':0,'recruitment_candidate_id':row['id']}]}
        def after(native_action,row,data,db):
            result=deepcopy(data)
            if not row['data'].get('office_schema'):result['office_legacy_source']=True
            result.update(office_schema=1,office_tenant_id=identity['tenant_id'])
            review=action in REVIEWS or action=='close' and row['data']['status']=='accepted'
            if not review:result['office_fact_editors']=sorted(set(result.get('office_fact_editors',[]))|{identity['username']})
            if action=='upload':self.native._history(result,'original_uploaded',identity['username'],self.native.today(),reason)
            if result['history']:
                result['history'][-1]['actor_identity']=actor_snapshot(identity)
                if review:result['history'][-1]['office_reviewed']=True
                if action=='close':result['history'][-1]['previous_status']=row['data']['status']
            if native_action=='recruitment-handoff':self.link_employee(row,result,identity,db,reason)
            return result
        return access.office_scope(guard,before,after)

    def link_employee(self,row,data,identity,db,reason):
        linked=scope.binding(db,row['id'],identity['tenant_id'])
        if not linked or not linked['data']['active'] or not linked['data']['link_on_handoff']:return
        subject=linked['data']['actor'];existing=access.mine(db,{'tenant_id':identity['tenant_id'],'username':subject})
        if existing:raise Conflict('候选人账号已有员工关联，请先核对；本次招聘与员工交接尚未保存。')
        employee=access.employee(self.store,data['employee_id'],identity['tenant_id'],db)
        if access.binding(db,employee['id']):raise Conflict('新员工已有账号关联，请保留原关系并检查。')
        authorization=linked['data']['history'][-1]
        self.p.insert(access.BINDING,{'tenant_id':identity['tenant_id'],'employee_id':employee['id'],'actor':subject,'display_name':linked['data']['display_name'],'active':True,
            'history':[{'at':timestamp(),'actor':actor_snapshot(identity),'previous_actor':None,'subject_actor':subject,'active':True,'reason':reason,
                'source_version':employee['version'],'source_sha256':sha256(encoded(employee).encode()).hexdigest(),
                'authorization_candidate_id':row['id'],'authorization_binding_id':linked['id'],'authorization_binding_version':linked['version'],
                'authorized_by':authorization['actor'],'authorization_reason':authorization['reason']}]},db,'office-employee-account:'+employee['id'])

    def change(self,candidate_id,action,body,request,identity):
        if action=='edit':return self.edit(candidate_id,body,request,identity)
        self.require(identity);v=deepcopy(body.fields)
        if set(v)&{'key','version','synthetic','confirmed','note','reason','evidence_mode'}:raise Conflict('请重新打开招聘办理表单后提交。')
        model=(RealCandidate if self.store.mode=='production' else Candidate) if action=='create' else MODELS[action]
        values={**v,'key':self.key(identity,body.key)}
        if action=='create':values.update(synthetic=self.store.mode!='production',evidence_mode='originals_required')
        else:
            values['version']=body.version
            values['reason' if action=='close' else 'note']=body.reason
            if action in {'handoff','close','reconfirm'}:values['confirmed']=True
        try:parsed=model.model_validate(values)
        except ValidationError:raise Conflict('请核对招聘日期、结果、录用答复及对应办理依据。') from None
        if action=='interview-result' and not parsed.evidence_ids:raise Conflict('请先选择面试结果普通原件，再审核本次结果。')
        if action=='offer-result' and (not parsed.acceptance_evidence_ids or parsed.result=='accepted' and not parsed.approval_evidence_ids):raise Conflict('请补齐本次录用批准及候选人答复原件，再登记结果。')
        def perform(guard):
            scoped=self.object_guard(guard,candidate_id,identity,action,parsed.key)
            with self.context(identity,scoped,action,body.reason):
                args={'body':parsed}
                if candidate_id:args.update(candidate_id=candidate_id,identity=identity)
                return self.handlers[action](**args)
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.require(identity))
        return {'id':result['id'],'version':result['version']}

    def edit(self,candidate_id,body,request,identity):
        self.require(identity);v=fields(body.fields,('name','role','applied_on','review_due','source_reference'),('name','role','applied_on','review_due','source_reference'))
        with self.store.readonly() as db:
            original=scope.candidate(self.store,candidate_id,identity['tenant_id'],db);self.authority(original,identity,db,'edit')
        model=RealCandidate if self.store.mode=='production' else Candidate
        try:parsed=model.model_validate({**v,'code':original['data']['code'],'key':self.key(identity,body.key),'synthetic':self.store.mode!='production','evidence_mode':original['data'].get('evidence_mode','reference_only')})
        except ValidationError:raise Conflict('请核对候选人姓名、岗位和跟进日期。') from None
        def change(row,db):
            data=self.native._editable(row,'applied');previous={k:deepcopy(data.get(k)) for k in v}
            data.update(parsed.model_dump(mode='json',exclude={'key','synthetic','code','evidence_mode'}))
            self.native._history(data,'application_corrected',identity['username'],self.native.today(),body.reason,previous=previous);return data
        def perform(guard):
            scoped=self.object_guard(guard,candidate_id,identity,'edit',parsed.key)
            with self.context(identity,scoped,'edit',body.reason):return self.store.change(candidate_id,body.version,'recruitment.edited',parsed.key,body.model_dump(mode='json'),access.wrap_change(change,'recruitment.edited'),guard=scoped)
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.require(identity));return {'id':result['id'],'version':result['version']}

    def upload(self,candidate_id,body,raw,request,identity):
        def perform(guard):
            scoped=self.object_guard(guard,candidate_id,identity,'upload',body.key)
            with self.context(identity,scoped,'upload',body.reason):return self.evidence.upload(candidate_id,body,raw,identity['username'])
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.require(identity));return {'id':result['id'],'version':result['version']}

    def bind(self,candidate_id,body,request,identity):
        self.p.functions.admin(identity)
        v=fields(body.fields,('actor','active','link_on_handoff','candidate_version'),('actor','active','link_on_handoff','candidate_version'))
        if not isinstance(v['actor'],str) or type(v['active']) is not bool or type(v['link_on_handoff']) is not bool or type(v['candidate_version']) is not int or v['candidate_version']<1 or v['link_on_handoff'] and not v['active']:raise Conflict('请核对账号、关联状态和转员工后的关联选择。')
        with self.p.functions.store.readonly() as db:principal=self.p.functions.known(v['actor'],identity['tenant_id'],db)
        def guard_case():
            self.p.functions.admin(identity)
            with self.store.readonly() as db:scope.candidate(self.store,candidate_id,identity['tenant_id'],db)
        def operation(db):
            row=scope.candidate(self.store,candidate_id,identity['tenant_id'],db)
            if row['version']!=v['candidate_version']:raise Conflict('候选人资料已变化，请刷新后核对账号。')
            if row['data']['status']=='handed_off':raise Conflict('已转员工，请在员工档案更正当前账号关联，保留原招聘关系。')
            participant=AttachedStore(db,self.p.functions.store)
            if participant.get(principal['id'])!=principal:raise Conflict('账号资料已更新，请重新选择。')
            prior=scope.binding(db,candidate_id,identity['tenant_id'])
            if (prior['version'] if prior else 0)!=body.version:raise Conflict('候选人账号关系已有变化，请刷新后核对。')
            if not v['active'] and (not prior or not prior['data']['active'] or prior['data']['actor']!=v['actor']):raise Conflict('未找到该账号的有效候选人关联。')
            event={'at':timestamp(),'actor':actor_snapshot(identity),'reason':body.reason,'previous_actor':prior['data']['actor'] if prior else None,
                'subject_actor':v['actor'],'active':v['active'],'link_on_handoff':v['link_on_handoff'],'source_version':row['version'],'identity_fingerprint':scope.identity_fingerprint(row)}
            data={'tenant_id':identity['tenant_id'],'candidate_id':candidate_id,'actor':v['actor'],'display_name':principal['data']['display_name'],'active':v['active'],
                'link_on_handoff':v['link_on_handoff'],'identity_fingerprint':scope.identity_fingerprint(row),'history':[*prior['data']['history'],event] if prior else [event]}
            if len(data['history'])>2000:raise Conflict('账号关系历史较多，请安排完整归档。')
            if prior:
                changed=db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(prior['version']+1,encoded(data),prior['id'],prior['version'])).rowcount
                if changed!=1:raise Conflict('账号关联刚被修改，请刷新。')
                self.store.event(db,prior['id'],'candidate.account.changed',prior['version']+1);return self.store.get(prior['id'],db)
            return self.p.insert(scope.BINDING,data,db,'office-candidate-account:'+candidate_id)
        return protected_write(self.auth,self.lock,request,identity,lambda guard:self.store.command(self.key(identity,body.key),['candidate.account',identity['tenant_id'],identity['username'],candidate_id,body.model_dump(mode='json')],operation,guard=guard),extra_guard=guard_case)

    def present(self,row,identity,db,*,detail=True):
        self.authority(row,identity,db,'read')
        if not detail:
            return {'record':{'id':row['id'],'version':row['version'],'kind':row['kind'],
                'data':{k:deepcopy(row['data'].get(k)) for k in ('code','name','role','status','applied_on','review_due')}},'actions':[]}
        names=('code','name','role','applied_on','review_due','source_reference','evidence_mode','status','interview_on','offer_due','handoff_due','accepted_on','employee_id','originals')
        d={k:deepcopy(row['data'].get(k)) for k in names}
        history_fields=('action','actor','actor_identity','office_reviewed','on','note','proofs','approval_reference','acceptance_reference','approval_proofs','acceptance_proofs','employee_code','employee_id','basis','previous_basis_sha256','previous','previous_status')
        d['history']=[{k:deepcopy(x[k]) for k in history_fields if k in x} for x in row['data']['history'] if x['action'] in EVENTS]
        result={'record':{'id':row['id'],'version':row['version'],'kind':row['kind'],'data':d},'actions':[],'employee':None}
        linked=scope.binding(db,row['id'],identity['tenant_id'])
        result['account_needs_recheck']=bool(linked and linked['data']['active'] and linked['data']['identity_fingerprint']!=scope.identity_fingerprint(row))
        if d.get('employee_id'):
            try:
                employee=access.employee(self.store,d['employee_id'],identity['tenant_id'],db)
                if employee['data'].get('recruitment_candidate_id')!=row['id']:raise Conflict('原员工招聘关联待核对。')
                result['employee']=access.public_employee(employee)
            except (Conflict,Missing):result['employee_link_pending']=True
        choices={'applied':['edit','interview','upload','close'],'interviewing':['interview-result','upload','close'],
            'offer_pending':['offer-result','upload','close'],'accepted':['reconfirm','handoff','upload','close'],'handed_off':[],'closed':[]}[d['status']]
        for action in choices:
            if action=='interview-result' and d['interview_on']>self.native.today().isoformat():continue
            try:self.authority(row,identity,db,action);result['actions'].append(action)
            except (Conflict,Missing):pass
        if 'ADMIN' in identity['roles']:result['binding']=linked
        if detail:
            originals=[]
            for ref in self.evidence.original_ids(row):
                try:originals.append(self.evidence.original(row,ref,db)[0])
                except (Conflict,Missing) as error:originals.append({'id':ref,'error':str(error)})
            result['originals']=originals
            try:
                basis=self.evidence.basis(row,db);frozen,receipt,status=self.evidence.snapshot(row,basis)
                result['basis']={'ready':True,'all_originals':all(basis['proofs'][p] for p in PURPOSES),'source_event_sha256':basis['source_event_sha256'],
                    'evidence_mode':basis['evidence_mode'],'proofs':deepcopy(basis['proofs']),'receipt':receipt,'snapshot_status':status,'recorded_basis':frozen}
            except (Conflict,Missing) as error:
                result['basis']={'ready':False,'message':str(error)}
                try:result['basis']['source_event_sha256']=sha256(encoded(self.evidence.source_event(row)).encode()).hexdigest()
                except Conflict:pass
            if d['status']=='accepted':
                try:self.strict_basis(row,identity,db);result['basis'].update(handoff_ready=True,handoff_message='当前独立核对记录可用于建立入职清单。')
                except (Conflict,Missing) as error:result['basis'].update(handoff_ready=False,handoff_message=str(error))
        return result

    def report_authority(self,report_id,candidate_id,identity,db):
        self.require(identity);scope.candidate(self.store,candidate_id,identity['tenant_id'],db)
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.candidate_id') AS subject FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=REPORT or meta['tenant']!=identity['tenant_id'] or meta['subject']!=candidate_id:raise Missing('未找到本候选人的招聘报告。')

    def report(self,candidate_id,body,request,identity):
        self.require(identity);fields(body.fields,());key=self.key(identity,body.key)
        def report_guard(guard):
            def checked():
                guard()
                with self.store.readonly() as db:
                    self.authority(scope.candidate(self.store,candidate_id,identity['tenant_id'],db),identity,db,'read')
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.report_authority(prior['id'],candidate_id,identity,db)
            return checked
        def operation(db):
            row=scope.candidate(self.store,candidate_id,identity['tenant_id'],db)
            if row['version']!=body.version:raise Conflict('招聘记录已有变化，请刷新后生成新报告。')
            snapshot=self.present(row,identity,db);d=snapshot['record']['data'];basis=snapshot['basis']
            # Identity management is ADMIN-only and is never copied into an HR report.
            snapshot.pop('binding',None)
            rows=[['项目','内容'],['候选人',d['name']],['候选人编号',d['code']],['岗位',d['role']],['当前阶段',STATES[d['status']]],['登记日期',d['applied_on']],
                ['初次核对日期',d['review_due']],['人才来源编号',d.get('source_reference') or '未登记外部来源编号'],['原记录ID',row['id']],['原记录版本',row['version']],
                ['员工关联',snapshot['employee']['data']['code'] if snapshot['employee'] else '原员工关系待核对' if snapshot.get('employee_link_pending') else '尚未转入员工'],
                ['录用依据',('三类原件已核对' if basis['all_originals'] else '原记录仅有部分或编号依据') if basis['ready'] else basis['message']]]
            if basis.get('handoff_message'):rows.append(['当前交接需核对事项',basis['handoff_message']])
            history=[['日期','办理','办理账号','说明','录用批准编号','候选人答复编号']]+[[x['on'],EVENTS.get(x['action'],'招聘办理'),(x.get('actor_identity') or {}).get('display_name',x.get('actor','原记录未分列')),
                x['note'],x.get('approval_reference',''),x.get('acceptance_reference','')] for x in d['history']]
            originals=[['用途','原件名称','原件ID','上传日期','上传说明']]+[[PURPOSES[x['purpose']],x['filename'],x['id'],x['at'],x['reason']] for x in snapshot['originals'] if 'error' not in x]
            sheets=[('招聘录用汇总',rows),('办理与审批历史',history),('普通办理原件',originals)]
            if basis['ready']:
                sheets.append(('录用交接依据',[['用途','依据原件','原件ID']]+[[PURPOSES[p],x['filename'],x['id']] for p,values in basis['proofs'].items() for x in values]))
            contents={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','招聘录用中文报告').replace('采购、库存、应付、付款与总账报告','招聘录用中文报告').encode('utf-8')}
            return self.p.insert(REPORT,{'tenant_id':identity['tenant_id'],'candidate_id':candidate_id,'source_version':row['version'],'at':timestamp(),'actor':actor_snapshot(identity),
                'reason':body.reason,'snapshot':snapshot,'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in contents.items()}},db)
        result=protected_write(self.auth,self.lock,request,identity,lambda guard:self.store.command(key,['recruitment.report',identity['tenant_id'],identity['username'],candidate_id,body.model_dump(mode='json')],operation,guard=report_guard(guard)),extra_guard=lambda:self.require(identity))
        return {'id':result['id'],'source_version':result['data']['source_version'],'at':result['data']['at']}
