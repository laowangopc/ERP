from copy import deepcopy
from uuid import uuid4
from urllib.parse import quote
import base64
import pytest
from core.workflows import Workflows
from tests.test_workflows import template, case, post, command, complete, action, BASE, definition
from tests.test_flows import employee, tasks, available, active, material_plan


def file_spec():
    spec=definition()
    spec['materials']=[{'key':'original','label':'办理原件','kind':'file'}]
    spec['steps']=[{'key':'review','title':'核对原件','instructions':'对照原件检查','materials':['original']},
                   {'key':'approve','title':'本人确认','instructions':'核对后确认','depends_on':['review']}]
    return spec


def upload(c,row,raw=b'fictional evidence',filename='办理凭据.txt',base=BASE,status=200,key=None):
    response=c.post(base+f'/cases/{row["id"]}/attachments/original',content=raw,
        headers={'content-type':'application/octet-stream','x-command-key':key or str(uuid4()),
                 'x-record-version':str(row['version']),'x-file-name':quote(filename),'x-change-reason':quote('补充原件供人工核对')})
    assert response.status_code==status,response.text
    return response.json()


def test_files_upload_version_replace_and_history(client):
    row=case(client,template(client,spec=file_spec()))
    complete(client,row,'review',status=409)
    key=str(uuid4())
    saved=upload(client,row,key=key)
    assert upload(client,row,key=key)==saved
    old=saved['data']['materials']['original']
    download=client.get(BASE+f'/cases/{row["id"]}/attachments/{old}')
    assert download.content==b'fictional evidence'
    assert download.headers['content-disposition'].startswith('attachment;')
    assert saved['attachments']['original']['filename']=='办理凭据.txt'
    assert 'content_base64' not in str(saved)
    saved=complete(client,saved,'review');saved=complete(client,saved,'approve')
    saved=upload(client,saved,b'revised evidence')
    assert saved['data']['materials']['original']!=old
    assert all(s['status']=='pending' for s in saved['data']['steps'].values())
    assert client.get(BASE+f'/cases/{row["id"]}/attachments/{old}').content==b'fictional evidence'
    full=client.get(BASE+f'/cases/{row["id"]}/export').json()
    assert len(full['payload']['attachments'])==2
    assert {base64.b64decode(a['data']['content_base64']) for a in full['payload']['attachments']}=={b'fictional evidence',b'revised evidence'}


def test_file_reference_cannot_be_forged_or_borrowed(client):
    t=template(client,spec=file_spec())
    first=upload(client,case(client,t))
    second=case(client,t)
    reference=first['data']['materials']['original']
    post(client,BASE+f'/cases/{second["id"]}/materials',command(second,materials={'original':reference},reason='不能借用其他事项原件',confirmed=True),422)
    assert client.get(BASE+f'/cases/{second["id"]}/attachments/{reference}').status_code==404
    assert client.get('/api/workflows/people/cases/'+first['id']+'/attachments/'+reference).status_code==404


@pytest.mark.parametrize('name,raw',[('../test.txt',b'abc'),('C:\\secret.txt',b'abc'),('bad.html',b'<script>x</script>'),('fake.pdf',b'not pdf'),('test.txt',b'\x00abc'),('empty.txt',b'')])
def test_attachment_format_and_filename_refusal(client,name,raw):
    row=case(client,template(client,spec=file_spec()))
    upload(client,row,raw,name,status=422)
    assert client.get(BASE+'/cases/'+row['id']).json()['version']==row['version']


def test_upload_size_limit_and_ordinary_api_limit(client):
    row=case(client,template(client,spec=file_spec()))
    saved=upload(client,row,b'A'*(600*1024))
    assert saved['attachments']['original']['size']==600*1024
    upload(client,saved,b'A'*(8*1024*1024+1),status=413)
    response=client.post(BASE+'/cases',content=b'A'*(600*1024),headers={'content-type':'application/json'})
    assert response.status_code==413


