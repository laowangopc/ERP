"""Synthetic component definitions only; deferred until overall source freeze.

The local test identity verifies component guards and transactions. It is not
an OIDC, real Core application-authorization, CSRF or production acceptance.
"""
import base64
from copy import deepcopy
from hashlib import sha256
from threading import RLock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from core.erp_attribution import token
from core.erp_office import ErpOffice
from core.erp_office_policy import OfficePolicy,actor_snapshot
from core.erp_office_contracts import (OfficeContracts,GRANT_KIND,RELEASE_KIND,checked_release,pair_key)
from core.erp_office_reports import contract_grant_sheets
from core.purchase_sources import PurchaseSources
from core.store import Store,Conflict,Missing,encoded
from people_domain.purchases import Purchases


class TestIdentity:
    __test__=False
    identity_mode='platform'
    def __init__(self):
        self.lock=RLock();self.sessions={};self.provider=SimpleNamespace(tenant_id='synthetic')
    def person(self,name,roles):
        person={'username':'platform:'+name,'display_name':'测试'+name,'roles':roles,'tenant_id':'synthetic','_sid':name}
        self.sessions[name]=person;return person
    def read(self,request:Request):
        person=self.sessions.get(getattr(request.state,'sid',None))
        if person is None:raise HTTPException(401,'测试账号已退出')
        return person
    def write(self,request:Request):return self.read(request)


@pytest.fixture
def contracts(tmp_path):
    auth=TestIdentity();admin=auth.person('admin',['ADMIN']);buyer=auth.person('buyer',['BUSINESS_USER'])
    other=auth.person('other',['BUSINESS_USER']);reviewer=auth.person('reviewer',['REVIEWER'])
    erp=Store(tmp_path/'erp','erp');legal=Store(tmp_path/'legal','legal');purchases=Store(tmp_path/'purchases','admin')
    policy=OfficePolicy(auth);native_policy=OfficePolicy(auth)
    sources=PurchaseSources(legal,tmp_path/'finance')
    office=SimpleNamespace(auth=auth,policy=policy,erp=SimpleNamespace(store=erp),lock=RLock(),
        people=SimpleNamespace(admin=purchases,purchases=SimpleNamespace(store=purchases,office_policy=native_policy,
            sources=sources,source_occupations=Purchases.source_occupations)))
    office.require=ErpOffice.require.__get__(office);office.read_guard=ErpOffice.read_guard.__get__(office)
    service=OfficeContracts(office);office.contracts=service
    purchase_id,contract_id=str(uuid4()),str(uuid4());text='【测试资料】办公采购合同，测试商店提供服务，人民币壹佰元。'
    raw=text.encode();digest=sha256(raw).hexdigest()
    data={'status':'active','source':text,'source_sha256':digest,
        'fields':{'title':'测试办公采购合同','party':'测试商店','amount':'100.00'},
        'review':{'method':'human-confirmed','source_sha256':digest},
        'source_document':{'filename':'TEST-contract.txt','size':len(raw),'sha256':digest,'text_sha256':digest,
            'format':'txt','content_base64':base64.b64encode(raw).decode()}}
    with legal.connect() as db:db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(contract_id,'contract',1,encoded(data)))
    purchase={'code':'TEST-PO','title':'测试采购','status':'requested','amount':'100.00','office_schema':1,
        'office_owner':actor_snapshot(buyer),'procurement':{}}
    with purchases.connect() as db:db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(purchase_id,'purchase',1,encoded(purchase)))
    app=FastAPI()
    @app.middleware('http')
    async def identity_header(request,call_next):
        request.state.sid=request.headers.get('x-test-identity');return await call_next(request)
    @app.exception_handler(Conflict)
    async def conflict(request,exc):return JSONResponse({'detail':str(exc)},status_code=409)
    @app.exception_handler(Missing)
    async def missing(request,exc):return JSONResponse({'detail':str(exc)},status_code=404)
    app.include_router(service.router)
    with TestClient(app) as client:
        yield SimpleNamespace(auth=auth,admin=admin,buyer=buyer,other=other,reviewer=reviewer,service=service,
            office=office,erp=erp,legal=legal,purchases=purchases,purchase_id=purchase_id,contract_id=contract_id,client=client)


