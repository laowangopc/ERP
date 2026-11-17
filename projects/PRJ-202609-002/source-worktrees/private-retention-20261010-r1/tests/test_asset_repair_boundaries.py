from copy import deepcopy
import base64
from hashlib import sha256
import json
import sqlite3
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from core.store import encoded
from tests.test_flows import available, request
from tests.test_asset_confirmation import original
from tests.test_workflows import post, template, case, complete, action, command
from tests.test_asset_repair_sop import BASE, CODE, repair_template, fixture_repair
from tests.test_harness_step_proposals import controller, ready_turn, draft, approve, execute
from tests.conftest import business_database_paths

def eight(setup):
    paths=business_database_paths(setup[2])
    result=[]
    for path in paths:
        with sqlite3.connect('file:'+path.as_posix()+'?mode=ro',uri=True) as db:
            tables=db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
            data={name:db.execute('SELECT * FROM "'+name+'"').fetchall() for name,_ in tables}
            result.append((path.relative_to(setup[2]).as_posix(),tables,data))
    return result

def upload_result(client,row,raw=b'Fictional result received after actual repair',filename='实际维修结果.txt'):
    response=client.post(BASE+'/cases/'+row['id']+'/attachments/result_original',content=raw,
        headers={'content-type':'application/octet-stream','x-command-key':str(uuid4()),
            'x-record-version':str(row['version']),'x-file-name':quote(filename),'x-change-reason':quote('上传已经核对的实际结果')})
    assert response.status_code==200,response.text
    return response.json()

def late_case(client):
    asset=original(client,available(client),raw=b'Fictional approved repair before sending')
    fields={'vendor':'虚构维修服务方','started':'2026-09-14','due':'2026-09-20',
        'approval':'TEST-APPROVED-REPAIR','approval_original':asset['data']['originals'][0]}
    row=case(client,repair_template(client),BASE,subject_id=asset['id'],materials=fields)
    return asset,row

def finish_fields(client,row,outcome='正常可用'):
    return post(client,BASE+'/cases/'+row['id']+'/materials',command(row,
        materials={'finished':'2026-09-14','cost':'23.00','outcome':outcome},
        reason='维修实际结束后填写本人核对结果',confirmed=True))

def test_actual_result_can_arrive_after_sending_and_is_retained_only_when_finish_commits(client,setup):
    asset,row=late_case(client)
    row=complete(client,row,'start',BASE)
    row=finish_fields(client,row)
    row=upload_result(client,row)
    native=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert len(native['data']['originals'])==1 and native['data']['status']=='repair'
    before=deepcopy(native)
    row=complete(client,row,'finish',BASE)
    native=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert len(native['data']['originals'])==2 and native['version']==before['version']+2
    proof=native['data']['repair']['workflow_result_original']
    assert proof['workflow_source_id']==row['data']['materials']['result_original']
    assert client.get('/api/admin/assets/'+asset['id']+'/originals/'+proof['id']).content==b'Fictional result received after actual repair'
    receipt=row['data']['steps']['finish']['result']['business']
    assert receipt['before']==before and receipt['after']==native
    row=complete(client,row,'reconcile',BASE);row=action(client,row,'close',BASE)
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==200

def test_late_result_copy_and_native_repair_are_rolled_back_across_all_eight_databases(client,setup,monkeypatch):
    asset,row=late_case(client);row=complete(client,row,'start',BASE)
    row=finish_fields(client,row);row=upload_result(client,row)
    engine=setup[1].state.workflows['admin'];event=engine.store.event
    def fail(db,identifier,name,version):
        if name=='case.complete_step':raise ValueError('Synthetic failure after retained result')
        return event(db,identifier,name,version)
    monkeypatch.setattr(engine.store,'event',fail)
    before=eight(setup)
    complete(client,row,'finish',BASE,status=422)
    assert eight(setup)==before

@pytest.mark.parametrize('field',['action','skip','dependency','approval-kind','outcome','code'])
def test_template_cannot_remove_repair_controls(client,field):
    spec=next(x['definition'] for x in client.get(BASE+'/linked-templates').json() if x['definition']['code']==CODE)
    spec=deepcopy(spec)
    if field=='action':spec['steps'][0]['action']='record'
    if field=='skip':spec['steps'][1]['optional']=True
    if field=='dependency':spec['steps'][1]['depends_on']=[]
    if field=='approval-kind':spec['materials'][4]['kind']='file'
    if field=='outcome':spec['materials'][7]['choices']=['正常可用','丢失']
    if field=='code':spec['code']='B-11-WEAKENED'
    post(client,BASE+'/templates',{'key':str(uuid4()),'definition':spec},422)