def test_corrupt_stored_attachment_blocks_confirmation_download_and_close(client,setup):
    row=upload(client,case(client,template(client,spec=file_spec())))
    engine=setup[1].state.workflows['admin']
    ref=row['data']['materials']['original']
    from core.store import encoded
    with engine.store.connect() as db:
        stored=engine.store.get(ref,db);stored['data']['content_base64']=base64.b64encode(b'tampered').decode()
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(stored['data']),ref))
    assert client.get(BASE+f'/cases/{row["id"]}/attachments/{ref}').status_code==409
    complete(client,row,'review',status=409)
    action(client,row,'close',status=409)


def test_attachment_domain_export_restore(client,tmp_path):
    row=upload(client,case(client,template(client,spec=file_spec())))
    bundle=client.get(BASE+'/export').json()
    restored=Workflows(tmp_path/'restored','admin')
    restored.store.restore_empty(bundle)
    assert restored.case(row['id'])==row
    assert restored.attachment(row['id'],row['data']['materials']['original'])[1]==b'fictional evidence'


def business_spec(action_name):
    return {'code':'TEST-'+action_name.replace('.','-'),'name':'测试实际业务办理','purpose':'验证受控更新台账',
        'materials':[],'steps':[{'key':'execute','title':'确认业务结果','instructions':'核对对象和实际结果后办理','action':action_name}]}


def test_workflow_updates_employee_atomically_and_replays(client,setup):
    person=tasks(client,employee(client))
    base='/api/workflows/people'
    row=case(client,template(client,base,business_spec('people.activate')),base,subject_id=person['id'])
    body=command(row,action='complete_step',step='execute',confirmed=True,note='已核实入职材料',evidence=[{'description':'真实台账更新使用虚构员工测试'}])
    result=post(client,base+f'/cases/{row["id"]}/action',body)
    assert result['data']['steps']['execute']['result']['business']['status']=='active'
    person2=setup[1].state.domains['people_admin'].people.get(person['id'])
    assert person2['data']['status']=='active' and person2['version']==person['version']+1
    assert post(client,base+f'/cases/{row["id"]}/action',body)==result
    assert setup[1].state.domains['people_admin'].people.get(person['id'])['version']==person2['version']
    action(client,result,'reopen_step',base,status=409,step='execute')


def test_business_changes_require_explicit_rebinding(client):
    person=employee(client);base='/api/workflows/people'
    row=case(client,template(client,base,business_spec('people.activate')),base,subject_id=person['id'])
    tasks(client,person)
    complete(client,row,'execute',base,status=409)
    row=post(client,base+f'/cases/{row["id"]}/binding',command(row,subject_id=person['id'],reason='重新核对员工最新记录',confirmed=True))
    result=complete(client,row,'execute',base)
    assert result['data']['binding']['version']>person['version']


def test_business_transaction_failure_rolls_back_both_databases(client,setup,monkeypatch):
    person=tasks(client,employee(client));base='/api/workflows/people'
    row=case(client,template(client,base,business_spec('people.activate')),base,subject_id=person['id'])
    engine=setup[1].state.workflows['people']
    original=engine.store.event
    def fail(db,obj,act,version):
        if act=='case.complete_step':raise ValueError('测试提交中断')
        return original(db,obj,act,version)
    monkeypatch.setattr(engine.store,'event',fail)
    complete(client,row,'execute',base,status=422)
    assert setup[1].state.domains['people_admin'].people.get(person['id'])==person
    assert engine.case(row['id'])['version']==row['version']


def test_business_action_rejects_wrong_domain_and_unbound_case(client):
    post(client,BASE+'/templates',{'key':str(uuid4()),'definition':business_spec('people.activate')},422)
    base='/api/workflows/people';t=template(client,base,business_spec('people.activate'))
    post(client,base+'/cases',{'key':str(uuid4()),'template_id':t['id'],'title':'不可无对象执行','synthetic':True},422)


