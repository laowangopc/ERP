"""Account-scoped reuse of native private originals, retention and immutable audit.

Private originals stay in their original people store. Ordinary HR reports and
Agent context never receive private bytes. No password directory or owner unlock
is proxied here. Sensitive access uses fresh, same-account OIDC proof.
"""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from typing import Literal
from urllib.parse import unquote
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from pydantic import Field,ValidationError
from starlette.concurrency import run_in_threadpool

from core.contracts import Command,Input
from core.erp_office_policy import actor_snapshot
from core import people_authority as people_scope
from core import recruitment_scope
from core.private_retention import RetentionChange,StopUse,change,require_use,ensure_usable
from core.private_stepup import PrivateStepUp
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import MAX_FILE_BYTES,MAX_CASE_BYTES
from people_domain.private_materials import PrivateMaterials,AccessCommand

Domain = Literal['employee','candidate']
Purpose = Literal['review','upload','export']


class OpenPrivate(Input):
    purpose:Purpose
    confirmed:Literal[True]


class VisibilityChange(Command):
    visible:bool
    reason:str=Field(min_length=2,max_length=1000)
    confirmed:Literal[True]


class PrivateCommandStore:
    """Include the visibility decision in native replay fingerprints."""
    def __init__(self,driver,native):self.driver,self.native=driver,native
    def __getattr__(self,key):return getattr(self.native,key)
    def command(self,key,payload,operation,*,guard=None):
        return self.native.command(key,['office-private/1',self.driver.identity['tenant_id'],
            self.driver.employee_visible,payload],operation,guard=guard)


class ScopedPrivate(PrivateMaterials):
    """Request-local adapter; reuse native validation, bytes, revisions and events."""
    def __init__(self, office, native, request, identity, domain, subject, purpose,
                 *, employee_visible=False):
        self.office,self.native,self.request,self.identity = office,native,request,identity
        self.domain,self.subject,self.purpose = domain,subject,purpose
        self.service,self.store,self.auth = native.service,native.store,native.auth
        self.employee_visible = employee_visible
        self.store = PrivateCommandStore(self,self.store)
        for key in ('kind','access_kind','subject_key','subject_label','package_format','package_title','upload_model'):
            setattr(self,key,getattr(native,key))

    def owner(self, identifier, db=None):
        if identifier != self.subject:raise Missing('请选择本次核对的人员资料。')
        if db is None:
            with self.store.readonly() as view:return self.owner(identifier,view)
        return self.office.subject(self.identity,self.domain,identifier,db)

    def authority(self,db=None):
        return self.office.authority(self.identity,self.domain,self.subject,self.purpose,db)

    def require(self, request, identifier, lease=None):
        if identifier!=self.subject:raise Missing('请选择本次核对的人员资料。')
        return self.office.stepup.require(request,self.domain,identifier,self.purpose,lease)

    def check_upload_owner(self,row):self.native.check_upload_owner(row)

    def visible(self,data,db):
        scope=self.authority(db)
        return (data.get('office_tenant_id') in {None,self.identity['tenant_id']} and
                (scope['staff'] or data.get('office_employee_visible') is True))

    def rows(self,identifier,db):
        # Filter before deserializing private bytes; old unmarked files are staff-only.
        self.owner(identifier,db)
        staff=self.authority(db)['staff']
        sql="SELECT * FROM records WHERE kind=? AND json_extract(data,?)=? AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?)"
        args=[self.kind,'$.'+self.subject_key,identifier,self.identity['tenant_id']]
        if not staff:sql+=" AND json_type(data,'$.office_employee_visible')='true'"
        return [Store.row(r) for r in db.execute(sql+' ORDER BY rowid',args)]

    def original(self,identifier,original_id,db):
        self.owner(identifier,db)
        # Avoid loading an unrelated/hidden original's Base64 into this response path.
        raw=db.execute("SELECT kind,json_extract(data,?) AS subject,json_extract(data,'$.office_tenant_id') AS tenant,json_type(data,'$.office_employee_visible') AS visible FROM records WHERE id=?",
            ('$.'+self.subject_key,original_id)).fetchone()
        if (not raw or raw['kind']!=self.kind or raw['subject']!=identifier or
                raw['tenant'] not in {None,self.identity['tenant_id']} or
                not self.authority(db)['staff'] and raw['visible']!='true'):
            raise Missing('未找到当前账号可查看的私密原件。')
        return super().original(identifier,original_id,db)

    def check_capacity(self,identifier,raw,db):
        # A personal uploader cannot evade the shared 160-file/128MB capacity.
        # Integrity is checked internally without returning hidden filenames/bytes.
        rows=PrivateMaterials.rows(self,identifier,db)
        verified=[PrivateMaterials.original(self,identifier,r['id'],db)[0] for r in rows]
        if len(rows)>=160 or sum(x['size'] for x in verified)+len(raw)>MAX_CASE_BYTES:
            raise Conflict('该人员资料已达保管容量，请联系人事经办核对。')

    def check_replacement(self,identifier,original_id,db):
        self.original(identifier,original_id,db)
        if not self.authority(db)['staff']:
            data=self.store.get(original_id,db)['data']
            if data.get('office_personal_submission') is not True:
                raise Conflict('只能替换本人提交的原件，请联系人事经办核对其他资料。')

    def _insert(self,db,kind,data):
        values={**data,'office_tenant_id':self.identity['tenant_id']}
        if kind==self.kind:
            staff=self.authority(db)['staff']
            values.update(office_employee_visible=self.employee_visible if staff else True,
                office_personal_submission=not staff)
        elif kind==self.access_kind:
            values['actor_identity']=actor_snapshot(self.identity)
        return super()._insert(db,kind,values)


