"""Company-scoped allowance ledger UI over existing native proofs and attribution."""
import base64
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from urllib.parse import quote,unquote
from uuid import UUID

from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core import people_authority as access
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,timestamp
from core.erp_attribution_documents import workbook
from core.erp_office_people import iter_router_routes
from core.erp_office_policy import actor_snapshot
from core.record_evidence import RecordEvidence,EvidenceUpload
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import validate_file,MAX_FILE_BYTES
from core.write_authority import protected_write
from people_domain.leave_balances import Account,RealAccount,EvidenceAction,Adjustment,Disposition,Allocation,Reconciliation,text_days

REPORT='erp_leave_balance_report'
REVIEWS={'approve','adjust','credit-review','exclude','release-allocation','release-exclusion','reconcile','close','reopen'}
MODELS={'approve':EvidenceAction,'adjust':Adjustment,'credit-review':EvidenceAction,'allocate':Allocation,'exclude':Disposition,
    'release-allocation':EvidenceAction,'release-exclusion':EvidenceAction,'reconcile':Reconciliation,'close':Reconciliation,'reopen':EvidenceAction}
STATES={'draft':'待核准额度','approved':'办理中','closed':'已关账'}
EVENTS={'draft':'登记待核准额度','edited':'更正待核准额度','approved':'核准额度','adjusted':'调整额度','credit.evidence-reviewed':'重新核对额度依据',
    'allocation.reviewed':'核对请假归属','source.excluded':'登记未计入依据','allocation.released':'解除归属','exclusion.released':'解除排除',
    'reconciled':'确认余额核对','closed':'确认关账','reopened':'重开更正','original.uploaded':'补充额度依据'}


class LeaveEvidenceStore:
    def __init__(self,office,identity,reason,visible):self.office,self.identity,self.reason,self.visible=office,identity,reason,visible
    def __getattr__(self,name):return getattr(self.office.store,name)
    def change(self,object_id,version,action,key,payload,change,*,guard=None):
        def mutate(row,db):
            self.office.authority(row,self.identity,db,'upload')
            data=change(row,db)
            data.setdefault('history',[]).append(self.office.native.event('original.uploaded',self.identity['username'],self.reason))
            return self.office.after(row,data,db,self.identity,'upload',self.visible)
        return self.office.store.change(object_id,version,action,key,payload,mutate,guard=guard)