def test_real_asset_return_then_departure_via_workflows(client,setup):
    person=active(client);item=available(client)
    item=post(client,f'/api/admin/records/{item["id"]}/loan',command(item,employee_id=person['id'],confirmed=True))
    person=post(client,f'/api/people/records/{person["id"]}/depart',command(person,end='2026-09-20',confirmed=True))
    person=tasks(client,person)
    people_base='/api/workflows/people'
    from tests.test_offboarding_settlement import reviewed, check
    reviewed(client, person)
    assert check(client, person)['ready']
    departure=case(client,template(client,people_base,business_spec('people.finish')),people_base,subject_id=person['id'])
    complete(client,departure,'execute',people_base,status=409)
    returned=case(client,template(client,BASE,business_spec('admin.return')),subject_id=item['id'])
    returned=complete(client,returned,'execute')
    assert returned['data']['steps']['execute']['result']['business']['status']=='available'
    finished=complete(client,departure,'execute',people_base)
    assert finished['data']['steps']['execute']['result']['business']['status']=='departed'
    assert setup[1].state.domains['people_admin'].outstanding(person['id'])==0


def put_file(c, row, field, base):
    response=c.post(base+f'/cases/{row["id"]}/attachments/{field}',content=b'Fictional signed evidence only',
        headers={'content-type':'application/octet-stream','x-command-key':str(uuid4()),'x-record-version':str(row['version']),
                 'x-file-name':quote('测试凭据.txt'),'x-change-reason':quote('记录已线下核对的测试材料')})
    assert response.status_code==200,response.text
    return response.json()


def test_linked_starters_complete_employee_and_asset_journey(client,setup):
    """Full B07/B09 and B11 loan/return, not repeated manual checklist ticks."""
    person=employee(client)
    created={}
    for domain in ('people','admin'):
        base='/api/workflows/'+domain
        starters=client.get(base+'/linked-templates').json()
        for starter in starters:
            created[starter['definition']['code']]=template(client,base,starter['definition'])
    people_base='/api/workflows/people'
    onboard=case(client,created['B-07-LINKED'],people_base,subject_id=person['id'])
    for field in ('original','contract','accounts'):
        onboard=put_file(client,onboard,field,people_base)
    for step in ('documents','arrangements','accounts','labor_review','activate'):
        onboard=complete(client,onboard,step,people_base)
    onboard=action(client,onboard,'close',people_base)
    domain=setup[1].state.domains['people_admin']
    assert domain.people.get(person['id'])['data']['status']=='active'
    item=available(client)
    loan=case(client,created['B-11-LOAN'],subject_id=item['id'],materials={'employee':person['id']})
    loan=put_file(client,loan,'original',BASE)
    for step in ('check','loan'):loan=complete(client,loan,step)
    assert domain.admin.get(item['id'])['data']['status']=='loaned'
    departure=case(client,created['B-09-LINKED'],people_base,subject_id=person['id'],materials={'end':'2026-09-20'})
    for field in ('handover','accounts','archive'):departure=put_file(client,departure,field,people_base)
    for step in ('depart','handover','accounts','archive','labor_review'):departure=complete(client,departure,step,people_base)
    from tests.test_offboarding_settlement import reviewed, check
    current = domain.people.get(person['id'])
    reviewed(client, current)
    assert check(client, current)['ready']
    complete(client,departure,'finish',people_base,status=409)
    returned=case(client,created['B-11-RETURN'],subject_id=item['id'])
    returned=put_file(client,returned,'original',BASE)
    for step in ('check','return'):returned=complete(client,returned,step)
    returned=action(client,returned,'close')
    departure=complete(client,departure,'finish',people_base)
    departure=action(client,departure,'close',people_base)
    assert domain.people.get(person['id'])['data']['status']=='departed'
    assert domain.outstanding(person['id'])==0
    for row,store_domain in ((onboard,'people'),(departure,'people'),(returned,'admin')):
        full=client.get(f'/api/workflows/{store_domain}/cases/{row["id"]}/export').json()['payload']
        assert full['attachments'] and len(full['attachment_events'])==len(full['attachments'])
    from core.store import Store
    for name in ('people','admin'):
        source=getattr(domain,name)
        target=Store(setup[2]/('restore-'+name),name)
        target.restore_empty(source.export())
        assert {r['id']:r for r in target.list()}=={r['id']:r for r in source.list()}