def headers(person):return {'x-test-identity':person['_sid']}
def base(c):return '/api/erp/office/purchase/'+c.purchase_id+'/contracts/grants'
def publish_body(c,*,level='summary',version=0):
    purchase=c.purchases.get(c.purchase_id)
    return {'key':str(uuid4()),'purchase_version':purchase['version'],'purchase_fingerprint':token(purchase),
        'contract_id':c.contract_id,'source_fingerprint':c.service.sources.contract(c.contract_id)['fingerprint'],
        'grant_version':version,'share_level':level,'reason':'测试管理员核对采购用途后提供合同资料','confirmed':True}
def publish(c,**kwargs):
    response=c.client.post(base(c),json=publish_body(c,**kwargs),headers=headers(c.admin));assert response.status_code==200
    return response.json()
def material_url(c,grant,release=None):return base(c)+'/'+grant['id']+'/releases/'+(release or grant['latest_release'])


def test_only_current_admin_can_publish_or_revoke_contracts(contracts):
    c=contracts;body=publish_body(c)
    assert c.client.post(base(c),json=body,headers=headers(c.buyer)).status_code==403
    assert c.client.get('/api/erp/office/contracts/catalog',headers=headers(c.buyer)).status_code==403
    grant=publish(c)
    assert c.client.post(base(c)+'/'+grant['id']+'/revoke',json={'key':str(uuid4()),'version':grant['version'],
        'reason':'测试非管理员尝试撤销合同资料','confirmed':True},headers=headers(c.buyer)).status_code==403


def test_ungranted_contract_id_is_not_authority_and_publication_is_purchase_bound(contracts):
    c=contracts;purchase=c.purchases.get(c.purchase_id)
    assert not c.service.contract_scope(c.contract_id,c.buyer,purchase)
    grant=publish(c)
    proof=c.service.contract_scope(c.contract_id,c.buyer,purchase)
    assert proof['grant_id']==grant['id'] and proof['release_id']==grant['latest_release']
    assert not c.service.contract_scope(c.contract_id,c.other,purchase)
    other={**purchase,'id':str(uuid4())}
    assert not c.service.contract_scope(c.contract_id,c.buyer,other)


def test_summary_permission_allows_native_source_but_never_full_material(contracts):
    c=contracts;grant=publish(c)
    assert c.service.contract_scope(c.contract_id,c.buyer,c.purchases.get(c.purchase_id))
    assert c.client.get(material_url(c,grant),headers=headers(c.buyer)).status_code==403
    public=c.client.get(base(c),headers=headers(c.buyer)).json()
    assert 'content_base64' not in encoded(public) and 'material' not in encoded(public)


def test_full_publication_has_checked_original_and_revocation_keeps_history(contracts):
    c=contracts;grant=publish(c,level='full_document');url=material_url(c,grant)
    material=c.client.get(url,headers=headers(c.buyer));assert material.status_code==200
    assert 'content_base64' not in encoded(material.json())
    original=c.client.get(url+'/original',headers=headers(c.buyer));assert original.status_code==200
    assert sha256(original.content).hexdigest()==original.headers['X-Content-SHA256']
    stored=deepcopy(c.erp.get(grant['latest_release']))
    response=c.client.post(base(c)+'/'+grant['id']+'/revoke',json={'key':str(uuid4()),'version':grant['version'],
        'reason':'测试合同不再用于本采购，需要撤销后重新核对','confirmed':True},headers=headers(c.admin))
    assert response.status_code==200 and response.json()['status']=='revoked'
    assert c.client.get(url,headers=headers(c.buyer)).status_code==403
    assert c.client.get(url+'/original',headers=headers(c.buyer)).status_code==403
    assert c.erp.get(grant['latest_release'])==stored
    assert c.client.get(url,headers=headers(c.admin)).status_code==200
    assert not c.service.contract_scope(c.contract_id,c.buyer,c.purchases.get(c.purchase_id))


def test_renewing_with_summary_removes_old_full_material_access(contracts):
    c=contracts;first=publish(c,level='full_document');old=c.erp.get(first['latest_release'])
    second=publish(c,version=first['version'],level='summary')
    assert second['version']==2 and second['latest_release']!=first['latest_release']
    assert c.client.get(material_url(c,first),headers=headers(c.buyer)).status_code==403
    assert c.erp.get(first['latest_release'])==old and len(second['history'])==2


def test_source_metadata_does_not_revoke_grant_but_agreed_fields_change_does(contracts):
    c=contracts;publish(c);purchase=c.purchases.get(c.purchase_id)
    old=c.legal.get(c.contract_id)
    data=deepcopy(old['data']);data['metadata_note']='仅更新提醒记录'
    with c.legal.connect() as db:db.execute('UPDATE records SET version=2,data=? WHERE id=?',(encoded(data),c.contract_id))
    assert c.service.contract_scope(c.contract_id,c.buyer,purchase)
    data['fields']['amount']='200.00'
    with c.legal.connect() as db:db.execute('UPDATE records SET version=3,data=? WHERE id=?',(encoded(data),c.contract_id))
    assert not c.service.contract_scope(c.contract_id,c.buyer,purchase)


