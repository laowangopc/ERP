"""Physical inventory, custody and approved disposal are facts, not automatic purchases."""
from copy import deepcopy
from datetime import date
from urllib.parse import quote
import pytest
from fastapi.testclient import TestClient
from core.store import Store, encoded
from tests.test_flows import available, active, request, post, cmd, key, completion, tasks

BASE='/api/admin/assets/'


def upload(client,row,raw=b'Fictional asset evidence',name='资产核对依据.txt',status=200,command=None):
    response=client.post(BASE+row['id']+'/originals',content=raw,headers={'content-type':'application/octet-stream',
        'x-command-key':command or key(),'x-record-version':str(row['version']),'x-file-name':quote(name),'x-change-reason':quote('虚构线下办理依据')})
    assert response.status_code==status,response.text
    return response.json()


def body(row,action,**fields):
    return {**cmd(row,action=action,occurred_on='2026-09-14',note='已人工核对虚构线下结果',
        evidence_ids=row['data']['originals'][-1:],confirmed=True),**fields}


def act(client,row,action,status=200,**fields):
    return post(client,BASE+row['id']+'/action',body(row,action,**fields),status)


def asset(client):
    return act(client,upload(client,available(client)),'locate',location='测试仓库 A')


def start(client,*rows):
    return post(client,BASE+'inventories',{'key':key(),'title':'测试九月盘点','asset_ids':[r['id'] for r in rows],'due':'2026-09-14','confirmed':True})


def latest(client,row):
    return client.get(BASE+row['id']).json()['asset']


def count(client,inv,row,status=200,**fields):
    return post(client,BASE+'inventories/'+inv['id']+'/count',{**cmd(inv,asset_id=row['id'],asset_version=row['version'],
        occurred_on='2026-09-14',observed='working',location=row['data'].get('location',''),employee_id=row['data'].get('employee_id'),
        note='逐件实物核对，全部为虚构资料',evidence_ids=row['data']['originals'][-1:],confirmed=True),**fields},status)


def finish(client,inv,action='close',status=200):
    return post(client,BASE+'inventories/'+inv['id']+'/'+action,completion(inv),status)


def loan(client,row,person):
    return post(client,'/api/admin/records/'+row['id']+'/loan',cmd(row,employee_id=person['id'],confirmed=True))


def test_asset_transfer_changes_custody_without_erasing_history(client,setup):
    old,new=active(client),active(client)
    row=loan(client,asset(client),old)
    payload=body(row,'transfer',employee_id=new['id'],location='测试办公室 B')
    moved=post(client,BASE+row['id']+'/action',payload)
    assert post(client,BASE+row['id']+'/action',payload)==moved
    service=setup[1].state.domains['people_admin']
    assert service.outstanding(old['id'])==0 and service.outstanding(new['id'])==1
    event=moved['data']['asset_history'][-1]
    assert event['before']['employee_id']==old['id'] and event['after']['employee_id']==new['id']
    assert event['actor']=='admin' and event['evidence_ids']==row['data']['originals']
    act(client,row,'transfer',409,employee_id=new['id'],location='测试其他地点')
    act(client,moved,'transfer',422,employee_id=new['id'],location='测试其他地点')


def test_repair_keeps_custody_and_blocks_departure_until_return(client,setup):
    from tests.test_offboarding_settlement import reviewed, check
    person=active(client);row=loan(client,asset(client),person)
    row=act(client,row,'repair_start',vendor='测试维修商',due='2026-09-20',approval_reference='维修批准01')
    assert row['data']['status']=='repair'
    assert setup[1].state.domains['people_admin'].outstanding(person['id'])==1
    person=post(client,'/api/people/records/'+person['id']+'/depart',cmd(person,end='2026-09-14',confirmed=True))
    person=tasks(client,person)
    # Explicit written zero-scope review isolates the custody guard under test.
    reviewed(client,person)
    assert check(client,person)['ready']
    post(client,'/api/people/records/'+person['id']+'/finish',completion(person),409)
    post(client,'/api/admin/records/'+row['id']+'/return',completion(row),409)
    act(client,row,'repair_finish',422,outcome='lost',amount='0')
    row=act(client,row,'repair_finish',outcome='working',amount='25.50')
    assert row['data']['status']=='loaned' and row['data']['repair']['cost']=='25.50'
    row=post(client,'/api/admin/records/'+row['id']+'/return',completion(row))
    assert row['data']['employee_id'] is None
    assert check(client,person)['ready']
    assert post(client,'/api/people/records/'+person['id']+'/finish',completion(person))['data']['status']=='departed'