class OfficeLeave:
    def __init__(self,people):
        self.p,self.office,self.store,self.auth,self.lock=people,people.office,people.store,people.auth,people.lock
        self.native=people.people.leave_balances;self.handlers={}
        paths={'create':'','approve':'/{object_id}/approve','adjust':'/{object_id}/adjust','credit-review':'/{object_id}/credits/{credit_id}/evidence-review',
            'allocate':'/{object_id}/allocations','exclude':'/{object_id}/exclude','release-allocation':'/{object_id}/allocations/{request_id}/release',
            'release-exclusion':'/{object_id}/exclusions/{request_id}/release','reconcile':'/{object_id}/reconcile','close':'/{object_id}/close','reopen':'/{object_id}/reopen'}
        for action,path in paths.items():
            found=[r.endpoint for r in iter_router_routes(self.native.router) if getattr(r,'path',None)=='/api/people/leave-balances'+path and 'POST' in (getattr(r,'methods',None) or set())]
            if len(found)!=1:raise ValueError('native allowance command missing or ambiguous: '+action)
            self.handlers[action]=found[0]
        router=self.router=APIRouter(prefix='/api/erp/office/people/leave-balances',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('')
        def records(request:Request,q:str=Query(default='',max_length=160),year:int|None=Query(default=None,ge=1900,le=2200),employee_id:UUID|None=None,identity=Depends(auth.read)):
            self.p.basic(identity);staff=self.p.staff(identity)
            with self.store.readonly() as db:
                where="kind=? AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?) AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.label')),lower(?))>0"
                args=[self.native.kind,identity['tenant_id'],q.strip()]
                if staff:
                    where+=" AND json_extract(data,'$.employee_id') IN (SELECT id FROM records WHERE kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?)))";args.extend((identity['tenant_id'],access.SCOPE,identity['tenant_id']))
                else:
                    own=access.mine(db,identity);where+=" AND json_extract(data,'$.employee_id')=?";args.append(own['data']['employee_id'] if own else '')
                if employee_id:where+=" AND json_extract(data,'$.employee_id')=?";args.append(str(employee_id))
                if year:where+=" AND json_extract(data,'$.starts_on')<=? AND json_extract(data,'$.ends_on')>=?";args.extend((f'{year:04d}-12-31',f'{year:04d}-01-01'))
                rows=db.execute('SELECT * FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 501',args).fetchall()
                if len(rows)>500:raise Conflict('额度账户较多，请按年份、编号或假类缩小查询。')
                result={'items':[self.present(Store.row(row),identity,db,detail=False) for row in rows]}
            self.read_guard(request,identity,staff=staff)
            for item in result['items']:self.check_read(item['record']['id'],identity)
            return result

        @router.get('/{object_id}')
        def detail(object_id:UUID,request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:result=self.present(self.native.get(str(object_id),db),identity,db)
            self.read_guard(request,identity,str(object_id),result['staff']);return result

        @router.post('')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(None,'create',body,request,identity)

        @router.post('/{object_id}/actions/{action}')
        def change(object_id:UUID,action:Literal['edit','approve','adjust','credit-review','allocate','exclude','release-allocation','release-exclusion','reconcile','close','reopen'],body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(str(object_id),action,body,request,identity)

        @router.post('/{object_id}/originals')
        async def upload(object_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),
                         x_employee_visible:bool=Header(default=False),identity=Depends(auth.write)):
            self.p.basic(identity)
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请选择本额度账户的依据文件后上传。')
            try:body=EvidenceUpload(key=self.key(identity,x_command_key),version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对额度依据名称和上传说明。') from None
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>MAX_FILE_BYTES:raise HTTPException(413,'请上传不超过八兆的额度依据文件。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload,str(object_id),body,bytes(raw),x_employee_visible,request,identity)

        @router.get('/{object_id}/originals/{original_id}')
        def original(object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                row=self.native.get(str(object_id),db);self.authority(row,identity,db,'read')
                if not self.file_visible(row,str(original_id),identity,db):raise Missing('该依据未向本人提供，请联系人事经办核对。')
                meta,raw=self.native.files.read(row['id'],str(original_id),db)
            self.read_guard(request,identity,str(object_id))
            with self.store.readonly() as db:
                if not self.file_visible(self.native.get(str(object_id),db),str(original_id),identity,db):raise Missing('依据可见范围已有变化，请重新打开。')
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':meta['sha256'],
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        @router.post('/{object_id}/reports')
        def report(object_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):return self.report(str(object_id),body,request,identity)

        @router.get('/{object_id}/reports')
        def reports(object_id:UUID,request:Request,identity=Depends(auth.read)):
            self.p.basic(identity);staff=self.p.staff(identity)
            with self.store.readonly() as db:
                self.authority(self.native.get(str(object_id),db),identity,db,'read')
                rows=db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.audience') AS audience FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.account_id')=? ORDER BY rowid DESC LIMIT 201",(REPORT,identity['tenant_id'],str(object_id))).fetchall()
                if len(rows)>200:raise Conflict('本额度账户报告较多，请安排完整归档。')
                result={'items':[dict(row) for row in rows if staff or row['audience']=='self']}
            self.read_guard(request,identity,str(object_id),staff);return result

        @router.get('/{object_id}/reports/{report_id}/{format}')
        def download(object_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                self.report_authority(str(report_id),str(object_id),identity,db);file=self.store.get(str(report_id),db)['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (KeyError,TypeError,ValueError):raise Conflict('报告内容暂不可核对，请保留旧报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('报告完整性无法确认，请保留旧报告并重新生成。')
            self.read_guard(request,identity,str(object_id))
            with self.store.readonly() as db:self.report_authority(str(report_id),str(object_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('假额核对报告-'+str(report_id)+'.'+format,safe='')})

    def key(self,identity,key):return 'office-leave:'+sha256(encoded([identity['tenant_id'],identity['username'],key]).encode()).hexdigest()
    def own(self,row,identity,db):
        linked=access.mine(db,identity)
        return bool('BUSINESS_USER' in identity['roles'] and linked and linked['data']['employee_id']==row['data']['employee_id'])

    def authority(self,row,identity,db,action,*,receipt=False):
        self.p.basic(identity)
        if row['kind']!=self.native.kind or row['data'].get('office_tenant_id') not in {None,identity['tenant_id']}:raise Missing('未找到当前公司的额度账户。')
        person=access.employee(self.store,row['data']['employee_id'],identity['tenant_id'],db)
        own=self.own(row,identity,db)
        if not own and not self.p.staff(identity,db):raise Missing('未找到本人可查看的额度账户。')
        if action=='read' or action=='upload' and own:return person
        self.p.functions.require(identity,'people','reviewer' if action in REVIEWS else 'operator',db)
        if not receipt and action in REVIEWS:
            owners=access.subject_actors(db,person['id'])|set(row['data'].get('office_fact_editors',[]))|{(row['data'].get('office_owner') or {}).get('actor')}
            if identity['username'] in owners:raise Conflict('本人额度或本人准备依据的账户，请交由其他人事审批人核对。')
        return person

    def check_read(self,object_id,identity):
        with self.store.readonly() as db:self.authority(self.native.get(object_id,db),identity,db,'read')

    def read_guard(self,request,identity,object_id=None,staff=None):
        self.p.read_guard(request,identity)
        if staff is not None:self.p.audience_guard(identity,staff)
        if object_id:self.check_read(object_id,identity)

    def object_guard(self,guard,object_id,identity,action,key,employee_id=None):
        def checked():
            guard()
            with self.store.readonly() as db:
                if object_id is None:
                    self.p.functions.require(identity,'people','operator',db);access.employee(self.store,employee_id,identity['tenant_id'],db)
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.authority(self.native.get(prior['id'],db),identity,db,'read')
                else:
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior and prior['id']!=object_id:raise Conflict('办理回执对应账户不同，请重新打开原账户。')
                    self.authority(self.native.get(object_id,db),identity,db,action,receipt=bool(prior))
            return identity
        return checked

    def after(self,row,data,db,identity,action,visible=False):
        result=deepcopy(data)
        if not row['data'].get('office_schema'):result['office_legacy_source']=True
        result.update(office_schema=1,office_tenant_id=identity['tenant_id'])
        if action not in REVIEWS:result['office_fact_editors']=sorted(set(result.get('office_fact_editors',[]))|{identity['username']})
        if result.get('history'):
            result['history'][-1].update(actor_identity=actor_snapshot(identity),office_employee_visible=action in {'approve','adjust','allocate','exclude','release-allocation','release-exclusion','reconcile','close','reopen'} or action=='upload' and visible)
        return result

    def context(self,identity,guard,action,body):
        def before(native_action,row,db,data=None):
            guard()
            if row is None:
                self.p.functions.require(identity,'people','operator',db);access.employee(self.store,data['employee_id'],identity['tenant_id'],db)
                if native_action=='leave-created':
                    result={**deepcopy(data),'office_schema':1,'office_tenant_id':identity['tenant_id'],'office_owner':actor_snapshot(identity),'office_fact_editors':[identity['username']]}
                    result['history'][-1].update(actor_identity=actor_snapshot(identity),office_employee_visible=False);return result
                return data
            self.authority(row,identity,db,'read' if native_action=='leave-reuse' else action)
            if native_action!='leave-reuse' and action in {'allocate','exclude'}:
                source=self.p.native.get(str(body.request_id),db);self.p.time_authority(source,identity,db,'read')
            if native_action!='leave-reuse' and action in {'reconcile','close'}:self.check_scope(self.native.inspect(row,db),identity,db)
        return access.office_scope(guard,before,lambda native_action,row,data,db:self.after(row,data,db,identity,action))

    def check_scope(self,check,identity,db):
        for item in check['sources']:
            if item.get('source'):
                if item['source']['data']['employee_id']!=check['record']['data']['employee_id']:raise Conflict('请假来源与额度员工不一致，请由人事经办核对。')
                self.p.time_authority(item['source'],identity,db,'read')
            for peer in item.get('global_allocations',[]):
                account=self.native.get(peer['account_id'],db);self.authority(account,identity,db,'read')
                if account['data']['employee_id']!=check['record']['data']['employee_id']:raise Conflict('同一请假存在归属待核对的账户，请先更正原归属。')

    def change(self,object_id,action,body,request,identity):
        if action=='edit':return self.edit(object_id,body,request,identity)
        self.p.basic(identity);v=deepcopy(body.fields)
        if set(v)&{'key','version','synthetic','confirmed','note'}:raise Conflict('请重新打开额度办理表单后提交。')
        target_name='credit_id' if action=='credit-review' else 'request_id' if action.startswith('release-') else None
        target=v.pop(target_name,None) if target_name else None
        if target_name:
            try:target=str(UUID(str(target)))
            except (ValueError,TypeError):raise Conflict('请选择本账户的原批准、归属或排除记录。') from None
        model=(RealAccount if self.store.mode=='production' else Account) if action=='create' else MODELS[action]
        values={**v,'key':self.key(identity,body.key),'note':body.reason}
        if action=='create':values['synthetic']=self.store.mode!='production'
        else:values.update(version=body.version,confirmed=True)
        try:parsed=model.model_validate(values)
        except ValidationError:raise Conflict('请核对额度期间、天数、请假来源及批准依据。') from None
        def perform(guard):
            scoped=self.object_guard(guard,object_id,identity,action,parsed.key,str(parsed.employee_id) if action=='create' else None)
            with self.context(identity,scoped,action,parsed):
                args={'body':parsed,'identity':identity}
                if object_id:args['object_id']=object_id
                if target_name:args[target_name]=target
                return self.handlers[action](**args)
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))
        return {'id':result['id'],'version':result['version']}

    def edit(self,object_id,body,request,identity):
        self.p.basic(identity)
        v=fields(body.fields,('label','starts_on','ends_on','opening_days','reference'),('label','starts_on','ends_on','opening_days','reference'))
        with self.store.readonly() as db:
            current=self.native.get(object_id,db);self.authority(current,identity,db,'edit')
        model=RealAccount if self.store.mode=='production' else Account
        try:parsed=model.model_validate({**v,'code':current['data']['code'],'employee_id':current['data']['employee_id'],'key':self.key(identity,body.key),'note':body.reason,'synthetic':self.store.mode!='production'})
        except ValidationError:raise Conflict('请核对修改后的假类、期间、天数和批准依据。') from None
        def change(row,db):
            data=self.native.editable(row,'draft');person=access.employee(self.store,data['employee_id'],identity['tenant_id'],db)
            if parsed.ends_on.isoformat()<person['data']['start']:raise Conflict('额度期间在入职之前，请核对实际期间。')
            label=self.native.label(parsed.label)
            for peer in self.native.accounts(db):
                d=peer['data']
                if peer['id']!=row['id'] and d['employee_id']==data['employee_id'] and d['normalized_label']==label and d['starts_on']<=parsed.ends_on.isoformat() and parsed.starts_on.isoformat()<=d['ends_on']:raise Conflict('同一假类及期间已有账户，请核对原账户，不重复增加额度。')
            names=('label','starts_on','ends_on','opening_days','reference','note');previous={k:deepcopy(data[k]) for k in names}
            data.update(parsed.model_dump(mode='json',exclude={'key','synthetic','employee_id','code'}),normalized_label=label)
            data['opening_days']=text_days(parsed.opening_days)
            data['history'].append(self.native.event('edited',identity['username'],body.reason,previous=previous));return data
        def perform(guard):
            scoped=self.object_guard(guard,object_id,identity,'edit',parsed.key)
            with self.context(identity,scoped,'edit',parsed):return self.store.change(object_id,body.version,'leave-balance.edited',parsed.key,body.model_dump(mode='json'),access.wrap_change(change,'leave-balance.edited'),guard=scoped)
        result=protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))
        return {'id':result['id'],'version':result['version']}

    def upload(self,object_id,body,raw,visible,request,identity):
        with self.store.readonly() as db:
            row=self.native.get(object_id,db);self.authority(row,identity,db,'upload');visible=visible or self.own(row,identity,db)
        files=RecordEvidence(LeaveEvidenceStore(self,identity,body.reason,visible),self.native.kind,self.lock,
            upload_guard=self.native.upload_guard,validator=lambda name,content:{**validate_file(name,content),'office_employee_visible':visible})
        result=protected_write(self.auth,self.lock,request,identity,lambda guard:files.upload(object_id,body,raw,identity['username'],
            guard=self.object_guard(guard,object_id,identity,'upload',body.key)),extra_guard=lambda:self.p.basic(identity))
        return {'id':result['id'],'version':result['version']}

    def file_visible(self,row,ref,identity,db):
        if ref not in row['data'].get('originals',[]):return False
        if self.p.staff(identity,db):return True
        meta=db.execute("SELECT json_extract(data,'$.office_employee_visible') FROM records WHERE id=? AND kind=? AND json_extract(data,'$.owner_id')=?",(ref,self.native.kind+'_original',row['id'])).fetchone()
        return bool(meta and meta[0]==1)

    def scoped_history(self,value,employee_id,identity,db):
        """Historical native snapshots keep their own company/employee boundary."""
        if isinstance(value,list):return [self.scoped_history(x,employee_id,identity,db) for x in value]
        if not isinstance(value,dict):return deepcopy(value)
        try:
            if value.get('kind')=='time_request':
                if value['data']['employee_id']!=employee_id:raise Missing('原来源归属待核对。')
                self.p.time_authority(value,identity,db,'read')
            if 'account_id' in value:
                account=self.native.get(value['account_id'],db);self.authority(account,identity,db,'read')
                if account['data']['employee_id']!=employee_id:raise Missing('原账户归属待核对。')
        except (Conflict,Missing,KeyError,TypeError):return {'source_unavailable':True}
        return {k:self.scoped_history(v,employee_id,identity,db) for k,v in value.items()}

    def present(self,row,identity,db,*,detail=True):
        employee=self.authority(row,identity,db,'read');staff=self.p.staff(identity,db);d=row['data'];check=self.native.inspect(row,db)
        data=self.scoped_history(d,d['employee_id'],identity,db) if staff else {k:deepcopy(d[k]) for k in ('code','employee_id','label','starts_on','ends_on','opening_days','status')}
        if not staff:data['history']=[{k:deepcopy(x[k]) for k in ('action','on','at','actor_identity') if k in x} for x in d['history'] if x.get('office_employee_visible') is True]
        result={'record':{'id':row['id'],'version':row['version'],'kind':row['kind'],'data':data},'employee':access.public_employee(employee),'staff':staff,
            'balance':deepcopy(check['balance']),'issues':list(check['issues']),'fingerprint':check['fingerprint'],'reconciliation_current':check['reconciliation_current'],
            'close_review_current':check['close_review_current'],'actions':[]}
        try:self.check_scope(check,identity,db)
        except (Conflict,Missing):
            result['issues'].append('来源归属或可见范围待核对，请联系人事经办处理。')
            result['balance'].update(verified=False,available_days=None,remaining_days=None)
            result.update(reconciliation_current=False,close_review_current=False)
        choices=['upload','edit','approve'] if d['status']=='draft' else ['upload','adjust','credit-review','allocate','exclude','release-allocation','release-exclusion','reconcile','close'] if d['status']=='approved' else ['reopen']
        for action in choices:
            try:self.authority(row,identity,db,action);result['actions'].append(action)
            except (Conflict,Missing):pass
        if detail:
            result['originals']=[x for x in check['originals'] if self.file_visible(row,x['id'],identity,db)]
            result['sources']=[]
            for item in check['sources']:
                safe={k:deepcopy(item[k]) for k in ('request_id','disposition','problems','source_version','quantity') if k in item};safe['peers']=[]
                allocation=d['allocations'].get(item['request_id']);exclusion=d['exclusions'].get(item['request_id'])
                selected=allocation if allocation and allocation['state']=='active' else exclusion if exclusion and exclusion['state']=='active' else None
                safe.update(account_days=allocation['days'] if allocation and allocation['state']=='active' else '',
                    account_stage=allocation['stage'] if allocation and allocation['state']=='active' else None,
                    basis_reference=selected.get('reference','') if selected and staff else '',basis_note=selected.get('note','') if selected and staff else '')
                try:
                    if item.get('source'):
                        if item['source']['data']['employee_id']!=d['employee_id']:raise Missing('原请假员工归属待核对。')
                        safe['source']=self.p.present(item['source'],identity,db)['record']
                    for peer in item.get('global_allocations',[]):
                        account=self.native.get(peer['account_id'],db);self.authority(account,identity,db,'read')
                        if account['data']['employee_id']!=d['employee_id']:raise Missing('原账户员工归属待核对。')
                        safe['peers'].append({'account_id':account['id'],'code':account['data']['code'],'label':account['data']['label'],'days':peer['allocation']['days'],'stage':peer['allocation']['stage']})
                except (Conflict,Missing):
                    safe={'request_id':item['request_id'],'disposition':item['disposition'],'problems':['来源归属或可见范围待核对，请联系人事经办处理。'],'peers':[],
                        'account_days':'','account_stage':None,'basis_reference':'','basis_note':''}
                    result['issues'].append(safe['problems'][0]);result['balance'].update(verified=False,available_days=None,remaining_days=None)
                result['sources'].append(safe)
        result['allocation_open']=d['status']=='approved' and result['balance']['verified']
        return result

    def report_authority(self,report_id,object_id,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.account_id') AS subject,json_extract(data,'$.audience') AS audience FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=REPORT or meta['tenant']!=identity['tenant_id'] or meta['subject']!=object_id:raise Missing('未找到本额度账户的报告。')
        self.authority(self.native.get(object_id,db),identity,db,'read')
        if meta['audience']!='self' and not self.p.staff(identity,db):raise Missing('该报告供人事岗位核对，请生成本人可见报告。')

    def report(self,object_id,body,request,identity):
        self.p.basic(identity);fields(body.fields,());key=self.key(identity,body.key)
        def report_guard(guard):
            def checked():
                guard()
                with self.store.readonly() as db:
                    self.authority(self.native.get(object_id,db),identity,db,'read')
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.report_authority(prior['id'],object_id,identity,db)
            return checked
        def operation(db):
            row=self.native.get(object_id,db)
            if row['version']!=body.version:raise Conflict('额度账户已有变化，请刷新后生成新报告。')
            snapshot=self.present(row,identity,db);d=snapshot['record']['data'];b=snapshot['balance'];employee=snapshot['employee']['data']
            rows=[['项目','内容'],['员工',employee['name']],['工号',employee['code']],['账户',d['code']],['假类',d['label']],['期间',d['starts_on']+' 至 '+d['ends_on']],
                ['状态',STATES[d['status']]],['核准天数',b['approved_days']],['实际已用天数',b['used_days']],['已批准占用天数',b['reserved_days']],
                ['可继续分配天数',b['available_days'] if snapshot['allocation_open'] else '已关账，保留原余量' if d['status']=='closed' else '待核对或待核准，不确认可用'],
                ['账面未用余量',b['ledger_remaining_days']],
                ['原账户ID',row['id']],['原账户版本',row['version']],['核对事项','；'.join(snapshot['issues']) or '当前资料已核对']]
            sources=[['请假编号','原单ID','原单版本','请假天数','本账户处理','本账户计入天数','计入依据','排除原因','核对依据编号','重复占用核对','需处理事项']]+[[x.get('source',{}).get('data',{}).get('code','来源待核对'),x['request_id'],x.get('source_version',''),x.get('quantity',''),
                {'assigned':'已归属','excluded':'未计入','unclassified':'待明确归属'}[x['disposition']],x['account_days'],
                (('根据实际结果计用' if x['account_stage']=='used' else '根据批准结果占用')+('；'+x['basis_note'] if x['basis_note'] else '')) if x['disposition']=='assigned' else '',
                (x['basis_note'] or '已由人事核对，具体意见请联系人事经办') if x['disposition']=='excluded' else '',x['basis_reference'],
                '；'.join(p['code']+'：'+p['days']+' 天（'+('实际已用' if p['stage']=='used' else '批准占用')+'）' for p in x['peers']),'；'.join(x['problems']) or '已核对'] for x in snapshot['sources']]
            history=[['日期','办理','办理人','说明']]+[[x.get('on',''),EVENTS.get(x['action'],'额度办理'),(x.get('actor_identity') or {}).get('display_name',x.get('actor','原记录未分列')),
                x.get('note','本人进度不列内部意见')] for x in d['history']]
            sheets=[('假额核对汇总',rows),('请假归属与重复占用',sources),('修改与审批历史',history)]
            if snapshot['staff']:
                sheets.append(('额度批准与调整',[['原额度事项ID','事项','天数','日期','批准账号','批准依据','说明']]+[[x['id'],'初始核准' if x['kind']=='opening' else '额度调整',x['days'],x['on'],x['actor'],x['reference'],x['note']] for x in d['credits']]))
            contents={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','假额与请假归属中文报告').replace('采购、库存、应付、付款与总账报告','假额与请假归属中文报告').encode('utf-8')}
            return self.p.insert(REPORT,{'tenant_id':identity['tenant_id'],'account_id':object_id,'source_version':row['version'],'audience':'staff' if snapshot['staff'] else 'self',
                'at':timestamp(),'actor':actor_snapshot(identity),'reason':body.reason,'snapshot':snapshot,
                'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in contents.items()}},db)
        result=protected_write(self.auth,self.lock,request,identity,lambda guard:self.store.command(key,['leave.report',identity['tenant_id'],identity['username'],object_id,body.model_dump(mode='json')],operation,guard=report_guard(guard)),extra_guard=lambda:self.p.basic(identity))
        return {'id':result['id'],'at':result['data']['at'],'source_version':result['data']['source_version']}
