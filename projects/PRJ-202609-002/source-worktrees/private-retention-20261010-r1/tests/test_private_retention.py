"""Fictional, per-original processing basis, consent and retention lifecycle."""
from copy import deepcopy
from datetime import date
from urllib.parse import quote
import pytest
from core.store import encoded
from tests.test_flows import employee,key
from tests.test_recruitment import candidate
from tests.test_private_people_materials import unlock as employee_unlock
from tests.test_recruitment_private_materials import unlock as candidate_unlock

RAW=b'FICTIONAL-PRIVATE-RETENTION-ORIGINAL'
DETAILS={'purpose':'PRIVATE-PURPOSE-SENTINEL','basis':'consent',
    'basis_reference':'PRIVATE-CONSENT-REFERENCE','retain_until':'2029-09-14',
    'consent_confirmed':True,'confirmed':True}

def subject(client,kind):
    row=(employee if kind=='employee' else candidate)(client)
    (employee_unlock if kind=='employee' else candidate_unlock)(client,row)
    base='/api/people/'+('private-materials' if kind=='employee' else 'candidate-private-materials')+'/'+row['id']
    return row,base,'identity' if kind=='employee' else 'resume'

def headers(row,category,details=None,missing=None):
    data=dict(DETAILS if details is None else details)
    result={'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(row['version']),
        'x-file-name':quote('测试保管原件.txt'),'x-change-reason':quote('测试本人核对保管设置'),
        'x-private-category':category,'x-private-confirmed':'true',
        'x-private-purpose':quote(data['purpose']),'x-private-basis':data['basis'],
        'x-private-basis-reference':quote(data['basis_reference']),
        'x-private-retain-until':data['retain_until'],'x-private-consent-confirmed':str(data['consent_confirmed']).lower()}
    if missing:result.pop(missing)
    return result

def upload(client,row,base,category,details=None,missing=None):
    return client.post(base+'/originals',content=RAW,headers=headers(row,category,details,missing))

def saved(client,kind):
    row,base,category=subject(client,kind);response=upload(client,row,base,category)
    assert response.status_code==200,response.text
    return row,base,response.json()

def change(client,base,original,details=None,command=None):
    return client.post(base+'/originals/'+original['id']+'/retention',json={
        'key':command or key(),'version':original['version'],'reason':'测试逐项核对新的保管依据',
        'retention':DETAILS if details is None else details})

@pytest.mark.parametrize('kind',['employee','candidate'])
def test_new_upload_binds_explicit_basis_purpose_consent_and_date(client,kind):
    row,base,original=saved(client,kind)
    assert original['retention_state']=='active'
    assert all(original['retention'][name]==value for name,value in DETAILS.items())
    assert original['retention']['actor']=='admin' and original['retention']['at']
    assert 'content_base64' not in original
    response=client.post(base+'/originals/'+original['id']+'/download',json={'key':key()})
    assert response.status_code==200 and response.content==RAW

@pytest.mark.parametrize('kind',['employee','candidate'])
@pytest.mark.parametrize('missing',['x-private-purpose','x-private-basis','x-private-basis-reference',
    'x-private-retain-until','x-private-consent-confirmed'])
def test_new_upload_without_one_required_setting_is_atomically_rejected(client,setup,kind,missing):
    row,base,category=subject(client,kind);store=setup[1].state.domains['people_admin'].people
    before=deepcopy(store.export());response=upload(client,row,base,category,missing=missing)
    assert response.status_code==422,response.text
    assert store.export()==before

@pytest.mark.parametrize('field,value',[('purpose',' '),('basis','automatic_legal_conclusion'),
    ('basis_reference',' '),('retain_until','2025-01-01'),('retain_until','bad-date'),('consent_confirmed',False)])
def test_invalid_or_unconfirmed_basis_does_not_create_an_original(client,setup,field,value):
    row,base,category=subject(client,'employee');details={**DETAILS,field:value}
    store=setup[1].state.domains['people_admin'].people;before=deepcopy(store.export())
    response=upload(client,row,base,category,details)
    assert response.status_code==422,response.text
    assert store.export()==before

@pytest.mark.parametrize('kind',['employee','candidate'])
def test_expiry_blocks_file_and_whole_package_but_preserves_bytes_and_metadata(client,setup,kind):
    row,base,original=saved(client,kind);service=setup[1].state.domains['people_admin']
    service.today=lambda:date(2029,9,15)
    before=deepcopy(service.people.export())
    detail=client.get(base);assert detail.status_code==200
    assert detail.json()['originals'][0]['retention_state']=='expired'
    assert client.post(base+'/originals/'+original['id']+'/download',json={'key':key()}).status_code==409
    assert client.post(base+'/package',json={'key':key()}).status_code==409
    assert service.people.export()==before and service.people.get(original['id'])['data']['content_base64']
    # No automatic purge, approval, or creation of an ordinary workflow.
    assert client.get('/api/agent-runs/proposals').json()==[]

def test_retain_until_is_inclusive_not_an_invented_statutory_duration(client,setup):
    row,base,original=saved(client,'employee');setup[1].state.domains['people_admin'].today=lambda:date(2029,9,14)
    assert client.post(base+'/originals/'+original['id']+'/download',json={'key':key()}).status_code==200

