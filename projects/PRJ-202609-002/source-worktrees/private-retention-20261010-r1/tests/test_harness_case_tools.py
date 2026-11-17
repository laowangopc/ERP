"""Selected-case credentials grant no raw-file, cross-case or business-write access."""
from datetime import date
from contextlib import closing
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.mode import data_root
from core.store import encoded
from agents.conversations import _source_token
from tests.test_workflows import PASSWORD, action, case, command, complete, definition, post, template

DOMAINS=('finance','legal','people','admin')
PUBLIC_KEYS={'format','domain','case_id','case_version','case_status','source_token','synthetic',
             'mutated','requires_human_confirmation','view','missing_fields','steps','evidence','answer'}

def selected(owner,domain='admin',*,synthetic=True,materials=None):
    base='/api/workflows/'+domain
    spec=definition();spec['code']='HARNESS-'+uuid4().hex[:8].upper();spec['name']='虚构单事项办理'
    t=template(owner,base,spec)
    if synthetic:return case(owner,t,base,materials=materials or {})
    return post(owner,base+'/cases',{'key':str(uuid4()),'template_id':t['id'],'title':'虚构正式模式事项',
                 'synthetic':False,'materials':materials or {}})

def grant(owner,row,domain='admin',status=200,**extra):
    return post(owner,f'/api/agents/{domain}/case-tools/grants',
                {'case_id':row['id'],'case_version':row['version'],'confirmed':True,**extra},status)

def tool_client(app,permission,*,peer='127.0.0.1'):
    result=TestClient(app,base_url='http://127.0.0.1',client=(peer,58403))
    result.headers['Authorization']='Bearer '+permission['token']
    return result

def tool_post(c,domain,method,body,status=200):
    return post(c,f'/api/harness-workflows/{domain}/{method}',body,status)

@pytest.mark.parametrize('domain',DOMAINS)
def test_native_selected_case_three_tools_are_current_minimal_and_read_only(client,setup,domain):
    row=selected(client,domain,materials={'optional_note':'PRIVATE-MATERIAL-DO-NOT-RETURN'})
    before=client.get(f'/api/workflows/{domain}/export').json()
    permission=grant(client,row,domain)
    assert permission['actor']=='admin' and permission['expires_in']==300 and permission['scope']=='selected-case-read'
    assert permission['case_id']==row['id'] and permission['domain']==domain and permission['cloud_allowed'] is False
    with closing(tool_client(setup[1],permission)) as c:
        response=c.get(f'/api/harness-workflows/{domain}/context')
        assert response.status_code==200,response.text
        context=response.json()
        assert set(context)==PUBLIC_KEYS and context['format']=='function-harness-case-guide/1'
        assert context['synthetic'] is True and context['mutated'] is False and context['requires_human_confirmation']
        assert context['case_status']=='active' and context['case_id']==row['id'] and context['case_version']==row['version']
        assert all(set(field)=={'key','label'} for field in context['missing_fields'])
        assert all(set(item)=={'kind','id','key','version'} for item in context['evidence'])
        assert 'PRIVATE-MATERIAL-DO-NOT-RETURN' not in encoded(context)
        assert response.headers['cache-control']=='no-store'
        guided=tool_post(c,domain,'guidance',{'focus':'missing','source_token':context['source_token']})
        planned=tool_post(c,domain,'plan',{'source_token':context['source_token']})
        assert set(guided)==set(planned)==PUBLIC_KEYS
        assert guided['source_token']==planned['source_token']==context['source_token']
        assert planned['view']=='plan' and any('金额' in x['label'] for x in planned['missing_fields'])
        assert c.get(f'/api/workflows/{domain}/cases/{row["id"]}').status_code==401
        assert c.get(f'/api/workflows/{domain}/cases/{row["id"]}/attachments/amount').status_code==401
        assert c.post(f'/api/workflows/{domain}/cases/{row["id"]}/action',json=command(row,action='pause',confirmed=True,note='工具不能写')).status_code==401
        assert c.get('/api/agent-runs/proposals').status_code==401
    assert client.get(f'/api/workflows/{domain}/export').json()==before
    assert client.get('/api/agent-runs/proposals').json()==[]

def test_grant_requires_owner_csrf_same_origin_and_explicit_confirmation(client,setup):
    row=selected(client);url='/api/agents/admin/case-tools/grants'
    body={'case_id':row['id'],'case_version':row['version'],'confirmed':True}
    with TestClient(setup[1],base_url='http://127.0.0.1') as stranger:
        assert stranger.post(url,json=body).status_code==401
    csrf=client.headers.pop('x-csrf-token')
    assert client.post(url,json=body).status_code==403
    client.headers['x-csrf-token']=csrf
    assert client.post(url,json=body,headers={'Origin':'https://untrusted.invalid'}).status_code==403
    assert client.post(url,json={**body,'confirmed':False}).status_code==422
    assert client.post(url,json={k:v for k,v in body.items() if k!='confirmed'}).status_code==422
    assert client.post(url+'?scope=all',json=body).status_code==422
    assert grant(client,row)['scope']=='selected-case-read'

