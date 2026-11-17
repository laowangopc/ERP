"""B-08 synthetic linked workflows; real native decisions and fail-closed evidence."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest
from core.store import encoded
from tests.test_employment import upload, probation, assignment_body, native_scan
from tests.test_flows import active, cmd, key, post
from tests.test_labor_contracts import signed_for, link, renew
from tests.test_workflows import action, case, template

BASE = '/api/workflows/people'
KINDS = ('probation', 'assignment', 'labor')
STEPS = ('prepare', 'decision', 'effective', 'follow')


def native(client, kind, *, pending=False):
    employee = upload(client, active(client))
    if kind == 'probation':
        if not pending: employee = probation(client, employee)
        selected = 'probation:' + employee['id']
    elif kind == 'assignment':
        employee = post(client, f"/api/people/employment/{employee['id']}/assignment",
            assignment_body(employee, **({'effective_on': '2026-10-01'} if pending else {})))
        selected = 'assignment:' + employee['data']['employment_history'][-1]['id']
    else:
        legal, _ = signed_for(client, employee)
        previous = link(client, employee, legal)
        if not pending:
            next_legal, _ = signed_for(client, employee, title='测试续签劳动合同', end='2027-10-15')
            renew(client, previous, next_legal)
        selected = 'labor:' + previous['id']
    native_scan(client)
    return employee, selected


def start(client, kind, selected):
    definitions = client.get(BASE + '/linked-templates').json()
    code = 'B-08-' + kind.upper()
    assert code in [r['definition']['code'] for r in definitions], 'Native B-08 subtype is absent'
    spec = next(r['definition'] for r in definitions if r['definition']['code'] == code)
    return case(client, template(client, BASE, spec), BASE, subject_id=selected)


def do(client, flow, *, op='complete_step', step=None, status=200):
    fresh = client.get(BASE + '/cases/' + flow['id']).json()
    payload = cmd(fresh, action=op, confirmed=True, note='本人已核对合成资料与原台账',
        source_fingerprint=fresh['business_check']['fingerprint'])
    if step:
        payload.update(step=step, evidence=[{'description':'测试办理依据：已在原台账核对'}] if op=='complete_step' else [])
    return post(client, BASE + '/cases/' + flow['id'] + '/action', payload, status)


@pytest.mark.parametrize('kind', KINDS)
def test_lifecycle_four_steps_archive_and_native_unchanged(client, setup, kind):
    employee, selected = native(client, kind)
    people = setup[1].state.domains['people_admin'].people
    before = people.export()
    flow = start(client, kind, selected)
    assert client.get(BASE + '/cases/' + flow['id'] + '/archive').status_code == 409
    for step in STEPS:
        flow = do(client, flow, step=step)
        receipt = flow['data']['steps'][step]['result']['business']
        assert receipt['observational'] is True and receipt['domain'] == 'people'
        assert receipt['snapshot'] and receipt['fingerprint']
    flow = do(client, flow, op='close')
    assert flow['business_check']['closed_current']
    response = client.get(BASE + '/cases/' + flow['id'] + '/archive')
    assert response.status_code == 200, response.text
    assert sha256(response.content).hexdigest() == response.headers['X-Content-SHA256']
    with ZipFile(BytesIO(response.content)) as package:
        manifest = json.loads(package.read('manifest.json'))
        assert manifest['domain'] == 'people' and manifest['lifecycle_kind'] == kind
        assert manifest['professional_approval_verified'] is False
        assert 'lifecycle/current.json' in package.namelist()
        assert any(name.startswith('lifecycle/originals/') for name in package.namelist())
        for name, pin in manifest['files'].items():
            raw = package.read(name); assert len(raw)==pin['size'] and sha256(raw).hexdigest()==pin['sha256']
    evidence = Path(os.environ['LIFECYCLE_EVIDENCE'])
    saved = evidence / (kind + '.zip'); saved.write_bytes(response.content)
    from core import people_lifecycle_archive_verify as verifier
    trusted = Path(verifier.__file__)
    result = subprocess.run([sys.executable,'-I','-S','-B',str(trusted),str(saved)],
        capture_output=True,text=True,encoding='utf-8',check=False)
    assert result.returncode==0,(result.stdout,result.stderr)
    (evidence / (kind+'-trusted-result.json')).write_text(json.dumps(dict(actual_exit=result.returncode,
        stdout=result.stdout,stderr=result.stderr,verifier_sha256=sha256(trusted.read_bytes()).hexdigest(),
        archive_sha256=sha256(response.content).hexdigest(),never_execute_zip_code=True)),encoding='utf-8')
    assert people.export() == before, 'Observational SOP changed native employee or contract/reminder facts'
    assert len(client.get(BASE + '/subjects').json()) == 1


@pytest.mark.parametrize('kind', KINDS)
def test_lifecycle_pending_cannot_fake_effective_or_close(client, kind):
    employee, selected = native(client, kind, pending=True)
    flow = start(client, kind, selected)
    flow = do(client, flow, step='prepare')
    blocked = 'effective' if kind == 'assignment' else 'decision'
    if blocked == 'effective': flow = do(client, flow, step='decision')
    do(client, flow, step=blocked, status=409)
    do(client, flow, op='close', status=409)
    do(client, flow, op='skip_step', step=blocked, status=409)


@pytest.mark.parametrize('kind', KINDS)
def test_lifecycle_corrupt_original_stales_and_archive_refused(client, setup, kind):
    employee, selected = native(client, kind)
    flow = start(client, kind, selected)
    for step in STEPS: flow = do(client, flow, step=step)
    flow = do(client, flow, op='close')
    services = setup[1].state.domains
    if kind == 'labor':
        people = services['people_admin'].people
        old = people.get(selected.split(':')[1]); new = people.get(old['data']['renewed_by'])
        ref = new['data']['legal']['originals'][0]['id']; store = services['legal'].store
    else:
        ref = employee['data']['employment_history'][-1]['evidence_ids'][0]; store = services['people_admin'].people
    with store.connect() as db:
        row = store.get(ref, db); row['data']['content_base64'] = 'YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(row['data']), ref))
    fresh = client.get(BASE + '/cases/' + flow['id']).json()
    assert fresh['business_check']['stale_steps'] and not fresh['business_check']['closed_current']
    assert client.get(BASE + '/cases/' + flow['id'] + '/archive').status_code == 409


@pytest.mark.parametrize('kind', KINDS)
def test_lifecycle_rejects_wrong_subject_type(client, kind):
    employee, selected = native(client, kind)
    spec = next(r['definition'] for r in client.get(BASE + '/linked-templates').json()
        if r['definition']['code'] == 'B-08-' + kind.upper())
    t = template(client, BASE, spec)
    post(client, BASE + '/cases', dict(key=key(), template_id=t['id'], title='测试错误类型',
        synthetic=True, materials={}, subject_id=employee['id']), 409)


def test_lifecycle_assignment_cancel_keeps_native_history_and_rejects(client):
    employee, selected = native(client, 'assignment', pending=True)
    flow = start(client, 'assignment', selected)
    flow = do(client, flow, step='prepare'); flow = do(client, flow, step='decision')
    event = selected.split(':')[1]
    cancelled = post(client, f"/api/people/employment/{employee['id']}/assignments/{event}/cancel",
        cmd(employee, confirmed=True, note='本人确认取消合成未生效计划'))
    assert cancelled['data']['employment_history'][-1]['status'] == 'cancelled'
    do(client, flow, step='effective', status=409)
    assert client.get(BASE + '/cases/' + flow['id'] + '/archive').status_code == 409


def test_lifecycle_follow_requires_real_reminder_refresh(client, setup):
    employee = upload(client, active(client)); native_scan(client)
    employee = probation(client, employee)
    flow = start(client, 'probation', 'probation:' + employee['id'])
    for step in STEPS[:3]: flow = do(client, flow, step=step)
    do(client, flow, step='follow', status=409)
    native_scan(client)
    flow = do(client, flow, step='follow'); flow = do(client, flow, op='close')
    assert flow['business_check']['closed_current']


def test_native_subject_controls_remain_plain_employees(client):
    employee = active(client)
    rows = client.get(BASE + '/subjects').json()
    assert len(rows) == 1 and rows[0]['id'] == employee['id']


def test_lifecycle_extension_closes_only_after_new_reminder_date(client):
    employee=upload(client,active(client));native_scan(client)
    employee=probation(client,employee,'extend',new_end='2026-11-30',compliance_reference='测试专业核对编号')
    flow=start(client,'probation','probation:'+employee['id'])
    for step in STEPS[:3]:flow=do(client,flow,step=step)
    do(client,flow,step='follow',status=409)
    native_scan(client);flow=do(client,flow,step='follow');flow=do(client,flow,op='close')
    reminders=flow['data']['steps']['follow']['result']['business']['snapshot']['reminders']
    assert reminders[0]['pending'] is True and reminders[0]['due']=='2026-11-30' and reminders[0]['status']!='closed'
    assert client.get(BASE+'/cases/'+flow['id']+'/archive').status_code==200


def test_lifecycle_future_assignment_requires_real_advance_and_recheck(client,setup):
    from datetime import date
    employee,selected=native(client,'assignment',pending=True)
    flow=start(client,'assignment',selected)
    flow=do(client,flow,step='prepare');flow=do(client,flow,step='decision')
    do(client,flow,step='effective',status=409)
    people=setup[1].state.domains['people_admin']
    people.today=people.employment.today=lambda:date(2026,10,1)
    people.employment.advance();native_scan(client)
    changed=client.get(BASE+'/cases/'+flow['id']).json()
    assert changed['business_check']['stale_steps']
    flow=do(client,changed,op='reopen_step',step='prepare')
    for step in STEPS:flow=do(client,flow,step=step)
    flow=do(client,flow,op='close')
    assert flow['business_check']['closed_current']
    assert people.people.get(employee['id'])['data']['role']=='测试新岗位'


@pytest.mark.parametrize('change',('optional','action','predecessor','missing','materials'))
def test_lifecycle_template_cannot_loosen_native_gates(client,change):
    spec=next(r['definition'] for r in client.get(BASE+'/linked-templates').json() if r['definition']['code']=='B-08-PROBATION')
    spec=deepcopy(spec)
    if change=='optional':spec['steps'][-1]['optional']=True
    if change=='action':spec['steps'][-1]['action']='record'
    if change=='predecessor':spec['steps'][-1]['depends_on']=[]
    if change=='missing':spec['steps'].pop()
    if change=='materials':spec['materials']=[dict(key='fake',label='手填批准',kind='text')]
    post(client,BASE+'/templates',dict(key=key(),definition=spec),422)


@pytest.mark.parametrize('domain',('admin','legal','finance'))
def test_lifecycle_subject_endpoint_rejects_other_domains(client,domain):
    assert client.get('/api/workflows/'+domain+'/lifecycle-subjects').status_code==404


def test_lifecycle_signed_renewal_not_closed_when_source_revoked(client,setup):
    employee,selected=native(client,'labor');flow=start(client,'labor',selected)
    for step in STEPS:flow=do(client,flow,step=step)
    flow=do(client,flow,op='close')
    people=setup[1].state.domains['people_admin'].people
    old=people.get(selected.split(':')[1]);new=people.get(old['data']['renewed_by'])
    legal=setup[1].state.domains['legal'].store.get(new['data']['legal']['id'])
    post(client,f"/api/legal/records/{legal['id']}/execution/revoke",cmd(legal,confirmed=True,
        evidence=[new['data']['legal']['originals'][0]['id']],note='测试撤销错误签署登记'))
    fresh=client.get(BASE+'/cases/'+flow['id']).json()
    assert not fresh['business_check']['closed_current']
    assert client.get(BASE+'/cases/'+flow['id']+'/archive').status_code==409


@pytest.mark.parametrize('mutation',('native','original_owner','decision_status','reminder_state'))
def test_lifecycle_trusted_verifier_rejects_rehashed_inconsistent_packet(client,mutation):
    from core.people_lifecycle_archive_verify import verify
    employee,selected=native(client,'probation');flow=start(client,'probation',selected)
    for step in STEPS:flow=do(client,flow,step=step)
    flow=do(client,flow,op='close');response=client.get(BASE+'/cases/'+flow['id']+'/archive')
    assert response.status_code==200,response.text
    with ZipFile(BytesIO(response.content)) as z:files={n:z.read(n) for n in z.namelist()}
    manifest=json.loads(files.pop('manifest.json'));envelope=json.loads(files['workflow/record.json'])
    selected=json.loads(files['lifecycle/current.json'])
    if mutation=='native':selected['employee']['code']='测试另一员工编号'
    else:
        if mutation=='original_owner':selected['originals'][0]['owner_id']='00000000-0000-0000-0000-000000000000'
        if mutation=='decision_status':selected['event']['status']='cancelled'
        envelope['payload']['business_snapshot']['snapshot']=deepcopy(selected)
        for step in STEPS:
            proof=envelope['payload']['case']['data']['steps'][step]['result']['business']
            prior_reminders=proof['snapshot'].get('reminders')
            proof['snapshot']=deepcopy(selected)
            if prior_reminders:proof['snapshot']['reminders']=prior_reminders
            if mutation=='reminder_state' and step=='follow':proof['snapshot']['reminders'][0]['pending']=True
            proof['fingerprint']=sha256(encoded(proof['snapshot']).encode()).hexdigest()
            envelope['payload']['case']['business_check']['stages'][step].update(snapshot=deepcopy(proof['snapshot']),fingerprint=proof['fingerprint'])
    files['lifecycle/current.json']=encoded(selected).encode()
    envelope['sha256']=sha256(encoded(envelope['payload']).encode()).hexdigest()
    files['workflow/record.json']=encoded(envelope).encode()
    for name,raw in files.items():manifest['files'][name].update(size=len(raw),sha256=sha256(raw).hexdigest())
    out=BytesIO()
    with ZipFile(out,'w') as z:
        for name,raw in files.items():z.writestr(name,raw)
        z.writestr('manifest.json',encoded(manifest))
    with pytest.raises(ValueError):verify(BytesIO(out.getvalue()))