def test_other_administrative_kind_cannot_bind_repair(client,setup):
    item=request(client,category='purchase')
    before=eight(setup)
    post(client,BASE+'/cases',{'key':str(uuid4()),'template_id':repair_template(client)['id'],
        'title':'虚构维修不能关联采购事项','synthetic':True,'subject_id':item['id']},409)
    # Template creation is allowed; no repair or case is created by the rejection.
    assert setup[1].state.domains['people_admin'].admin.get(item['id'])==item

def test_native_asset_change_invalidates_old_sop_version_without_partial_result(client,setup):
    asset,row=fixture_repair(client)
    changed=post(client,'/api/admin/assets/'+asset['id']+'/action',command(asset,
        action='locate',location='虚构新位置',occurred_on='2026-09-14',
        evidence_ids=[asset['data']['originals'][0]],note='已实际移动并核对',confirmed=True))
    before=eight(setup)
    complete(client,row,'start',BASE,status=409)
    assert eight(setup)==before and changed['data']['status']=='available'

def test_approval_original_corruption_is_not_empty_or_completed(client,setup):
    asset,row=fixture_repair(client)
    store=setup[1].state.domains['people_admin'].admin
    item=store.get(asset['data']['originals'][0]);data=deepcopy(item['data'])
    data['content_base64']=base64.b64encode(b'Changed original content').decode('ascii')
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),item['id']))
    before=eight(setup)
    complete(client,row,'start',BASE,status=409)
    assert eight(setup)==before

def test_result_cannot_reuse_approval_contents_and_refuses_atomically(client,setup):
    asset,row=late_case(client);row=complete(client,row,'start',BASE)
    row=finish_fields(client,row)
    row=upload_result(client,row,b'Fictional approved repair before sending')
    before=eight(setup)
    complete(client,row,'finish',BASE,status=409)
    assert eight(setup)==before

def test_damaged_result_is_not_misreported_working_and_can_be_followed_up(client):
    asset,row=late_case(client);row=complete(client,row,'start',BASE)
    row=finish_fields(client,row,'仍有损坏');row=upload_result(client,row)
    row=complete(client,row,'finish',BASE);row=complete(client,row,'reconcile',BASE)
    row=action(client,row,'close',BASE)
    current=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert current['data']['condition']=='damaged' and current['data']['status']=='available'
    assert row['data']['steps']['reconcile']['result']['business']['snapshot']['outcome']=='damaged'

def test_exact_replay_does_not_duplicate_repair_or_result_original(client,setup):
    asset,row=late_case(client)
    body=command(row,action='complete_step',step='start',confirmed=True,
        note='本人核对批准与送修事实',evidence=[{'description':'虚构批准原件已核对'}])
    saved=post(client,BASE+'/cases/'+row['id']+'/action',body)
    before=eight(setup)
    assert post(client,BASE+'/cases/'+row['id']+'/action',body)==saved
    assert eight(setup)==before
    post(client,BASE+'/cases/'+row['id']+'/action',{**body,'note':'不同确认意见'},409)
    assert eight(setup)==before

def test_auth_csrf_and_foreign_domain_keep_eight_databases_unchanged(client,setup):
    _,row=fixture_repair(client)
    before=eight(setup)
    outsider=TestClient(setup[1],base_url='http://127.0.0.1')
    assert outsider.post(BASE+'/cases/'+row['id']+'/action',json={}).status_code==401
    csrf=client.headers.pop('x-csrf-token')
    assert client.post(BASE+'/cases/'+row['id']+'/action',json={}).status_code==403
    client.headers['x-csrf-token']=csrf
    assert client.get('/api/workflows/people/cases/'+row['id']).status_code==404
    assert eight(setup)==before

def test_approved_g07_proposal_executes_real_native_repair_once(controller):
    client,app,_,_=controller
    asset,row=fixture_repair(client)
    _,session=ready_turn(controller,row=row,step='start')
    p=draft(client,session);approved=approve(client,p)
    p=execute(client,approved)
    current=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert p['status']=='executed' and current['data']['status']=='repair'
    assert execute(client,approved)==p
    assert client.get('/api/admin/assets/'+asset['id']).json()['asset']==current
    assert len([h for h in current['data']['asset_history'] if h['action']=='repair_start'])==1

def test_changed_asset_refuses_previously_approved_g07_proposal(controller):
    client,app,_,_=controller
    asset,row=fixture_repair(client)
    _,session=ready_turn(controller,row=row,step='start')
    p=approve(client,draft(client,session))
    changed=post(client,'/api/admin/assets/'+asset['id']+'/action',command(asset,
        action='locate',location='虚构资料变化后新位置',occurred_on='2026-09-14',
        evidence_ids=[asset['data']['originals'][0]],note='本人已核对保管位置变动',confirmed=True))
    execute(client,p,status=409)
    assert client.get('/api/admin/assets/'+asset['id']).json()['asset']==changed
    assert app.state.workflows['admin'].case(row['id'])['data']['steps']['start']['status']=='pending'
