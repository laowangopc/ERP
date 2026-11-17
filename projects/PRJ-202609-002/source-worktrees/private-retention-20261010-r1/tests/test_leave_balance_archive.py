"""Actual guarded export and trusted offline verification, never ZIP code execution."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from tests.test_flows import active, cmd, key, post
from tests.test_leave_balances import BASE, approved, bind, evidence, inspect, leave, reconcile, snapshot
from tests.test_time_requests import BASE as TIME


def package(client, row):
    response = client.get(BASE+'/'+row['id']+'/archive-package')
    assert response.status_code == 200, response.text
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-archive-sha256'] == sha256(response.content).hexdigest()
    return response.content


def verify(raw, expected=None):
    from core.leave_balance_archive_verify import verify_bytes
    return verify_bytes(raw, expected or sha256(raw).hexdigest())


def rewrite(raw, change=None, extra=None, remove=()):
    with ZipFile(BytesIO(raw)) as source:
        files = {name:source.read(name) for name in source.namelist()}
    manifest = json.loads(files.pop('manifest.json'))
    payload = json.loads(files['snapshot.json'])
    if change: change(payload, manifest)
    files['snapshot.json'] = json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    if extra: files.update(extra)
    for name in remove:
        del files[name]; del manifest['files'][name]
    for name, content in files.items():
        previous = manifest['files'].get(name, {'role':'unknown'})
        manifest['files'][name] = {**previous,'size':len(content),'sha256':sha256(content).hexdigest()}
    output = BytesIO()
    with ZipFile(output, 'w', ZIP_DEFLATED) as target:
        for name, content in files.items(): target.writestr(name,content)
        target.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False).encode())
    return output.getvalue()


def source_with_original(client, person):
    source=leave(client,person,'recorded',quantity='0.75')
    response=client.post(TIME+'/'+source['id']+'/originals',content='【测试资料】虚构请假结果依据。'.encode(),
        headers={'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(source['version']),
            'x-file-name':quote('测试请假原件.txt'),'x-change-reason':quote('测试原件归属核对')})
    assert response.status_code==200,response.text
    return response.json()


def rebind_forged_inspection(payload):
    # The forged outer digest alone must not replace native original relationships.
    from core.leave_balance_archive_verify import digest, reference
    data=payload['account']['data']; check=payload['inspection']
    for fact in payload['source_facts']:
        identifier=fact['record']['id']
        fingerprint=digest({'record':fact['record'],'originals':[reference(meta) for meta in fact['originals']],'policy':fact['policy']})
        item=data['allocations'][identifier]; item['source_fingerprint']=fingerprint
        entry=next(value for value in check['sources'] if value['request_id']==identifier)
        entry['source_fingerprint']=fingerprint
        for value in entry['global_allocations']:
            if value['account_id']==payload['account']['id']: value['allocation']=deepcopy(item)
    basis={'account':{name:data[name] for name in ('code','employee_id','label','normalized_label','starts_on','ends_on','opening_days')},
        'credits':data['credits'],'credit_reviews':data['credit_reviews'],'allocations':data['allocations'],
        'exclusions':data['exclusions'],'employee':payload['employee'],'sources':check['sources'],'issues':[]}
    check['fingerprint']=digest(basis)
    if data['reconciliation']: data['reconciliation']['fingerprint']=check['fingerprint']
    if data['close_review']: data['close_review']['fingerprint']=check['fingerprint']
    check['record']=deepcopy(payload['account'])


def test_current_package_recomputes_decimals_and_preserves_store(client, setup):
    person = active(client); row = approved(client, person)
    row = bind(client,row,leave(client,person,'recorded',quantity='0.75'))
    row = reconcile(client,row)
    before = snapshot(setup)
    raw = package(client,row)
    result = verify(raw)
    assert result['result']=='PASS' and result['available_days']=='4.25'
    assert result['reconciliation_current'] and not result['closed_current']
    assert result['live_after_export_validated'] is False
    assert result['professional_approval_verified'] is False
    assert snapshot(setup)==before
    with ZipFile(BytesIO(raw)) as archive:
        assert not any(name.endswith(('.py','.exe','.ps1','.cmd')) for name in archive.namelist())
        assert all('private-people' not in name and 'identity/' not in name for name in archive.namelist())


def test_stale_account_is_not_exported_as_a_current_balance(client, setup):
    person=active(client); row=approved(client,person); source=leave(client,person)
    row=bind(client,row,source); row=reconcile(client,row)
    post(client,TIME+'/'+source['id']+'/actual',cmd(source,occurred_on='2026-09-14',actual_quantity='0.75',
        reference='测试实际不同数量',note='测试重新核对前不能宣称余额有效',confirmed=True))
    before=snapshot(setup)
    response=client.get(BASE+'/'+row['id']+'/archive-package')
    assert response.status_code==409
    assert snapshot(setup)==before


def test_current_close_and_stale_close_are_distinct(client, setup):
    person=active(client); row=approved(client,person); row=reconcile(client,row)
    row=post(client,BASE+'/'+row['id']+'/close',evidence(row,fingerprint=inspect(client,row)['fingerprint']))
    assert verify(package(client,row))['closed_current'] is True
    leave(client,person)
    before=snapshot(setup)
    assert client.get(BASE+'/'+row['id']+'/archive-package').status_code==409
    assert snapshot(setup)==before and inspect(client,row)['record']['data']['status']=='closed'


@pytest.mark.parametrize('attack',['balance','credit','employee','source-quantity','source-owner','closed-claim','original-owner'])
def test_rehashed_outer_manifest_cannot_forge_balance_or_bindings(client, attack):
    person=active(client); row=approved(client,person)
    row=bind(client,row,leave(client,person,'recorded',quantity='0.75'))
    row=reconcile(client,row); raw=package(client,row)
    def change(payload,manifest):
        if attack=='balance': payload['inspection']['balance']['available_days']='999.00'
        elif attack=='credit': payload['account']['data']['credits'][0]['days']='999.00'
        elif attack=='employee': payload['employee']['id']='11111111-1111-4111-8111-111111111111'
        elif attack=='source-quantity': payload['source_facts'][0]['record']['data']['actual_quantity']='0.01'
        elif attack=='source-owner': payload['source_facts'][0]['record']['data']['employee_id']='11111111-1111-4111-8111-111111111111'
        elif attack=='closed-claim': manifest['closed_current']=True
        else:
            name=next(name for name,meta in manifest['files'].items() if meta['role']=='leave-balance-original')
            manifest['files'][name]['owner_id']='11111111-1111-4111-8111-111111111111'
    forged=rewrite(raw,change)
    with pytest.raises(ValueError): verify(forged,sha256(raw).hexdigest())
    # Even supplying the newly recomputed outer hash cannot hide incoherent semantics.
    with pytest.raises(ValueError): verify(forged)


def test_archive_does_not_execute_injected_code_or_extract_paths(client, tmp_path):
    person=active(client); row=reconcile(client,approved(client,person)); raw=package(client,row)
    marker=tmp_path/'executed.txt'
    forged=rewrite(raw,extra={'../escaped.txt':b'wrong','verify.py':('from pathlib import Path\nPath('+repr(str(marker))+').write_text("executed")').encode()})
    with pytest.raises(ValueError): verify(forged)
    assert not marker.exists() and not (tmp_path.parent/'escaped.txt').exists()


def test_standard_library_cli_requires_an_external_anchor(client, tmp_path):
    person=active(client); row=reconcile(client,approved(client,person)); raw=package(client,row)
    path=tmp_path/'fictional.zip'; path.write_bytes(raw)
    tool=Path(__file__).resolve().parents[1]/'core/leave_balance_archive_verify.py'
    response=subprocess.run([sys.executable,'-I',str(tool),str(path),'--expected-sha256',sha256(raw).hexdigest()],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert response.returncode==0,response.stdout+response.stderr
    assert json.loads(response.stdout)['result']=='PASS'
    response=subprocess.run([sys.executable,'-I',str(tool),str(path)],capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert response.returncode!=0


def test_native_source_originals_are_included_and_cannot_be_semantically_omitted(client):
    person=active(client); row=approved(client,person); source=source_with_original(client,person)
    row=reconcile(client,bind(client,row,source)); raw=package(client,row)
    assert verify(raw)['originals']==2
    with ZipFile(BytesIO(raw)) as archive:
        removed=[name for name in archive.namelist() if name.startswith('originals/time/')]
    assert len(removed)==1
    def change(payload,_manifest):
        assert payload['source_facts'][0]['record']['data']['originals']
        payload['source_facts'][0]['originals']=[]
        rebind_forged_inspection(payload)
    forged=rewrite(raw,change,remove=removed)
    with pytest.raises(ValueError): verify(forged)


def test_source_original_corruption_blocks_export_without_store_changes(client, setup):
    person=active(client); row=approved(client,person); source=source_with_original(client,person)
    row=reconcile(client,bind(client,row,source))
    store=setup[1].state.domains['people_admin'].people
    original=store.get(source['data']['originals'][0]); value=deepcopy(original['data']); value['content_base64']='broken'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?',(json.dumps(value),original['id']))
    before=snapshot(setup)
    assert client.get(BASE+'/'+row['id']+'/archive-package').status_code==409
    assert snapshot(setup)==before


def test_cross_account_source_cap_is_independently_recomputed(client):
    person=active(client); a=approved(client,person); b=approved(client,person,label='测试额度乙')
    source=leave(client,person,'recorded',quantity='2.00')
    a=bind(client,a,source,'0.75'); b=bind(client,b,source,'1.25'); a=reconcile(client,a)
    raw=package(client,a); assert verify(raw)['available_days']=='4.25'
    def change(payload,_manifest):
        entries=payload['inspection']['sources'][0]['global_allocations']
        next(value for value in entries if value['account_id']==b['id'])['allocation']['days']='1.26'
    with pytest.raises(ValueError): verify(rewrite(raw,change))


@pytest.mark.parametrize('attack',['duplicate-member','duplicate-property'])
def test_duplicate_zip_members_and_json_properties_are_rejected(client, attack):
    person=active(client); row=reconcile(client,approved(client,person)); raw=package(client,row)
    output=BytesIO()
    with ZipFile(BytesIO(raw)) as source:
        files={name:source.read(name) for name in source.namelist()}
    if attack=='duplicate-property':
        manifest=json.loads(files['manifest.json'])
        content=files['snapshot.json']; assert content.startswith(b'{')
        files['snapshot.json']=b'{"account":null,'+content[1:]
        manifest['files']['snapshot.json'].update(size=len(files['snapshot.json']),sha256=sha256(files['snapshot.json']).hexdigest())
        files['manifest.json']=json.dumps(manifest).encode()
    with ZipFile(output,'w',ZIP_DEFLATED) as target:
        for name,content in files.items(): target.writestr(name,content)
        if attack=='duplicate-member':
            with pytest.warns(UserWarning,match='Duplicate name'): target.writestr('snapshot.json',files['snapshot.json'])
    with pytest.raises(ValueError): verify(output.getvalue())


def test_logout_blocks_material_download_without_durable_changes(client, setup):
    person=active(client); row=reconcile(client,approved(client,person)); before=snapshot(setup)
    assert client.post('/api/logout').status_code==200
    assert client.get(BASE+'/'+row['id']+'/archive-package').status_code==401
    assert snapshot(setup)==before
