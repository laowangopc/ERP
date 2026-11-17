"""A genuine configured Harness session must not be a rule-answer fallback."""
import pytest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from uuid import uuid4
from datetime import date
from fastapi.testclient import TestClient
from app import create_app
from agents.harness_case_tools import bound_source
from agents.harness_process import HarnessUnavailable
from tests.test_harness_case_tools import DOMAINS, selected
from tests.test_workflows import post, command, PASSWORD


@pytest.mark.parametrize('domain', DOMAINS)
def test_unconfigured_harness_keeps_rules_available_but_refuses_fake_session(client, domain):
    row = selected(client, domain)
    post(client, f'/api/agents/{domain}/harness-conversations', {
        'case_id': row['id'], 'case_version': row['version'], 'confirmed': True,
        'key': 'unconfigured-start-' + domain, 'synthetic': True,
    }, 503)
    status = client.get('/api/agents/harness/status')
    assert status.status_code == 200
    assert status.json()['configured'] is False
    assert client.get(f'/api/agents/{domain}/workflow-cases').status_code == 200


class ControllerWorker:
    """Controller-only double; these tests do not claim SDK/model coverage."""
    def __init__(self,values,app,*,delayed=False,bad=None):
        self.values=values;self.app=app;self.alive=True;self.calls=[];self.cancelled=False
        self.entered=Event();self.release=Event();self.delayed=delayed;self.bad=bad
    def ask(self,question):
        self.calls.append(question);self.entered.set()
        if self.delayed:assert self.release.wait(8),'controller test did not release its own worker'
        row=self.app.state.workflows[self.values['domain']].case(self.values['case_id'])
        if self.bad=='error':return {'status':'error'}
        if self.bad=='before-turn':return {'status':'cancelled-before-turn'}
        return {'status':'cancelled' if self.cancelled else 'completed',
                'answer':'' if self.cancelled else self.values['token'] if self.bad=='token' else '控制器测试答复：请核对当前事项。',
                'events':[{'type':'controller-test-only','data':{'questions':len(self.calls)}}],
                'source_token':bound_source(self.values['domain'],row),'case_version':row['version']}
    def cancel(self):self.cancelled=True;self.release.set()
    def close(self):self.alive=False;self.release.set()


@pytest.fixture
def controller(setup):
    c,app,root=setup;workers=[]
    login=c.post('/api/login',json={'username':'admin','password':PASSWORD})
    assert login.status_code==200
    c.headers['x-csrf-token']=login.json()['csrf']
    def factory(values):
        worker=ControllerWorker(values,app);workers.append(worker);return worker
    app.state.harness_sessions.factory=factory
    yield c,app,root,workers
    app.state.harness_sessions.close_all()
    assert all(not w.alive for w in workers)


def begin(c,row,domain='admin',*,key=None,status=200,**extra):
    return post(c,f'/api/agents/{domain}/harness-conversations',{
        'case_id':row['id'],'case_version':row['version'],'confirmed':True,
        'key':key or str(uuid4()),'synthetic':True,**extra},status)


def ask(c,session,domain='admin',*,status=200,key=None,question='现在还缺哪些材料？',**extra):
    return post(c,f'/api/agents/{domain}/harness-conversations/{session["id"]}/turns',{
        'version':session['version'],'question':question,'key':key or str(uuid4()),'synthetic':True,**extra},status)


def resume(c,session,domain='admin',*,status=200,**extra):
    return post(c,f'/api/agents/{domain}/harness-conversations/{session["id"]}/resume',{
        'version':session['version'],'case_version':session['case']['version'],'confirmed':True,
        'key':str(uuid4()),'synthetic':True,**extra},status)


