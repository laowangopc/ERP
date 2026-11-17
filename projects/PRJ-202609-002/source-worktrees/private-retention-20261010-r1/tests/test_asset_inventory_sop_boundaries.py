"""Rejected native/SOP substitutions, source changes, archive tampering and queued authority."""
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from core import archive_verify, asset_inventory_workflow_verify
from core.store import encoded
from tests.test_assets import asset,start,count,latest,finish,act,BASE as ASSETS
from tests.test_flows import key,cmd,post
from tests.test_asset_inventory_archive import completed_inventory
from tests.test_asset_inventory_sop import BASE,definition,template,case,refresh,observe,close,snapshots,completed_case


def packet(client,row):
    response=client.get(BASE+'/cases/'+row['id']+'/archive')
    assert response.status_code==200,(response.status_code,response.headers.get('content-type'))
    return response.content


@pytest.fixture
def complete_packet(client):
    batch,_,_=completed_inventory(client)
    row=completed_case(client,batch)
    return row,batch,packet(client,row)


@pytest.mark.parametrize('change',['omit','optional','order','record-action','material','code'])
def test_inventory_template_cannot_drop_native_guards(client,setup,change):
    spec=deepcopy(definition(client))
    if change=='omit':spec['steps']=spec['steps'][:-1]
    elif change=='optional':spec['steps'][2]['optional']=True
    elif change=='order':spec['steps'][2]['depends_on']=[]
    elif change=='record-action':spec['steps'][1]['action']='record'
    elif change=='material':spec['materials']=[{'key':'proof','label':'手填办理事实','kind':'text'}]
    elif change=='code':spec['code']='TEST-INVENTORY-GENERIC'
    before=snapshots(setup[1])
    response=client.post(BASE+'/templates',json={'key':key(),'definition':spec})
    assert response.status_code in {400,422}
    assert snapshots(setup[1])==before


@pytest.mark.parametrize('domain',['people','finance','legal'])
def test_native_inventory_actions_cannot_be_published_in_another_domain(client,setup,domain):
    spec=definition(client);before=snapshots(setup[1])
    response=client.post('/api/workflows/'+domain+'/templates',json={'key':key(),'definition':spec})
    assert response.status_code in {400,422}
    assert snapshots(setup[1])==before


def test_single_asset_cannot_replace_inventory_batch(client,setup):
    item=asset(client);chosen=template(client);before=snapshots(setup[1])
    post(client,BASE+'/cases',{'key':key(),'template_id':chosen['id'],'title':'错误对象盘点核对',
        'subject_id':item['id'],'materials':{},'synthetic':True},409)
    assert snapshots(setup[1])==before


def test_recount_invalidates_physical_step_and_old_source_confirmation(client,setup):
    item=asset(client);batch=start(client,item);batch=count(client,batch,latest(client,item))
    row=case(client,batch);row=observe(client,row,'scope');row=observe(client,row,'counts')
    old_fingerprint=row['business_check']['fingerprint']
    batch=count(client,batch,latest(client,item));row=refresh(client,row)
    assert 'scope' not in row['business_check']['stale_steps']
    assert 'counts' in row['business_check']['stale_steps']
    before=snapshots(setup[1]);observe(client,row,'differences',409)
    post(client,BASE+'/cases/'+row['id']+'/action',cmd(row,action='complete_step',step='differences',
        confirmed=True,note='错误使用上次来源确认',evidence=[{'description':'虚构旧确认'}],source_fingerprint=old_fingerprint),409)
    assert snapshots(setup[1])==before
    row=post(client,BASE+'/cases/'+row['id']+'/action',cmd(row,action='reopen_step',step='counts',
        confirmed=True,note='本次重盘后重新核对，旧记录保留'))
    row=observe(client,row,'counts');row=observe(client,row,'differences')
    finish(client,batch);row=refresh(client,row);row=observe(client,row,'closure')
    assert close(client,row)['business_check']['closed_current']


def test_later_asset_movement_does_not_replace_completed_inventory_history(client,setup):
    batch,first,_=completed_inventory(client);row=completed_case(client,batch)
    before_packet=packet(client,row)
    act(client,latest(client,first),'locate',location='测试下一轮位置，不属于旧盘点')
    row=refresh(client,row);assert row['business_check']['closed_current']
    after_packet=packet(client,row)
    with ZipFile(BytesIO(before_packet)) as before,ZipFile(BytesIO(after_packet)) as after:
        with ZipFile(BytesIO(before.read('inventory/native.zip'))) as first_zip,ZipFile(BytesIO(after.read('inventory/native.zip'))) as second_zip:
            assert first_zip.read('inventory/record.json')==second_zip.read('inventory/record.json')


def test_corrupt_owned_original_makes_closed_sop_stale_without_archive_writes(client,setup):
    batch,first,_=completed_inventory(client);row=completed_case(client,batch)
    store=setup[1].state.domains['people_admin'].admin
    identifier=batch['data']['items'][first['id']]['counts'][0]['evidence_ids'][0]
    with store.connect() as db:
        original=store.get(identifier,db);data=deepcopy(original['data']);data['content_base64']='WA=='
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),identifier))
    before=snapshots(setup[1]);view=refresh(client,row)
    assert not view['business_check']['closed_current']
    assert 'counts' in view['business_check']['stale_steps']
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409
    assert snapshots(setup[1])==before


