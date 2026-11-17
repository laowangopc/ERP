"""Retained annual opening, personal actual-income and coverage in current ERP."""
import base64
from copy import deepcopy
from datetime import datetime,timezone
from urllib.parse import quote,unquote
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from core import people_authority as access
from core.attached_store import AttachedStore
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp,PREFIX as ERP
from core.payroll_receipt_models import Kind,MODELS
from core.payroll_receipt_sources import PayrollReceiptSources,PREFIX,digest
from core.record_evidence import RecordEvidence,EvidenceUpload
from core.store import Conflict,Missing,Store,encoded
from core.workflow_files import validate_file,MAX_FILE_BYTES,MAX_CASE_BYTES
from core.write_authority import protected_write

STATES={'draft':'待核对','pending':'待核准','approved':'已核准','returned':'已退回','void_pending':'作废待核准','voided':'已作废','cancelled':'已取消'}
REVIEW={'approve','return','approve_void','reject_void'}
ACTIONS={'edit','submit','withdraw','approve','return','cancel','revise','request_void','approve_void','reject_void','upload'}


class OfficePayrollReceipts(PayrollReceiptSources):
    def __init__(self,office):
        self.o,self.p,self.store,self.auth,self.functions=office,office.office.people_office,office.store,office.auth,office.functions
        self.lock=office.lock;office.office.payroll_receipts=self;office.native.service.office_payroll_receipts=self
        self.files={kind:RecordEvidence(self.store,PREFIX+kind,self.lock) for kind in MODELS}
        auth=self.auth;router=self.router=APIRouter(prefix='/receipts',dependencies=[Depends(auth.read)])

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                own=access.mine(db,identity);employee=access.public_employee(access.employee(self.store,own['data']['employee_id'],identity['tenant_id'],db)) if own and 'BUSINESS_USER' in identity['roles'] else None
                result={'operator':self.op(identity,db),'reviewer':self.rv(identity,db),'employee':employee,'binding_version':own['version'] if employee else None}
            self.p.read_guard(request,identity)
            with self.store.readonly() as db:
                current=access.mine(db,identity)
                if (current['version'] if current and 'BUSINESS_USER' in identity['roles'] else None)!=result['binding_version']:raise Conflict('员工关联已有变化，请重新打开当前可见记录。')
                if result['operator']!=self.op(identity,db) or result['reviewer']!=self.rv(identity,db):raise Conflict('薪资岗位已有变化，请重新打开。')
            return result

        @router.get('/employees')
        def employees(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.require_staff(identity)
            with self.store.readonly() as db:
                rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind='employee' AND (json_extract(data,'$.office_tenant_id')=? OR id IN (SELECT json_extract(data,'$.employee_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?)) AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0 ORDER BY id LIMIT 201",(identity['tenant_id'],access.SCOPE,identity['tenant_id'],q.strip()))]
                if len(rows)>200:raise Conflict('员工较多，请按工号或姓名缩小范围。')
                items=[access.public_employee(access.employee(self.store,x['id'],identity['tenant_id'],db)) for x in rows]
            self.p.read_guard(request,identity);self.require_staff(identity);return {'items':items}

        @router.get('/options/openings')
        def opening_options(employee_id:UUID,tax_year:int,request:Request,identity=Depends(auth.read)):
            self.require_staff(identity)
            with self.store.readonly() as db:
                access.employee(self.store,str(employee_id),identity['tenant_id'],db)
                rows=self.effective('opening',str(employee_id),tax_year,identity,db)
                result=[{'id':x['id'],'version':x['version'],'fields':deepcopy(x['data']['fields']),'approved_version':self.approved(x)['version']} for x in rows if x['data']['status']=='approved']
            self.p.read_guard(request,identity);self.require_staff(identity);return {'items':result}

        @router.get('/options/payments')
        def payment_options(batch_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require_staff(identity)
            with self.store.readonly() as db:
                batch=self.o.batch(str(batch_id),identity,db);erp=AttachedStore(db,self.o.office.erp.store)
                releases=[x['id'] for x in db.execute("SELECT id FROM records WHERE kind='erp_payroll_release' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.batch_id')=? AND json_extract(data,'$.status')='approved' LIMIT 501",(identity['tenant_id'],batch['id']))]
                if len(releases)>500:raise Conflict('原批次汇总版本较多，请先安排完整核对。')
                result=[];zero_accruals=[]
                if releases:
                    args=[ERP+'payroll_accrual',identity['tenant_id'],*releases]
                    zero_accruals=[dict(x) for x in db.execute("SELECT id,version,json_extract(data,'$.code') AS code,json_extract(data,'$.posting_date') AS posting_date FROM "+erp.alias+".records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.status')='posted' AND json_extract(data,'$.release_id') IN ("+','.join('?' for _ in releases)+') LIMIT 501',args)]
                    accruals=[x['id'] for x in zero_accruals]
                    if len(accruals)>500:raise Conflict('原批次入账版本较多，请先安排完整核对。')
                    if accruals:
                        result=[dict(x) for x in db.execute("SELECT id,version,json_extract(data,'$.code') AS code,json_extract(data,'$.posting_date') AS posting_date,json_extract(data,'$.total') AS total FROM "+erp.alias+".records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.status')='posted' AND json_extract(data,'$.direction')='pay' AND json_extract(data,'$.liability')='salary' AND json_extract(data,'$.accrual_id') IN ("+','.join('?' for _ in accruals)+') ORDER BY rowid DESC LIMIT 501',[ERP+'payroll_settlement',identity['tenant_id'],*accruals])]
                        if len(result)>500:raise Conflict('原批次实际付款较多，请先分期核对。')
            self.p.read_guard(request,identity);self.require_staff(identity)
            return {'items':result,'zero_accruals':zero_accruals,'batch_id':batch['id'],'batch_version':batch['version']}

        @router.get('/options/coverage')
        def coverage_options(employee_id:UUID,tax_year:int,starts_on:str,ends_on:str,request:Request,identity=Depends(auth.read)):
            self.require_staff(identity)
            from datetime import date
            try:a,b=date.fromisoformat(starts_on),date.fromisoformat(ends_on)
            except ValueError:raise Conflict('请填写正确的核对起止日期。') from None
            if a.year!=tax_year or b.year!=tax_year or b<a:raise Conflict('核对区间须在本年度内。')
            starts_on,ends_on=a.isoformat(),b.isoformat()
            with self.store.readonly() as db:
                access.employee(self.store,str(employee_id),identity['tenant_id'],db)
                rows=[x for x in self.effective('income',str(employee_id),tax_year,identity,db) if starts_on<=x['data']['fields']['paid_on']<=ends_on]
                result=[{'id':x['id'],'code':x['data']['fields']['code'],'paid_on':x['data']['fields']['paid_on'],'sequence':x['data']['fields']['sequence'],
                    'amounts':deepcopy(x['data']['fields']['amounts']),'approved_version':self.approved(x)['version'],'sha256':self.approved(x)['sha256']} for x in rows]
            self.p.read_guard(request,identity);self.require_staff(identity);return {'items':result}

        @router.get('/snapshot')
        def snapshot(opening_id:UUID,income_on:str,sequence:int,request:Request,identity=Depends(auth.read)):
            self.require_staff(identity)
            try:
                with self.store.readonly() as db:result=self.snapshot(str(opening_id),income_on,sequence,identity,db)
            except (ValueError,ArithmeticError):raise Conflict('请核对本次实际发生日期、顺序和金额。') from None
            self.p.read_guard(request,identity);self.require_staff(identity);return result

        @router.get('/{kind}')
        def listing(kind:Kind,request:Request,tax_year:int|None=None,q:str=Query(default='',max_length=160),before:UUID|None=None,identity=Depends(auth.read)):
            self.p.basic(identity)
            with self.store.readonly() as db:
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND instr(lower(json_extract(data,'$.fields.code')||' '||json_extract(data,'$.fields.name')),lower(?))>0";args=[PREFIX+kind,identity['tenant_id'],q.strip()]
                if tax_year is not None:where+=" AND json_extract(data,'$.fields.tax_year')=?";args.append(tax_year)
                if not self.staff(identity,db):
                    own=access.mine(db,identity);where+=" AND json_extract(data,'$.fields.employee_id')=? AND json_type(data,'$.approved')='object'";args.append(own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else '')
                if before:
                    prior=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not prior:raise Missing('查询位置已变化，请从最新记录重新查询。')
                    where+=' AND rowid<?';args.append(prior['rowid'])
                ids=[x['id'] for x in db.execute('SELECT id FROM records WHERE '+where+' ORDER BY rowid DESC LIMIT 101',args)]
                modes={};items=[];source_issues=[]
                for object_id in ids[:100]:
                    try:
                        row=self.get(object_id,kind,identity,db);view=self.present(row,identity,db,summary=True);modes[row['id']]=view['mode'];items.append(view)
                    except (Conflict,Missing,TypeError,KeyError,ValueError) as error:
                        if self.staff(identity,db):
                            raw=self.store.get(object_id,db);data=raw.get('data') if isinstance(raw.get('data'),dict) else {};fields_data=data.get('fields') if isinstance(data.get('fields'),dict) else {}
                            source_issues.append({'id':raw['id'],'code':fields_data.get('code','历史工资记录'),'name':fields_data.get('name',''),'status':data.get('status','待核对'),'problem':str(error)})
            self.read_guard(request,identity,kind,modes);return {'items':items,'source_issues':source_issues,'next':ids[99] if len(ids)>100 else None}

        @router.post('/{kind}')
        def create(kind:Kind,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(kind,None,'create',body,request,identity)

        @router.get('/{kind}/{object_id}')
        def detail(kind:Kind,object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:result=self.present(self.get(str(object_id),kind,identity,db),identity,db)
            self.read_guard(request,identity,kind,{str(object_id):result['mode']});return result

        @router.post('/{kind}/{object_id}/actions/{action}')
        def action(kind:Kind,object_id:UUID,action:str,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.execute(kind,str(object_id),action,body,request,identity)

        @router.get('/{kind}/{object_id}/access')
        def record_access(kind:Kind,object_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),kind,identity,db);mode=self.authority(row,identity,db,'read');allowed=[]
                for action in ACTIONS:
                    if not self.allowed(row,action):continue
                    try:self.authority(row,identity,db,action);allowed.append(action)
                    except (Conflict,Missing):pass
                result={'mode':mode,'version':row['version'],'status':row['data']['status'],'actions':allowed}
            self.read_guard(request,identity,kind,{row['id']:mode});return result

        @router.post('/{kind}/{object_id}/originals')
        async def upload(kind:Kind,object_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),x_employee_visible:bool=Header(default=False),identity=Depends(auth.write)):
            self.require(identity,'operator')
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请从本累计记录上传原件。')
            try:body=EvidenceUpload(key=x_command_key,version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise Conflict('请核对原件名称和办理说明。') from None
            raw=bytearray()
            async for chunk in request.stream():
                if len(raw)+len(chunk)>MAX_FILE_BYTES:raise HTTPException(413,'请上传不超过八兆的原件。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload,kind,str(object_id),body,bytes(raw),x_employee_visible,request,identity)

        @router.get('/{kind}/{object_id}/originals/{original_id}')
        def original(kind:Kind,object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.get(str(object_id),kind,identity,db);mode=self.authority(row,identity,db,'read');self.file_authority(row,str(original_id),mode,db)
                meta,raw=self.files[kind].read(row['id'],str(original_id),db)
            self.read_guard(request,identity,kind,{row['id']:mode})
            return Response(raw,media_type=meta['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':meta['sha256'],'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'],safe='')})

        from core.erp_office_payroll_receipt_reports import PayrollReceiptReports
        self.reports=PayrollReceiptReports(self)

    @staticmethod
    def today():return datetime.now(timezone.utc).astimezone().date()
    def actor(self,identity):return self.o.actor(identity)
    def op(self,identity,db=None):return self.functions.allows(identity,'payroll','operator',db)
    def rv(self,identity,db=None):return self.functions.allows(identity,'payroll','reviewer',db)
    def staff(self,identity,db=None):return self.op(identity,db) or self.rv(identity,db)
    def require(self,identity,level,db=None):self.p.basic(identity);self.functions.require(identity,'payroll',level,db)
    def require_staff(self,identity):
        self.p.basic(identity)
        if not self.staff(identity):raise Missing('请由已分配薪资岗位的经办或审批人核对累计来源。')

    def authority(self,row,identity,db,action):
        self.p.basic(identity);d=self._require_receipt_shape(row);f=d['fields'];access.employee(self.store,f['employee_id'],identity['tenant_id'],db)
        staff=self.staff(identity,db);own=access.mine(db,identity)
        if not staff and not(own and 'BUSINESS_USER' in identity['roles'] and own['data']['employee_id']==f['employee_id'] and row['data'].get('approved')):raise Missing('请查看本人已经核准的累计记录。')
        if action=='read':return 'payroll' if staff else 'self'
        self.require(identity,'reviewer' if action in REVIEW else 'operator',db)
        if action in REVIEW:
            d=row['data'];authors=set(d['fact_editors'])|access.subject_actors(db,f['employee_id'])|{d['created_by']['username'],(d.get('submitted_by') or {}).get('username'),(d.get('void_request') or {}).get('actor',{}).get('username')}
            authors.update(((d.get('source') or {}).get('basis') or {}).get('contributors',[]))
            if identity['username'] in authors:raise Conflict('不能核准本人发生或本人填写、提交的累计记录，请交由其他薪资审批人。')

    def read_guard(self,request,identity,kind,modes):
        self.p.read_guard(request,identity)
        with self.store.readonly() as db:
            for object_id,mode in modes.items():
                if self.authority(self.get(object_id,kind,identity,db),identity,db,'read')!=mode:raise Conflict('薪资岗位或员工关联已有变化，请重新打开当前可见记录。')

    def file_authority(self,row,original_id,mode,db):
        meta=db.execute("SELECT json_extract(data,'$.employee_visible') AS visible FROM records WHERE id=? AND kind=? AND json_extract(data,'$.owner_id')=?",(original_id,row['kind']+'_original',row['id'])).fetchone()
        if not meta or mode=='self' and meta['visible']!=1:raise Missing('该依据未向本人提供，请联系薪资经办核对。')

    @staticmethod
    def allowed(row,action):
        status=row['data']['status']
        return action in {'edit','submit','upload','cancel'} and status in {'draft','returned'} or action in {'withdraw','approve','return'} and status=='pending' or action=='revise' and status in {'approved','voided'} or action=='request_void' and status=='approved' or action in {'approve_void','reject_void'} and status=='void_pending'

    def present(self,row,identity,db,summary=False):
        mode=self.authority(row,identity,db,'read');d=deepcopy(row['data']);actions=[]
        successors=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.fields.code') AS code,json_extract(data,'$.status') AS status,json_type(data,'$.approved') AS approved_type FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.replaces_id')=?"+(" AND json_type(data,'$.approved')='object'" if mode=='self' else '')+' ORDER BY rowid DESC LIMIT 101',(row['kind'],identity['tenant_id'],row['id']))]
        if len(successors)>100:raise Conflict('原记录更正分支较多，请先安排完整归档。')
        superseded=any(x['approved_type']=='object' for x in successors)
        for action in ACTIONS:
            if not self.allowed(row,action):continue
            try:self.authority(row,identity,db,action);actions.append(action)
            except (Conflict,Missing):pass
        if mode=='self':
            self.approved(row)
            d={k:deepcopy(d[k]) for k in ('fields','status','replaces_id','root_id')}
            allowed={'code','name','employee_id','tax_year','currency','managed_from','opening','paid_on','sequence','amounts','deductions','net_paid','starts_on','ends_on','zero_reason','settlement_mode'}
            d['fields']={k:v for k,v in d['fields'].items() if k in allowed};d['history']=[]
            check={'needs_recheck':None,'personal_projection_only':True,'error':None}
        elif summary:check={'needs_recheck':None,'summary_not_revalidated':True,'error':None}
        elif d.get('approved') and (d['status']=='voided' or superseded):
            self.approved(row);check={'needs_recheck':None,'historical_projection_only':True,'error':None,'message':'查看原核准历史版本；已作废或已有后续核准更正，本版不重新计入。'}
        else:
            try:
                current=self.source(row,identity,db);approved=self.approved(row) if d.get('approved') else None
                check={'needs_recheck':not approved or current['sha256']!=approved['source_sha256'],'error':None}
            except (Conflict,Missing,ValueError,KeyError,TypeError,ArithmeticError):check={'needs_recheck':True,'error':'期初、个人发生或原结算依据待重新核对，请保留原记录并联系薪资经办。'}
        originals=[]
        if not summary:
            for object_id in row['data']['originals']:
                try:self.file_authority(row,object_id,mode,db)
                except Missing:continue
                try:
                    meta=self.files[row['kind'].removeprefix(PREFIX)].read(row['id'],object_id,db)[0]
                    originals.append({k:meta[k] for k in ('id','filename','size','sha256','mime','employee_visible')} if mode=='self' else meta)
                except (Conflict,Missing):originals.append({'id':object_id,'error':'原件完整性待核对，请保留原文件。'})
        if summary:d={k:d[k] for k in ('fields','status','replaces_id','root_id')}
        return {'id':row['id'],'version':row['version'],'kind':row['kind'].removeprefix(PREFIX),'mode':mode,'employee':access.public_employee(access.employee(self.store,row['data']['fields']['employee_id'],identity['tenant_id'],db)),
            'data':d,'actions':actions,'check':check,'originals':originals,'superseded':superseded,'successors':successors}

    def parse(self,kind,value):
        try:return MODELS[kind].model_validate(value).model_dump(mode='json')
        except (ValidationError,ValueError,TypeError):raise Conflict('请核对员工、年度、日期、实际金额、所选原单与依据。') from None

    def save(self,row,data,action,reason,identity,db):
        history=deepcopy(row['data']['history'])
        if len(history)>=500:raise Conflict('本累计记录历史较多，请先安排完整归档。')
        history.append({'at':timestamp(),'action':action,'actor':self.actor(identity),'reason':reason,'previous_version':row['version'],'previous':{k:deepcopy(v) for k,v in row['data'].items() if k!='history'}})
        data={**data,'history':history}
        if len(encoded(data).encode())>8*1024*1024:raise Conflict('本记录资料较多，请先安排完整归档。')
        return self.o.native._replace(db,row,data,'payroll-receipt.'+action)

    def execute(self,kind,object_id,action,body,request,identity):
        if action!='create' and action not in ACTIONS:raise Missing('请选择有效的累计记录办理动作。')
        self.require(identity,'reviewer' if action in REVIEW else 'operator');key='payroll-receipt:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            row=self.get(object_id,kind,identity,db) if object_id else None
            if row:
                self.authority(row,identity,db,action)
                if row['version']!=body.version or not self.allowed(row,action):raise Conflict('原记录状态或内容已有变化，请重新打开。')
            if action in {'create','revise'}:
                if action=='create' and body.version!=0:raise Conflict('新累计记录请从新建入口提交。')
                if row and db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.replaces_id')=? AND json_type(data,'$.approved')='object' LIMIT 1",(row['kind'],identity['tenant_id'],row['id'])).fetchone():raise Conflict('原记录已有后续核准版本，请从当前最后版本创建更正。')
                value=self.parse(kind,body.fields);access.employee(self.store,value['employee_id'],identity['tenant_id'],db)
                if self.store.mode!='production' and not value['code'].startswith('TEST-'):raise Conflict('演示记录编号请以 TEST- 开头。')
                if row and any(value[k]!=row['data']['fields'][k] for k in ('employee_id','tax_year')):raise Conflict('更正保留原员工与年度，请另行编制其他员工年度记录。')
                if db.execute('SELECT 1 FROM records WHERE dedupe=?',('payroll-receipt-code:'+digest([identity['tenant_id'],kind,value['code']]),)).fetchone():raise Conflict('编号已使用，请填写新的更正编号。')
                object_id_new=str(uuid4());d={'tenant_id':identity['tenant_id'],'fields':value,'status':'draft','source':None,'approved':None,'created_at':timestamp(),'created_by':self.actor(identity),
                    'fact_editors':[identity['username']],'originals':[],'history':[],'replaces_id':row['id'] if row else None,'root_id':row['data']['root_id'] if row else object_id_new}
                candidate={'id':object_id_new,'kind':PREFIX+kind,'version':1,'data':d};self.ancestors(candidate,identity,db)
                db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id_new,PREFIX+kind,1,encoded(d),'payroll-receipt-code:'+digest([identity['tenant_id'],kind,value['code']])));self.store.event(db,object_id_new,'payroll-receipt.created',1);return candidate
            d=deepcopy(row['data'])
            if action=='edit':
                value=self.parse(kind,body.fields)
                if any(value[k]!=d['fields'][k] for k in ('code','employee_id','tax_year')):raise Conflict('原编号、员工与年度保留，请另建对应记录。')
                d.update(fields=value,status='draft',source=None)
            else:fields(body.fields,())
            candidate={**row,'data':d}
            if action in {'submit','approve'}:
                actual=self.source(candidate,identity,db);candidate['data']['source']=actual;self.reserve(candidate,identity,db)
                if action=='submit':d.update(status='pending',source=actual,submitted_source_sha256=actual['sha256'],submitted_by=self.actor(identity))
                else:
                    if actual['sha256']!=d['submitted_source_sha256']:raise Conflict('提交后原付款、区间清单或材料已有变化，请退回重新核对。')
                    d.update(source=actual,status='approved');value={k:deepcopy(d[k]) for k in ('tenant_id','fields','source','replaces_id','root_id')}
                    value.update(record_id=row['id'],kind=row['kind'],version=row['version']+1,source_sha256=actual['sha256'],proofs=actual['proofs'],actor=self.actor(identity),at=timestamp())
                    d['approved']={**value,'sha256':digest(value)}
            elif action in {'withdraw','return'}:d['status']='draft' if action=='withdraw' else 'returned'
            elif action=='cancel':d['status']='cancelled'
            elif action=='request_void':d.update(status='void_pending',void_request={'actor':self.actor(identity),'at':timestamp(),'reason':body.reason})
            elif action in {'approve_void','reject_void'}:d['status']='voided' if action=='approve_void' else 'approved'
            if action not in REVIEW:d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            saved=self.save(row,d,action,body.reason,identity,db);self.sync_links(saved,identity,db)
            if action=='approve' and self.source(saved,identity,db)['sha256']!=self.approved(saved)['source_sha256']:
                raise Conflict('核准后原发生、容量或来源不一致，本次未保存，请保留原记录并重新核对。')
            return saved
        return self.command(kind,object_id,action,key,body.model_dump(mode='json'),operation,request,identity)

    def command(self,kind,object_id,action,key,payload,operation,request,identity):
        def perform(guard):
            def checked():
                current=guard();self.require(identity,'reviewer' if action in REVIEW else 'operator')
                with self.store.readonly() as db:
                    if object_id:self.authority(self.get(object_id,kind,identity,db),identity,db,action)
                    previous=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if previous:self.authority(self.get(previous['id'],kind,identity,db),identity,db,'read')
                return current
            def receipt(db):
                row=operation(db);return {k:row[k] for k in ('id','kind','version')}
            return self.store.command(key,['payroll-receipt/1',identity['tenant_id'],identity['username'],kind,object_id,action,payload],receipt,guard=checked)
        return protected_write(self.auth,self.lock,request,identity,perform,extra_guard=lambda:self.p.basic(identity))

    def upload(self,kind,object_id,body,raw,visible,request,identity):
        meta=validate_file(body.filename,raw);key='payroll-receipt-file:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            row=self.get(object_id,kind,identity,db);self.authority(row,identity,db,'upload')
            if row['version']!=body.version or not self.allowed(row,'upload'):raise Conflict('原记录已变化，请重新打开或创建更正后补充依据。')
            originals=db.execute("SELECT json_extract(data,'$.size') AS size FROM records WHERE kind=? AND json_extract(data,'$.owner_id')=?",(row['kind']+'_original',row['id'])).fetchall()
            if len(originals)>=160 or sum(x['size'] for x in originals)+len(raw)>MAX_CASE_BYTES:raise Conflict('本记录原件已达容量，请先安排完整归档。')
            original=self.o.native._insert(db,row['kind']+'_original',{**meta,'owner_id':row['id'],'content_base64':base64.b64encode(raw).decode('ascii'),'employee_visible':visible,'actor':identity['username'],'at':timestamp(),'reason':body.reason})
            d=deepcopy(row['data']);d['originals'].append(original['id']);d['fact_editors']=sorted(set(d['fact_editors'])|{identity['username']})
            return self.save(row,d,'original.uploaded',body.reason,identity,db)
        return self.command(kind,object_id,'upload',key,[body.model_dump(mode='json'),meta,visible],operation,request,identity)
