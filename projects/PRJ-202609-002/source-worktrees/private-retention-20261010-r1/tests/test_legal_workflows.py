"""A workflow observes saved contract facts, never fabricates performance."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
import json
import pytest
from core.store import encoded
from tests.test_workflows import key, command, post, template, case
from tests import test_legal_milestones as legal
from tests.test_flows import completion, intake, confirm, TEXT

BASE='/api/workflows/legal'

def spec(c):
    return next(x['definition'] for x in c.get(BASE+'/linked-templates').json() if x['definition']['code']=='B-06-LINKED')

def begin(c,subject):return case(c,template(c,BASE,spec(c)),BASE,subject_id=subject['id'])
def fresh(c,row):return c.get(BASE+'/cases/'+row['id']).json()
def act(c,row,action,step=None,status=200):
    return post(c,BASE+'/cases/'+row['id']+'/action',command(row,action=action,step=step,confirmed=True,
        note='虚构合同实际结果核对',source_fingerprint=row['business_check']['fingerprint'],
        evidence=[{'description':'核对本合同已保存的结果与原件'}] if action=='complete_step' else []),status)
def check(c,row,step,status=200):return act(c,row,'complete_step',step,status)
def done_native(c):
    row,ref=legal.upload(c,legal.plan(c))
    row=legal.act(c,row,evidence=[ref]);row=legal.act(c,row,index=1,evidence=[ref])
    row=post(c,f"/api/legal/records/{row['id']}/complete",completion(row))
    return post(c,f"/api/legal/records/{row['id']}/archive",completion(row)),ref
def closed(c,n):
    row=begin(c,n)
    for step in ('review','plan','perform','archive'):row=check(c,row,step)
    return act(c,row,'close')

def test_legal_sop_cannot_replace_actual_obligations(client):
    n=legal.plan(client);row=begin(client,n);check(client,row,'review',409)
    n,ref=legal.upload(client,n);row=check(client,fresh(client,row),'review');row=check(client,row,'plan')
    check(client,row,'perform',409);n=legal.act(client,n,evidence=[ref]);check(client,fresh(client,row),'perform',409)
    n=legal.act(client,n,index=1,evidence=[ref]);row=check(client,fresh(client,row),'perform')
    check(client,row,'archive',409);n=post(client,f"/api/legal/records/{n['id']}/complete",completion(n))
    check(client,fresh(client,row),'archive',409);n=post(client,f"/api/legal/records/{n['id']}/archive",completion(n))
    row=check(client,fresh(client,row),'archive');row=act(client,row,'close')
    assert row['business_check']['closed_current'] and legal.fresh(client,n)==n
    assert all(s['result']['business']['observational'] for s in row['data']['steps'].values())

def test_contract_amendment_invalidates_plan_and_old_submission(client):
    n,ref=legal.upload(client,legal.plan(client));row=begin(client,n);row=check(client,row,'review');row=check(client,row,'plan')
    n=post(client,f"/api/legal/records/{n['id']}/obligations/{n['data']['obligations'][0]['id']}/amend",
        legal.cmd(n,confirmed=True,reason='有据变更',evidence=[ref],item=legal.item(due='2026-10-01')))
    check(client,row,'perform',409);current=fresh(client,row)
    assert 'plan' in current['business_check']['stale_steps']
    current=act(client,current,'reopen_step','plan');current=check(client,current,'plan')
    assert current['data']['steps']['plan']['history'] and legal.fresh(client,n)==n

@pytest.mark.parametrize('change',['reopen','supersede','source','original','missing'])
def test_changed_closed_contract_blocks_archive_and_reopens_workflow_followup(client,setup,change):
    n,ref=done_native(client);row=closed(client,n);store=setup[1].state.domains['legal'].store
    post(client,'/api/reminders/legal/refresh',{})
    if change=='reopen':post(client,f"/api/legal/records/{n['id']}/reopen",completion(n))
    elif change=='supersede':
        n=post(client,f"/api/legal/records/{n['id']}/reopen",completion(n))
        confirm(client,intake(client,TEXT+'\n新版本测试',previous_id=n['id']))
    else:
        with store.connect() as db:
            if change=='missing':db.execute('DELETE FROM records WHERE id=?',(n['id'],))
            else:
                r=store.get(ref if change=='original' else n['id'],db)
                r['data']['content_base64' if change=='original' else 'source']='changed'
                db.execute('UPDATE records SET data=? WHERE id=?',(encoded(r['data']),r['id']))
    current=fresh(client,row);assert not current['business_check']['closed_current'] and current['business_check']['stale_steps']
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409
    reminders=post(client,'/api/reminders/legal/refresh',{})
    assert any(r['data']['source_type']=='workflow' and r['data']['case_id']==row['id'] and r['data']['status']=='open' for r in reminders)
    assert client.get(BASE+'/cases').status_code==200

def test_contract_workflow_archive_originals_and_offline_integrity(client,tmp_path):
    n,ref=done_native(client);row=closed(client,n);r=client.get(BASE+'/cases/'+row['id']+'/archive')
    assert r.status_code==200,r.text
    with ZipFile(BytesIO(r.content)) as z:
        m=json.loads(z.read('manifest.json'));assert m['domain']=='legal'
        assert any(x['role']=='obligation-original' for x in m['files'].values())
        assert z.read('contracts/'+n['id']+'/source.txt')==n['data']['source'].encode('utf-8')
        for name,meta in m['files'].items():assert sha256(z.read(name)).hexdigest()==meta['sha256']
    path=tmp_path/'legal-sop.zip';path.write_bytes(r.content)
    from core.archive_verify import verify
    assert verify(path)['result']=='PASS'

@pytest.mark.parametrize('mutation',['omit','duplicate','optional','order','cross_domain'])
def test_legal_workflow_definition_cannot_skip_real_checkpoints(client,mutation):
    d=spec(client)
    if mutation=='omit':d['steps'].pop()
    elif mutation=='duplicate':d['steps'][-1]['action']=d['steps'][0]['action']
    elif mutation=='optional':d['steps'][1]['optional']=True
    elif mutation=='order':d['steps'][1]['depends_on']=[]
    else:d['steps'][-1]['action']='finance.expense_closed'
    post(client,BASE+'/templates',{'key':key(),'definition':d},422)

def test_binding_wrong_kind_legacy_and_cancellation_preserve_native(client,setup):
    n,ref=legal.upload(client,legal.active(client));t=template(client,BASE,spec(client))
    post(client,BASE+'/cases',{'key':key(),'template_id':t['id'],'title':'错误绑定','synthetic':True,'subject_id':ref},404)
    row=case(client,t,BASE,subject_id=n['id']);row=check(client,row,'review');check(client,row,'plan',409)
    row=act(client,row,'cancel');assert legal.fresh(client,n)==n
    assert row['data']['status']=='cancelled'

def test_rebind_keeps_previous_contract_and_originals_in_archive(client,setup):
    old,ref=legal.upload(client,legal.plan(client));row=begin(client,old);row=check(client,row,'review')
    n=confirm(client,intake(client,TEXT+'\n另一个虚构合同'))
    n=post(client,f"/api/legal/records/{n['id']}/plan",legal.cmd(n,confirmed=True,reason='虚构安排',items=[legal.item()]))
    n,new_ref=legal.upload(client,n);n=legal.act(client,n,evidence=[new_ref]);n=post(client,f"/api/legal/records/{n['id']}/complete",completion(n));n=post(client,f"/api/legal/records/{n['id']}/archive",completion(n))
    row=post(client,BASE+'/cases/'+row['id']+'/binding',command(row,subject_id=n['id'],confirmed=True,reason='更正误选合同'))
    for s in ('review','plan','perform','archive'):row=check(client,row,s)
    row=act(client,row,'close');response=client.get(BASE+'/cases/'+row['id']+'/archive');assert response.status_code==200,response.text
    with ZipFile(BytesIO(response.content)) as z:
        assert 'contracts/'+old['id']+'/record.json' in z.namelist() and 'contracts/'+n['id']+'/record.json' in z.namelist()
    assert legal.fresh(client,old)==old
    store=setup[1].state.domains['legal'].store
    with store.connect() as db:
        original=store.get(ref,db);original['data']['content_base64']='broken'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(original['data']),ref))
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409

def test_auth_csrf_and_idempotency(client):
    n,_=done_native(client);row=begin(client,n)
    body=command(row,action='complete_step',step='review',confirmed=True,note='虚构人工核对',source_fingerprint=row['business_check']['fingerprint'],evidence=[{'description':'虚构原件核对'}])
    url=BASE+'/cases/'+row['id']+'/action';first=post(client,url,body);assert post(client,url,body)==first
    client.headers.pop('x-csrf-token');post(client,url,body,403);client.cookies.clear()
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==401


def test_source_change_during_confirmation_rolls_back_workflow(client,setup,monkeypatch):
    n,_=done_native(client);row=begin(client,n);business=setup[1].state.workflows['legal'].business
    inspect=business.inspect_case;calls=0
    def changing(data):
        nonlocal calls
        result=inspect(data);calls+=1
        if calls==2:result['fingerprint']='0'*64
        return result
    monkeypatch.setattr(business,'inspect_case',changing)
    check(client,row,'review',409)
    monkeypatch.setattr(business,'inspect_case',inspect)
    assert fresh(client,row)==row and legal.fresh(client,n)==n


def test_prior_contract_version_is_included_and_damage_is_not_silently_omitted(client,setup):
    old,ref=legal.upload(client,legal.plan(client))
    n=confirm(client,intake(client,TEXT+'\n修订合同测试',previous_id=old['id']))
    n=post(client,f"/api/legal/records/{n['id']}/plan",legal.cmd(n,confirmed=True,reason='新版本约定',items=[legal.item()]))
    n,new_ref=legal.upload(client,n);n=legal.act(client,n,evidence=[new_ref]);n=post(client,f"/api/legal/records/{n['id']}/complete",completion(n));n=post(client,f"/api/legal/records/{n['id']}/archive",completion(n))
    row=closed(client,n);r=client.get(BASE+'/cases/'+row['id']+'/archive');assert r.status_code==200,r.text
    with ZipFile(BytesIO(r.content)) as z:
        previous=json.loads(z.read('contracts/'+old['id']+'/record.json'))
        assert previous['data']['status']=='superseded'
        assert any(ref in name for name in z.namelist())
    store=setup[1].state.domains['legal'].store
    with store.connect() as db:
        prior=store.get(old['id'],db);prior['data']['source']='damaged old contract'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(prior['data']),prior['id']))
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409


def test_legal_sop_production_mode_cold_restore_preserves_records_and_originals(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup,restore
    root=data_root(tmp_path/'source','production',initialize=True);c,app=connect(root)
    n=post(c,'/api/legal/intake',{'text':TEXT,'synthetic':False,'key':key()});n=confirm(c,n)
    n=post(c,f"/api/legal/records/{n['id']}/plan",legal.cmd(n,confirmed=True,reason='虚构生产模式验证',items=[legal.item()]))
    n,ref=legal.upload(c,n);n=legal.act(c,n,evidence=[ref]);n=post(c,f"/api/legal/records/{n['id']}/complete",completion(n));n=post(c,f"/api/legal/records/{n['id']}/archive",completion(n))
    row=case(c,template(c,BASE,spec(c)),BASE,subject_id=n['id'],synthetic=False)
    for step in ('review','plan','perform','archive'):row=check(c,row,step)
    row=act(c,row,'close');post(c,'/api/reminders/legal/refresh',{})
    before=c.get(BASE+'/cases/'+row['id']+'/archive');assert before.status_code==200
    package=tmp_path/'backup.zip';backup(root,package);restore(package,tmp_path/'restored')
    again,_=connect(tmp_path/'restored');assert fresh(again,row)==row
    after=again.get(BASE+'/cases/'+row['id']+'/archive');assert after.status_code==200
    from core.workflow_archive import stable_export
    with ZipFile(BytesIO(before.content)) as a,ZipFile(BytesIO(after.content)) as b:
        assert set(a.namelist())==set(b.namelist())
        for name in a.namelist():
            if name=='workflow/record.json':assert stable_export(json.loads(a.read(name)))==stable_export(json.loads(b.read(name)))
            elif name!='manifest.json':assert a.read(name)==b.read(name)
