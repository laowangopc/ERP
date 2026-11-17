"""Account provenance and local suggestions around the native receipt ledger.

Invoice fields, revisions, originals, jobs and audit remain native. The two
office namespace tables contain ownership and processing events only. Native
ingest's serialized callback adds provenance and supersedes the queued provider
job in the SAME transaction, before any worker can claim it.
"""
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from finance_receipts.domain.schemas import ReceiptDraftFields
from finance_receipts.ingest.service import IngestService
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import Receipt, ReceiptSource
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.review.service import (append_review_edit, confirm_receipt, load_review_document,
    start_manual_review, VersionConflict, ConfirmationRejected, ReviewDataError)
from core.contracts import Input
from core.erp_office_policy import actor_snapshot,native_receipt_actor
from core.office_receipt_extract import inspect_original, extract, preview_pdf_page
from core.record_evidence import EvidenceUpload
from core.store import Conflict, encoded
from core.write_authority import protected_write


class ReceiptCommand(Input):
    key:str=Field(min_length=8,max_length=128)
    version:int=Field(ge=1)
    reason:str=Field(min_length=2,max_length=1000)


class ReceiptReview(ReceiptCommand):
    fields:ReceiptDraftFields
    reviewed_pages:list[int]=Field(max_length=12)
    confirmed:bool=Field(strict=True)

    @field_validator('fields',mode='before')
    @classmethod
    def reviewed_fields(cls,value):
        if isinstance(value,dict):
            value=dict(value)
            if isinstance(value.get('issue_date'),str):value['issue_date']=date.fromisoformat(value['issue_date'])
            if any(isinstance(v,str) and len(v)>160 for v in value.values()):raise ValueError('票据信息过长，请核对。')
            if any(type(value.get(k)) is int and value[k]>99999999999999 for k in ('total_fen','subtotal_fen','tax_fen')):
                raise ValueError('票据金额超出范围，请核对。')
        return value


class OwnedIngest(IngestService):
    """One explicit extension point in the pinned native ingest implementation."""
    def __init__(self,*args,office,identity,guard,digest,filename,pages,key,**kwargs):
        super().__init__(*args,**kwargs)
        self.office,self.identity,self.guard=office,identity,guard
        self.digest,self.filename,self.pages,self.key=digest,filename,pages,key

    def _run_serialized(self,action):
        def bounded(session):
            self.guard();self.office.employee(self.identity)
            saved=session.execute(text('SELECT receipt_id,payload FROM office_receipt_events WHERE actor=:actor AND command_key=:key'),
                {'actor':self.identity['username'],'key':self.key}).first()
            if saved:
                data=json.loads(saved[1])
                if data.get('sha256')!=self.digest or data.get('filename')!=self.filename or data.get('operation')!='upload':
                    raise Conflict('同次上传内容发生变化，请重新选择文件。')
                self.office.access(session,saved[0],self.identity,write=True)
                source=session.get(ReceiptSource,data['source_id']);receipt=session.get(Receipt,saved[0])
                self.guard();return self._result(source,receipt,Path(receipt.evidence_path))
            prior=session.scalar(select(Receipt).where(Receipt.sha256==self.digest))
            if prior is not None:
                self.office.access(session,prior.id,self.identity,write=True)
                metadata=self.office.metadata(session,prior.id)
                if metadata.get('upload_key')==self.key:
                    if metadata['source_name']!=self.filename:raise Conflict('同次上传内容发生变化，请重新选择文件。')
                    source=session.get(ReceiptSource,metadata['source_id'])
                    self.guard()
                    return self._result(source,prior,Path(prior.evidence_path))
            # Reject reuse of the same command for a different original.
            used=session.execute(text('SELECT receipt_id FROM office_receipt_owners WHERE tenant_id=:tenant AND actor=:actor AND upload_key=:key'),
                {'tenant':self.identity['tenant_id'],'actor':self.identity['username'],'key':self.key}).first()
            if used:raise Conflict('同次上传内容发生变化，请重新选择文件。')
            result=action(session)
            if result.receipt is None:raise ValueError('票据原件未能接收，请检查格式和文件完整性。')
            receipt=session.get(Receipt,result.receipt.id)
            if receipt.sha256!=self.digest:raise Conflict('上传内容发生变化，请重新选择。')
            if prior is None:
                data={'source_name':self.filename,'source_id':result.source.id,'sha256':self.digest,
                    'page_count':self.pages,'upload_key':self.key,'created_at':datetime.now(timezone.utc).isoformat(),
                    'actor_identity':actor_snapshot(self.identity)}
                session.execute(text('INSERT INTO office_receipt_owners(receipt_id,tenant_id,actor,upload_key,data) VALUES(:id,:tenant,:actor,:key,:data)'),
                    {'id':receipt.id,'tenant':self.identity['tenant_id'],'actor':self.identity['username'],'key':self.key,'data':encoded(data)})
                # No default paid/native provider job escapes the ingest commit.
                start_manual_review(session,receipt.id,receipt.row_version,native_receipt_actor(self.identity))
            self.office.event(session,receipt.id,'upload',self.identity,{'filename':self.filename,'sha256':self.digest,
                'source_id':result.source.id,'operation':'upload'},self.key)
            self.guard()
            return result
        return super()._run_serialized(bounded)