def test_private_purchase_material_is_not_exposed_to_other_employee_or_unsubmitted_reviewer(contracts):
    c=contracts;grant=publish(c,level='full_document')
    assert c.client.get(base(c),headers=headers(c.other)).status_code==404
    assert c.client.get(material_url(c,grant),headers=headers(c.other)).status_code==404
    assert c.client.get(material_url(c,grant),headers=headers(c.reviewer)).status_code==404
    row=c.purchases.get(c.purchase_id);row['data']['procurement']['office_submission']={'actor':c.buyer['username']}
    with c.purchases.connect() as db:db.execute('UPDATE records SET version=2,data=? WHERE id=?',(encoded(row['data']),c.purchase_id))
    assert c.client.get(material_url(c,grant),headers=headers(c.reviewer)).status_code==200


def test_role_or_session_revocation_is_effective_without_restarting(contracts):
    c=contracts;grant=publish(c,level='full_document');c.buyer['roles']=['READER']
    assert c.client.get(material_url(c,grant),headers=headers(c.buyer)).status_code==404
    c.auth.sessions.pop(c.admin['_sid'])
    assert c.client.get('/api/erp/office/contracts/catalog',headers=headers(c.admin)).status_code==401


def test_publication_is_idempotent_and_stale_grant_version_cannot_overwrite(contracts):
    c=contracts;body=publish_body(c);first=c.client.post(base(c),json=body,headers=headers(c.admin)).json()
    repeated=c.client.post(base(c),json=body,headers=headers(c.admin));assert repeated.status_code==200 and repeated.json()==first
    stale=publish_body(c);assert c.client.post(base(c),json=stale,headers=headers(c.admin)).status_code==409
    with c.erp.connect() as db:
        assert db.execute('SELECT count(*) FROM records WHERE kind=?',(RELEASE_KIND,)).fetchone()[0]==1


def test_changing_case_or_source_after_reading_rejects_publication(contracts):
    c=contracts;body=publish_body(c)
    with c.purchases.connect() as db:db.execute('UPDATE records SET version=2 WHERE id=?',(c.purchase_id,))
    assert c.client.post(base(c),json=body,headers=headers(c.admin)).status_code==409
    assert not c.erp.list(GRANT_KIND)


def test_admin_role_loss_before_commit_rolls_back_release_parent_and_history(contracts,monkeypatch):
    c=contracts;event=c.erp.event
    def revoke_role(db,identifier,action,version):
        event(db,identifier,action,version)
        if action=='published':c.admin['roles']=['REVIEWER']
    monkeypatch.setattr(c.erp,'event',revoke_role)
    response=c.client.post(base(c),json=publish_body(c,level='full_document'),headers=headers(c.admin))
    assert response.status_code==403
    assert not c.erp.list(GRANT_KIND) and not c.erp.list(RELEASE_KIND)


def test_scope_callback_closes_erp_read_transaction_before_native_legal_read(contracts,monkeypatch):
    c=contracts;publish(c);state={'erp_open':False};ordinary=c.service.readonly;current=c.service.current_source
    from contextlib import contextmanager
    @contextmanager
    def observed():
        with ordinary() as db:
            state['erp_open']=True
            try:yield db
            finally:state['erp_open']=False
    def legal_read(identifier,db=None):
        assert not state['erp_open'];return current(identifier,db)
    monkeypatch.setattr(c.service,'readonly',observed);monkeypatch.setattr(c.service,'current_source',legal_read)
    assert c.service.contract_scope(c.contract_id,c.buyer,c.purchases.get(c.purchase_id))


def test_release_integrity_and_foreign_release_parent_are_checked(contracts):
    c=contracts;grant=publish(c,level='full_document');release=c.erp.get(grant['latest_release'])
    altered=deepcopy(release);altered['data']['material']['text']+='不应静默改变的文字'
    with pytest.raises(Conflict):checked_release(altered)
    altered['data']['snapshot_sha256']=sha256(encoded({k:v for k,v in altered['data'].items() if k!='snapshot_sha256'}).encode()).hexdigest()
    with pytest.raises(Conflict):checked_release(altered)
    assert c.client.get(base(c)+'/'+str(uuid4())+'/releases/'+grant['latest_release'],headers=headers(c.buyer)).status_code==404