def test_damage_repair_failure_disposal_approval_completion_archive(client):
    row=asset(client)
    row=act(client,row,'repair_start',vendor='测试维修商',due='2026-09-20',approval_reference='维修批准01')
    row=act(client,row,'repair_finish',outcome='damaged',amount='0')
    assert row['data']['condition']=='damaged'
    post(client,'/api/admin/records/'+row['id']+'/loan',cmd(row,employee_id=active(client)['id'],confirmed=True),409)
    row=act(client,row,'dispose_request')
    act(client,row,'dispose_complete',409,amount='10')
    post(client,'/api/admin/records/'+row['id']+'/archive',completion(row),409)
    row=act(client,row,'dispose_approve',approval_reference='虚构本人批准报废01')
    row=act(client,row,'dispose_complete',amount='10.00')
    assert row['data']['status']=='disposed' and row['data']['disposal']['recovery_amount']=='10.00'
    row=post(client,'/api/admin/records/'+row['id']+'/archive',completion(row))
    assert row['data']['status']=='archived'
    assert [e['action'] for e in row['data']['asset_history']][-4:]==['dispose_request','dispose_approve','dispose_complete','archive']


def test_inventory_batch_freezes_assets_requires_all_counts_and_differences(client):
    first,second=asset(client),asset(client)
    inv=start(client,first,second)
    first,second=latest(client,first),latest(client,second)
    act(client,first,'locate',409,location='盘点期间不得擅改位置')
    post(client,'/api/admin/records/'+first['id']+'/loan',cmd(first,employee_id=active(client)['id'],confirmed=True),409)
    finish(client,inv,status=409)
    inv=count(client,inv,first)
    inv=count(client,inv,second,location='测试实际位置 B')
    finish(client,inv,status=409)
    second=latest(client,second)
    assert second['data']['location']=='测试仓库 A'  # Observation does not overwrite facts.
    assert second['data']['inventory_issue']['status']=='open'
    second=act(client,second,'resolve',outcome='working',location='测试实际位置 B',approval_reference='差异核准01')
    inv=finish(client,inv)
    assert inv['data']['status']=='closed'
    assert inv['data']['items'][second['id']]['resolution']['status']=='resolved'
    assert not latest(client,first)['data'].get('inventory_id')
    assert inv['data']['items'][second['id']]['initial']['location']=='测试仓库 A'


def test_missing_not_returned_cancel_keeps_issue_and_loss_keeps_responsibility(client,setup):
    person=active(client);row=loan(client,asset(client),person);inv=start(client,row);row=latest(client,row)
    inv=count(client,inv,row,observed='missing',location='',employee_id=None)
    inv=finish(client,inv,'cancel');row=latest(client,row)
    assert row['data']['inventory_issue']['status']=='open'
    post(client,'/api/admin/records/'+row['id']+'/return',completion(row),409)
    row=act(client,row,'resolve',outcome='lost',approval_reference='虚构丢失核准与责任处理记录')
    service=setup[1].state.domains['people_admin']
    assert row['data']['status']=='lost' and service.outstanding(person['id'])==1
    row=act(client,row,'dispose_request');row=act(client,row,'dispose_approve',approval_reference='虚构损失处置批准')
    row=act(client,row,'dispose_complete',amount='0')
    assert service.outstanding(person['id'])==0
    assert row['data']['disposal']['before']['employee_id']==person['id']


def test_inventory_no_partial_start_and_no_duplicate_selection(client):
    first,second=asset(client),asset(client);inv=start(client,second)
    before=latest(client,first)
    post(client,BASE+'inventories',{'key':key(),'title':'测试冲突批次','asset_ids':[first['id'],second['id']],'due':'2026-09-14','confirmed':True},409)
    assert latest(client,first)==before
    post(client,BASE+'inventories',{'key':key(),'title':'测试重复批次','asset_ids':[first['id'],first['id']],'due':'2026-09-14','confirmed':True},422)
    finish(client,inv,'cancel')


def test_disposal_cancel_preserves_history_and_restores_eligibility(client):
    row=act(client,asset(client),'dispose_request')
    post(client,'/api/admin/records/'+row['id']+'/loan',cmd(row,employee_id=active(client)['id'],confirmed=True),409)
    row=act(client,row,'dispose_approve',approval_reference='虚构批准01')
    row=act(client,row,'dispose_cancel')
    row=loan(client,row,active(client))
    assert row['data']['status']=='loaned'
    assert row['data']['disposal']['status']=='cancelled'
    assert any(e['action']=='dispose_approve' for e in row['data']['asset_history'])