class OfficeReceipts:
    def __init__(self,office,root,sources):
        self.office,self.auth,self.lock=office,office.auth,office.lock
        self.root,self.sources=Path(root).absolute(),sources
        self._engine=None
        office.policy.receipt_scope=self.receipt_scope
        office.finance.reimbursements.office_policy.receipt_scope=self.receipt_scope
        office.people.purchases.office_policy.receipt_scope=self.receipt_scope
        self.router=APIRouter(prefix='/api/erp/office/receipts',dependencies=[Depends(self.auth.read)])
        router=self.router

        @router.get('')
        def listing(request:Request,q:str=Query(default='',max_length=160),before:UUID|None=None,
                    limit:int=Query(default=25,ge=1,le=100),identity=Depends(self.auth.read)):
            self.office.require();self.employee(identity)
            if not self.ready():return {'items':[],'next':None}
            with self.lock,Session(self.engine()) as session:
                args={'tenant':identity['tenant_id'],'actor':identity['username'],'limit':limit+1,'q':q.strip()}
                scope='''tenant_id=:tenant AND actor=:actor AND (
                    instr(lower(data),lower(:q))>0 OR EXISTS(
                        SELECT 1 FROM review_versions AS latest
                        WHERE latest.receipt_id=office_receipt_owners.receipt_id
                        AND latest.revision=(SELECT MAX(revision) FROM review_versions WHERE receipt_id=office_receipt_owners.receipt_id)
                        AND instr(lower(latest.fields_json),lower(:q))>0))'''
                if before:
                    position=session.execute(text('SELECT rowid FROM office_receipt_owners WHERE receipt_id=:id AND '+scope),{**args,'id':str(before)}).first()
                    if position is None:raise HTTPException(404,'列表位置已失效，请重新查询。')
                    scope+=' AND rowid<:before';args['before']=position[0]
                rows=session.execute(text('SELECT receipt_id FROM office_receipt_owners WHERE '+scope+' ORDER BY rowid DESC LIMIT :limit'),args).all()
                items=[self.document(session,row[0],identity,events=False) for row in rows[:limit]]
            self.auth.read(request);self.employee(identity)
            return {'items':items,'next':rows[limit-1][0] if len(rows)>limit else None}

        @router.post('')
        async def upload(request:Request,x_command_key:str=Header(),x_file_name:str=Header(),x_synthetic_data:str=Header(),identity=Depends(self.auth.write)):
            self.office.require();self.employee(identity)
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请从票据上传入口选择原件。')
            if not 8<=len(x_command_key)<=128:raise HTTPException(422,'上传凭据无效，请重新选择原件。')
            filename=unquote(x_file_name,errors='strict');raw=await request.body()
            if x_synthetic_data!='true' or not filename.startswith('TEST-'):
                raise HTTPException(422,'当前仅接收 TEST- 开头的虚构票据，请先确认是测试资料。')
            mime,pages=await run_in_threadpool(inspect_original,raw,filename)
            def perform(guard):
                guard();self.employee(identity);engine=self.engine(guard)
                inbox=self.root/'inbox';inbox.mkdir(exist_ok=True)
                self.directory(inbox)
                path=inbox/('office-'+str(uuid4())+{ 'application/pdf':'.pdf','image/png':'.png','image/jpeg':'.jpg'}[mime])
                try:
                    with path.open('xb') as stream:stream.write(raw)
                    result=OwnedIngest(inbox=inbox,data_root=self.root,engine=engine,office=self,
                        identity=identity,guard=guard,digest=sha256(raw).hexdigest(),filename=filename,pages=pages,key=x_command_key).accept(path,source_name=filename)
                    with Session(engine) as session:
                        guard();return self.document(session,result.receipt.id,identity)
                finally:
                    # Only our newly created, fixed-name inbox file; never the original.
                    if path.is_file() and not path.is_symlink():path.unlink()
            return await run_in_threadpool(protected_write,self.auth,self.lock,request,identity,perform)

        @router.get('/{receipt_id}')
        def detail(receipt_id:UUID,request:Request,identity=Depends(self.auth.read)):
            self.office.require()
            with self.lock,Session(self.existing()) as session:result=self.document(session,str(receipt_id),identity)
            self.read_again(request,identity,str(receipt_id))
            return result

        @router.get('/{receipt_id}/history')
        def history(receipt_id:UUID,request:Request,before:int|None=Query(default=None,ge=1),identity=Depends(self.auth.read)):
            self.office.require()
            with self.lock,Session(self.existing()) as session:
                self.access(session,str(receipt_id),identity)
                result=self.history(session,str(receipt_id),before)
            self.read_again(request,identity,str(receipt_id))
            return result

        @router.get('/{receipt_id}/original')
        def original(receipt_id:UUID,request:Request,identity=Depends(self.auth.read)):
            self.office.require()
            with self.lock,Session(self.existing()) as session:
                self.access(session,str(receipt_id),identity)
                receipt=session.get(Receipt,str(receipt_id));meta=self.metadata(session,str(receipt_id))
                raw=self.original(receipt)
            self.read_again(request,identity,str(receipt_id))
            return Response(raw,media_type=receipt.mime_type,headers={'Cache-Control':'no-store',
                'X-Content-Type-Options':'nosniff','Content-Disposition':"inline; filename*=UTF-8''"+quote(meta['source_name'],safe='')})

        @router.post('/{receipt_id}/extract')
        def recognize(receipt_id:UUID,body:ReceiptCommand,request:Request,identity=Depends(self.auth.write)):
            self.office.require();identifier=str(receipt_id)
            # Bounded expensive OCR outside the SQLite/auth transaction. Recheck
            # account and native version before recording its suggestion.
            with self.lock,Session(self.existing()) as session:
                self.access(session,identifier,identity,write=True)
                receipt=session.get(Receipt,identifier)
                if receipt.row_version!=body.version:raise Conflict('票据已更新，请重新打开后识别。')
                raw=self.original(receipt);mime=receipt.mime_type
            try:result=extract(raw,mime)
            except ValueError as exc:result={'error':str(exc),'requires_human_confirmation':True}
            def operation(session):
                self.access(session,identifier,identity,write=True)
                self.event(session,identifier,'extract',identity,{'reason':body.reason,'source_sha256':sha256(raw).hexdigest(),**result})
            return self.mutate(request,identity,identifier,body,'extract',operation)

        @router.get('/{receipt_id}/pages/{page}')
        def preview(receipt_id:UUID,page:int,request:Request,identity=Depends(self.auth.read)):
            self.office.require();identifier=str(receipt_id)
            with self.lock,Session(self.existing()) as session:
                self.access(session,identifier,identity)
                receipt=session.get(Receipt,identifier);metadata=self.metadata(session,identifier)
                if receipt.mime_type!='application/pdf' or not 1<=page<=min(metadata['page_count'],12):
                    raise HTTPException(404,'没有找到这一页，请重新打开原件。')
                raw=self.original(receipt)
            # Rendering does not hold a business/SQLite/auth transaction. Check
            # current object authority again before returning any image bytes.
            image=preview_pdf_page(raw,page)
            self.read_again(request,identity,identifier)
            return Response(image,media_type='image/png',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"inline; filename*=UTF-8''"+quote(metadata['source_name']+'.page-'+str(page)+'.png',safe='')})

        def review_route(action):
            @router.post('/{receipt_id}/'+action)
            def review(receipt_id:UUID,body:ReceiptReview,request:Request,identity=Depends(self.auth.write)):
                self.office.require();identifier=str(receipt_id)
                def operation(session):
                    self.access(session,identifier,identity,write=True)
                    self.editable(identifier)
                    if not body.confirmed:raise ValueError('请先对照原件核对本次票据信息。')
                    expected=list(range(1,self.metadata(session,identifier)['page_count']+1))
                    if sorted(body.reviewed_pages)!=expected:raise ValueError('请逐页对照原件核对并勾选后保存。')
                    if action=='confirm':confirm_receipt(session,identifier,body.version,body.fields,native_receipt_actor(identity))
                    else:append_review_edit(session,identifier,body.version,body.fields,native_receipt_actor(identity))
                    self.event(session,identifier,action,identity,{'reason':body.reason,'reviewed_pages':expected})
                return self.mutate(request,identity,identifier,body,action,operation)
        review_route('edit');review_route('confirm')

        @router.post('/{receipt_id}/attach/{claim_id}')
        def attach(receipt_id:UUID,claim_id:UUID,body:ReceiptCommand,request:Request,identity=Depends(self.auth.write)):
            """Explicitly reuse the exact original as the claim's native evidence.

            The claim keeps its own immutable evidence copy. This introduces no
            new invoice, allocation, approval or second amount in either ledger.
            body.version is the claim version for this route.
            """
            self.office.require();self.employee(identity)
            files=self.office.native['reimbursement'].files
            def operation(guard):
                with Session(self.existing()) as session:
                    self.access(session,str(receipt_id),identity,write=True)
                    receipt=session.get(Receipt,str(receipt_id));raw=self.original(receipt)
                    metadata=self.metadata(session,str(receipt_id))
                with files.store.connect() as db:
                    hint=files.owner(str(claim_id),db)
                    self.office.policy.authority('reimbursement',hint,'upload',identity)
                    if not any(str(line.get('receipt_id'))==str(receipt_id) for line in hint['data']['facts']['lines']):
                        raise Conflict('请先在本申请费用明细选择并保存这张发票，再加入办理依据。')
                guarded=self.office.policy.guarded('reimbursement',hint,'upload',identity,identity['username'],guard)
                saved=files.upload(str(claim_id),EvidenceUpload(key=body.key,version=body.version,
                    filename=metadata['source_name'],reason=body.reason),raw,identity['username'],guard=guarded)
                return self.office.safe_result(saved,identity)
            return protected_write(self.auth,self.lock,request,identity,operation)

    @staticmethod
    def directory(path):
        for part in (path,*path.parents):
            stat=part.lstat()
            if part.is_symlink() or getattr(stat,'st_file_attributes',0)&0x400:
                raise Conflict('资料位置发生变化，请检查本机部署后重试。')

    def engine(self,guard=None):
        self.directory(self.root)
        database=self.root/'finance_receipts.sqlite3'
        if self._engine is not None:
            self.sources.ordinary(database)
            return self._engine
        if not database.exists():
            if guard is None:raise HTTPException(404,'尚未上传本人票据。')
            guard();upgrade_database(self.root);guard()
        self.sources.ordinary(database)
        engine=create_engine_for_root(self.root)
        if guard is None:
            # Read paths never install a schema or assign legacy ownership.
            with engine.connect() as connection:
                count=connection.execute(text("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('office_receipt_owners','office_receipt_events')")).scalar()
            if count!=2:raise HTTPException(404,'尚未上传本人票据。')
        else:
            with engine.begin() as connection:
                guard()
                connection.execute(text('CREATE TABLE IF NOT EXISTS office_receipt_owners(receipt_id TEXT PRIMARY KEY REFERENCES receipts(id),tenant_id TEXT NOT NULL,actor TEXT NOT NULL,upload_key TEXT NOT NULL,data TEXT NOT NULL,UNIQUE(tenant_id,actor,upload_key))'))
                connection.execute(text('CREATE TABLE IF NOT EXISTS office_receipt_events(id INTEGER PRIMARY KEY AUTOINCREMENT,receipt_id TEXT NOT NULL REFERENCES receipts(id),action TEXT NOT NULL,actor TEXT NOT NULL,command_key TEXT,payload TEXT NOT NULL,UNIQUE(actor,command_key))'))
                connection.execute(text('CREATE INDEX IF NOT EXISTS office_receipt_events_receipt ON office_receipt_events(receipt_id,id)'))
                guard()
        self._engine=engine
        return engine

    def ready(self):
        if not (self.root/'finance_receipts.sqlite3').exists():return False
        try:self.engine();return True
        except HTTPException as exc:
            if exc.status_code==404:return False
            raise

    def existing(self):
        if not self.ready():raise HTTPException(404,'尚未上传本人票据。')
        return self.engine()

    def read_again(self,request,identity,identifier):
        # Refresh outside the domain lock: legacy auth-first readers must not
        # deadlock with a domain-first protected write.
        self.auth.read(request)
        with self.lock,Session(self.existing()) as session:self.access(session,identifier,identity)

    def employee(self,identity):
        self.office.require();self.office.policy.principal(identity)
        if 'BUSINESS_USER' not in identity['roles']:raise HTTPException(403,'请由经办人上传和核对本人票据。')

    @staticmethod
    def metadata(session,identifier):
        raw=session.execute(text('SELECT data FROM office_receipt_owners WHERE receipt_id=:id'),{'id':identifier}).scalar()
        if raw is None:raise HTTPException(404,'未找到本人可用的票据。')
        return json.loads(raw)

    def access(self,session,identifier,identity,*,write=False):
        self.office.policy.principal(identity)
        row=session.execute(text('SELECT tenant_id,actor FROM office_receipt_owners WHERE receipt_id=:id'),{'id':identifier}).first()
        if row is not None and row[0]==identity['tenant_id'] and row[1]==identity['username'] and 'BUSINESS_USER' in identity['roles']:
            return
        # Wider reviewers see a receipt only through a currently visible claim.
        if not write and row is not None and row[0]==identity['tenant_id'] and set(identity['roles'])&{'ADMIN','REVIEWER','OPERATOR'}:
            with self.office.finance.store.connect() as db:
                for native in db.execute("SELECT DISTINCT records.* FROM records,json_each(records.data,'$.facts.lines') AS line WHERE kind='reimbursement' AND json_extract(line.value,'$.receipt_id')=?",(identifier,)):
                    if self.office.policy.visible(self.office.finance.store.row(native),identity):return
            with self.office.people.admin.connect() as db:
                for native in db.execute("SELECT DISTINCT records.* FROM records,json_each(records.data,'$.procurement.references') AS ref WHERE kind='purchase' AND json_extract(ref.value,'$.source.kind')='receipt' AND json_extract(ref.value,'$.source.id')=?",(identifier,)):
                    if self.office.policy.visible(self.office.people.admin.row(native),identity):return
        raise HTTPException(404,'未找到本人可用的票据，请从业务页面重新选择。')

    def receipt_scope(self,identifier,identity,row=None):
        if not self.ready():return False
        try:
            with Session(self.engine()) as session:self.access(session,identifier,identity,write=True)
            return True
        except HTTPException as exc:
            if exc.status_code in {403,404}:return False
            raise

    def editable(self,identifier):
        # Shared domain lock serializes with create/edit/submit/approve/pay.
        with self.office.finance.store.connect() as db:
            found=db.execute("SELECT 1 FROM records,json_each(records.data,'$.facts.lines') AS line WHERE kind='reimbursement' AND json_extract(line.value,'$.receipt_id')=? AND json_extract(records.data,'$.status') NOT IN ('draft','returned','cancelled') LIMIT 1",(identifier,)).fetchone()
        if found:raise Conflict('票据已有申请进入审批或付款流程，请先退回核对；原确认与历史仍保留。')
        with self.office.people.admin.connect() as db:
            found=db.execute("SELECT 1 FROM records,json_each(records.data,'$.procurement.references') AS ref WHERE kind='purchase' AND json_extract(ref.value,'$.status')='active' AND json_extract(ref.value,'$.source.kind')='receipt' AND json_extract(ref.value,'$.source.id')=? AND json_extract(records.data,'$.status') IN ('approved','ordered','receiving','received','archived') LIMIT 1",(identifier,)).fetchone()
        if found:raise Conflict('票据仍关联已批准或已下单采购，请先重开核对并解除关联；原版本仍保留。')

    def original(self,receipt):
        row={'evidence_path':receipt.evidence_path,'byte_size':receipt.byte_size,'sha256':receipt.sha256}
        self.sources.original(row)
        raw=(self.root/receipt.evidence_path).read_bytes()
        if len(raw)!=receipt.byte_size or sha256(raw).hexdigest()!=receipt.sha256:raise Conflict('票据原件完整性检查未通过。')
        return raw

    @staticmethod
    def event(session,identifier,action,identity,payload,command_key=None):
        data={**payload,'at':datetime.now(timezone.utc).isoformat(),'actor_identity':actor_snapshot(identity),
              'native_actor_id':native_receipt_actor(identity)}
        session.execute(text('INSERT INTO office_receipt_events(receipt_id,action,actor,command_key,payload) VALUES(:id,:action,:actor,:key,:payload)'),
            {'id':identifier,'action':action,'actor':identity['username'],'key':command_key,'payload':encoded(data)})

    @staticmethod
    def history(session,identifier,before=None):
        args={'id':identifier}
        where='receipt_id=:id'
        if before is not None:where+=' AND id<:before';args['before']=before
        rows=session.execute(text('SELECT id,action,payload FROM office_receipt_events WHERE '+where+' ORDER BY id DESC LIMIT 101'),args).all()
        return {'items':[{'id':r[0],'action':r[1],**json.loads(r[2])} for r in rows[:100]],'next':rows[99][0] if len(rows)>100 else None}

    def document(self,session,identifier,identity,*,events=True):
        self.access(session,identifier,identity)
        receipt=session.get(Receipt,identifier);document=load_review_document(session,identifier)
        result={'id':identifier,'version':receipt.row_version,'state':receipt.state,'fields':document.fields.model_dump(mode='json'),
            'original':self.metadata(session,identifier),'can_edit':False,'url':'/api/erp/office/receipts/'+identifier+'/original'}
        if receipt.mime_type=='application/pdf':
            count=result['original']['page_count']
            if type(count) is not int or not 1<=count<=12:raise Conflict('原件页数无法核对，请下载原件并联系维护人员。')
            result['preview_pages']=[{'page':number,'url':'/api/erp/office/receipts/'+identifier+'/pages/'+str(number)} for number in range(1,count+1)]
        try:self.access(session,identifier,identity,write=True);self.editable(identifier);result['can_edit']=True
        except (HTTPException,Conflict):pass
        if events:result['history']=self.history(session,identifier)
        return result

    def mutate(self,request,identity,identifier,body,action,operation):
        signature=sha256(encoded([identifier,action,body.model_dump(mode='json')]).encode()).hexdigest()
        def execute(guard):
            with Session(self.existing()) as session:
                begin_immediate(session);guard();self.employee(identity)
                self.access(session,identifier,identity,write=True)
                saved=session.execute(text('SELECT receipt_id,payload FROM office_receipt_events WHERE actor=:actor AND command_key=:key'),
                    {'actor':identity['username'],'key':body.key}).first()
                if saved:
                    if saved[0]!=identifier or json.loads(saved[1]).get('signature')!=signature:raise Conflict('本次办理内容已变化，请重新打开票据。')
                else:
                    receipt=session.get(Receipt,identifier)
                    if receipt.row_version!=body.version:raise Conflict('票据已更新，请重新打开后办理。')
                    operation(session)
                    # Provisional OCR is only an append-only processing event.
                    # Native invoice facts/version change on human edit/confirm,
                    # so rereading an original cannot invalidate approved links.
                    self.event(session,identifier,'command',identity,{'signature':signature,'operation':action},body.key)
                session.flush();result=self.document(session,identifier,identity);guard();session.commit();return result
        try:return protected_write(self.auth,self.lock,request,identity,execute)
        except VersionConflict:raise Conflict('票据已更新，请重新打开后办理。') from None
        except (ConfirmationRejected,ReviewDataError):raise ValueError('票据尚未达到确认条件，请核对类型、票号、日期、商家、未税金额、税额和合计。') from None

    def report_snapshots(self,detail,identity):
        if 'reimbursement' in detail:
            identifiers=sorted({str(line['receipt_id']) for line in detail['reimbursement']['data']['facts']['lines'] if line.get('receipt_id')})
        else:
            identifiers=sorted({link['source']['id'] for link in (detail['purchase']['data'].get('procurement') or {}).get('references',[]) if link['source']['kind']=='receipt'})
        if not identifiers:return []
        snapshots=[]
        with Session(self.existing()) as session:
            for identifier in identifiers:
                item=self.document(session,identifier,identity,events=False)
                # Reports keep processing facts and review evidence, without
                # duplicating potentially large provisional OCR transcripts.
                history=self.history(session,identifier)
                item['history']={'next':history['next'],'items':[]}
                for event in history['items']:
                    if event['action']=='command':continue
                    value={k:v for k,v in event.items() if k not in {'pages','fields'}}
                    if 'pages' in event:value['pages']=[{k:v for k,v in page.items() if k!='text'} for page in event['pages']]
                    item['history']['items'].append(value)
                item.pop('can_edit',None);snapshots.append(item)
        return snapshots