def test_policy_returns_only_public_grant_evidence_and_no_self_approval(contracts):
    c=contracts;grant=publish(c);purchase=c.purchases.get(c.purchase_id)
    proof=c.office.policy.purchase_source('contract',c.contract_id,c.buyer,purchase)
    assert proof['grant_id']==grant['id'] and '_sid' not in proof and 'material' not in proof
    c.buyer['roles']=['BUSINESS_USER','REVIEWER']
    with pytest.raises(HTTPException):c.office.policy.authority('purchase',purchase,'approve',c.buyer)


def test_grant_reports_keep_each_historical_amount_without_publishing_full_text(contracts):
    c=contracts;first=publish(c,level='full_document');row=c.legal.get(c.contract_id)
    row['data']['fields']['amount']='200.00'
    with c.legal.connect() as db:db.execute('UPDATE records SET version=2,data=? WHERE id=?',(encoded(row['data']),c.contract_id))
    publish(c,version=first['version'],level='summary')
    observations=c.service.for_case(c.purchases.get(c.purchase_id),c.buyer)
    rows=dict(contract_grant_sheets({'contract_grant_observations':observations}))['合同提供与撤销记录']
    assert str(rows[1][2])=='100.00' and str(rows[2][2])=='200.00'
    assert '【测试资料】' not in str(rows) and 'content_base64' not in str(rows)


def test_publication_does_not_change_native_purchase_approval_or_native_contract(contracts):
    c=contracts;purchase=deepcopy(c.purchases.get(c.purchase_id));contract=deepcopy(c.legal.get(c.contract_id))
    publish(c,level='full_document')
    assert c.purchases.get(c.purchase_id)==purchase and c.legal.get(c.contract_id)==contract
    assert pair_key('synthetic',c.purchase_id,c.contract_id)!=pair_key('other-tenant',c.purchase_id,c.contract_id)


def test_frozen_material_does_not_expose_later_unpublished_contract_changes(contracts):
    c=contracts;grant=publish(c,level='full_document');row=c.legal.get(c.contract_id)
    row['data']['fields']['party']='未重新提供的对方名称'
    with c.legal.connect() as db:db.execute('UPDATE records SET version=2,data=? WHERE id=?',(encoded(row['data']),c.contract_id))
    result=c.client.get(material_url(c,grant),headers=headers(c.buyer))
    assert result.status_code==200 and '未重新提供的对方名称' not in encoded(result.json())
    choices=c.service.choices(c.purchases.get(c.purchase_id),c.buyer,'',None,25)
    assert not choices['items'][0]['can_select'] and '未重新提供的对方名称' not in encoded(choices)


def test_foreign_release_cannot_be_read_through_an_owned_grant(contracts):
    c=contracts;first=publish(c,level='full_document');old_id=c.contract_id;other_id=str(uuid4())
    original=c.legal.get(old_id)
    with c.legal.connect() as db:db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(other_id,'contract',1,encoded(original['data'])))
    c.contract_id=other_id;second=publish(c,level='full_document');c.contract_id=old_id
    assert c.client.get(material_url(c,first,second['latest_release']),headers=headers(c.buyer)).status_code==404


def test_agreement_proof_cache_keeps_each_event_reference_but_reads_each_original_once(contracts,monkeypatch):
    from core.record_evidence import RecordEvidence
    c=contracts;row=c.legal.get(c.contract_id);proof=str(uuid4());raw='【测试资料】履约变更依据'.encode();digest=sha256(raw).hexdigest()
    metadata={'owner_id':c.contract_id,'filename':'TEST-proof.txt','mime':'text/plain; charset=utf-8',
        'size':len(raw),'sha256':digest,'content_base64':base64.b64encode(raw).decode()}
    row['data']['obligations']=[{'id':'test-obligation','terms':{'description':'测试履约事项'},'history':[
        {'action':'added','evidence':[proof]},{'action':'amended','evidence':[proof]}]}]
    with c.legal.connect() as db:
        db.execute('UPDATE records SET version=2,data=? WHERE id=?',(encoded(row['data']),c.contract_id))
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(proof,'contract_original',1,encoded(metadata)))
    calls=[];original_read=RecordEvidence.read
    def observed(self,record_id,original_id,db):
        calls.append(original_id);return original_read(self,record_id,original_id,db)
    monkeypatch.setattr(RecordEvidence,'read',observed)
    with c.legal.connect() as db:agreement=c.service.sources.contract_agreement(c.legal.get(c.contract_id,db),db)
    changes=agreement['items'][0]['agreement_changes']
    expected={'id':proof,'sha256':digest,'size':len(raw)}
    assert calls==[proof] and [change['originals'] for change in changes]==[[expected],[expected]]