class OfficePrivate:
    def __init__(self,people,candidate_private):
        self.p,self.office,self.auth = people,people.office,people.auth
        self.store,self.functions = people.store,people.functions
        self.natives={'employee':people.people.private_materials,'candidate':candidate_private}
        self.stepup=PrivateStepUp(self.auth,self.authority,self.fresh_audit)
        router=self.router=APIRouter(prefix='/api/erp/office/people/private',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            result={'operator':self.functions.allows(identity,'people_private','operator'),
                'reviewer':self.functions.allows(identity,'people_private','reviewer'),
                'personal':'BUSINESS_USER' in identity['roles']}
            self.p.read_guard(request,identity)
            return result

        @router.get('/subjects')
        def subjects(request:Request,domain:Domain='employee',q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.p.basic(identity)
            result=[]
            staff=self.staff(identity,'review')
            with self.store.readonly() as db:
                if domain=='employee':
                    sql="SELECT * FROM records WHERE kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?))"
                    args=[identity['tenant_id'],people_scope.SCOPE,identity['tenant_id']]
                else:
                    sql="SELECT * FROM records WHERE kind='recruitment_candidate' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.candidate_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?))"
                    args=[identity['tenant_id'],recruitment_scope.SCOPE,identity['tenant_id']]
                # Bound before decoding candidate originals/history. Personal rows are
                # explicitly account-linked, never selected by name or approximate match.
                if not staff:
                    if domain=='employee':
                        own=people_scope.mine(db,identity)
                        sql+=' AND id=?';args.append(own['data']['employee_id'] if own else '')
                    else:
                        own=people_scope.mine(db,identity)
                        sql+=" AND (id IN (SELECT json_extract(data,'$.candidate_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.actor')=? AND json_extract(data,'$.active')=1) OR json_extract(data,'$.employee_id')=?)"
                        args.extend((recruitment_scope.BINDING,identity['tenant_id'],identity['username'],own['data']['employee_id'] if own else ''))
                sql+=" AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0"
                args.append(q.strip())
                rows=db.execute(sql+' ORDER BY rowid DESC LIMIT 501',args).fetchall()
                if len(rows)>500:raise Conflict('资料较多，请按工号、编号或姓名缩小查询。')
                for raw in rows:
                    row=Store.row(raw)
                    try:self.authority(identity,domain,row['id'],'review',db)
                    except (Missing,Conflict,HTTPException):continue
                    result.append({'id':row['id'],'version':row['version'],
                        'code':row['data']['code'],'name':row['data']['name'],'status':row['data']['status']})
            self.p.read_guard(request,identity)
            # The result must also remain visible after live account refresh.
            for row in result:self.authority(identity,domain,row['id'],'review')
            return {'items':result}

        @router.post('/{domain}/{subject}/unlock')
        def unlock(domain:Domain,subject:UUID,body:OpenPrivate,request:Request,identity=Depends(auth.write)):
            self.p.basic(identity)
            return self.stepup.begin(request,domain,str(subject),body.purpose)

        @router.post('/{domain}/{subject}/lock')
        def lock(domain:Domain,subject:UUID,body:Input,request:Request,identity=Depends(auth.write)):
            self.p.basic(identity)
            # Locking can revoke a proof after a role/link was removed, with no DB edit.
            return self.stepup.lock(request,domain,str(subject))

        @router.get('/{domain}/{subject}/status')
        def status(domain:Domain,subject:UUID,request:Request,purpose:Purpose='review',identity=Depends(auth.write)):
            with auth.lock:
                self.authority(identity,domain,str(subject),purpose)
                driver=self.driver(request,identity,domain,str(subject),purpose)
                with self.store.readonly() as db:
                    row=driver.owner(str(subject),db)
                    count=len(driver.rows(str(subject),db))
                    scope=self.authority(identity,domain,str(subject),purpose,db)
                remaining=self.stepup.remaining(request,domain,str(subject),purpose)
                return {'unlocked':remaining>0,'expires_in':remaining,'count':count,
                    'subject':{'id':row['id'],'version':row['version'],'name':row['data']['name'],'code':row['data']['code']},
                    'staff':scope['staff'],'can_upload':self.can(identity,domain,str(subject),'upload'),
                    'can_export':self.can(identity,domain,str(subject),'export')}

        @router.get('/{domain}/{subject}')
        def detail(domain:Domain,subject:UUID,request:Request,purpose:Purpose='review',identity=Depends(auth.write)):
            subject=str(subject);driver=self.driver(request,identity,domain,subject,purpose)
            with auth.lock:
                lease=driver.require(request,subject)
                with self.store.readonly() as db:
                    staff=driver.authority(db)['staff']
                    originals=[self.metadata(driver.original(subject,r['id'],db)[0],staff) for r in driver.rows(subject,db)]
                    audit=self.audit_rows(driver,db,staff)
                driver.require(request,subject,lease)
                return {'originals':originals,'audit':audit,'staff':staff}

        @router.post('/{domain}/{subject}/originals')
        async def upload(domain:Domain,subject:UUID,request:Request,
                         x_private_metadata:str=Header(),identity=Depends(auth.write)):
            subject=str(subject)
            if request.headers.get('content-type')!='application/octet-stream' or len(x_private_metadata)>16000:
                raise HTTPException(415,'请从私密资料入口选择文件并填写保管信息。')
            try:
                value=json.loads(unquote(x_private_metadata,errors='strict'))
                if not isinstance(value,dict):raise ValueError()
                visible=value.pop('employee_visible',None)
                if type(visible) is not bool:raise ValueError()
                body=self.natives[domain].upload_model.model_validate(value)
            except (ValidationError,ValueError,TypeError,UnicodeError):
                raise HTTPException(422,'请核对文件、分类、用途、保管依据和期限。') from None
            body=body.model_copy(update={'key':self.key(identity,domain,subject,'upload',body.key)})
            driver=self.driver(request,identity,domain,subject,'upload',employee_visible=visible)
            lease=driver.require(request,subject)
            with self.store.readonly() as db:
                if not driver.authority(db)['staff'] and body.retention.basis!='consent':
                    raise Conflict('本人提交资料请填写已核对的同意依据；其他保管依据请联系人事经办。')
            raw=bytearray()
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw)>MAX_FILE_BYTES:raise HTTPException(413,'文件较大，请选择不超过 8 MB 的原件。')
            result=await run_in_threadpool(driver.upload,subject,body,bytes(raw),identity['username'],request=request,lease=lease)
            driver.require(request,subject,lease)
            return self.metadata(result,driver.authority()['staff'])

        @router.post('/{domain}/{subject}/originals/{original_id}/download')
        def download(domain:Domain,subject:UUID,original_id:UUID,body:AccessCommand,request:Request,
                     purpose:Purpose='review',identity=Depends(auth.write)):
            subject,original_id=str(subject),str(original_id)
            driver=self.driver(request,identity,domain,subject,purpose)
            with auth.lock:
                lease=driver.require(request,subject)
                with self.store.readonly() as db:
                    metadata,raw=driver.original(subject,original_id,db)
                    require_use(driver,subject,original_id,db)
                driver.audit(subject,'download',identity['username'],key=self.key(identity,domain,subject,'download',body.key),
                    original_id=original_id,sha256=metadata['sha256'],
                    guard=lambda:(driver.require(request,subject,lease),ensure_usable(metadata,driver.service.today())))
                driver.require(request,subject,lease)
                require_use(driver,subject,original_id)
                return driver.response(raw,metadata['mime'],metadata['filename'])

        @router.post('/{domain}/{subject}/package')
        def package(domain:Domain,subject:UUID,body:AccessCommand,request:Request,identity=Depends(auth.write)):
            subject=str(subject);driver=self.driver(request,identity,domain,subject,'export')
            with auth.lock:
                lease=driver.require(request,subject);contents=BytesIO()
                manifest={'format':driver.package_format,'tenant_id':identity['tenant_id'],
                    driver.subject_key:subject,'originals':[]}
                with self.store.readonly() as db:
                    rows=driver.rows(subject,db)
                    if not rows:raise Conflict('尚无可导出的私密原件。')
                    with ZipFile(contents,'w',ZIP_DEFLATED) as archive:
                        for row in rows:
                            require_use(driver,subject,row['id'],db)
                            metadata,raw=driver.original(subject,row['id'],db)
                            path='originals/'+row['id']+'/'+metadata['filename']
                            driver.zip_member(archive,path,raw);manifest['originals'].append({**metadata,'path':path})
                        driver.zip_member(archive,'manifest.json',encoded(manifest).encode())
                raw=contents.getvalue()
                driver.audit(subject,'package',identity['username'],key=self.key(identity,domain,subject,'package',body.key),
                    sha256=sha256(raw).hexdigest(),guard=lambda:(driver.require(request,subject,lease),
                        [ensure_usable(x,driver.service.today()) for x in manifest['originals']]))
                driver.require(request,subject,lease);driver.require_package_use(subject)
                return driver.response(raw,'application/zip',driver.package_title+'-'+subject+'.zip')

        @router.post('/{domain}/{subject}/originals/{original_id}/retention')
        def retention(domain:Domain,subject:UUID,original_id:UUID,body:RetentionChange,request:Request,identity=Depends(auth.write)):
            return self.retention(request,identity,domain,str(subject),str(original_id),body,False)

        @router.post('/{domain}/{subject}/originals/{original_id}/retention/stop')
        def stop(domain:Domain,subject:UUID,original_id:UUID,body:StopUse,request:Request,identity=Depends(auth.write)):
            return self.retention(request,identity,domain,str(subject),str(original_id),body,True)

        @router.post('/{domain}/{subject}/originals/{original_id}/visibility')
        def visibility(domain:Domain,subject:UUID,original_id:UUID,body:VisibilityChange,request:Request,identity=Depends(auth.write)):
            subject,original_id=str(subject),str(original_id)
            driver=self.driver(request,identity,domain,subject,'upload')
            with auth.lock:
                lease=driver.require(request,subject)
                if not driver.authority()['staff']:
                    raise HTTPException(403,'请由获授权的人事经办调整原件的本人可见范围。')
                def operation(db):
                    driver.original(subject,original_id,db)
                    row=driver.store.get(original_id,db);data=deepcopy(row['data'])
                    # A private-material fact editor must not approve their
                    # own visibility decision.  Keep the original uploader
                    # actor in the source row and require another authorized
                    # HR reviewer for the change; the original bytes and
                    # audit trail remain untouched.
                    if data.get('actor')==identity['username']:
                        raise Conflict('私密原件上传人不能调整本人提交原件的可见范围，请交由其他人事审批。')
                    if row['version']!=body.version:raise Conflict('原件刚被修改，请重新打开后核对可见范围。')
                    history=data.setdefault('office_visibility_history',[])
                    if len(history)>=2000:raise Conflict('可见范围记录较多，请先核对完整归档安排。')
                    from datetime import datetime,timezone
                    at=datetime.now(timezone.utc).isoformat()
                    history.append({'at':at,'actor':actor_snapshot(identity),'reason':body.reason,
                        'previous_visible':data.get('office_employee_visible') is True,'visible':body.visible})
                    data['office_employee_visible']=body.visible
                    db.execute('UPDATE records SET version=?,data=? WHERE id=?',(row['version']+1,encoded(data),original_id))
                    driver.store.event(db,original_id,'private.visibility.changed',row['version']+1)
                    driver._insert(db,driver.access_kind,{driver.subject_key:subject,'action':'visibility','actor':identity['username'],
                        'original_id':original_id,'version':row['version']+1,'at':at})
                    return driver.original(subject,original_id,db)[0]
                with driver.service.lock:
                    return driver.store.command(self.key(identity,domain,subject,'visibility',body.key),
                        ['private.visibility',domain,subject,original_id,body.model_dump(mode='json'),identity['username']],
                        operation,guard=lambda:driver.require(request,subject,lease))

    def staff(self,identity,purpose):
        operator=self.functions.allows(identity,'people_private','operator')
        return operator or purpose=='review' and self.functions.allows(identity,'people_private','reviewer')

    def subject(self,identity,domain,subject,db):
        self.p.basic(identity)
        if domain=='employee':return people_scope.employee(self.store,subject,identity['tenant_id'],db)
        if domain=='candidate':return recruitment_scope.candidate(self.store,subject,identity['tenant_id'],db)
        raise Missing('请选择员工或候选人资料。')

    def authority(self,identity,domain,subject,purpose,db=None):
        self.p.basic(identity)
        if purpose not in {'review','upload','export'}:raise Conflict('请选择本次资料用途。')
        if db is None:
            with self.store.readonly() as view:return self.authority(identity,domain,subject,purpose,view)
        row=self.subject(identity,domain,subject,db)
        if domain=='employee':
            linked=people_scope.binding(db,subject)
            own=bool(linked and linked['data'].get('tenant_id')==identity['tenant_id'] and
                linked['data'].get('employee_id')==subject and linked['data'].get('active') is True and
                linked['data'].get('actor')==identity['username'])
            binding_proof=[linked['id'],linked['version']] if linked else None
        else:
            linked=recruitment_scope.binding(db,subject,identity['tenant_id'])
            if row['data'].get('status')=='handed_off':
                employee_id=row['data'].get('employee_id')
                employee=people_scope.employee(self.store,employee_id,identity['tenant_id'],db)
                if employee['data'].get('recruitment_candidate_id')!=subject:raise Conflict('招聘与员工关联需由人事经办重新核对。')
                linked=people_scope.binding(db,employee_id)
                own=bool(linked and linked['data'].get('active') is True and
                    linked['data'].get('tenant_id')==identity['tenant_id'] and linked['data'].get('actor')==identity['username'])
                binding_proof=[employee['id'],employee['version'],linked['id'],linked['version']] if linked else [employee['id'],employee['version']]
            else:
                own=bool(linked and linked['data'].get('active') is True and
                    linked['data'].get('actor')==identity['username'] and
                    linked['data'].get('identity_fingerprint')==recruitment_scope.identity_fingerprint(row))
                binding_proof=[linked['id'],linked['version']] if linked else None
        staff=self.staff(identity,purpose)
        own=own and 'BUSINESS_USER' in identity['roles']
        if not staff and (not own or purpose=='export'):
            raise HTTPException(403,'当前账号无权按此用途打开这些资料，请联系人事经办。')
        if purpose=='upload':self.natives[domain].check_upload_owner(row)
        assignments=[self.functions.assignment(identity,'people_private',level) for level in ('operator','reviewer')]
        return {'tenant_id':identity['tenant_id'],'actor':identity['username'],'roles':sorted(identity['roles']),
            'domain':domain,'subject':subject,'subject_version':row['version'],'purpose':purpose,'staff':staff,
            'binding':binding_proof,'assignments':[[r['id'],r['version']] if r else None for r in assignments]}

    def can(self,identity,domain,subject,purpose):
        try:self.authority(identity,domain,subject,purpose);return True
        except (Conflict,Missing,HTTPException):return False

    def driver(self,request,identity,domain,subject,purpose,**kwargs):
        self.authority(identity,domain,subject,purpose)
        return ScopedPrivate(self,self.natives[domain],request,identity,domain,subject,purpose,**kwargs)

    def key(self,identity,domain,subject,action,key):
        return 'office-private:'+sha256(encoded([identity['tenant_id'],identity['username'],domain,subject,action,key]).encode()).hexdigest()

    def fresh_audit(self,identity,value,guard):
        driver=ScopedPrivate(self,self.natives[value['domain']],None,identity,
            value['domain'],value['subject'],value['purpose'])
        driver.audit(value['subject'],'reauth_confirmed',identity['username'],
            purpose=value['purpose'],guard=guard)

    def metadata(self,value,staff):
        if staff:return value
        return {k:deepcopy(value[k]) for k in ('id','version','filename','category','status','at','mime','size','sha256',
            'retention_state','office_employee_visible','office_personal_submission') if k in value}

    def audit_rows(self,driver,db,staff):
        visible={r['id'] for r in driver.rows(driver.subject,db)}
        rows=db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,?)=? AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?) ORDER BY rowid LIMIT 5001",
            (driver.access_kind,'$.'+driver.subject_key,driver.subject,driver.identity['tenant_id'])).fetchall()
        if len(rows)>5000:raise Conflict('处理记录较多，请联系人事经办安排完整归档。')
        result=[]
        for raw in rows:
            d=Store.row(raw)['data']
            if staff:result.append(d)
            elif d.get('actor')==driver.identity['username'] and (not d.get('original_id') or d['original_id'] in visible):
                result.append({k:deepcopy(d[k]) for k in ('at','action','original_id','version') if k in d})
        return result

    def retention(self,request,identity,domain,subject,original_id,body,stop):
        driver=self.driver(request,identity,domain,subject,'upload')
        if not driver.authority()['staff']:
            raise HTTPException(403,'请由获授权的人事经办调整保管依据或停止使用原件。')
        body=body.model_copy(update={'key':self.key(identity,domain,subject,'stop' if stop else 'retention',body.key)})
        result=change(driver,subject,original_id,body,request,identity['username'],stop=stop)
        driver.require(request,subject)
        return result
