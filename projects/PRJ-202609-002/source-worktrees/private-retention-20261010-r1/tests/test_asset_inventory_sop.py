"""Native physical counts, retained human decisions and completed SOP must agree."""
from io import BytesIO
import json
from zipfile import ZipFile

from tests.test_flows import key, cmd, post
from tests.test_assets import asset, start, count, latest, finish, act, BASE as ASSETS
from tests.test_asset_inventory_archive import completed_inventory
from tests.test_asset_inventory_history import repeated_differences
from tests.conftest import business_stores

BASE = '/api/workflows/admin'
CODE = 'B-11-INVENTORY'
STEPS = ('scope', 'counts', 'differences', 'closure')


def definition(client):
    response=client.get(BASE+'/linked-templates')
    assert response.status_code==200
    matches=[row for row in response.json() if row['definition']['code']==CODE]
    assert len(matches)==1, 'Native inventory SOP is missing or duplicated'
    assert matches[0]['subject_kind']=='asset_inventory'
    return matches[0]['definition']


def template(client):
    row=post(client,BASE+'/templates',{'key':key(),'definition':definition(client)})
    return post(client,BASE+'/templates/'+row['id']+'/action',cmd(row,
        action='publish',confirmed=True,note='已核对虚构盘点阶段、材料和办理边界'))


def case(client,batch):
    chosen=template(client)
    return post(client,BASE+'/cases',{'key':key(),'template_id':chosen['id'],
        'title':'测试资产盘点全过程核对','subject_id':batch['id'],'materials':{},'synthetic':True})


def refresh(client,row):
    response=client.get(BASE+'/cases/'+row['id']);assert response.status_code==200,response.text
    return response.json()


def observe(client,row,step,status=200):
    return post(client,BASE+'/cases/'+row['id']+'/action',cmd(row,action='complete_step',step=step,
        confirmed=True,note='本人已对照虚构盘点原件与本次结果',
        evidence=[{'description':'已逐项核对虚构实物记录、原件和处理出处'}],
        source_fingerprint=row['business_check']['fingerprint']),status)


def close(client,row,status=200):
    return post(client,BASE+'/cases/'+row['id']+'/action',cmd(row,action='close',confirmed=True,
        note='核对虚构批次结束结果与全部步骤',source_fingerprint=row['business_check']['fingerprint']),status)


def snapshots(app):
    return {name:store.export() for name,store in business_stores(app).items()}


def completed_case(client,batch):
    row=case(client,batch)
    for step in STEPS:row=observe(client,row,step)
    return close(client,row)


def test_inventory_template_and_subject_picker_use_native_batches(client):
    row=asset(client);batch=start(client,row)
    spec=definition(client)
    assert [step['key'] for step in spec['steps']]==list(STEPS)
    assert spec['materials']==[] and all(not step['optional'] for step in spec['steps'])
    subjects=client.get(BASE+'/subjects').json()
    target=next(item for item in subjects if item['id']==batch['id'])
    assert target['kind']=='asset_inventory' and target['status']=='open'
    assert target['evidence_backed'] is True


def test_completed_inventory_sop_observes_without_rewriting_native_facts(client,setup):
    batch,_,_=completed_inventory(client)
    native=setup[1].state.domains['people_admin'].admin
    before=native.export()
    row=completed_case(client,batch)
    assert row['data']['status']=='completed' and row['business_check']['closed_current']
    assert not row['business_check']['stale_steps']
    assert row['data']['binding']['kind']=='asset_inventory'
    for step in STEPS:
        proof=row['data']['steps'][step]['result']['business']
        assert proof['id']==batch['id'] and proof['observational'] is True
        assert proof['action']=='admin.asset_inventory_'+step
    assert native.export()==before
    response=client.get(BASE+'/cases/'+row['id']+'/archive')
    assert response.status_code==200,response.text
    with ZipFile(BytesIO(response.content)) as packet:
        manifest=json.loads(packet.read('manifest.json'))
        assert manifest['historical_only'] is True and manifest['current_asset_validated'] is False
        assert manifest['native_inventory']['id']==batch['id']
        assert manifest['native_inventory']['version']==batch['version']
        nested=packet.read('inventory/native.zip')
    with ZipFile(BytesIO(nested)) as native_packet:
        record=json.loads(native_packet.read('inventory/record.json'))
        assert record['inventory']==batch
    assert native.export()==before


def test_open_inventory_cannot_be_manually_ticked_closed(client,setup):
    item=asset(client);batch=start(client,item);row=case(client,batch)
    row=observe(client,row,'scope')
    before=snapshots(setup[1]);observe(client,row,'counts',409);assert snapshots(setup[1])==before
    batch=count(client,batch,latest(client,item))
    row=refresh(client,row);assert 'counts' in row['ready_steps']
    row=observe(client,row,'counts');row=observe(client,row,'differences')
    before=snapshots(setup[1]);observe(client,row,'closure',409);close(client,row,409)
    assert snapshots(setup[1])==before
    batch=finish(client,batch);row=refresh(client,row)
    assert not row['business_check']['stale_steps'] and 'closure' in row['ready_steps']
    row=observe(client,row,'closure');row=close(client,row)
    assert row['data']['status']=='completed'


def test_unresolved_difference_needs_real_owned_decision_and_original(client,setup):
    item=asset(client);batch=start(client,item)
    batch=count(client,batch,latest(client,item),location='测试新位置 B')
    row=case(client,batch);row=observe(client,row,'scope');row=observe(client,row,'counts')
    before=snapshots(setup[1]);observe(client,row,'differences',409);assert snapshots(setup[1])==before
    act(client,latest(client,item),'resolve',outcome='working',location='测试新位置 B',
        approval_reference='TEST-REAL-INVENTORY-DECISION')
    row=refresh(client,row);row=observe(client,row,'differences')
    batch=finish(client,batch);row=refresh(client,row)
    assert not row['business_check']['stale_steps']
    row=observe(client,row,'closure');assert close(client,row)['business_check']['closed_current']


def test_cancelled_batch_invalidates_earlier_sop_and_refuses_closure(client,setup):
    item=asset(client);batch=start(client,item);row=case(client,batch);row=observe(client,row,'scope')
    finish(client,batch,action='cancel');row=refresh(client,row)
    assert 'scope' in row['business_check']['stale_steps'] and not row['business_check']['closed_current']
    before=snapshots(setup[1]);observe(client,row,'counts',409);close(client,row,409)
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409
    assert snapshots(setup[1])==before


def test_every_difference_decision_survives_sop_archive(client):
    batch,item,first,second=repeated_differences(client)
    row=completed_case(client,batch)
    response=client.get(BASE+'/cases/'+row['id']+'/archive');assert response.status_code==200,response.text
    with ZipFile(BytesIO(response.content)) as archive:
        nested=archive.read('inventory/native.zip')
    with ZipFile(BytesIO(nested)) as archive:
        record=json.loads(archive.read('inventory/record.json'))
    counts=record['inventory']['data']['items'][item['id']]['counts']
    assert counts[0]['resolution']==first['data']['inventory_issue']
    assert counts[1]['resolution']==second['data']['inventory_issue']
    assert counts[0]['resolution']['id']!=counts[1]['resolution']['id']


def test_original_native_inventory_archive_control_is_retained(client):
    batch,_,_=completed_inventory(client)
    assert client.get(ASSETS+'inventories/'+batch['id']+'/archive').status_code==200