@pytest.mark.parametrize('domain',DOMAINS)
def test_grant_refuses_stale_selection_and_other_domain_case(client,setup,domain):
    row=selected(client,domain)
    assert grant(client,row,domain,409,case_version=row['version']+1)['detail']
    other=next(x for x in DOMAINS if x!=domain)
    assert grant(client,row,other,404)['detail']
    assert grant(client,row,'unknown',404)['detail']
    assert grant(client,{**row,'id':str(uuid4())},domain,404)['detail']

@pytest.mark.parametrize('extra',[{'scope':'write'},{'lifetime':3600},{'cloud_allowed':True},
                                {'actor':'ceo'},{'url':'https://untrusted.invalid'},{'payload':{'action':'close'}}])
def test_grant_rejects_hidden_authority_or_cloud_arguments(client,extra):
    row=selected(client)
    assert grant(client,row,status=422,**extra)['detail']

@pytest.mark.parametrize('extra',[{'case_id':str(uuid4())},{'domain':'legal'},{'action':'close'},{'materials':{'amount':'1'}},
                                {'confirmed':True},{'url':'https://untrusted.invalid'},{'tool':'run_code'}])
def test_model_arguments_cannot_select_or_write_any_case(client,setup,extra):
    row=selected(client);permission=grant(client,row)
    before=client.get('/api/workflows/admin/export').json()
    with closing(tool_client(setup[1],permission)) as c:
        context=c.get('/api/harness-workflows/admin/context').json()
        assert tool_post(c,'admin','plan',{'source_token':context['source_token'],**extra},422)['detail']
        assert tool_post(c,'admin','guidance',{'source_token':context['source_token'],'focus':'next',**extra},422)['detail']
        assert c.get('/api/harness-workflows/admin/context',params=extra).status_code==422
    assert client.get('/api/workflows/admin/export').json()==before

@pytest.mark.parametrize('domain',DOMAINS)
def test_selected_case_token_is_not_other_domain_or_legacy_tool_identity(client,setup,domain):
    row=selected(client,domain);permission=grant(client,row,domain)
    other=next(x for x in DOMAINS if x!=domain)
    with closing(tool_client(setup[1],permission)) as c:
        assert c.get(f'/api/harness-workflows/{other}/context').status_code==403
        assert c.post(f'/api/{domain}/tools/run',json={'name':domain+'.review_checks','arguments':{}}).status_code==403
        assert c.post('/api/agents/admin/case-tools/grants',json={'case_id':row['id'],'case_version':row['version'],'confirmed':True}).status_code==401
    legacy=client.post('/api/tools/token/'+domain).json()
    with closing(tool_client(setup[1],legacy)) as c:
        assert c.get(f'/api/harness-workflows/{domain}/context').status_code==401
    with closing(TestClient(setup[1],base_url='http://127.0.0.1',client=('127.0.0.1',58403))) as cookie_only:
        cookie_only.cookies.update(client.cookies)
        assert cookie_only.get(f'/api/harness-workflows/{domain}/context').status_code==401

@pytest.mark.parametrize('domain',DOMAINS)
def test_changed_materials_require_new_case_bound_source_not_new_business_action(client,setup,domain):
    row=selected(client,domain);permission=grant(client,row,domain)
    with closing(tool_client(setup[1],permission)) as c:
        original=c.get(f'/api/harness-workflows/{domain}/context').json()
        row=post(client,f'/api/workflows/{domain}/cases/{row["id"]}/materials',
                 command(row,materials={'amount':'200.00'},confirmed=True,reason='补齐虚构金额'))
        before=client.get(f'/api/workflows/{domain}/export').json()
        assert tool_post(c,domain,'plan',{'source_token':original['source_token']},409)['detail']
        current=c.get(f'/api/harness-workflows/{domain}/context').json()
        assert current['case_version']==row['version'] and current['source_token']!=original['source_token']
        assert tool_post(c,domain,'guidance',{'focus':'next','source_token':current['source_token']})['case_version']==row['version']
    assert client.get(f'/api/workflows/{domain}/export').json()==before

def test_identical_native_state_has_distinct_domain_and_case_source_binding(client,setup):
    rows={domain:selected(client,domain) for domain in DOMAINS}
    assert len({_source_token(setup[1].state.workflows[d].case(r['id'])) for d,r in rows.items()})==1
    clients=[]
    try:
        for domain,row in rows.items():clients.append((domain,tool_client(setup[1],grant(client,row,domain))))
        sources={domain:c.get(f'/api/harness-workflows/{domain}/context').json()['source_token'] for domain,c in clients}
        assert len(set(sources.values()))==4
        for domain,c in clients:
            foreign=next(token for other,token in sources.items() if other!=domain)
            assert tool_post(c,domain,'plan',{'source_token':foreign},409)['detail']
        same=selected(client,'admin')
        with closing(tool_client(setup[1],grant(client,same))) as second:
            current=second.get('/api/harness-workflows/admin/context').json()
            assert current['source_token']!=sources['admin']
            assert tool_post(second,'admin','plan',{'source_token':sources['admin']},409)['detail']
    finally:
        for domain,c in clients:c.close()