@pytest.mark.parametrize('kind',['employee','candidate'])
def test_legacy_original_requires_explicit_review_not_silent_default(client,setup,kind):
    row,base,original=saved(client,kind);store=setup[1].state.domains['people_admin'].people
    record=store.get(original['id']);data=dict(record['data']);data.pop('retention')
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),original['id']))
    before=deepcopy(store.export())
    assert client.get(base).json()['originals'][0]['retention_state']=='review_required'
    assert client.post(base+'/originals/'+original['id']+'/download',json={'key':key()}).status_code==409
    assert client.post(base+'/package',json={'key':key()}).status_code==409
    assert store.export()==before
    response=change(client,base,original);assert response.status_code==200,response.text
    assert response.json()['version']==original['version']+1 and response.json()['retention_state']=='active'
    assert client.post(base+'/originals/'+original['id']+'/download',json={'key':key()}).content==RAW

@pytest.mark.parametrize('kind',['employee','candidate'])
def test_stop_using_revokes_current_and_cached_downloads_without_destroying_original(client,setup,kind):
    row,base,original=saved(client,kind);command=key()
    assert client.post(base+'/originals/'+original['id']+'/download',json={'key':command}).status_code==200
    response=client.post(base+'/originals/'+original['id']+'/retention/stop',json={
        'key':key(),'version':original['version'],'reason':'测试资料本人撤回使用范围','confirmed':True})
    assert response.status_code==200,response.text
    assert response.json()['retention_state']=='stopped'
    store=setup[1].state.domains['people_admin'].people;before=deepcopy(store.export())
    assert client.post(base+'/originals/'+original['id']+'/download',json={'key':command}).status_code==409
    assert client.post(base+'/package',json={'key':key()}).status_code==409
    assert store.export()==before and store.get(original['id'])['data']['content_base64']

def test_revised_settings_preserve_prior_scope_bind_versions_and_do_not_duplicate(client,setup):
    row,base,original=saved(client,'candidate');command=key();details={**DETAILS,'purpose':'测试新的核对用途','retain_until':'2030-01-01'}
    response=change(client,base,original,details,command);assert response.status_code==200,response.text
    revised=response.json();assert revised['version']==2 and revised['retention_history'][0]['purpose']==DETAILS['purpose']
    store=setup[1].state.domains['people_admin'].people;before=deepcopy(store.export())
    assert change(client,base,original,details,command).json()==revised and store.export()==before
    assert change(client,base,original).status_code==409 and store.export()==before
    assert change(client,base,original,{**details,'purpose':'测试改变重试内容'},command).status_code==409
    assert store.export()==before

def test_expired_settings_can_be_renewed_only_by_explicit_new_basis_review(client,setup):
    row,base,original=saved(client,'employee');setup[1].state.domains['people_admin'].today=lambda:date(2030,1,1)
    assert change(client,base,original).status_code==422
    details={**DETAILS,'basis':'verified_other','consent_confirmed':False,'basis_reference':'测试专业复核后的另行依据','retain_until':'2030-02-01'}
    response=change(client,base,original,details);assert response.status_code==200,response.text
    assert response.json()['retention_state']=='active'

def test_retention_changes_need_exact_owner_unlock_and_csrf(client,setup):
    one,base,original=saved(client,'employee');two,foreign,category=subject(client,'employee')
    assert change(client,foreign,original).status_code==404
    client.post(base+'/lock',json={});assert change(client,base,original).status_code==403
    employee_unlock(client,one);csrf=client.headers.pop('x-csrf-token')
    assert change(client,base,original).status_code==403
    client.headers['x-csrf-token']=csrf
    assert client.post(base+'/originals/'+original['id']+'/retention/stop',json={
        'key':key(),'version':original['version'],'reason':'测试未确认停止使用','confirmed':False}).status_code==422

@pytest.mark.parametrize('kind',['employee','candidate'])
def test_private_purpose_reference_and_history_do_not_leak_to_regular_tools_or_audit(client,kind):
    row,base,original=saved(client,kind);response=change(client,base,original)
    assert response.status_code==200,response.text
    for path in ('/api/people/records','/api/people/checks','/api/workflows/people/subjects',base+'/audit'):
        result=client.get(path);assert result.status_code==200
        assert DETAILS['purpose'] not in result.text and DETAILS['basis_reference'] not in result.text
    assert client.get('/api/people/export').status_code==409
    response=client.post('/api/agents/people/ask',json={'question':'人事汇总','synthetic':True})
    assert response.status_code==200 and DETAILS['purpose'] not in response.text and DETAILS['basis_reference'] not in response.text

@pytest.mark.parametrize('damage',['retain_until','basis','confirmed','actor','at'])
def test_corrupt_stored_settings_fail_closed_on_download(client,setup,damage):
    row,base,original=saved(client,'employee');store=setup[1].state.domains['people_admin'].people
    record=store.get(original['id']);record['data']['retention'][damage]=None
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(record['data']),original['id']))
    before=deepcopy(store.export())
    assert client.get(base).json()['originals'][0]['retention_state']=='review_required'
    assert client.post(base+'/originals/'+original['id']+'/download',json={'key':key()}).status_code==409
    assert store.export()==before
