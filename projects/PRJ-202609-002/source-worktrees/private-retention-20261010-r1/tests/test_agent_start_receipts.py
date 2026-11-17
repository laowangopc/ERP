"""A lost preparation/execution response is read back, never guessed or repeated."""
from copy import deepcopy
from datetime import date
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from app import create_app
from tests.test_workflows import template,definition,post,PASSWORD

PATH='/api/agent-runs/workflow-handoff'
ROLES=['finance','legal','people','admin']

def prepared(client,domain='admin'):
    spec=definition();spec['code']='JOURNEY-'+domain;spec['name']='合成事项核对-'+domain
    active=template(client,'/api/workflows/'+domain,spec)
    key=str(uuid4())
    proposal=post(client,'/api/agent-runs/proposals',dict(domain=domain,intent=domain+'.workflow.start',
        payload={'template_id':active['id']},request_key=key))
    return active,proposal,key

def lookup(client,*,proposal_id=None,request_key=None,status=200):
    params={}
    if proposal_id is not None:params['proposal_id']=proposal_id
    if request_key is not None:params['request_key']=request_key
    response=client.get(PATH,params=params)
    assert response.status_code==status,response.text
    return response.json()

@pytest.mark.parametrize('domain',ROLES)
def test_pending_and_approved_readback_are_read_only_and_do_not_create_cases(client,setup,domain):
    active,proposal,key=prepared(client,domain)
    before=client.get('/api/agent-runs/audit').json()
    for selector in ({'proposal_id':proposal['id']},{'request_key':key}):
        result=lookup(client,**selector)
        assert result['found'] and result['read_only'] and result['receipt'] is None
        assert result['proposal']['id']==proposal['id'] and result['proposal']['domain']==domain
        assert result['proposal']['template_active'] is True
        assert result['proposal']['template_name']==active['data']['definition']['name']
        assert result['proposal']['status']=='pending_approval'
    assert client.get('/api/agent-runs/audit').json()==before
    assert client.get('/api/workflows/'+domain+'/cases').json()==[]
    post(client,'/api/agent-runs/proposals/'+proposal['id']+'/approve',{})
    assert lookup(client,request_key=key)['proposal']['status']=='approved'
    assert lookup(client,request_key=key)['receipt'] is None
    assert client.get('/api/workflows/'+domain+'/cases').json()==[]

@pytest.mark.parametrize('domain',ROLES)
def test_execution_receipt_is_case_verified_and_readback_does_not_reexecute(client,setup,domain):
    active,proposal,key=prepared(client,domain)
    post(client,'/api/agent-runs/proposals/'+proposal['id']+'/approve',{})
    receipt=post(client,'/api/agent-runs/proposals/'+proposal['id']+'/execute',{})
    before=client.get('/api/agent-runs/audit').json()
    for selector in ({'proposal_id':proposal['id']},{'request_key':key}):
        result=lookup(client,**selector)
        assert result['receipt']==receipt
        assert result['proposal']['status']=='executed'
        assert result['case']['id']==receipt['business_result']['case_id']
        assert result['case']['template_id']==active['id']
        assert set(result['case'])=={'id','title','status','version','template_id'}
    assert client.get('/api/agent-runs/audit').json()==before
    cases=client.get('/api/workflows/'+domain+'/cases').json()
    assert len(cases)==1 and cases[0]['id']==receipt['business_result']['case_id']
    assert post(client,'/api/agent-runs/proposals/'+proposal['id']+'/execute',{})==receipt
    assert len(client.get('/api/workflows/'+domain+'/cases').json())==1

def test_receipt_readback_survives_reconstructing_the_synthetic_app_not_a_native_restart(client,setup):
    _,_,root=setup;_,proposal,key=prepared(client)
    post(client,'/api/agent-runs/proposals/'+proposal['id']+'/approve',{})
    receipt=post(client,'/api/agent-runs/proposals/'+proposal['id']+'/execute',{})
    rebuilt=create_app(root,password=PASSWORD,today=lambda:date(2026,9,14))
    second=TestClient(rebuilt,base_url='http://127.0.0.1')
    login=second.post('/api/login',json={'username':'admin','password':PASSWORD});assert login.status_code==200
    second.headers['x-csrf-token']=login.json()['csrf']
    assert lookup(second,request_key=key)['receipt']==receipt
    assert len(second.get('/api/workflows/admin/cases').json())==1

def test_unreceived_request_has_no_invented_proposal_or_receipt(client):
    assert lookup(client,request_key=str(uuid4()))=={'found':False,'read_only':True,'proposal':None,'receipt':None,'case':None}

@pytest.mark.parametrize('params',[{}, {'proposal_id':str(uuid4()),'request_key':str(uuid4())},
    {'proposal_id':'private-not-a-uuid'},{'request_key':'private-not-a-uuid'}])
def test_exactly_one_well_formed_reference_is_required(client,params):
    result=client.get(PATH,params=params)
    assert result.status_code==422
    assert 'private-not-a-uuid' not in result.text

def test_unknown_proposal_is_not_an_executed_receipt(client):
    lookup(client,proposal_id=str(uuid4()),status=404)

def test_logged_out_client_cannot_read_handoff(client,setup):
    _,proposal,_=prepared(client)
    stranger=TestClient(setup[1],base_url='http://127.0.0.1')
    assert stranger.get(PATH,params={'proposal_id':proposal['id']}).status_code==401

def test_other_intents_cannot_use_workflow_handoff_or_expose_payload(client,setup):
    app=setup[1];private='SYN-PRIVATE-NEVER-IN-HANDOFF'
    row=app.state.agent_orchestrator.propose('finance','finance.receipt.review',{'note':private})
    response=client.get(PATH,params={'proposal_id':row['id']})
    assert response.status_code==409 and private not in response.text

def test_retired_template_is_not_presented_as_a_current_pending_choice(client):
    active,proposal,key=prepared(client)
    post(client,'/api/workflows/admin/templates/'+active['id']+'/action',
        dict(version=active['version'],key=str(uuid4()),action='retire',confirmed=True,note='合成测试停用'))
    result=lookup(client,request_key=key)
    assert result['proposal']['template_active'] is False and result['receipt'] is None
    assert result['proposal']['id']==proposal['id']

@pytest.mark.parametrize('corruption',['missing_receipt','wrong_template','wrong_domain','missing_case'])
def test_a_missing_or_mismatched_business_receipt_cannot_be_presented_as_success(client,setup,monkeypatch,corruption):
    _,proposal,key=prepared(client)
    post(client,'/api/agent-runs/proposals/'+proposal['id']+'/approve',{})
    result=post(client,'/api/agent-runs/proposals/'+proposal['id']+'/execute',{})
    app=setup[1];original=app.state.agent_orchestrator.saved_result
    if corruption=='missing_receipt':monkeypatch.setattr(app.state.agent_orchestrator,'saved_result',lambda _:None)
    elif corruption=='wrong_domain':
        def broken(identifier):
            value=deepcopy(original(identifier));value['domain']='legal';return value
        monkeypatch.setattr(app.state.agent_orchestrator,'saved_result',broken)
    else:
        engine=app.state.workflows['admin'];case=engine.case(result['business_result']['case_id'])
        if corruption=='wrong_template':
            def broken(_):
                value=deepcopy(case);value['data']['template_id']=str(uuid4());return value
            monkeypatch.setattr(engine,'case',broken)
        else:
            from core.store import Missing
            def missing(_):raise Missing('合成缺失事项')
            monkeypatch.setattr(engine,'case',missing)
    lookup(client,request_key=key,status=409)