def test_changed_material_cannot_erase_committed_action(client,setup):
    base='/api/workflows/people';person=tasks(client,employee(client))
    spec=business_spec('people.activate');spec['materials']=file_spec()['materials'];spec['steps'][0]['materials']=['original']
    row=upload(client,case(client,template(client,base,spec),base,subject_id=person['id']),base=base)
    row=complete(client,row,'execute',base)
    upload(client,row,b'changed evidence',base=base,status=409)
    post(client,base+f'/cases/{row["id"]}/materials',command(row,materials={'original':''},reason='清空材料不能撤销结果',confirmed=True),409)
    post(client,base+f'/cases/{row["id"]}/binding',command(row,subject_id=person['id'],reason='不能转移已执行结果',confirmed=True),409)
    cancelled=action(client,row,'cancel',base)
    assert cancelled['data']['steps']['execute']['result']['business']['status']=='active'
    assert setup[1].state.domains['people_admin'].people.get(person['id'])['data']['status']=='active'


def test_close_checks_latest_business_version(client,setup):
    base='/api/workflows/people';person=tasks(client,employee(client))
    row=case(client,template(client,base,business_spec('people.activate')),base,subject_id=person['id'])
    row=complete(client,row,'execute',base)
    current=setup[1].state.domains['people_admin'].people.get(person['id'])
    post(client,f'/api/people/records/{person["id"]}/depart',command(current,end='2026-09-20',confirmed=True))
    action(client,row,'close',base,status=409)


def test_participants_refuse_wal_without_mutation(client,setup):
    import sqlite3
    person=tasks(client,employee(client));base='/api/workflows/people'
    t=template(client,base,business_spec('people.activate'))
    row=case(client,t,base,subject_id=person['id'])
    with sqlite3.connect(setup[1].state.domains['people_admin'].people.path) as db:db.execute('PRAGMA journal_mode=WAL')
    complete(client,row,'execute',base,status=409)
    assert setup[1].state.domains['people_admin'].people.get(person['id'])==person


