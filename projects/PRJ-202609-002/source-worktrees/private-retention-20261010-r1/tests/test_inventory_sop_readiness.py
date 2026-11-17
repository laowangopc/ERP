"""A readable native batch is not the same state as a completed workflow."""
from copy import deepcopy

from core.store import encoded
from tests.test_asset_inventory_archive import completed_inventory
from tests.test_asset_inventory_sop import BASE,STEPS,case,observe,close,refresh,snapshots


def check(client,row):
    response=client.get(BASE+'/cases/'+row['id']+'/closeout')
    assert response.status_code==200
    return response.json()


def test_current_batch_is_readable_before_observations_but_archive_stays_closed(client,setup):
    batch,_,_=completed_inventory(client);row=case(client,batch)
    before=snapshots(setup[1]);state=check(client,row)
    assert row['data']['status']=='active' and row['business_check'].get('current') is True
    assert row['business_check']['closed_current'] is False
    assert '关联业务台账当前不可核对' not in state['blockers']
    assert '流程尚未结案' in state['blockers'] and '仍有步骤待办理' in state['blockers']
    assert state['archive_ready'] is False
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409
    assert snapshots(setup[1])==before


def test_four_current_observations_do_not_require_fake_closed_readiness(client,setup):
    batch,_,_=completed_inventory(client);row=case(client,batch)
    for step in STEPS:row=observe(client,row,step)
    before=snapshots(setup[1]);state=check(client,row)
    assert row['data']['status']=='active' and row['business_check'].get('current') is True
    assert row['business_check']['closed_current'] is False
    assert state['blockers']==['流程尚未结案'] and state['archive_ready'] is False
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409
    assert snapshots(setup[1])==before
    row=close(client,row)
    assert row['business_check']['current'] is True and row['business_check']['closed_current'] is True
    assert check(client,row)['archive_ready'] is True
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==200


def test_unreadable_original_is_not_marked_current_by_the_readiness_fix(client,setup):
    batch,first,_=completed_inventory(client);row=case(client,batch)
    for step in STEPS:row=observe(client,row,step)
    store=setup[1].state.domains['people_admin'].admin
    identifier=batch['data']['items'][first['id']]['counts'][0]['evidence_ids'][0]
    with store.connect() as db:
        original=store.get(identifier,db);data=deepcopy(original['data']);data['content_base64']='WA=='
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),identifier))
    before=snapshots(setup[1]);row=refresh(client,row);state=check(client,row)
    assert row['business_check'].get('current') is False
    assert row['business_check']['closed_current'] is False and row['business_check']['stale_steps']
    assert '关联业务台账当前不可核对' in state['blockers'] and not state['archive_ready']
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409
    assert snapshots(setup[1])==before
