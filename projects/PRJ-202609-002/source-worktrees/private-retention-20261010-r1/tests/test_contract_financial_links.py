"""Contract performance is backed by real synthetic financial terms and refunds."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from zipfile import ZipFile
import json
import pytest
from tests import test_obligations as ob
from tests import test_legal_milestones as legal
from tests import test_legal_workflows as wf
from tests.test_purchase_references import contract
from tests.test_flows import cmd,post,completion,key
from tests.test_cashbook import confirmed


def fixture(c,direction='payable'):
    row=contract(c)
    row=post(c,f"/api/legal/records/{row['id']}/plan",cmd(row,confirmed=True,reason='真实虚构分期核对',
        items=[legal.item('合同款项',kind=direction,amount='200',due='2026-09-20')]))
    row,ref=legal.upload(c,row)
    finance=ob.active(c,basis_kind='contract',basis_id=row['id'],basis_reference='',direction=direction)
    refs=[{'obligation_id':finance['id'],'term_key':name} for name in ('first','last')]
    return row,finance,refs,ref


def path(row):return f"/api/legal/records/{row['id']}/obligations/{row['data']['obligations'][0]['id']}"


def preview(c,row,refs):return post(c,path(row)+'/financial-preview',{'terms':refs})


def bind(c,row,refs,status=200,fingerprint=None):
    return post(c,path(row)+'/financial-link',cmd(row,terms=refs,
        source_fingerprint=fingerprint or preview(c,row,refs)['fingerprint'],confirmed=True,
        evidence=row['data']['originals'],note='合同分期及财务台账核对'),status)


def complete(c,row,status=200):
    current=inspect(c,row)['financial_checks'][row['data']['obligations'][0]['id']]
    return post(c,path(row)+'/action',cmd(row,confirmed=True,action='complete',note='实际款项核对完成',
        occurred_on='2026-09-14',evidence=row['data']['originals'],financial_fingerprint=current['fingerprint']),status)


def inspect(c,row):
    r=c.get('/api/legal/records/'+row['id']+'/milestones');assert r.status_code==200,r.text
    return r.json()


def test_money_requires_binding_and_net_settlement_not_note(client):
    row,finance,refs,ref=fixture(client)
    complete(client,row,409)
    row=bind(client,row,refs);complete(client,row,409)
    cash=confirmed(client,amount='120');finance=ob.settle(client,finance,cash,'120')
    complete(client,row,409)
    cash2=confirmed(client,amount='80');finance=ob.settle(client,finance,cash2,'80','last')
    row=complete(client,row)
    assert row['data']['obligations'][0]['result']['financial_check']['net']=='200.00'
    assert ob.detail(client,finance)['obligation']['data']['status']=='active'  # Full ledger close is not fabricated.
    row=post(client,'/api/legal/records/'+row['id']+'/complete',completion(row))
    row=post(client,'/api/legal/records/'+row['id']+'/archive',completion(row))
    assert not inspect(client,row)['problems'] and not ob.detail(client,finance)['problems']


def test_refund_invalidates_contract_sop_reminder_and_archive(client,tmp_path):
    row,finance,refs,ref=fixture(client);row=bind(client,row,refs)
    cash=confirmed(client);finance=ob.settle(client,finance,cash,'120');finance=ob.settle(client,finance,cash,'80','last')
    row=complete(client,row);row=post(client,'/api/legal/records/'+row['id']+'/complete',completion(row))
    row=post(client,'/api/legal/records/'+row['id']+'/archive',completion(row));flow=wf.closed(client,row)
    before=client.get('/api/legal/records/'+row['id']+'/archive-package');assert before.status_code==200,before.text
    from core.archive_verify import verify
    archive=tmp_path/'contract-financial.zip';archive.write_bytes(before.content);assert verify(archive)['result']=='PASS'
    with ZipFile(BytesIO(before.content)) as z:
        assert b'Fictional bank voucher' in [z.read(n) for n in z.namelist()]
        assert 'finance/obligation/'+finance['id']+'/record.json' in z.namelist()
    linked=client.get(wf.BASE+'/cases/'+flow['id']+'/archive');assert linked.status_code==200,linked.text
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='20')
    assert inspect(client,row)['problems'] and not wf.fresh(client,flow)['business_check']['closed_current']
    assert client.get('/api/legal/records/'+row['id']+'/archive-package').status_code==409
    assert client.get(wf.BASE+'/cases/'+flow['id']+'/archive').status_code==409
    assert any(r['data']['status']=='open' for r in legal.remind(client) if r['data']['source_type']=='contract')
    finance=ob.settle(client,finance,refund,'20');row=post(client,'/api/legal/records/'+row['id']+'/reopen',completion(row))
    row=legal.act(client,row,action='reopen',occurred_on=None);complete(client,row,409)
    extra=confirmed(client,amount='20');finance=ob.settle(client,finance,extra,'20')
    row=complete(client,row)
    assert len([h for h in row['data']['obligations'][0]['history'] if h['action']=='complete'])==2


@pytest.mark.parametrize('change',['amount','date','direction','party','foreign','duplicate'])
def test_wrong_financial_binding_is_rejected_without_mutation(client,change):
    row,finance,refs,ref=fixture(client)
    if change in {'amount','date','direction','party'}:
        f=deepcopy(finance['data']['facts'])
        if change=='amount':f['amount']='199';f['terms'][1]['amount']='79'
        if change=='date':f['terms'][1]['due']='2026-09-21'
        if change=='direction':f['direction']='receivable'
        if change=='party':f['party']='测试代付公司';f['party_exception']='测试主体关联说明'
        source=post(client,ob.BASE+'/basis-preview',f)
        finance=ob.act(client,finance,'amend',facts=f,source_fingerprint=source['fingerprint'])
    if change=='foreign':refs[0]['obligation_id']=ob.active(client)['id']
    if change=='duplicate':
        post(client,path(row)+'/financial-preview',{'terms':refs+refs},422)
    else:
        assert preview(client,row,refs)['problems'];bind(client,row,refs,409)
    assert legal.fresh(client,row)==row


def test_stale_link_replay_and_wrong_owner_proof(client):
    row,finance,refs,ref=fixture(client);old=preview(client,row,refs)['fingerprint']
    cash=confirmed(client,amount='120');finance=ob.settle(client,finance,cash,'120')
    bind(client,row,refs,409,fingerprint=old)
    body=cmd(row,confirmed=True,note='逐项金额核对',terms=refs,evidence=[ref],source_fingerprint=preview(client,row,refs)['fingerprint'])
    new=post(client,path(row)+'/financial-link',body)
    assert post(client,path(row)+'/financial-link',body)==new
    body['note']='不同内容';post(client,path(row)+'/financial-link',body,409)
    assert len([h for h in new['data']['obligations'][0]['history'] if h['action']=='financial_link'])==1


def test_same_term_cannot_be_claimed_by_two_contract_items(client):
    row,finance,refs,ref=fixture(client)
    row=post(client,'/api/legal/records/'+row['id']+'/obligations',cmd(row,confirmed=True,reason='新增待核对事项',evidence=[ref],
        item=legal.item('第二款项',kind='payable',amount='200',due='2026-09-20')))
    fresh=post(client,ob.BASE+'/basis-preview',finance['data']['facts'])
    finance=ob.act(client,finance,'amend',facts=finance['data']['facts'],source_fingerprint=fresh['fingerprint'])
    row=bind(client,row,refs)
    second=row['data']['obligations'][1]['id']
    result=post(client,f"/api/legal/records/{row['id']}/obligations/{second}/financial-preview",{'terms':refs})
    assert any('重复' in p for p in result['problems'])
    assert all(v['problems'] for v in client.get(f"/api/legal/records/{row['id']}/obligations/{second}/financial-options").json()['items'])


def test_concurrent_finance_followup_and_contract_check_do_not_deadlock(client,setup):
    row,finance,refs,ref=fixture(client);row=bind(client,row,refs)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(inspect,client,row)
        b=pool.submit(ob.act,client,finance,'followup',contact='测试联系人',outcome='并发核对合同款项')
        assert a.result(timeout=15)['record']['id']==row['id']
        assert b.result(timeout=15)['data']['followups']
    assert setup[1].state.domains['legal'].store.lock is setup[1].state.cashbook.lock


def test_receivable_and_partial_term_can_complete_without_whole_ledger_close(client):
    row,finance,refs,ref=fixture(client,direction='receivable')
    row=bind(client,row,refs);cash=confirmed(client,direction='receipt')
    finance=ob.settle(client,finance,cash,'120');finance=ob.settle(client,finance,cash,'80','last')
    row=complete(client,row);assert not inspect(client,row)['problems']
    refund=confirmed(client,direction='refund_out',parent_id=cash['id'],amount='10')
    assert inspect(client,row)['problems']


def test_one_due_term_does_not_require_future_term_to_be_paid(client):
    row=contract(client)
    row=post(client,f"/api/legal/records/{row['id']}/plan",cmd(row,confirmed=True,reason='按合同分期逐项办理',items=[
        legal.item('第一期款',kind='payable',amount='120',due='2026-09-14'),
        legal.item('第二期款',kind='payable',amount='80',due='2026-09-20')]))
    row,ref=legal.upload(client,row);finance=ob.active(client,basis_kind='contract',basis_id=row['id'],basis_reference='')
    row=bind(client,row,[{'obligation_id':finance['id'],'term_key':'first'}])
    cash=confirmed(client,amount='120');finance=ob.settle(client,finance,cash,'120')
    row=complete(client,row)
    assert row['data']['obligations'][0]['status']=='completed'
    assert ob.detail(client,finance)['remaining']=='80.00'
    post(client,'/api/legal/records/'+row['id']+'/complete',completion(row),409)


def test_unlink_preserves_money_and_history_and_allows_rebinding(client):
    row,finance,refs,ref=fixture(client);row=bind(client,row,refs)
    cash=confirmed(client);finance=ob.settle(client,finance,cash,'120');finance=ob.settle(client,finance,cash,'80','last')
    row=complete(client,row);before=ob.detail(client,finance)
    def unlink(row,status=200):return post(client,path(row)+'/financial-unlink',cmd(row,confirmed=True,note='更正对应关系',evidence=[ref]),status)
    unlink(row,409);row=legal.act(client,row,action='reopen',occurred_on=None);row=unlink(row)
    complete(client,row,409)
    after=ob.detail(client,finance)
    assert after['obligation']==before['obligation']
    assert after['settlements']==before['settlements']
    assert after['basis']['fingerprint']==before['basis']['fingerprint']
    assert row['data']['obligations'][0]['history'][-1]['previous_binding']['terms']==refs
    row=bind(client,row,refs);row=complete(client,row)
    assert len([h for h in row['data']['obligations'][0]['history'] if h['action']=='financial_link'])==2


def test_completion_requires_fresh_financial_snapshot_and_valid_date(client):
    row,finance,refs,ref=fixture(client);row=bind(client,row,refs)
    before=inspect(client,row)['financial_checks'][row['data']['obligations'][0]['id']]
    cash=confirmed(client);finance=ob.settle(client,finance,cash,'120');finance=ob.settle(client,finance,cash,'80','last')
    body=cmd(row,confirmed=True,action='complete',note='核对本项实际款项',occurred_on='2026-09-14',evidence=[ref],
        financial_fingerprint=before['fingerprint'])
    post(client,path(row)+'/action',body,409)
    body['key']=key();body['financial_fingerprint']=inspect(client,row)['financial_checks'][row['data']['obligations'][0]['id']]['fingerprint']
    body['occurred_on']='2026-09-13';post(client,path(row)+'/action',body,409)
    assert legal.fresh(client,row)==row


@pytest.mark.parametrize('owner',['contract','finance','cash'])
def test_corrupt_proof_invalidates_money_performance(client,setup,owner):
    from core.store import encoded
    row,finance,refs,ref=fixture(client);row=bind(client,row,refs)
    cash=confirmed(client);finance=ob.settle(client,finance,cash,'120');finance=ob.settle(client,finance,cash,'80','last')
    row=complete(client,row)
    store=setup[1].state.domains['legal'].store if owner=='contract' else setup[1].state.cashbook.store
    identifier=ref if owner=='contract' else (finance if owner=='finance' else cash)['data']['originals'][0]
    with store.connect() as db:
        r=store.get(identifier,db);r['data']['content_base64']='YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(r['data']),identifier))
    assert inspect(client,row)['problems']
    post(client,'/api/legal/records/'+row['id']+'/complete',completion(row),409)


def test_financial_link_failure_rolls_back_and_command_can_retry(client,setup,monkeypatch):
    row,finance,refs,ref=fixture(client);store=setup[1].state.domains['legal'].store
    original=store.event
    def fail(db,identifier,action,version):
        original(db,identifier,action,version)
        if 'financial_link' in action:raise RuntimeError('injected contract link failure')
    check=preview(client,row,refs)
    body=cmd(row,confirmed=True,note='虚构中断及重试',terms=refs,evidence=[ref],source_fingerprint=check['fingerprint'])
    with monkeypatch.context() as patch:
        patch.setattr(store,'event',fail)
        with pytest.raises(RuntimeError,match='injected'):client.post(path(row)+'/financial-link',json=body)
    assert legal.fresh(client,row)==row
    assert post(client,path(row)+'/financial-link',body)['data']['obligations'][0]['financial_binding']


def test_old_manual_money_completion_is_not_grandfathered(client,setup):
    from core.store import encoded
    row,finance,refs,ref=fixture(client);store=setup[1].state.domains['legal'].store
    old=deepcopy(row['data']);old['obligations'][0].update(status='completed',result={
        'actor':'admin','action':'complete','evidence':[ref],'note':'legacy manual proof','occurred_on':'2026-09-14'})
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(old),row['id']))
    assert any('旧结果' in p for p in inspect(client,row)['problems'])
    post(client,'/api/legal/records/'+row['id']+'/complete',completion(row),409)


def test_financial_link_auth_wrong_owner_and_csrf(client,setup):
    from fastapi.testclient import TestClient
    row,finance,refs,ref=fixture(client)
    anon=TestClient(setup[1],base_url='http://127.0.0.1')
    assert anon.get(path(row)+'/financial-options').status_code==401
    assert client.get('/api/legal/records/'+ref+'/obligations/'+row['data']['obligations'][0]['id']+'/financial-options').status_code==404
    client.headers.pop('x-csrf-token')
    post(client,path(row)+'/financial-preview',{'terms':refs},403)


def test_contract_finance_binding_cold_restore_keeps_proofs_and_refund_control(client,setup,tmp_path):
    from app import create_app
    from datetime import date
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    from deploy.recovery import backup,restore
    row,finance,refs,ref=fixture(client);row=bind(client,row,refs)
    cash=confirmed(client);finance=ob.settle(client,finance,cash,'120');finance=ob.settle(client,finance,cash,'80','last')
    row=complete(client,row);row=post(client,'/api/legal/records/'+row['id']+'/complete',completion(row))
    before=inspect(client,row);package=tmp_path/'contract-links.zip';backup(setup[2],package);target=tmp_path/'restored';restore(package,target)
    again=TestClient(create_app(target,password=PASSWORD,today=lambda:date(2026,9,14)),base_url='http://127.0.0.1')
    again.headers['x-csrf-token']=again.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
    assert inspect(again,row)==before
    assert again.get('/api/legal/records/'+row['id']+'/archive-package').status_code==200
    confirmed(again,direction='refund_in',parent_id=cash['id'],amount='10')
    assert inspect(again,row)['problems']
    assert again.get('/api/legal/records/'+row['id']+'/archive-package').status_code==409