def test_process_crash_rolls_back_workflow_and_employee(client,setup):
    import subprocess,sys,json,time
    person=tasks(client,employee(client));base='/api/workflows/people'
    row=case(client,template(client,base,business_spec('people.activate')),base,subject_id=person['id'])
    code='''import os,sys,json
from pathlib import Path
from app import create_app
from core.workflow_models import CaseAction
app=create_app(Path(sys.argv[1]),password='Synthetic-Test-2026!')
engine=app.state.workflows['people']
original=engine.store.event
def crash(db,obj,act,version):
    if act=='case.complete_step':os._exit(37)
    return original(db,obj,act,version)
engine.store.event=crash
ready=Path(sys.argv[4]);temporary=ready.with_suffix('.tmp')
temporary.write_text(json.dumps({'pid':os.getpid(),'case_id':sys.argv[2]}),encoding='utf-8')
temporary.replace(ready)
if sys.stdin.buffer.read(1)!=b'1':os._exit(38)
engine.act_case(sys.argv[2],CaseAction.model_validate(json.loads(sys.argv[3])),'admin')
'''
    body=command(row,action='complete_step',step='execute',confirmed=True,note='测试进程中断',evidence=[{'description':'虚构办理依据'}])
    ready=setup[2].parent/'workflow-crash-ready.json'
    assert not ready.exists() and not ready.with_suffix('.tmp').exists()
    # The large application imports before this fault test starts its command.
    # Bound bootstrap separately, then retain the original 30-second operation
    # budget and all original crash/rollback/resume assertions below.
    with subprocess.Popen([sys.executable,'-B','-c',code,str(setup[2]),row['id'],json.dumps(body),str(ready)],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as child:
        try:
            deadline=time.monotonic()+120
            while not ready.exists():
                if child.poll() is not None:
                    stdout,stderr=child.communicate(timeout=10)
                    raise AssertionError('Fault child did not finish bootstrap: '+stderr.decode(errors='replace'))
                if time.monotonic()>=deadline:raise subprocess.TimeoutExpired(child.args,120)
                time.sleep(0.025)
            assert json.loads(ready.read_text(encoding='utf-8'))=={'pid':child.pid,'case_id':row['id']}
            stdout,stderr=child.communicate(input=b'1',timeout=30)
            result=subprocess.CompletedProcess(child.args,child.returncode,stdout,stderr)
        except BaseException:
            if child.poll() is None:child.kill()
            child.communicate(timeout=10)
            raise
    assert result.returncode==37,result.stderr.decode(errors='replace')
    assert setup[1].state.domains['people_admin'].people.get(person['id'])==person
    engine=setup[1].state.workflows['people']
    assert engine.case(row['id'])['version']==row['version']
    assert complete(client,row,'execute',base)['data']['steps']['execute']['result']['business']['status']=='active'


def test_upload_auth_csrf_and_bad_metadata(client,setup):
    row=case(client,template(client,spec=file_spec()))
    path=BASE+f'/cases/{row["id"]}/attachments/original'
    csrf=client.headers.pop('x-csrf-token')
    assert client.post(path,content=b'test').status_code==403
    client.headers['x-csrf-token']=csrf
    response=client.post(path,content=b'test',headers={'content-type':'application/octet-stream',
        'x-command-key':'short','x-record-version':'1','x-file-name':'a.txt','x-change-reason':'xx'})
    assert response.status_code==422
    client.cookies.clear()
    assert client.get(BASE+f'/cases/{row["id"]}/export').status_code==401


def test_valid_pdf_image_docx_roundtrip(client):
    from io import BytesIO
    from zipfile import ZipFile
    from PIL import Image
    from core.pdf_extract import _fitz
    pdf=_fitz().open();page=pdf.new_page();page.insert_text((72,72),'Synthetic evidence');pdf_raw=pdf.tobytes();pdf.close()
    image=BytesIO();Image.new('RGB',(2,2),'white').save(image,format='PNG')
    document=BytesIO()
    with ZipFile(document,'w') as archive:
        archive.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Fictional original</w:t></w:r></w:p></w:body></w:document>')
    row=case(client,template(client,spec=file_spec()))
    for name,raw in [('核验.pdf',pdf_raw),('核验.png',image.getvalue()),('核验.docx',document.getvalue())]:
        row=upload(client,row,raw,name)
        downloaded=client.get(BASE+f'/cases/{row["id"]}/attachments/{row["data"]["materials"]["original"]}')
        assert downloaded.content==raw and downloaded.headers['cache-control']=='no-store'


def test_docx_external_or_archive_traversal_refused(client):
    from io import BytesIO
    from zipfile import ZipFile
    row=case(client,template(client,spec=file_spec()))
    for filename,content in [('../escape.txt','x'),('word/_rels/document.xml.rels','<Relationships><Relationship TargetMode="External" Target="https://example.com"/></Relationships>')]:
        raw=BytesIO()
        with ZipFile(raw,'w') as archive:
            archive.writestr('[Content_Types].xml','<Types/>');archive.writestr('word/document.xml','<document/>');archive.writestr(filename,content)
        upload(client,row,raw.getvalue(),'拒收.docx',status=422)


def test_production_contract_with_fictional_data_cold_backup_and_restore(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup,restore
    root=data_root(tmp_path/'real','production',initialize=True)
    client,app=connect(root)
    person=post(client,'/api/people/records',{'key':str(uuid4()),'code':'EVIDENCE-001','name':'虚构人员','role':'虚构岗位','start':'2026-09-20','probation_end':'2026-12-20','synthetic':False})
    person=material_plan(client,person)
    base='/api/workflows/people'
    spec=client.get(base+'/linked-templates').json()[0]['definition']
    row=case(client,template(client,base,spec),base,subject_id=person['id'],synthetic=False)
    for field in ('original','contract','accounts'):row=put_file(client,row,field,base)
    for step in ('documents','arrangements','accounts','labor_review','activate'):row=complete(client,row,step,base)
    row=action(client,row,'close',base)
    archive=tmp_path/'whole-evidence-backup.zip'
    backup(root,archive);target=tmp_path/'restored';restore(archive,target)
    restored_client,restored=connect(target)
    assert restored_client.get(base+'/cases/'+row['id']).json()==row
    before=app.state.domains['people_admin'].people.get(person['id'])
    assert restored.state.domains['people_admin'].people.get(person['id'])==before
    for field,reference in row['data']['materials'].items():
        assert restored_client.get(base+f'/cases/{row["id"]}/attachments/{reference}').content==b'Fictional signed evidence only'
    assert restored.state.workflows['people'].store.export()==app.state.workflows['people'].store.export()


def test_parallel_retries_update_business_once(client,setup):
    from concurrent.futures import ThreadPoolExecutor
    person=tasks(client,employee(client));base='/api/workflows/people'
    row=case(client,template(client,base,business_spec('people.activate')),base,subject_id=person['id'])
    body=command(row,action='complete_step',step='execute',confirmed=True,note='并发请求测试',evidence=[{'description':'仅虚构材料核验'}])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:post(client,base+f'/cases/{row["id"]}/action',body),range(2)))
    assert results[0]==results[1]
    assert setup[1].state.domains['people_admin'].people.get(person['id'])['version']==person['version']+1


