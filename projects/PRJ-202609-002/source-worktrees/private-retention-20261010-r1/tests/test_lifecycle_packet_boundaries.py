"""Rehashed metadata must still agree with the bounded native human observations."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile
import pytest
from core.store import encoded
from core.people_lifecycle_archive_verify import verify
from tests.test_people_lifecycle_sop import native,start,do,KINDS,STEPS,BASE


def packet(client,kind='probation'):
    employee,selected=native(client,kind);flow=start(client,kind,selected)
    for step in STEPS:flow=do(client,flow,step=step)
    flow=do(client,flow,op='close')
    response=client.get(BASE+'/cases/'+flow['id']+'/archive');assert response.status_code==200,response.text
    return employee,flow,response.content


@pytest.mark.parametrize('mutation',('scope','business_id','definition_action','definition_optional','decision_method','original_path'))
def test_lifecycle_packet_rejects_rehashed_metadata_boundary(client,mutation):
    _,_,raw=packet(client)
    with ZipFile(BytesIO(raw)) as z:files={n:z.read(n) for n in z.namelist()}
    manifest=json.loads(files.pop('manifest.json'));envelope=json.loads(files['workflow/record.json'])
    data=envelope['payload']['case']['data']
    if mutation=='scope':manifest['scope']='full-company-native-evidence'
    elif mutation=='business_id':manifest['business']['id']='00000000-0000-0000-0000-000000000000'
    elif mutation=='definition_action':data['definition']['steps'][0]['action']='record'
    elif mutation=='definition_optional':data['definition']['steps'][-1]['optional']=True
    elif mutation=='decision_method':data['steps']['decision']['result']['method']='automatically-approved'
    elif mutation=='original_path':
        name=next(n for n,p in manifest['files'].items() if p['role']=='source-original')
        replacement='lifecycle/originals/people/00000000-0000-0000-0000-000000000000.txt'
        files[replacement]=files.pop(name);manifest['files'][replacement]=manifest['files'].pop(name)
    envelope['sha256']=sha256(encoded(envelope['payload']).encode()).hexdigest()
    files['workflow/record.json']=encoded(envelope).encode()
    for name,content in files.items():manifest['files'][name].update(size=len(content),sha256=sha256(content).hexdigest())
    out=BytesIO()
    with ZipFile(out,'w') as z:
        for name,content in files.items():z.writestr(name,content)
        z.writestr('manifest.json',encoded(manifest))
    with pytest.raises(ValueError):verify(BytesIO(out.getvalue()))


@pytest.mark.parametrize('field,value',(('probation_status','pending'),('probation_end','2026-10-31')))
def test_lifecycle_probation_actual_employee_facts_cannot_disagree(client,setup,field,value):
    employee,flow,raw=packet(client)
    store=setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        current=store.get(employee['id'],db);current['data'][field]=value
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(current['data']),employee['id']))
    row=client.get(BASE+'/cases/'+flow['id']).json()
    assert not row['business_check']['closed_current']
    assert client.get(BASE+'/cases/'+flow['id']+'/archive').status_code==409


@pytest.mark.parametrize('kind',KINDS)
def test_lifecycle_unmodified_packet_boundary_positive_controls(client,kind):
    _,_,raw=packet(client,kind)
    assert verify(BytesIO(raw))['passed'] is True