def changed_packet(raw,change):
    from hashlib import sha256
    with ZipFile(BytesIO(raw)) as archive:files={name:archive.read(name) for name in archive.namelist()}
    manifest=json.loads(files['manifest.json']);envelope=json.loads(files['workflow/record.json'])
    row=envelope['payload']['case'];data=row['data']
    if change=='current-custody':manifest['current_asset_validated']=True
    elif change=='professional':manifest['professional_approval_verified']=True
    elif change=='source-authenticity':manifest['source_authenticity_verified']=True
    elif change=='native-version':manifest['native_inventory']['version']+=1
    elif change=='source-graph':manifest['sources']=[]
    elif change=='native-role':manifest['files']['inventory/native.zip']['role']='instructions'
    elif change=='wrong-action':data['steps']['counts']['result']['business']['action']='record'
    elif change=='skip-differences':data['steps']['differences']['status']='skipped'
    elif change=='optional-stage':data['definition']['steps'][2]['optional']=True
    elif change=='wrong-binding':data['binding']['id']=key();manifest['business']['id']=data['binding']['id'];manifest['business']['workflow_binding']=data['binding']
    elif change=='changed-snapshot':data['steps']['counts']['result']['business']['snapshot']['counts']={}
    elif change=='missing-native':files.pop('inventory/native.zip');manifest['files'].pop('inventory/native.zip')
    envelope['sha256']=sha256(encoded(envelope['payload']).encode('utf-8')).hexdigest()
    files['workflow/record.json']=encoded(envelope).encode('utf-8')
    for name,content in files.items():
        if name!='manifest.json':manifest['files'][name].update(size=len(content),sha256=sha256(content).hexdigest())
    files['manifest.json']=encoded(manifest).encode('utf-8')
    stream=BytesIO()
    with ZipFile(stream,'w',ZIP_DEFLATED) as archive:
        for name,content in files.items():archive.writestr(name,content)
    return stream.getvalue()


@pytest.mark.parametrize('change',['current-custody','professional','source-authenticity','native-version','source-graph',
    'native-role','wrong-action','skip-differences','optional-stage','wrong-binding','changed-snapshot','missing-native'])
def test_rehashed_sop_archive_cannot_change_native_guard_or_claims(complete_packet,tmp_path,change):
    _,_,raw=complete_packet;path=tmp_path/'changed.zip';path.write_bytes(changed_packet(raw,change))
    with pytest.raises((ValueError,KeyError,TypeError)):
        archive_verify.verify(path)


def test_trusted_standalone_stdlib_sop_verifier_runs_without_zip_code(complete_packet,tmp_path):
    row,batch,raw=complete_packet
    sink=Path(os.environ.get('INVENTORY_PACKET_EVIDENCE',str(tmp_path)));sink.mkdir(parents=True,exist_ok=True)
    packet_path=sink/'inventory-sop-closed.zip';packet_path.write_bytes(raw)
    helper=Path(asset_inventory_workflow_verify.__file__).read_bytes()
    verifier=Path(archive_verify.__file__).read_bytes()
    trusted=tmp_path/'trusted_inventory_sop_verify.py';trusted.write_bytes(helper+b'\n'+verifier)
    child=subprocess.run([sys.executable,'-I','-S','-B',str(trusted),str(packet_path)],capture_output=True,timeout=30)
    report={'actual_exit':child.returncode,'stdout':child.stdout.decode('utf-8'),'stderr':child.stderr.decode('utf-8'),
        'workflow_id':row['id'],'inventory_id':batch['id'],'trusted_source_paths':[asset_inventory_workflow_verify.__file__,archive_verify.__file__],
        'never_execute_zip_code':True}
    (sink/'trusted-inventory-sop-stdlib.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    assert child.returncode==0,report
    assert json.loads(report['stdout'])['result']=='PASS'


def test_queued_inventory_sop_archive_revalidates_logout_before_release(client,setup,monkeypatch):
    from core import workflow_archive
    batch,_,_=completed_inventory(client);row=completed_case(client,batch)
    service=setup[1].state.domains['people_admin'];entered=threading.Event();result={}
    auth=setup[1].state.auth;original=auth.session
    def observed(request):
        identity=original(request)
        if request.url.path==BASE+'/cases/'+row['id']+'/archive':entered.set()
        return identity
    monkeypatch.setattr(auth,'session',observed)
    def worker():
        try:result['response']=client.get(BASE+'/cases/'+row['id']+'/archive')
        except BaseException as exc:result['exception']=exc
    thread=threading.Thread(target=worker)
    with service.lock:
        thread.start();assert entered.wait(5),'Request never reached authenticated archive entry'
        assert client.post('/api/logout').status_code==200
    thread.join(10);assert not thread.is_alive(),'Archive worker did not finish'
    assert 'exception' not in result,result.get('exception')
    response=result['response']
    assert response.status_code==401,('Archive released after logout',response.status_code,response.headers.get('content-type'))
    assert response.headers.get('content-type','').startswith('application/json')