@pytest.mark.parametrize('domain',DOMAINS)
def test_controller_owner_history_current_source_no_business_mutation_and_restart(controller,domain):
    c,app,root,workers=controller
    assert c.post('/api/login',json={'username':'admin','password':PASSWORD}).status_code==200
    c.headers['x-csrf-token']=c.get('/api/session').json()['csrf']
    row=selected(c,domain,materials={'optional_note':'PRIVATE-NOT-IN-HARNESS-CONTEXT'})
    before=c.get(f'/api/workflows/{domain}/export').json()
    session=begin(c,row,domain);first=ask(c,session,domain)
    assert first['active'] and first['read_only'] and first['version']==2
    assert len(first['turns'])==1 and not first['turns'][0]['needs_recheck']
    assert 'token' not in first and 'sdk_events' not in first and 'source_token' not in first['turns'][0]
    assert c.get(f'/api/workflows/{domain}/export').json()==before
    other=next(d for d in DOMAINS if d!=domain)
    assert c.get(f'/api/agents/{other}/harness-conversations/{session["id"]}').status_code==404
    assert c.get(f'/api/agents/{domain}/conversations?case_id={row["id"]}').json()==[]
    row=post(c,f'/api/workflows/{domain}/cases/{row["id"]}/materials',
             command(row,materials={'amount':'200'},confirmed=True,reason='虚构材料补齐'))
    stale=c.get(f'/api/agents/{domain}/harness-conversations/{session["id"]}').json()
    assert stale['turns'][0]['needs_recheck'] and stale['case']['version']==row['version']
    second=ask(c,stale,domain);assert not second['turns'][-1]['needs_recheck']
    app.state.harness_sessions.close_all()
    again_app=create_app(root,password=PASSWORD,today=lambda:date(2026,9,14))
    with TestClient(again_app,base_url='http://127.0.0.1') as again:
        login=again.post('/api/login',json={'username':'admin','password':PASSWORD})
        again.headers['x-csrf-token']=login.json()['csrf']
        saved=again.get(f'/api/agents/{domain}/harness-conversations/{session["id"]}').json()
        assert saved['turns']==second['turns'] and not saved['active']
        assert len(again.get(f'/api/agents/{domain}/harness-conversations?case_id={row["id"]}').json())==1
        assert again.get('/api/agents/harness/status').json()['configured'] is False
    bundle=app.state.harness_sessions.stores[domain].export()
    assert workers[0].values['token'] not in str(bundle)


def test_controller_idempotency_does_not_repeat_worker_calls_or_reissue_permission(controller):
    c,app,_,workers=controller;row=selected(c);key=str(uuid4())
    session=begin(c,row,key=key);assert begin(c,row,key=key)['id']==session['id'] and len(workers)==1
    turn_key=str(uuid4());first=ask(c,session,key=turn_key)
    assert not first['busy']
    replay=ask(c,session,key=turn_key)
    assert not replay['busy'] and replay['turns']==first['turns'] and replay['version']==first['version'] and len(workers[0].calls)==1
    ask(c,session,key=turn_key,question='改变问题之后不能复用。',status=409)
    ask(c,session,status=409)
    post(c,f'/api/agents/admin/harness-conversations/{session["id"]}/close',{})
    assert not workers[0].alive and not begin(c,row,key=key)['active']
    current=c.get(f'/api/agents/admin/harness-conversations/{session["id"]}').json()
    reopened=resume(c,current);assert reopened['active'] and len(workers)==2
    assert workers[1].values['seed']==[{'type':'controller-test-only','data':{'questions':1}}]


@pytest.mark.parametrize('extra',[{'confirmed':False},{'synthetic':False},{'scope':'all'},
                                 {'model':'cloud'},{'case_version':True},{'case_version':99}])
def test_controller_start_rejects_unconfirmed_hidden_model_or_stale_case(controller,extra):
    c,app,_,workers=controller;row=selected(c)
    begin(c,row,status=409 if extra.get('case_version')==99 else 422,**extra)
    assert not workers and not app.state.harness_sessions.bindings