def test_admin_approval_fulfillment_and_archive_all_update_same_record(client,setup):
    item=post(client,'/api/admin/records',{'key':str(uuid4()),'category':'purchase','code':'TEST-ACTIONS','title':'测试采购','due':'2026-09-25','synthetic':True})
    spec=business_spec('admin.approve')
    spec['steps']=[{'key':name,'title':'测试'+name,'instructions':'虚构资料，核对后办理','action':'admin.'+name,'depends_on':[previous] if previous else []}
                   for name,previous in [('approve',None),('fulfill','approve'),('archive','fulfill')]]
    row=case(client,template(client,spec=spec),subject_id=item['id'])
    for name,expected in [('approve','approved'),('fulfill','completed'),('archive','archived')]:
        row=complete(client,row,name)
        assert setup[1].state.domains['people_admin'].admin.get(item['id'])['data']['status']==expected
    assert action(client,row,'close')['data']['status']=='completed'


@pytest.mark.parametrize('action_name', ['people.depart','admin.loan'])
def test_actions_with_required_parameter_refuse_missing_mapping(client,action_name):
    base='/api/workflows/'+action_name.split('.')[0]
    post(client,base+'/templates',{'key':str(uuid4()),'definition':business_spec(action_name)},422)


def test_old_attachment_corruption_blocks_full_case_archive(client,setup):
    row=upload(client,case(client,template(client,spec=file_spec())))
    old=row['data']['materials']['original']
    row=upload(client,row,b'current intact evidence')
    row=complete(client,row,'review');row=complete(client,row,'approve')
    from core.store import encoded
    engine=setup[1].state.workflows['admin']
    with engine.store.connect() as db:
        oldrow=engine.store.get(old,db);oldrow['data']['size']=999
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(oldrow['data']),old))
    action(client,row,'close',status=409)
    assert client.get(BASE+f'/cases/{row["id"]}/export').status_code==409


def test_asset_people_selector_contains_eligible_minimal_records_only(client):
    person=active(client)
    assert client.get(BASE+'/eligible-people').json()==[{'id':person['id'],'label':person['data']['name'],'code':person['data']['code']}]
    assert client.get('/api/workflows/legal/eligible-people').status_code==404
    post(client,f'/api/people/records/{person["id"]}/depart',command(person,end='2026-09-20',confirmed=True))
    assert client.get(BASE+'/eligible-people').json()==[]