def test_native_source_authority_rejects_truthy_but_unbound_contract_permission(contracts):
    c=contracts;purchase=c.purchases.get(c.purchase_id)
    c.office.policy.contract_scope=lambda identifier,identity,row:True
    with pytest.raises(HTTPException):c.office.policy.purchase_source('contract',c.contract_id,c.buyer,purchase)


def test_empty_restore_preserves_published_contract_grants_releases_and_revocation(contracts,tmp_path):
    c=contracts;grant=publish(c,level='full_document')
    response=c.client.post(base(c)+'/'+grant['id']+'/revoke',json={'key':str(uuid4()),'version':grant['version'],
        'reason':'测试撤销后恢复原授权事件和提供版本','confirmed':True},headers=headers(c.admin))
    assert response.status_code==200
    bundle=c.erp.export();restored=Store(tmp_path/'restored-erp','erp')
    restored.restore_empty(bundle)
    assert restored.export()==bundle
    assert restored.get(grant['id'])['data']['status']=='revoked'
    assert restored.get(grant['latest_release'])['kind']==RELEASE_KIND
    assert {event['action'] for event in bundle['payload']['events'] if event['version']==1}=={'published'}
    with pytest.raises(ValueError,match='restore requires empty target'):restored.restore_empty(bundle)
    assert restored.export()==bundle
    with pytest.raises(ValueError,match='export domain mismatch'):
        Store(tmp_path/'wrong-domain','admin').restore_empty(bundle)


@pytest.mark.parametrize('domain,kind,schema,action',[
    ('erp',GRANT_KIND,'office-contract-grant/1','published'),
    ('erp',RELEASE_KIND,'office-contract-release/1','published'),
    ('erp',GRANT_KIND,'wrong-schema','published'),
    ('erp','organization','office-contract-grant/1','published'),
    ('admin',GRANT_KIND,'office-contract-grant/1','published'),
    ('legal',RELEASE_KIND,'office-contract-release/1','published'),
    ('erp',GRANT_KIND,'office-contract-grant/1','approved'),
    ('erp',RELEASE_KIND,'office-contract-release/1','revoked'),
])
def test_published_creation_restore_is_limited_to_native_ERP_contract_kinds(tmp_path,domain,kind,schema,action):
    original=Store(tmp_path/'original',domain)
    original.create(kind,{'schema':schema},str(uuid4()))
    bundle=original.export();payload=bundle['payload'];previous='0'*64
    for event in payload['events']:
        event['action']=action;event['previous']=previous
        previous=sha256(encoded([domain,event['object_id'],event['action'],event['version'],event['at'],previous]).encode()).hexdigest()
        event['digest']=previous
    bundle['sha256']=sha256(encoded(payload).encode()).hexdigest()
    target=Store(tmp_path/'target',domain)
    if domain=='erp' and kind in {GRANT_KIND,RELEASE_KIND} and schema=={GRANT_KIND:'office-contract-grant/1',RELEASE_KIND:'office-contract-release/1'}[kind] and action=='published':
        target.restore_empty(bundle);assert target.export()==bundle
    else:
        with pytest.raises(ValueError,match='audit creation missing'):target.restore_empty(bundle)
        assert target.export()['payload']['records']==[]


@pytest.mark.parametrize('mutation',['missing-version','future-version','wrong-kind','id-only','missing-history'])
def test_public_grant_command_restore_still_rejects_invalid_result_shapes(contracts,tmp_path,mutation):
    c=contracts;publish(c);bundle=c.erp.export();payload=bundle['payload']
    result=__import__('json').loads(payload['commands'][0]['result'])
    if mutation=='missing-version':result.pop('version')
    elif mutation=='future-version':result['version']=100
    elif mutation=='wrong-kind':result['kind']='organization'
    elif mutation=='id-only':result={'id':result['id']}
    else:result.pop('history')
    payload['commands'][0]['result']=encoded(result)
    bundle['sha256']=sha256(encoded(payload).encode()).hexdigest()
    target=Store(tmp_path/'target','erp')
    with pytest.raises(ValueError,match='invalid command result version'):target.restore_empty(bundle)
    assert target.export()['payload']['records']==[]
