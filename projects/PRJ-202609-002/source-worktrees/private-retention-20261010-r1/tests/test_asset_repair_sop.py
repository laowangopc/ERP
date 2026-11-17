"""Native repair is a real version-bound transaction, not checklist prose."""
from copy import deepcopy
from uuid import uuid4

from tests.test_flows import available
from tests.test_asset_confirmation import original
from tests.test_workflows import post, template, case, complete, action, command

BASE='/api/workflows/admin'
CODE='B-11-REPAIR'

def repair_template(client):
    rows=client.get(BASE+'/linked-templates')
    assert rows.status_code==200,rows.text
    choices=[row['definition'] for row in rows.json() if row['definition']['code']==CODE]
    assert len(choices)==1,'Native B-11 repair SOP is missing; generic checklist is not repair execution.'
    return template(client,BASE,choices[0])

def fixture_repair(client):
    asset=original(client,available(client),raw=b'Fictional approved repair basis')
    asset=original(client,asset,raw=b'Fictional independent completed repair work order')
    fields={'vendor':'测试维修服务方','started':'2026-09-14','due':'2026-09-20',
        'approval':'TEST-REPAIR-APPROVAL','approval_original':asset['data']['originals'][0],
        'finished':'2026-09-14','cost':'20.00','outcome':'正常可用',
        'result_original':asset['data']['originals'][1]}
    result_reference=fields.pop('result_original')
    row=case(client,repair_template(client),BASE,subject_id=asset['id'],materials=fields)
    from urllib.parse import quote
    response=client.post(BASE+'/cases/'+row['id']+'/attachments/result_original',
        content=b'Fictional independent completed repair work order',headers={
            'content-type':'application/octet-stream','x-command-key':str(uuid4()),
            'x-record-version':str(row['version']),'x-file-name':quote('测试物品依据.txt'),
            'x-change-reason':quote('上传虚构维修实际结果')})
    assert response.status_code==200,response.text
    row=response.json()
    return asset,row

def test_native_repair_starter_exposes_actual_actions(client):
    item=repair_template(client)
    assert [step['action'] for step in item['data']['definition']['steps']]==[
        'admin.asset_repair_start','admin.asset_repair_finish','admin.asset_repair_review']

def test_repair_sop_really_updates_native_asset_and_can_archive_direct_originals(client,tmp_path):
    asset,row=fixture_repair(client)
    row=complete(client,row,'start',BASE)
    current=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert current['data']['status']=='repair'
    assert current['data']['repair']['status']=='open'
    row=complete(client,row,'finish',BASE)
    current=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert current['data']['status']=='available'
    assert current['data']['repair']['status']=='closed'
    assert current['data']['repair']['cost']=='20.00'
    row=complete(client,row,'reconcile',BASE)
    row=action(client,row,'close',BASE)
    package=client.get(BASE+'/cases/'+row['id']+'/archive')
    assert package.status_code==200,package.text
    from io import BytesIO
    from zipfile import ZipFile
    with ZipFile(BytesIO(package.content)) as zipped:
        assert 'asset/'+asset['id']+'/record.json' in zipped.namelist()
        assert all(any(original in name for name in zipped.namelist()) for original in asset['data']['originals'])
    saved=tmp_path/'repair-sop.zip'; saved.write_bytes(package.content)
    from core.archive_verify import verify
    assert verify(saved)['result']=='PASS'

def test_repair_step_failure_is_atomic_for_asset_and_workflow(client,setup,monkeypatch):
    asset,row=fixture_repair(client)
    engine=setup[1].state.workflows['admin']
    store=setup[1].state.domains['people_admin'].admin
    before=store.export()
    event=engine.store.event
    def fail(db,identifier,name,version):
        if name=='case.complete_step':raise ValueError('Synthetic coordinator write failure')
        return event(db,identifier,name,version)
    monkeypatch.setattr(engine.store,'event',fail)
    complete(client,row,'start',BASE,status=422)
    assert store.export()==before
    assert engine.store.get(row['id'])['version']==row['version']
