"""Purpose-bound publication of native confirmed contracts to one purchase.

The parent grant changes by version; every publication is an immutable ERP
record with a local integrity digest. Native legal facts, contract approval,
purchase amounts, and saved reports are never rewritten by publication/revoke.
Scope callbacks use a short read-only ERP transaction, closed BEFORE touching
legal/native stores, to avoid cross-domain writer-lock inversion.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime,timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import PurePosixPath
import sqlite3
from typing import Literal
from urllib.parse import quote
from uuid import UUID,uuid4

from fastapi import APIRouter,Depends,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import Field

from core.contracts import Input
from core.erp_attribution import token
from core.erp_office_policy import actor_snapshot,owner
from core.erp_office_sources import project_occupations
from core.store import Conflict,Missing,encoded
from core.workflow_files import validate_file
from core.write_authority import protected_write

GRANT_KIND='erp_contract_grant'
RELEASE_KIND='erp_contract_release'
MAX_RELEASE_BYTES=8*1024*1024


def pair_key(tenant,purchase_id,contract_id):
    return 'office.contract-grant:'+sha256(encoded([tenant,purchase_id,contract_id]).encode()).hexdigest()


def source_summary(source):
    result={key:deepcopy(source[key]) for key in ('kind','id','version','label','party','currency','total','fingerprint')}
    if result['kind']!='contract' or any(not isinstance(result[key],str) or not 1<=len(result[key])<=160 for key in ('label','party')):
        raise Conflict('合同摘要不完整或过长，请先核对原合同。')
    return result


def snapshot_material(record,share_level):
    if share_level=='summary':return None
    data=record['data'];text=data['source']
    if not isinstance(text,str) or not 1<=len(text)<=100_000 or sha256(text.encode()).hexdigest()!=data['source_sha256']:
        raise Conflict('合同原文完整性无法确认，请先核对原合同。')
    material={'text':text,'text_sha256':data['source_sha256'],'fields':deepcopy(data['fields']),
        'review':deepcopy(data['review']),'document':None}
    document=data.get('source_document')
    if document is not None:
        try:
            raw=base64.b64decode(document['content_base64'],validate=True)
            if not 0<len(raw)<=4_000_000 or document['size']!=len(raw) or sha256(raw).hexdigest()!=document['sha256'] or document['text_sha256']!=material['text_sha256']:
                raise ValueError()
            filename=document['filename']
            if PurePosixPath(filename).suffix.lower() not in {'.txt','.docx','.pdf'}:raise ValueError()
            checked=validate_file(filename,raw)
            material['document']={**checked,'content_base64':base64.b64encode(raw).decode('ascii'),
                'text_sha256':material['text_sha256']}
        except (KeyError,TypeError,ValueError):raise Conflict('合同原件无法安全提供，请保留原件并重新核对格式与完整性。') from None
    return material


def checked_release(row):
    if row['kind']!=RELEASE_KIND or row['version']!=1:raise Conflict('合同授权历史格式无法确认，请保留原记录并联系维护人员。')
    data=deepcopy(row['data']);digest=data.pop('snapshot_sha256',None)
    if data.get('schema')!='office-contract-release/1' or len(encoded(data).encode())>MAX_RELEASE_BYTES or sha256(encoded(data).encode()).hexdigest()!=digest:
        raise Conflict('合同授权历史完整性检查未通过，请保留原记录并联系维护人员。')
    material=data.get('material')
    if material is not None:
        if sha256(material['text'].encode()).hexdigest()!=material['text_sha256']:
            raise Conflict('授权合同原文完整性检查未通过，请联系维护人员。')
        document=material.get('document')
        if document:
            try:
                raw=base64.b64decode(document['content_base64'],validate=True)
                if not 0<len(raw)<=4_000_000 or len(raw)!=document['size'] or sha256(raw).hexdigest()!=document['sha256']:
                    raise ValueError()
            except (KeyError,TypeError,ValueError):raise Conflict('授权合同原件完整性检查未通过，请联系维护人员。') from None
    return row['data']


class PublishContract(Input):
    key:str=Field(min_length=8,max_length=128)
    purchase_version:int=Field(ge=1,strict=True)
    purchase_fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')
    contract_id:UUID
    source_fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')
    grant_version:int=Field(ge=0,strict=True)
    share_level:Literal['summary','full_document']
    reason:str=Field(min_length=10,max_length=1000)
    confirmed:Literal[True]


class RevokeContract(Input):
    key:str=Field(min_length=8,max_length=128)
    version:int=Field(ge=1,strict=True)
    reason:str=Field(min_length=10,max_length=1000)
    confirmed:Literal[True]


class OfficeContracts:
    def __init__(self,office):
        self.office,self.auth,self.store,self.sources=office,office.auth,office.erp.store,office.people.purchases.sources
        office.policy.contract_scope=self.contract_scope
        office.people.purchases.office_policy.contract_scope=self.contract_scope
        self.router=APIRouter(prefix='/api/erp/office',dependencies=[Depends(self.auth.read)])
        router=self.router

        @router.get('/contracts/catalog')
        def catalog(request:Request,q:str=Query(default='',max_length=160),before:UUID|None=None,
                    limit:int=Query(default=25,ge=1,le=100),identity=Depends(self.auth.read)):
            self.admin(identity);roles=tuple(sorted(identity['roles']))
            legal=self.sources.legal
            self.sources.ordinary(legal.path)
            scope="kind='contract'";args=[]
            with self.office.lock,legal.connect() as db:
                if before:
                    position=db.execute('SELECT rowid FROM records WHERE id=? AND '+scope,(str(before),)).fetchone()
                    if position is None:raise HTTPException(404,'查询位置已失效，请重新查询。')
                    scope+=' AND rowid<?';args.append(position[0])
                if q.strip():
                    scope+=" AND instr(lower(coalesce(json_extract(data,'$.fields.title'),'')||' '||coalesce(json_extract(data,'$.fields.party'),'')),lower(?))>0"
                    args.append(q.strip())
                rows=db.execute('SELECT id,kind,version,CASE WHEN length(CAST(data AS BLOB))<=? THEN data END AS data FROM records WHERE '+scope+' ORDER BY rowid DESC LIMIT ?',
                    [MAX_RELEASE_BYTES,*args,limit+1]).fetchall()
                items=[]
                for raw in rows[:limit]:
                    if raw['data'] is None:
                        items.append({'id':raw['id'],'can_select':False,'notice':'合同内容超出本次提供范围，请分包核对。'});continue
                    try:items.append({**source_summary(self.sources.contract(raw['id'],db=db)),'can_select':True})
                    except (Conflict,Missing) as exc:items.append({'id':raw['id'],'can_select':False,'notice':str(exc)})
            self.office.read_guard(request,identity,roles);self.admin(identity)
            return {'items':items,'next':rows[limit-1]['id'] if len(rows)>limit else None}

        @router.get('/purchase/{purchase_id}/contracts/grants')
        def grants(purchase_id:UUID,request:Request,identity=Depends(self.auth.read)):
            self.office.require();roles=tuple(sorted(identity['roles']))
            with self.office.lock:
                purchase=self.office.people.purchases.store.get(str(purchase_id));self.office.policy.read(purchase,identity)
                result=self.for_case(purchase,identity)
            self.office.read_guard(request,identity,roles)
            return {'items':result,'can_manage':'ADMIN' in identity['roles']}

        @router.post('/purchase/{purchase_id}/contracts/grants')
        def publish(purchase_id:UUID,body:PublishContract,request:Request,identity=Depends(self.auth.write)):
            self.office.require()
            def execute(guard):
                def guarded():guard();self.admin(identity)
                def operation(db):
                    purchase=self.office.people.purchases.store.get(str(purchase_id));self.office.policy.read(purchase,identity)
                    if purchase['kind']!='purchase' or purchase['version']!=body.purchase_version or token(purchase)!=body.purchase_fingerprint:
                        raise Conflict('采购已有变化，请重新打开采购后提供合同。')
                    self.sources.ordinary(self.sources.legal.path)
                    with self.sources.legal.connect() as legal_db:
                        source=source_summary(self.current_source(str(body.contract_id),legal_db))
                        if source['fingerprint']!=body.source_fingerprint:raise Conflict('合同约定已变化，请重新核对当前合同。')
                        record=self.sources.legal.get(str(body.contract_id),legal_db)
                        material=snapshot_material(record,body.share_level)
                    dedupe=pair_key(identity['tenant_id'],str(purchase_id),str(body.contract_id))
                    existing=db.execute('SELECT * FROM records WHERE dedupe=?',(dedupe,)).fetchone()
                    current=self.store.row(existing) if existing else None
                    if current is None and db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.purchase_id')=? AND json_extract(data,'$.tenant_id')=?",
                        (GRANT_KIND,str(purchase_id),identity['tenant_id'])).fetchone()[0]>=200:
                        raise Conflict('本采购已达合同授权数量上限，请保留记录并核对归档安排。')
                    if (current['version'] if current else 0)!=body.grant_version:
                        raise Conflict('本合同授权已有变化，请读取最新记录后重试。')
                    if current:self.valid_parent(current,purchase,identity)
                    history=deepcopy(current['data']['history']) if current else []
                    if len(history)>=200:raise Conflict('本采购合同授权历史已达上限，请保留原记录并核对归档安排。')
                    parent_id=current['id'] if current else str(uuid4());release_id=str(uuid4());at=datetime.now(timezone.utc).isoformat()
                    # The common domain lock prevents native legal changes
                    # between the verified agreement and material capture.
                    release={'schema':'office-contract-release/1','parent_id':parent_id,'tenant_id':identity['tenant_id'],
                        'purchase_id':str(purchase_id),'grantee_actor':owner(purchase),'source':source,'share_level':body.share_level,
                        'material':material,'actor_identity':actor_snapshot(identity),'at':at,'reason':body.reason}
                    if len(encoded(release).encode())>MAX_RELEASE_BYTES:raise Conflict('合同资料超过单次提供容量，请保留原件并分包核对。')
                    release['snapshot_sha256']=sha256(encoded(release).encode()).hexdigest()
                    history.append({'action':'publish','release_id':release_id,'source':source,'share_level':body.share_level,
                        'actor_identity':actor_snapshot(identity),'at':at,'reason':body.reason})
                    data={'schema':'office-contract-grant/1','tenant_id':identity['tenant_id'],'purchase_id':str(purchase_id),
                        'grantee_actor':owner(purchase),'contract_id':str(body.contract_id),'status':'active','source':source,
                        'share_level':body.share_level,'latest_release':release_id,'history':history}
                    if len(encoded(data).encode())>1024*1024:raise Conflict('本采购授权历史超出读取容量，请保留记录并核对归档安排。')
                    db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(release_id,RELEASE_KIND,1,encoded(release)))
                    self.store.event(db,release_id,'published',1)
                    version=(current['version']+1) if current else 1
                    if current:db.execute('UPDATE records SET version=?,data=? WHERE id=?',(version,encoded(data),parent_id))
                    else:db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(parent_id,GRANT_KIND,version,encoded(data),dedupe))
                    self.store.event(db,parent_id,'published',version)
                    return self.public(self.store.get(parent_id,db),identity)
                return self.store.command(body.key,['office.contract.publish',str(purchase_id),body.model_dump(mode='json'),identity['username']],operation,guard=guarded)
            return protected_write(self.auth,self.office.lock,request,identity,execute)

        @router.post('/purchase/{purchase_id}/contracts/grants/{grant_id}/revoke')
        def revoke(purchase_id:UUID,grant_id:UUID,body:RevokeContract,request:Request,identity=Depends(self.auth.write)):
            self.office.require()
            def execute(guard):
                def guarded():guard();self.admin(identity)
                def change(current,db):
                    purchase=self.office.people.purchases.store.get(str(purchase_id));self.office.policy.read(purchase,identity)
                    self.valid_parent(current,purchase,identity)
                    if current['data']['status']!='active':raise Conflict('本合同授权已撤销，请保留原历史或重新提供合同。')
                    data=deepcopy(current['data'])
                    if len(data['history'])>=200:raise Conflict('授权历史已达上限，请保留记录并联系维护人员。')
                    data['status']='revoked';data['history'].append({'action':'revoke','release_id':data['latest_release'],
                        'source':deepcopy(data['source']),'share_level':data['share_level'],'actor_identity':actor_snapshot(identity),
                        'at':datetime.now(timezone.utc).isoformat(),'reason':body.reason})
                    return data
                saved=self.store.change(str(grant_id),body.version,'office.contract.revoke',body.key,
                    [str(purchase_id),body.model_dump(mode='json'),identity['username']],change,guard=guarded)
                return self.public(saved,identity)
            return protected_write(self.auth,self.office.lock,request,identity,execute)

        @router.get('/purchase/{purchase_id}/contracts/grants/{grant_id}/releases/{release_id}')
        def material(purchase_id:UUID,grant_id:UUID,release_id:UUID,request:Request,identity=Depends(self.auth.read)):
            roles=tuple(sorted(identity['roles']))
            with self.office.lock:parent,release=self.material_access(str(purchase_id),str(grant_id),str(release_id),identity)
            self.office.read_guard(request,identity,roles)
            with self.office.lock:self.material_access(str(purchase_id),str(grant_id),str(release_id),identity)
            self.office.read_guard(request,identity,roles)
            document=release['material']['document'];public_material=deepcopy(release['material'])
            if document:
                public_material['document']={key:value for key,value in document.items() if key!='content_base64'}
                public_material['document']['url']=request.url.path+'/original'
            return {'source':deepcopy(release['source']),'material':public_material,'published_at':release['at'],
                'actor_identity':deepcopy(release['actor_identity']),'reason':release['reason'],
                'notice':'以下为该次提供时的合同资料，不代表当前合同约定；新增关联须重新核对当前授权和原合同。'}

        @router.get('/purchase/{purchase_id}/contracts/grants/{grant_id}/releases/{release_id}/original')
        def original(purchase_id:UUID,grant_id:UUID,release_id:UUID,request:Request,identity=Depends(self.auth.read)):
            roles=tuple(sorted(identity['roles']))
            with self.office.lock:
                _,release=self.material_access(str(purchase_id),str(grant_id),str(release_id),identity)
                material=release['material'];document=material['document']
                raw=base64.b64decode(document['content_base64'],validate=True) if document else material['text'].encode('utf-8')
                name=document['filename'] if document else '授权时合同原文.txt';digest=sha256(raw).hexdigest()
            self.office.read_guard(request,identity,roles)
            with self.office.lock:self.material_access(str(purchase_id),str(grant_id),str(release_id),identity)
            self.office.read_guard(request,identity,roles)
            return Response(raw,media_type='application/octet-stream',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'X-Content-SHA256':digest,'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name,safe='')})

    def admin(self,identity):
        self.office.require();self.office.policy.principal(identity)
        if 'ADMIN' not in identity['roles']:raise HTTPException(403,'请由管理员提供或撤销合同资料。')

    def valid_parent(self,parent,purchase,identity):
        data=parent['data']
        if (parent['kind']!=GRANT_KIND or data.get('schema')!='office-contract-grant/1' or
            data.get('purchase_id')!=purchase['id'] or data.get('tenant_id')!=identity['tenant_id'] or data.get('grantee_actor')!=owner(purchase) or
            data.get('status') not in {'active','revoked'} or data.get('share_level') not in {'summary','full_document'} or
            data.get('contract_id')!=(data.get('source') or {}).get('id')):
            raise HTTPException(404,'未找到本采购的合同授权记录。')

    @contextmanager
    def readonly(self):
        db=None
        try:
            self.sources.ordinary(self.store.path)
            db=sqlite3.connect(self.store.path.as_uri()+'?mode=ro',uri=True,timeout=3);db.row_factory=sqlite3.Row
            db.execute('PRAGMA query_only=ON');db.execute('BEGIN');yield db
        except (OSError,sqlite3.Error) as exc:raise Conflict('合同授权暂不可读取，请稍后刷新或联系管理员。') from exc
        finally:
            if db is not None:db.close()

    def grant_for(self,purchase,contract_id,identity):
        with self.readonly() as db:
            raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                (GRANT_KIND,pair_key(identity['tenant_id'],purchase['id'],str(contract_id)))).fetchone()
            parent=self.store.row(raw) if raw else None
        if parent:self.valid_parent(parent,purchase,identity)
        return parent

    def contract_scope(self,identifier,identity,purchase=None):
        self.office.policy.principal(identity)
        if purchase is None or purchase.get('kind')!='purchase' or owner(purchase)!=identity['username']:return False
        parent=self.grant_for(purchase,identifier,identity)
        if not parent or parent['data']['status']!='active':return False
        # The RO ERP transaction is already closed here. Never hold it while
        # acquiring a native legal transaction beneath a purchase writer.
        try:current=self.current_source(str(identifier))
        except (Conflict,Missing):return False
        if current['fingerprint']!=parent['data']['source']['fingerprint']:return False
        return {'kind':'contract-grant','grant_id':parent['id'],'grant_version':parent['version'],
            'release_id':parent['data']['latest_release'],'source_fingerprint':current['fingerprint'],
            'tenant_id':identity['tenant_id'],'grantee_actor':owner(purchase)}

    def current_source(self,identifier,db=None):
        if db is None:
            self.sources.ordinary(self.sources.legal.path)
            with self.sources.legal.connect() as connection:return self.current_source(identifier,connection)
        size=db.execute('SELECT length(CAST(data AS BLOB)) FROM records WHERE id=? AND kind=?',(identifier,'contract')).fetchone()
        if size is None:raise Missing('未找到这份原合同，请重新选择。')
        if size[0]>MAX_RELEASE_BYTES:raise Conflict('合同资料超出本次读取范围，请先分包核对。')
        return self.sources.contract(identifier,db=db)

    @staticmethod
    def public(parent,identity):
        data=parent['data'];full=data['status']=='active' and data['share_level']=='full_document'
        return {'id':parent['id'],'version':parent['version'],'status':data['status'],'contract_id':data['contract_id'],
            'source':deepcopy(data['source']),'share_level':data['share_level'],'latest_release':data['latest_release'],
            'history':[{**deepcopy(event),'can_view':event['action']=='publish' and event['share_level']=='full_document' and
                (full or 'ADMIN' in identity['roles'])} for event in data['history']]}

    def for_case(self,purchase,identity):
        with self.readonly() as db:
            rows=db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.purchase_id')=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 201",
                (GRANT_KIND,purchase['id'],identity['tenant_id'])).fetchall()
            if len(rows)>200:raise Conflict('本采购合同授权超过单次读取范围，请联系维护人员分批核对。')
            parents=[self.store.row(row) for row in rows]
        result=[]
        for parent in parents:self.valid_parent(parent,purchase,identity);result.append(self.public(parent,identity))
        return result

    def material_access(self,purchase_id,grant_id,release_id,identity):
        self.office.require();self.office.policy.principal(identity)
        purchase=self.office.people.purchases.store.get(purchase_id);self.office.policy.read(purchase,identity)
        with self.readonly() as db:
            parent=self.store.get(grant_id,db);self.valid_parent(parent,purchase,identity)
            if 'ADMIN' not in identity['roles'] and (parent['data']['status']!='active' or parent['data']['share_level']!='full_document'):
                raise HTTPException(403,'本合同原文与原件未提供给本采购或已撤销，请联系管理员。')
            raw=db.execute("SELECT * FROM records WHERE id=? AND kind=? AND json_extract(data,'$.parent_id')=?",(release_id,RELEASE_KIND,grant_id)).fetchone()
            release=self.store.row(raw)
        data=checked_release(release)
        if (data.get('parent_id')!=grant_id or data.get('purchase_id')!=purchase_id or data.get('tenant_id')!=identity['tenant_id'] or data.get('grantee_actor')!=owner(purchase) or
            (data.get('source') or {}).get('id')!=parent['data']['contract_id']):
            raise HTTPException(404,'未找到本采购的合同资料。')
        if data.get('share_level')!='full_document' or data.get('material') is None:
            raise HTTPException(404,'该次仅提供合同摘要，没有单独的原文与原件。')
        return parent,data

    def choices(self,purchase,identity,q,before,limit):
        with self.readonly() as db:
            scope="kind=? AND json_extract(data,'$.purchase_id')=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.status')='active'"
            args=[GRANT_KIND,purchase['id'],identity['tenant_id']]
            if before:
                position=db.execute('SELECT rowid FROM records WHERE id=? AND '+scope,[str(before),*args]).fetchone()
                if position is None:raise HTTPException(404,'查询位置已失效，请重新查询。')
                scope+=' AND rowid<?';args.append(position[0])
            if q.strip():scope+=" AND instr(lower(json_extract(data,'$.source.label')||' '||json_extract(data,'$.source.party')),lower(?))>0";args.append(q.strip())
            rows=db.execute('SELECT * FROM records WHERE '+scope+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1]).fetchall()
            parents=[self.store.row(row) for row in rows]
        items=[]
        with self.office.people.admin.connect() as db:
            for parent in parents[:limit]:
                self.valid_parent(parent,purchase,identity);data=parent['data'];source=deepcopy(data['source'])
                try:
                    if not self.contract_scope(data['contract_id'],identity,purchase):raise Conflict('合同约定已有变化，请管理员重新提供当前资料。')
                    current=source_summary(self.current_source(data['contract_id']))
                    occupations=list(self.office.people.purchases.source_occupations(db,'contract',current['id'],current))
                    used=sum((item['amount'] for item in occupations),Decimal(0));available=Decimal(current['total'])-used
                    visible,hidden=project_occupations(self.office,occupations,identity)
                    items.append({**current,'grant_id':parent['id'],'grant_version':parent['version'],'can_select':available>0,
                        'used':format(used,'.2f'),'available':format(available,'.2f'),'occupations':visible,'hidden_occupation':hidden,
                        'notice':'全历史已占用金额仍保留，不能重复分配。' if available<=0 else ''})
                except (Conflict,Missing) as exc:items.append({**source,'can_select':False,'notice':str(exc)})
        return {'items':items,'next':parents[limit-1]['id'] if len(parents)>limit else None,'contract_available':True}