def test_controller_requires_login_csrf_origin_and_current_login_ownership(controller):
    c,app,_,workers=controller;row=selected(c);session=begin(c,row)
    url=f'/api/agents/admin/harness-conversations/{session["id"]}'
    with closing(TestClient(app,base_url='http://127.0.0.1')) as other:
        assert other.get(url).status_code==401
        login=other.post('/api/login',json={'username':'admin','password':PASSWORD})
        other.headers['x-csrf-token']=login.json()['csrf']
        assert other.get(url).json()['active_elsewhere']
        ask(other,session,status=409);resume(other,session,status=409)
        assert other.post(url+'/cancel',json={}).status_code==409
        assert other.post(url+'/close',json={}).status_code==404
    csrf=c.headers.pop('x-csrf-token');assert c.post(url+'/close',json={}).status_code==403
    c.headers['x-csrf-token']=csrf
    assert c.post(url+'/close',json={},headers={'Origin':'https://untrusted.invalid'}).status_code==403
    assert c.post(url+'/close?case_id=all',json={}).status_code==422
    assert c.get('/api/agents/admin/harness-conversations?case_id='+row['id']+'&case_id='+row['id']).status_code==422
    assert workers[0].alive


@pytest.mark.parametrize('reason',['expiry','revoke','logout','password','dead'])
def test_controller_permission_loss_closes_owned_worker_and_keeps_history(controller,reason):
    c,app,_,workers=controller;row=selected(c);session=begin(c,row);first=ask(c,session)
    binding=app.state.harness_sessions.bindings[session['id']]
    if reason=='expiry':app.state.harness_case_tools.grants[binding['grant_id']]['expires']=0
    elif reason=='revoke':post(c,f'/api/agents/admin/case-tools/grants/{binding["grant_id"]}/revoke',{})
    elif reason=='dead':workers[0].alive=False
    elif reason=='logout':post(c,'/api/logout',{})
    else:post(c,'/api/account/password',{'old_password':PASSWORD,'new_password':'Synthetic-Changed-2026!'})
    app.state.harness_sessions.reap()
    assert not workers[0].alive and session['id'] not in app.state.harness_sessions.bindings
    assert app.state.harness_sessions.stores['admin'].get(session['id'])['data']['turns'][0]['answer']==first['turns'][0]['answer']


@pytest.mark.parametrize('method',['cancel','before-turn','close','logout'])
def test_controller_stop_is_nonblocking_and_no_late_answer_after_close(controller,method):
    c,app,_,workers=controller;row=selected(c);session=begin(c,row);workers[0].delayed=True
    if method=='before-turn':workers[0].bad='before-turn'
    url=f'/api/agents/admin/harness-conversations/{session["id"]}'
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(ask,c,session,status=200 if method in {'cancel','before-turn'} else 409)
        assert workers[0].entered.wait(5)
        post(c,'/api/logout' if method=='logout' else url+'/cancel' if method=='before-turn' else url+'/'+method,{})
        result=future.result(timeout=6)
    stored=app.state.harness_sessions.stores['admin'].get(session['id'])
    if method in {'cancel','before-turn'}:assert result['turns'][-1]['status']=='cancelled' and not result['turns'][-1]['answer']
    else:assert stored['data']['turns']==[] and not workers[0].alive


@pytest.mark.parametrize('bad',['error','token'])
def test_controller_bad_worker_result_never_persists_private_grant_or_fakes_answer(controller,bad):
    c,app,_,workers=controller;row=selected(c);session=begin(c,row);workers[0].bad=bad
    ask(c,session,status=503)
    assert not workers[0].alive and app.state.harness_sessions.stores['admin'].get(session['id'])['data']['turns']==[]


def test_controller_capacity_is_bounded_and_failed_worker_start_is_recoverable(controller):
    c,app,_,workers=controller;row=selected(c)
    sessions=[begin(c,row) for _ in range(4)]
    begin(c,row,status=429)
    post(c,f'/api/agents/admin/harness-conversations/{sessions[0]["id"]}/close',{})
    def fail(values):raise HarnessUnavailable()
    app.state.harness_sessions.factory=fail
    begin(c,row,status=503)
    assert len(app.state.harness_sessions.bindings)==3
    assert len(c.get('/api/agents/admin/harness-conversations?case_id='+row['id']).json())==5