@pytest.mark.parametrize('invalidation',['expiry','revoke','logout','password-change','restart','owner-session-expiry'])
def test_temporary_grant_invalidates_and_cannot_be_resurrected(client,setup,monkeypatch,invalidation):
    row=selected(client);permission=grant(client,row);app=setup[1]
    if invalidation=='expiry':
        tools=app.state.harness_case_tools;now=tools.clock();monkeypatch.setattr(tools,'clock',lambda:now+301)
    elif invalidation=='revoke':
        url=f'/api/agents/admin/case-tools/grants/{permission["grant_id"]}/revoke'
        assert post(client,url,{})['revoked'] is True
        assert post(client,url,{})['revoked'] is True
    elif invalidation=='logout':assert client.post('/api/logout').status_code==200
    elif invalidation=='password-change':
        assert client.post('/api/account/password',json={'old_password':PASSWORD,'new_password':'Changed-Synthetic-Password-2026!'}).status_code==200
    elif invalidation=='restart':app=create_app(setup[2],password=PASSWORD,today=lambda:date(2026,9,14))
    else:
        claim=app.state.auth.signer.loads(permission['token'],salt='harness-case-tool')
        app.state.auth.sessions[claim['sid']]['at']-=28801
    with closing(tool_client(app,permission)) as c:
        result=c.get('/api/harness-workflows/admin/context')
        assert result.status_code==401,result.text
        assert permission['token'] not in result.text

def test_only_issuing_owner_session_can_revoke_a_grant(client,setup):
    row=selected(client);permission=grant(client,row)
    with TestClient(setup[1],base_url='http://127.0.0.1') as other:
        login=post(other,'/api/login',{'username':'admin','password':PASSWORD})
        other.headers['x-csrf-token']=login['csrf']
        url=f'/api/agents/admin/case-tools/grants/{permission["grant_id"]}/revoke'
        assert other.post(url,json={}).status_code==404
    with closing(tool_client(setup[1],permission)) as c:assert c.get('/api/harness-workflows/admin/context').status_code==200

def test_tool_requires_actual_loopback_peer_not_forwarded_headers(client,setup):
    row=selected(client);permission=grant(client,row)
    with closing(tool_client(setup[1],permission,peer='192.168.1.66')) as remote:
        remote.headers['X-Forwarded-For']='127.0.0.1'
        assert remote.get('/api/harness-workflows/admin/context').status_code==403
    with closing(tool_client(setup[1],permission)) as c:assert c.get('/api/harness-workflows/admin/context').status_code==200

@pytest.mark.parametrize('header',['Forwarded','X-Forwarded-For','X-Real-IP'])
def test_forged_forwarded_headers_on_loopback_are_refused(client,setup,header):
    row=selected(client);permission=grant(client,row)
    with closing(tool_client(setup[1],permission)) as c:
        c.headers[header]='127.0.0.1'
        assert c.get('/api/harness-workflows/admin/context').status_code==403

@pytest.mark.parametrize('state',['paused','cancelled','completed'])
def test_nonactive_case_plan_does_not_offer_executable_steps(client,setup,state):
    row=selected(client,materials={'amount':'200','arrival':'2026-09-14'})
    if state=='completed':
        for step in ('review','approve','receive'):row=complete(client,row,step)
        row=action(client,row,'skip_step',step='extra');row=action(client,row,'close')
    else:row=action(client,row,'pause' if state=='paused' else 'cancel')
    permission=grant(client,row)
    with closing(tool_client(setup[1],permission)) as c:
        current=c.get('/api/harness-workflows/admin/context').json()
        plan=tool_post(c,'admin','plan',{'source_token':current['source_token']})
        assert plan['case_status']==state and all(not step['ready'] for step in plan['steps'])
        assert '不是在办状态' in plan['answer']

def test_invalid_or_tampered_identity_is_generic_and_never_echoed(client,setup):
    row=selected(client);permission=grant(client,row)
    with closing(tool_client(setup[1],permission)) as c:
        for header in ('','Basic invalid','Bearer forged-token','Bearer '+permission['token']+'tamper','Bearer '+'x'*4096):
            c.headers['Authorization']=header
            response=c.get('/api/harness-workflows/admin/context')
            assert response.status_code==401 and 'forged-token' not in response.text and permission['token'] not in response.text

def test_production_mode_protocol_uses_fictional_data_without_synthetic_mislabel(tmp_path):
    root=data_root(tmp_path/'fictional-production','production',initialize=True)
    app=create_app(root,password=PASSWORD,mode='production',today=lambda:date(2026,9,14))
    with closing(TestClient(app,base_url='http://127.0.0.1')) as owner:
        owner.headers['x-csrf-token']=post(owner,'/api/login',{'username':'admin','password':PASSWORD})['csrf']
        row=selected(owner,synthetic=False);permission=grant(owner,row)
        before=owner.get('/api/workflows/admin/export').json()
        with closing(tool_client(app,permission)) as c:
            context=c.get('/api/harness-workflows/admin/context').json()
            assert permission['synthetic'] is context['synthetic'] is False
            assert context['mutated'] is False and permission['cloud_allowed'] is False
        assert owner.get('/api/workflows/admin/export').json()==before
