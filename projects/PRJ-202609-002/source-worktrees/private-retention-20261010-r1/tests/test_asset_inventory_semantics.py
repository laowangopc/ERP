"""Native archive boundaries, rehashed attacks, trusted stdlib and queued identity loss."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from core.asset_inventory_verify import verify
from core.store import encoded
from tests.test_asset_inventory_archive import completed_inventory
from tests.test_asset_inventory_history import repeated_differences
from tests.test_assets import BASE, latest, act
from tests.test_expense_source_contract import unchanged


def download(client, batch):
    response=client.get(BASE+'inventories/'+batch['id']+'/archive')
    assert response.status_code==200,response.text
    assert response.headers['cache-control']=='no-store'
    assert response.headers['x-content-type-options']=='nosniff'
    return response.content


def rehashed(raw,change):
    with ZipFile(BytesIO(raw)) as package:
        files={name:package.read(name) for name in package.namelist()}
    manifest=json.loads(files.pop('manifest.json'))
    record=json.loads(files['inventory/record.json'])
    owner=next(iter(record['inventory']['data']['items']))
    item=record['inventory']['data']['items'][owner]
    original=record['originals'][0]
    if change=='open':record['inventory']['data']['status']='open'
    elif change=='final':item['final']['location']='伪造结束位置'
    elif change=='marker':item['counts'][0]['mismatch']=False
    elif change=='count-empty':item['counts']=[]
    elif change=='version':record['inventory']['version']+=1
    elif change=='current-claim':manifest['current_asset_validated']=True
    elif change=='professional-claim':manifest['professional_approval_verified']=True
    elif change=='authenticity-claim':manifest['source_authenticity_verified']=True
    elif change=='scope':manifest['scope']='entire-company-database'
    elif change=='asset-count-bool':manifest['asset_count']=True
    elif change=='foreign-owner':original['owner_id']=str(uuid4())
    elif change=='missing-original':record['originals'].pop(0)
    elif change=='extra-member':files['unrelated-secret.txt']=b'synthetic unrelated data'
    elif change=='missing-member':files.pop(original['path'])
    elif change=='wrong-role':manifest['files'][original['path']]['role']='employee-original'
    elif change=='source-graph':manifest['sources'][0]['id']=str(uuid4())
    elif change=='first-resolution-missing':item['counts'][0].pop('resolution')
    elif change=='first-resolution-rebound':item['counts'][0]['resolution']=deepcopy(item['resolution'])
    elif change=='wrong-decision-facts':item['counts'][0]['resolution']['resolved_facts']['location']='伪造核准位置'
    else:raise AssertionError(change)
    files['inventory/record.json']=json.dumps(record,ensure_ascii=False,sort_keys=True).encode('utf-8')
    for name,content in files.items():
        if name in manifest['files']:
            manifest['files'][name].update(size=len(content),sha256=sha256(content).hexdigest())
    output=BytesIO()
    with ZipFile(output,'w',ZIP_DEFLATED) as package:
        for name,content in files.items():package.writestr(name,content)
        package.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,sort_keys=True).encode('utf-8'))
    return output.getvalue()


@pytest.fixture
def resolved_packet(client):
    batch,_,_,_=repeated_differences(client)
    return download(client,batch)


@pytest.mark.parametrize('change',['open','final','marker','count-empty','version','current-claim',
    'professional-claim','authenticity-claim','scope','asset-count-bool','foreign-owner','missing-original',
    'extra-member','missing-member','wrong-role','source-graph','first-resolution-missing',
    'first-resolution-rebound','wrong-decision-facts'])
def test_rehashed_inventory_packets_cannot_change_scope_or_retained_relationships(resolved_packet,change):
    with pytest.raises((ValueError,KeyError,TypeError)):
        verify(BytesIO(rehashed(resolved_packet,change)))


def test_original_and_every_historical_decision_are_saved_and_trusted_stdlib_verifies(client,tmp_path):
    batch,row,first,second=repeated_differences(client)
    raw=download(client,batch)
    assert verify(BytesIO(raw))['result']=='PASS'
    sink=Path(os.environ.get('INVENTORY_PACKET_EVIDENCE',str(tmp_path)))
    sink.mkdir(parents=True,exist_ok=True)
    packet=sink/'native-repeated-differences.zip';packet.write_bytes(raw)
    with ZipFile(BytesIO(raw)) as archive:
        saved=json.loads(archive.read('inventory/record.json'))
        counts=saved['inventory']['data']['items'][row['id']]['counts']
        assert counts[0]['resolution']==first['data']['inventory_issue']
        assert counts[1]['resolution']==second['data']['inventory_issue']
        assert archive.read(saved['originals'][0]['path'])==b'Fictional asset evidence'
    import core.asset_inventory_verify as trusted
    result=subprocess.run([sys.executable,'-I','-S','-B',str(Path(trusted.__file__)),str(packet)],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    (sink/'trusted-stdlib.json').write_text(json.dumps({'command_source':trusted.__file__,'actual_exit':result.returncode,
        'stdout':result.stdout,'stderr':result.stderr},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    assert result.returncode==0,result.stdout+result.stderr
    assert json.loads(result.stdout)['result']=='PASS'


def test_later_asset_location_cannot_replace_closed_inventory_facts(client,setup):
    batch,first,second=completed_inventory(client)
    raw=download(client,batch)
    later=act(client,latest(client,first),'locate',location='后续测试位置，非原盘点结果')
    assert later['data']['location']!='测试仓库 A'
    before=unchanged(setup[2])
    exported=download(client,batch)
    assert unchanged(setup[2])==before
    with ZipFile(BytesIO(raw)) as old,ZipFile(BytesIO(exported)) as new:
        assert old.read('inventory/record.json')==new.read('inventory/record.json')
    assert verify(BytesIO(exported))['result']=='PASS'


def test_archive_does_not_export_unused_asset_originals(client):
    from tests.test_assets import upload
    batch,first,second=completed_inventory(client)
    extra=upload(client,latest(client,first),raw=b'synthetic unreferenced supporting file',name='未用于本批盘点.txt')
    with ZipFile(BytesIO(download(client,batch))) as archive:
        record=json.loads(archive.read('inventory/record.json'))
        assert extra['data']['originals'][-1] not in {row['id'] for row in record['originals']}
        assert len(record['originals'])==2


def test_legacy_unretained_earlier_decision_is_not_fabricated_from_current_asset(client,setup):
    batch,row,_,_=repeated_differences(client)
    data=deepcopy(batch['data']);data['items'][row['id']]['counts'][0].pop('resolution')
    store=setup[1].state.domains['people_admin'].admin
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),batch['id']))
    before=unchanged(setup[2])
    response=client.get(BASE+'inventories/'+batch['id']+'/archive')
    assert response.status_code==409,response.text
    assert unchanged(setup[2])==before


def test_missing_or_corrupted_owned_original_is_not_silently_omitted(client,setup):
    batch,first,_=completed_inventory(client)
    store=setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        original=store.get(first['data']['originals'][0],db)
        data=deepcopy(original['data']);data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),original['id']))
    before=unchanged(setup[2]);response=client.get(BASE+'inventories/'+batch['id']+'/archive')
    assert response.status_code==409,response.text
    assert unchanged(setup[2])==before


def test_logout_while_archive_waits_for_domain_lock_does_not_release_private_packet(client,setup,monkeypatch):
    batch,_,_=completed_inventory(client)
    app=setup[1];service=app.state.domains['people_admin'];auth=app.state.auth
    seen=Event();original_read=auth.read
    def observed(request):
        identity=original_read(request)
        if request.url.path.endswith('/archive'):seen.set()
        return identity
    monkeypatch.setattr(auth,'read',observed)
    result=[];error=[]
    def get_packet():
        try:result.append(client.get(BASE+'inventories/'+batch['id']+'/archive'))
        except BaseException as caught:error.append(caught)
    before=unchanged(setup[2]);worker=Thread(target=get_packet,daemon=True)
    service.lock.acquire()
    try:
        worker.start();assert seen.wait(3),'Request did not reach authorized read gate'
        assert client.post('/api/logout').status_code==200
    finally:
        service.lock.release();worker.join(5)
    assert not worker.is_alive() and not error
    assert len(result)==1 and result[0].status_code==401
    assert result[0].headers.get('content-type','').startswith('application/json')
    assert unchanged(setup[2])==before