def test_originals_typed_isolated_and_integrity_rechecked_before_disposal(client,setup):
    row,other=asset(client),asset(client);ref=row['data']['originals'][0]
    assert client.get(BASE+row['id']+'/originals/'+ref).content==b'Fictional asset evidence'
    assert client.get(BASE+other['id']+'/originals/'+ref).status_code==404
    act(client,other,'locate',404,location='另一个位置',evidence_ids=[ref])
    assert len(client.get('/api/admin/records').json())==2
    assert len(client.get('/api/workflows/admin/subjects').json())==2
    assert client.get(BASE+ref).status_code==404
    store=setup[1].state.domains['people_admin'].admin;original=store.get(ref)
    post(client,'/api/admin/records/'+ref+'/approve',completion(original),404)
    row=act(client,row,'dispose_request');row=act(client,row,'dispose_approve',approval_reference='测试批准')
    row=upload(client,row,b'New result evidence')
    with store.connect() as db:
        data=original['data'];data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),ref))
    assert client.get(BASE+row['id']+'/originals/'+ref).status_code==409
    act(client,row,'dispose_complete',409,amount='0')


@pytest.mark.parametrize('fields',[
    {'confirmed':False},{'evidence_ids':[]},{'note':' '},{'actor':'fake'},
    {'occurred_on':'2026-09-15'},{'amount':'1'}, {'location':''},
])
def test_action_validation(client,fields):
    row=asset(client)
    act(client,row,'locate',422,**{'location':'测试另一个位置',**fields})


def test_inventory_versions_recount_and_closed_guard(client):
    row=asset(client);inv=start(client,row)
    count(client,inv,row,409)
    row=latest(client,row);count(client,inv,row,422,occurred_on='2026-09-15')
    updated=count(client,inv,row);count(client,inv,row,409)
    inv=finish(client,updated);finish(client,inv,status=409)
    count(client,inv,latest(client,row),409)


def test_asset_original_upload_auth_limits_and_retry(client,setup):
    row=available(client);token=key();updated=upload(client,row,command=token)
    assert upload(client,row,command=token)==updated
    upload(client,row,raw=b'changed',command=token,status=409)
    upload(client,updated,name='../bad.txt',status=422)
    upload(client,updated,raw=b'x'*(8*1024*1024+1),status=413)
    outsider=TestClient(setup[1],base_url='http://127.0.0.1')
    assert outsider.get(BASE+row['id']).status_code==401
    client.headers.pop('x-csrf-token');upload(client,updated,status=403)


def test_native_asset_reminders_refresh_and_close_and_new_cycle(client,setup):
    row=asset(client)
    row=act(client,row,'repair_start',vendor='测试维修商',due='2026-09-14',approval_reference='批准维修01')
    notices=post(client,'/api/reminders/admin/refresh',{})
    repair=next(n for n in notices if n['data']['title']=='核对维修结果')
    assert repair['data']['source_type']=='asset' and repair['data']['status']=='open'
    post(client,'/api/reminders/admin/'+repair['id']+'/action?source=employee',cmd(repair,action='read'),404)
    post(client,'/api/reminders/admin/'+repair['id']+'/action?source=asset',cmd(repair,action='followup',note='虚构维修已联系'))
    row=act(client,row,'repair_finish',outcome='working',amount='0')
    assert post(client,'/api/reminders/admin/refresh',{})[0]['data']['status']=='closed'
    row=act(client,row,'repair_start',vendor='测试维修商',due='2026-09-14',approval_reference='再次维修批准')
    again=post(client,'/api/reminders/admin/refresh?source=asset',{})[0]
    assert again['data']['status']=='open' and again['data']['notification_count']==2
    assert len(setup[1].state.domains['people_admin'].admin.list('asset_reminder'))==1


