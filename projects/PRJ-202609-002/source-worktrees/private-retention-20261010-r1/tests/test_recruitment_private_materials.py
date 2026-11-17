"""Candidate-private originals never become ordinary evidence or employee data."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from urllib.parse import quote
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.store import encoded
from tests.conftest import PASSWORD
from tests.test_flows import cmd, employee, key, post
from tests.test_recruitment import candidate, scheduled, passed, accepted, BASE as RECRUIT

BASE='/api/people/candidate-private-materials/'
RAW=b'FICTIONAL-CANDIDATE-RESUME-DO-NOT-PUBLISH'
NAME='测试候选人私密简历.txt'

def path(row,suffix=''):return BASE+row['id']+suffix
def subject(client):
    row=candidate(client)
    response=client.get(path(row,'/status'))
    assert response.status_code==200,response.text
    assert response.json()=={'unlocked':False,'count':0,'expires_in':0}
    return row
def unlock(client,row,*,password=PASSWORD,expected=200):
    response=client.post(path(row,'/unlock'),json={'password':password,'purpose':'review','confirmed':True})
    assert response.status_code==expected,response.text
    return response
def upload(client,row,*,raw=RAW,name=NAME,category='resume',command=None,replace=None,expected=200):
    headers={'content-type':'application/octet-stream','x-command-key':command or key(),
        'x-record-version':str(row['version']),'x-file-name':quote(name),
        'x-change-reason':quote('测试本人核对候选人及本地保管权限'),
        'x-private-category':category,'x-private-confirmed':'true',
        'x-private-purpose':quote('测试核对招聘材料'),'x-private-basis':'verified_other',
        'x-private-basis-reference':quote('测试已核对的合成保管依据'),
        'x-private-retain-until':'2029-09-14','x-private-consent-confirmed':'false'}
    if replace:headers.update({'x-replace-original':replace['id'],'x-replace-version':str(replace['version'])})
    response=client.post(path(row,'/originals'),content=raw,headers=headers)
    assert response.status_code==expected,response.text
    return response
def download(client,row,original,expected=200):
    response=client.post(path(row,'/originals/'+original['id']+'/download'),json={'key':key()})
    assert response.status_code==expected,response.text
    return response

def test_candidate_private_defaults_locked_without_metadata(client):
    row=subject(client)
    assert client.get(path(row)).status_code==403
    upload(client,row,expected=403)
    assert client.get(path(row,'/audit')).status_code==403

@pytest.mark.parametrize('category',['resume','interview','offer','contact'])
def test_explicit_candidate_categories_and_original_bytes(client,category):
    row=subject(client);unlock(client,row)
    original=upload(client,row,category=category).json()
    assert original['candidate_id']==row['id'] and original['category']==category
    assert 'employee_id' not in original and 'content_base64' not in original
    assert client.get(path(row)).json()['originals']==[original]
    result=download(client,row,original)
    assert result.content==RAW and result.headers['cache-control']=='no-store'
    assert result.headers['content-disposition'].startswith('attachment;')
    assert result.headers['content-security-policy']=="sandbox; default-src 'none'"

@pytest.mark.parametrize('category',['identity','payroll','health','other','unknown'])
def test_employee_private_categories_do_not_expand_candidate_collection(client,category):
    row=subject(client);unlock(client,row)
    upload(client,row,category=category,expected=422)
    assert client.get(path(row)).json()['originals']==[]

def test_candidate_and_employee_ownership_grants_never_cross(client):
    one,two=subject(client),subject(client);staff=employee(client)
    unlock(client,one);unlock(client,two)
    original=upload(client,one).json()
    download(client,two,original,404)
    assert client.get(path(staff,'/status')).status_code==404
    assert client.post(path(staff,'/unlock'),json={'password':PASSWORD,'purpose':'review','confirmed':True}).status_code==404
    assert client.get('/api/people/private-materials/'+one['id']+'/status').status_code==404
    upload(client,staff,expected=403)

def test_wrong_password_throttle_is_shared_with_employee_private_access(client):
    row=subject(client);staff=employee(client)
    for _ in range(5):unlock(client,row,password='wrong-password',expected=403)
    result=client.post('/api/people/private-materials/'+staff['id']+'/unlock',
        json={'password':PASSWORD,'purpose':'review','confirmed':True})
    assert result.status_code==429,result.text
    unlock(client,row,expected=429)

@pytest.mark.parametrize('body',[{'password':PASSWORD,'purpose':'review'},
    {'password':PASSWORD,'purpose':'review','confirmed':False},
    {'password':PASSWORD,'purpose':'anything','confirmed':True},
    {'password':PASSWORD,'purpose':'review','confirmed':True,'all_candidates':True}])
def test_unlock_is_explicit_bounded_and_password_not_echoed(client,body):
    row=subject(client)
    response=client.post(path(row,'/unlock'),json=body)
    assert response.status_code==422 and PASSWORD not in response.text

@pytest.mark.parametrize('offset',[300,301,-1])
def test_short_grant_expiry_and_backward_clock_fail_closed(client,setup,offset):
    row=subject(client);private=setup[1].state.candidate_private_materials
    private.clock=lambda:1000.0
    unlock(client,row);original=upload(client,row).json()
    private.clock=lambda:1000.0+offset
    assert not client.get(path(row,'/status')).json()['unlocked']
    download(client,row,original,403)

def test_grant_is_bound_to_exact_browser_session(client,setup):
    row=subject(client);unlock(client,row)
    other=TestClient(setup[1],base_url='http://127.0.0.1')
    login=other.post('/api/login',json={'username':'admin','password':PASSWORD})
    other.headers['x-csrf-token']=login.json()['csrf']
    assert other.get(path(row)).status_code==403
    unlock(other,row)
    client.post(path(row,'/lock'),json={})
    assert other.get(path(row)).status_code==200 and client.get(path(row)).status_code==403

def test_explicit_lock_hides_filename_category_and_reason(client):
    row=subject(client);unlock(client,row);original=upload(client,row).json()
    assert client.post(path(row,'/lock'),json={}).status_code==200
    status=client.get(path(row,'/status'))
    assert status.json()=={'unlocked':False,'count':1,'expires_in':0}
    assert NAME not in status.text and 'category' not in status.text and 'reason' not in status.text
    download(client,row,original,403)

def test_csrf_and_untrusted_origin_cannot_view_or_unlock(client):
    row=subject(client);unlock(client,row);original=upload(client,row).json()
    response=client.post(path(row,'/unlock'),json={'password':PASSWORD,'purpose':'review','confirmed':True},
        headers={'origin':'http://untrusted.invalid'})
    assert response.status_code==403
    csrf=client.headers.pop('x-csrf-token')
    assert client.get(path(row)).status_code==403
    download(client,row,original,403)
    client.headers['x-csrf-token']=csrf

def test_private_replacement_preserves_both_byte_versions_and_is_idempotent(client):
    row=subject(client);unlock(client,row);old=upload(client,row).json();command=key()
    new=upload(client,row,raw=b'FICTIONAL-UPDATED-RESUME',replace=old,command=command).json()
    assert upload(client,row,raw=b'FICTIONAL-UPDATED-RESUME',replace=old,command=command).json()==new
    items=client.get(path(row)).json()['originals']
    assert len(items)==2 and items[0]['status']=='superseded' and items[1]['previous_id']==old['id']
    assert download(client,row,old).content==RAW
    assert download(client,row,new).content==b'FICTIONAL-UPDATED-RESUME'
    upload(client,row,replace=old,expected=409)
    upload(client,row,replace=new,category='contact',expected=409)

def test_stale_candidate_version_and_ended_upload_rejected_but_retention_readable(client):
    row=subject(client);unlock(client,row);original=upload(client,row).json()
    updated=scheduled(client,row)
    upload(client,row,expected=409)
    ended=post(client,RECRUIT+'/'+row['id']+'/close',cmd(updated,reason='测试不再招聘',confirmed=True))
    assert ended['data']['status']=='closed'
    upload(client,ended,expected=409)
    assert download(client,ended,original).content==RAW

def test_candidate_audit_omits_password_session_private_names_and_content(client):
    row=subject(client);unlock(client,row);original=upload(client,row).json();download(client,row,original)
    response=client.get(path(row,'/audit'))
    assert response.status_code==200
    for item in response.json():
        assert item['candidate_id']==row['id'] and item['actor']=='admin'
        assert 'employee_id' not in item
    for value in (PASSWORD,NAME,RAW.decode(),'content_base64','filename','category','reason','session'):
        assert value not in response.text

def test_private_files_never_enter_ordinary_records_tools_or_hiring_evidence(client):
    row=subject(client);before=deepcopy(client.get(RECRUIT+'/'+row['id']).json())
    unlock(client,row);original=upload(client,row).json()
    for endpoint in (RECRUIT+'/'+row['id'],RECRUIT+'/'+row['id']+'/evidence',
            '/api/people/records','/api/people/checks','/api/people/recruitment-worklist'):
        result=client.get(endpoint);assert result.status_code==200,result.text
        assert RAW.decode() not in result.text and NAME not in result.text and original['id'] not in result.text
    assert client.get(RECRUIT+'/'+row['id']).json()==before
    assert client.get('/api/people/export').status_code==409
    assert client.get(RECRUIT+'/'+row['id']+'/originals/'+original['id']).status_code==404
    archive=client.get(RECRUIT+'/'+row['id']+'/archive-package')
    assert archive.status_code==200,archive.text
    with ZipFile(BytesIO(archive.content)) as package:
        assert all(RAW not in package.read(name) and NAME.encode('utf-8') not in package.read(name) for name in package.namelist())

def test_private_package_has_only_selected_candidate_and_all_original_versions(client):
    one,two=subject(client),subject(client);unlock(client,one);unlock(client,two)
    old=upload(client,one).json();new=upload(client,one,raw=b'FICTIONAL-UPDATED',replace=old).json()
    other=upload(client,two,raw=b'OTHER-CANDIDATE-PRIVATE').json()
    response=client.post(path(one,'/package'),json={'key':key()})
    assert response.status_code==200 and response.headers['cache-control']=='no-store'
    with ZipFile(BytesIO(response.content)) as package:
        manifest=json.loads(package.read('manifest.json'))
        assert manifest['format']=='candidate-private-materials/1' and manifest['candidate_id']==one['id']
        assert 'employee_id' not in manifest and {row['id'] for row in manifest['originals']}=={old['id'],new['id']}
        assert all(row['id']!=other['id'] for row in manifest['originals'])
        for item in manifest['originals']:
            assert sha256(package.read(item['path'])).hexdigest()==item['sha256']

def test_testclient_reload_keeps_originals_but_not_short_grants_not_native_d2(client,setup):
    row=subject(client);unlock(client,row);original=upload(client,row).json()
    restarted=TestClient(create_app(setup[2],password='Not-Reset-On-Reload!'),base_url='http://127.0.0.1')
    login=restarted.post('/api/login',json={'username':'admin','password':PASSWORD})
    assert login.status_code==200
    restarted.headers['x-csrf-token']=login.json()['csrf']
    assert restarted.get(path(row,'/status')).json()=={'unlocked':False,'count':1,'expires_in':0}
    download(restarted,row,original,403);unlock(restarted,row)
    assert download(restarted,row,original).content==RAW

def test_onboarding_handoff_does_not_copy_candidate_private_into_employee_or_restore_access(client):
    row=subject(client);unlock(client,row);original=upload(client,row).json()
    row=accepted(client,passed(client,scheduled(client,row)))
    row=post(client,RECRUIT+'/'+row['id']+'/handoff',cmd(row,employee_code='TEST-PRIVATE-HANDOFF',
        start='2026-09-15',probation_end='2026-10-15',note='测试人工入职交接',confirmed=True))
    staff=client.get('/api/people/records').json()[0]
    assert staff['id']==row['data']['employee_id'] and RAW.decode() not in json.dumps(staff)
    result=client.get('/api/people/private-materials/'+staff['id']+'/status')
    assert result.status_code==200 and result.json()=={'unlocked':False,'count':0,'expires_in':0}
    assert download(client,row,original).content==RAW
    upload(client,row,expected=409)

@pytest.mark.parametrize('name,raw',[('../resume.txt',RAW),('resume.exe',RAW),('resume.pdf',b'not a PDF')])
def test_existing_original_format_and_path_guards_preserved(client,name,raw):
    row=subject(client);unlock(client,row)
    upload(client,row,name=name,raw=raw,expected=422)

def test_damaged_original_blocks_download_and_package(client,setup):
    row=subject(client);unlock(client,row);original=upload(client,row).json()
    store=setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        item=store.get(original['id'],db);item['data']['content_base64']='invalid'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(item['data']),original['id']))
    download(client,row,original,409)
    assert client.post(path(row,'/package'),json={'key':key()}).status_code==409
