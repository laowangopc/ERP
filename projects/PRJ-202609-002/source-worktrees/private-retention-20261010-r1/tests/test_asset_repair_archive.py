from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from core.archive_verify import verify
import core.archive_verify as archive_tool
from core.store import encoded
from tests.test_workflows import complete, action, post, command
from tests.test_asset_repair_sop import BASE
from tests.test_asset_repair_boundaries import late_case, finish_fields, upload_result, eight

def closed(client):
    asset,row=late_case(client)
    row=complete(client,row,'start',BASE)
    row=finish_fields(client,row);row=upload_result(client,row)
    row=complete(client,row,'finish',BASE);row=complete(client,row,'reconcile',BASE)
    return asset,action(client,row,'close',BASE)

def archive(client,row):
    response=client.get(BASE+'/cases/'+row['id']+'/archive')
    assert response.status_code==200,response.text
    return response.content

def test_archive_includes_the_trusted_self_contained_verifier(client,tmp_path):
    _,row=closed(client)
    raw=archive(client,row)
    trusted=Path(archive_tool.__file__).read_bytes()
    with ZipFile(BytesIO(raw)) as package:
        assert package.read('Verify-Archive.py')==trusted, 'Repair verification uses the pinned owned standalone implementation.'
    # Run only the pinned owned implementation, not any ZIP-provided source.
    tool=tmp_path/'Owned-Verify.py';tool.write_bytes(trusted)
    packet=tmp_path/'actual-repair.zip';packet.write_bytes(raw)
    result=subprocess.run([sys.executable,'-I','-B',str(tool),str(packet)],capture_output=True,text=True,encoding='utf-8')
    assert result.returncode==0,(result.stdout,result.stderr)
    assert json.loads(result.stdout)['result']=='PASS'

@pytest.mark.parametrize('change',['remove-result','receipt-asset','result-condition','material-cost'])
def test_rehashed_repair_archive_cannot_drop_evidence_or_claim_other_actual_facts(client,tmp_path,change):
    _,row=closed(client)
    with ZipFile(BytesIO(archive(client,row))) as package:
        files={name:package.read(name) for name in package.namelist()}
    manifest=json.loads(files['manifest.json']);envelope=json.loads(files['workflow/record.json'])
    payload=envelope['payload'];native_path='asset/'+payload['case']['data']['binding']['id']+'/record.json'
    native=json.loads(files[native_path])
    if change=='remove-result':
        ref=native['data']['repair']['workflow_result_original']['id']
        target=next(n for n in files if n.startswith('asset/'+native['id']+'/originals/'+ref+'.'))
        del files[target];del manifest['files'][target]
    elif change=='receipt-asset':
        payload['case']['data']['steps']['start']['result']['business']['before']['id']=str(uuid4())
    elif change=='result-condition':
        native['data']['condition']='damaged';files[native_path]=encoded(native).encode('utf-8')
    else:
        payload['case']['data']['materials']['cost']='999.00'
    envelope['sha256']=sha256(encoded(payload).encode('utf-8')).hexdigest()
    files['workflow/record.json']=encoded(envelope).encode('utf-8')
    for name,data in files.items():
        if name in manifest['files']:
            manifest['files'][name].update(size=len(data),sha256=sha256(data).hexdigest())
    unsigned={k:v for k,v in manifest.items() if k!='archive_id'}
    manifest['archive_id']=sha256(encoded(unsigned).encode('utf-8')).hexdigest()
    files['manifest.json']=encoded(manifest).encode('utf-8')
    target=tmp_path/'rehashed.zip'
    with ZipFile(target,'w',ZIP_DEFLATED) as package:
        for name,data in files.items():package.writestr(name,data)
    with pytest.raises(ValueError):verify(target)

def test_finish_exact_retry_retains_result_and_native_transition_once(client,setup):
    asset,row=late_case(client);row=complete(client,row,'start',BASE)
    row=finish_fields(client,row);row=upload_result(client,row)
    body=command(row,action='complete_step',step='finish',confirmed=True,
        note='本人核对实际维修结果及金额',evidence=[{'description':'独立测试维修工单已核对'}])
    saved=post(client,BASE+'/cases/'+row['id']+'/action',body);before=eight(setup)
    assert post(client,BASE+'/cases/'+row['id']+'/action',body)==saved
    assert eight(setup)==before
    native=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert len(native['data']['originals'])==2
    assert len([h for h in native['data']['asset_history'] if h['action']=='repair_finish'])==1
    post(client,BASE+'/cases/'+row['id']+'/action',{**body,'note':'改变已经确认的结果意见'},409)
    assert eight(setup)==before

def test_corrupted_workflow_result_refuses_finish_without_any_native_copy(client,setup):
    _,row=late_case(client);row=complete(client,row,'start',BASE)
    row=finish_fields(client,row);row=upload_result(client,row)
    engine=setup[1].state.workflows['admin'];item=engine.store.get(row['data']['materials']['result_original'])
    data=deepcopy(item['data']);data['content_base64']='bm90LXRoZS1vcmlnaW5hbA=='
    with engine.store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),item['id']))
    before=eight(setup)
    complete(client,row,'finish',BASE,status=409)
    assert eight(setup)==before

def test_repair_keeps_actual_custodian_and_outstanding_asset_until_return(client,setup):
    from tests.test_flows import active
    from tests.test_assets import loan
    from tests.test_asset_confirmation import original
    from tests.test_workflows import case
    from tests.test_asset_repair_sop import repair_template
    from tests.test_flows import available
    person=active(client)
    asset=loan(client,original(client,available(client),raw=b'Fictional loaned asset repair approval'),person)
    fields={'vendor':'虚构维修方','started':'2026-09-14','due':'2026-09-20','approval':'TEST-KEEP-CUSTODIAN',
        'approval_original':asset['data']['originals'][0]}
    row=case(client,repair_template(client),BASE,subject_id=asset['id'],materials=fields)
    row=complete(client,row,'start',BASE)
    service=setup[1].state.domains['people_admin']
    native=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert native['data']['employee_id']==person['id'] and native['data']['status']=='repair'
    assert service.outstanding(person['id'])==1
    row=finish_fields(client,row);row=upload_result(client,row)
    row=complete(client,row,'finish',BASE)
    native=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    assert native['data']['employee_id']==person['id'] and native['data']['status']=='loaned'
    assert service.outstanding(person['id'])==1
    row=complete(client,row,'reconcile',BASE);row=action(client,row,'close',BASE)
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==200

def test_repair_cancellation_keeps_actual_open_repair_and_native_history(client):
    asset,row=late_case(client);row=complete(client,row,'start',BASE)
    before=client.get('/api/admin/assets/'+asset['id']).json()['asset']
    row=action(client,row,'cancel',BASE)
    assert row['data']['status']=='cancelled'
    assert client.get('/api/admin/assets/'+asset['id']).json()['asset']==before
    assert before['data']['status']=='repair' and before['data']['repair']['status']=='open'
    assert client.get(BASE+'/cases/'+row['id']+'/archive').status_code==409

@pytest.mark.parametrize('domain',['people','finance','legal'])
def test_repair_executor_is_not_a_cross_domain_template(client,domain):
    from core.asset_repair_workflow import linked_definition
    post(client,'/api/workflows/'+domain+'/templates',{'key':str(uuid4()),
        'definition':linked_definition().model_dump(mode='json')},422)