def test_inventory_closed_preserves_evidence_and_cold_backup_restore(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup,restore
    root=data_root(tmp_path/'asset-real','production',initialize=True);client,app=connect(root)
    app.state.domains['people_admin'].today=lambda:date(2026,9,14)
    row=post(client,'/api/admin/records',{'key':key(),'code':'ASSET001','title':'虚构验收电脑','category':'asset','due':'2026-09-15','synthetic':False})
    for action in ('approve','fulfill'):row=post(client,'/api/admin/records/'+row['id']+'/'+action,completion(row))
    row=act(client,upload(client,row),'locate',location='虚构仓库');inv=start(client,row);row=latest(client,row)
    inv=count(client,inv,row,observed='damaged');row=latest(client,row)
    row=act(client,row,'resolve',outcome='damaged',location='虚构仓库',approval_reference='虚构差异核准')
    inv=finish(client,inv)
    post(client,'/api/reminders/admin/refresh',{})
    archive=tmp_path/'asset-cold.zip';backup(root,archive);target=tmp_path/'restored';restore(archive,target)
    recovered,restarted=connect(target)
    assert restarted.state.domains['people_admin'].admin.export()==app.state.domains['people_admin'].admin.export()
    assert recovered.get(BASE+'inventories/'+inv['id']).json()==inv
    assert recovered.get(BASE+row['id']+'/originals/'+row['data']['originals'][0]).content==b'Fictional asset evidence'
    restored=latest(recovered,row);assert not restored['data'].get('inventory_id')
    row=act(recovered,restored,'dispose_request');row=act(recovered,row,'dispose_approve',approval_reference='虚构处置批准')
    assert act(recovered,row,'dispose_complete',amount='0')['data']['status']=='disposed'


def test_workflow_exit_and_return_cannot_bypass_asset_controls(client):
    from tests.test_workflow_evidence import business_spec
    from tests.test_workflows import template,case,complete
    person=active(client);row=loan(client,asset(client),person)
    row=act(client,row,'repair_start',vendor='测试维修商',due='2026-09-20',approval_reference='测试批准')
    person=post(client,'/api/people/records/'+person['id']+'/depart',cmd(person,end='2026-09-14',confirmed=True));person=tasks(client,person)
    base='/api/workflows/people'
    flow=case(client,template(client,base,business_spec('people.finish')),base,subject_id=person['id'])
    complete(client,flow,'execute',base,status=409)
    row=act(client,row,'repair_finish',outcome='working',amount='0');inv=start(client,row)
    base='/api/workflows/admin'
    flow=case(client,template(client,base,business_spec('admin.return')),base,subject_id=row['id'])
    complete(client,flow,'execute',base,status=409)
    assert latest(client,row)['data']['employee_id']==person['id']


def test_inventory_failed_close_rolls_back_all_assets_and_corrupt_evidence(client,setup):
    first,second=asset(client),asset(client);inv=start(client,first,second)
    inv=count(client,inv,latest(client,first));inv=count(client,inv,latest(client,second))
    store=setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        original=store.get(second['data']['originals'][0],db);original['data']['sha256']='f'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(original['data']),original['id']))
    before=latest(client,first)
    finish(client,inv,status=409)
    assert latest(client,first)==before and latest(client,first)['data']['inventory_id']==inv['id']


def test_transfer_rejects_departing_employee_and_dates_before_intake(client):
    old,new=active(client),active(client);row=loan(client,asset(client),old)
    post(client,'/api/people/records/'+new['id']+'/depart',cmd(new,end='2026-09-14',confirmed=True))
    act(client,row,'transfer',409,employee_id=new['id'],location='测试位置 B')
    act(client,row,'locate',422,location='测试位置 B',occurred_on='2026-09-13')


def test_count_missing_during_repair_resolution_closes_repair_reminder(client):
    row=act(client,asset(client),'repair_start',vendor='测试维修商',due='2026-09-14',approval_reference='测试批准')
    post(client,'/api/reminders/admin/refresh',{})
    inv=start(client,row);inv=count(client,inv,latest(client,row),observed='missing',location='',employee_id=None)
    row=act(client,latest(client,row),'resolve',outcome='lost',approval_reference='核准丢失与责任记录')
    finish(client,inv)
    assert row['data']['repair']['status']=='interrupted'
    notices=post(client,'/api/reminders/admin/refresh',{})
    assert all(n['data']['status']=='closed' for n in notices)


def test_difference_may_retain_offboarding_custodian_without_fabricating_return(client,setup):
    person=active(client);row=loan(client,asset(client),person)
    post(client,'/api/people/records/'+person['id']+'/depart',cmd(person,end='2026-09-14',confirmed=True))
    inv=start(client,row);inv=count(client,inv,latest(client,row),location='测试实际办公室')
    row=act(client,latest(client,row),'resolve',outcome='working',employee_id=person['id'],location='测试实际办公室',approval_reference='位置修正，原保管责任保留')
    finish(client,inv)
    assert row['data']['status']=='loaned'
    assert setup[1].state.domains['people_admin'].outstanding(person['id'])==1
