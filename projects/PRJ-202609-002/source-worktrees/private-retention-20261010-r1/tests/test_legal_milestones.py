from datetime import date
from io import BytesIO
from zipfile import ZipFile
from uuid import uuid4
import json
from tests.test_flows import intake, confirm, post, completion


def cmd(row, **values):
    return {'key':str(uuid4()), 'version':row['version'], **values}


def active(client):
    return confirm(client, intake(client))


def item(title='第一批交付', **changes):
    return {'title':title, 'kind':'delivery', 'responsible':'测试经办人', 'due':'2026-09-14',
            'notice_days':7, 'source_reference':'合同履约事项条款，已人工核对', **changes}


def plan(client):
    row = active(client)
    return post(client, f"/api/legal/records/{row['id']}/plan", cmd(row, confirmed=True,
        reason='已核对完整履约安排', items=[item(), item('尾款支付',kind='payable',amount='200.00')]))


def test_contract_obligation_summary_and_legal_agent_projection_are_read_only(client):
    row = plan(client)
    before = client.get('/api/legal/records').json()
    summary = client.get(f"/api/legal/records/{row['id']}/milestones/summary")
    assert summary.status_code == 200, summary.text
    body = summary.json()
    assert body['mode'] == 'deterministic-read-only' and body['mutated'] is False
    assert body['obligation_count'] == 2
    assert body['status_counts']['pending'] == 2
    assert body['due_buckets']['due_within_7_days'] == 2
    assert body['amounts']['payable'] == '200.00'
    assert body['problem_count'] >= 2

    token = client.post('/api/tools/token/legal').json()['token']
    headers = {'Authorization': 'Bearer ' + token}
    projected = client.post('/api/legal/tools/run', headers=headers,
                            json={'name': 'legal.obligation_summary'})
    assert projected.status_code == 200, projected.text
    aggregate = projected.json()
    assert aggregate['tool'] == 'legal.obligation_summary'
    assert aggregate['contract_count'] == 1 and aggregate['obligation_count'] == 2
    assert aggregate['due_buckets']['due_within_7_days'] == 2
    assert aggregate['requires_human_confirmation'] is True
    encoded = json.dumps(aggregate, ensure_ascii=False)
    assert row['id'] not in encoded and '测试办公服务' not in encoded
    assert client.post('/api/legal/tools/run', headers=headers,
                       json={'name': 'legal.obligation_summary', 'arguments': {'record_id': row['id']}}).status_code == 403

    routed = client.post('/api/agents/legal/ask', json={
        'question': '请汇总合同履约情况和到期分层', 'synthetic': True,
    })
    assert routed.status_code == 200, routed.text
    routed_body = routed.json()
    assert routed_body['tool_call']['name'] == 'legal.obligation_summary'
    assert '逾期 0 项' in routed_body['answer']
    assert routed_body['mutated'] is False
    assert client.get('/api/legal/records').json() == before


def upload(client, row, body='【测试资料】验收签收及付款回执'):
    from urllib.parse import quote
    response = client.post(f"/api/legal/records/{row['id']}/originals",content=body.encode('utf-8'),headers={
        'content-type':'application/octet-stream','x-command-key':str(uuid4()),'x-record-version':str(row['version']),
        'x-file-name':quote('测试依据.txt'),'x-change-reason':quote('虚构履约证明')})
    assert response.status_code == 200, response.text
    row = response.json()
    return row, row['data']['originals'][-1]


def act(client, row, index=0, expected=200, **values):
    payload={'confirmed':True,'note':'虚构资料核对完成','action':'complete','occurred_on':'2026-09-14', **values}
    item=row['data']['obligations'][index]
    if expected==200 and payload['action']=='complete' and item['terms']['kind'] in {'payable','receivable'} and not item.get('financial_binding'):
        # Existing full-journey fixtures now create actual synthetic finance
        # records through its public API. No production shortcut/auto-payment.
        row=settle_money(client,row,index)
    if expected==200 and payload['action']=='complete' and item['terms']['kind'] in {'payable','receivable'}:
        check=client.get(f"/api/legal/records/{row['id']}/milestones").json()['financial_checks'][item['id']]
        payload['financial_fingerprint']=check['fingerprint']
    return post(client, f"/api/legal/records/{row['id']}/obligations/{row['data']['obligations'][index]['id']}/action",cmd(row, **payload),expected)


def settle_money(client,row,index=1):
    from tests import test_obligations as ob
    from tests.test_cashbook import confirmed
    item=row['data']['obligations'][index];t=item['terms'];party=row['data']['fields']['party']
    finance=ob.active(client,basis_kind='contract',basis_id=row['id'],basis_reference='',party=party,
        amount=t['amount'],direction=t['kind'],terms=[dict(key='contract_term',title=t['title'],due=t['due'],amount=t['amount'])])
    cash=confirmed(client,amount=t['amount'],party=party,direction='payment' if t['kind']=='payable' else 'receipt')
    finance=ob.settle(client,finance,cash,t['amount'],term='contract_term')
    path=f"/api/legal/records/{row['id']}/obligations/{item['id']}"
    refs=[{'obligation_id':finance['id'],'term_key':'contract_term'}]
    preview=post(client,path+'/financial-preview',{'terms':refs})
    return post(client,path+'/financial-link',cmd(row,confirmed=True,note='核对虚构财务实际结算',
        evidence=row['data']['originals'],terms=refs,source_fingerprint=preview['fingerprint']))


def test_multiple_obligations_gate_total_completion_and_keep_originals(client,tmp_path):
    row = plan(client)
    post(client, f"/api/legal/records/{row['id']}/complete", completion(row),409)
    act(client,row,expected=422,evidence=[])
    row,ref=upload(client,row)
    row=act(client,row,evidence=[ref])
    post(client,f"/api/legal/records/{row['id']}/complete",completion(row),409)
    row=act(client,row,index=1,evidence=[ref])
    row=post(client,f"/api/legal/records/{row['id']}/complete",completion(row))
    row=post(client,f"/api/legal/records/{row['id']}/archive",completion(row))
    response=client.get(f"/api/legal/records/{row['id']}/archive-package")
    assert response.status_code==200,response.text
    with ZipFile(BytesIO(response.content)) as z:
        assert any(z.read(n)=='【测试资料】验收签收及付款回执'.encode('utf-8') for n in z.namelist())
        data=json.loads(z.read('contract/record.json'))
        assert len(data['data']['obligations'])==2
        assert 'content_base64' not in z.read('contract/record.json').decode()
    from core.archive_verify import verify
    path=tmp_path/'contract.zip';path.write_bytes(response.content)
    assert verify(path)['result']=='PASS'


def fresh(c,row):
    return c.get('/api/legal/records/'+row['id']).json()


def remind(c):
    return post(c,'/api/reminders/legal/refresh',{})


def test_reminders_read_does_not_complete_and_reopen_reopens_notice(client):
    row,ref=upload(client,plan(client)); reminders=remind(client)
    assert len(reminders)==2 and all(r['data']['source_type']=='contract' for r in reminders)
    first=reminders[0]
    post(client,'/api/reminders/legal/'+first['id']+'/action?source=contract',cmd(first,action='read'))
    assert fresh(client,row)['data']['obligations'][0]['status']=='pending'
    row=act(client,row,evidence=[ref]);after=remind(client)
    assert len([r for r in after if r['data']['status']=='closed'])==1
    row=act(client,row,action='reopen',occurred_on=None)
    assert all(r['data']['status']=='open' for r in remind(client))
    assert len(row['data']['obligations'][0]['history'])==3


def test_amend_add_reschedule_keep_old_agreement_and_require_evidence(client):
    row,ref=upload(client,plan(client)); old=row['data']['obligations'][0]
    path=f"/api/legal/records/{row['id']}/obligations/{old['id']}/amend"
    change=cmd(row,item=item('变更后交付',due='2026-10-01'),reason='有据变更',confirmed=True,evidence=[])
    post(client,path,change,422)
    change['evidence']=[ref];row=post(client,path,change)
    current=row['data']['obligations'][0]
    assert current['history'][-1]['before']==old['terms']
    row=act(client,row,action='reschedule',occurred_on=None,reminder_due='2026-09-20')
    assert row['data']['obligations'][0]['terms']['due']=='2026-10-01'
    assert row['data']['fields']['due']=='2026-09-15'
    row=post(client,f"/api/legal/records/{row['id']}/obligations",cmd(row,item=item('续约核对',kind='renewal'),
        reason='核对补充约定',confirmed=True,evidence=[ref]))
    assert len(row['data']['obligations'])==3


def test_future_completion_foreign_evidence_duplicate_refs_and_stale_commands(client):
    row=plan(client)
    other=confirm(client,intake(client,'【测试资料】\n合同名称：另一合同\n对方：测试公司乙\n金额：200\n履约日期：2026-09-15\n履约事项：交付'))
    other,foreign=upload(client,other)
    act(client,row,expected=404,evidence=[foreign])
    row,ref=upload(client,row)
    act(client,row,expected=422,evidence=[ref,ref])
    act(client,row,expected=422,evidence=[ref],occurred_on='2099-01-01')
    new=act(client,row,evidence=[ref])
    act(client,row,index=1,expected=409,evidence=[ref])
    assert fresh(client,new)['version']==new['version']


def test_idempotent_action_and_wrong_kind_cannot_mutate(client,setup):
    row,ref=upload(client,plan(client));item_id=row['data']['obligations'][0]['id']
    path=f"/api/legal/records/{row['id']}/obligations/{item_id}/action"
    payload=cmd(row,action='complete',confirmed=True,note='核对完成',occurred_on='2026-09-14',evidence=[ref])
    result=post(client,path,payload)
    assert post(client,path,payload)==result
    post(client,path,{**payload,'note':'不同内容'},409)
    post(client,f'/api/legal/records/{ref}/plan',cmd({'version':1},confirmed=True,reason='不能把原件当合同',items=[item()]),404)
    assert len(client.get('/api/legal/records').json())==1
    assert client.get('/api/legal/records/'+ref).status_code==404
    post(client,'/api/legal/records/'+ref+'/complete',completion({'version':1}),404)


def test_contract_reopen_waive_and_supersession_preserve_history(client):
    row,ref=upload(client,plan(client));row=act(client,row,evidence=[ref])
    row=act(client,row,index=1,action='waive',evidence=[ref])
    row=post(client,f"/api/legal/records/{row['id']}/complete",completion(row))
    row=post(client,f"/api/legal/records/{row['id']}/archive",completion(row))
    act(client,row,action='reopen',occurred_on=None,expected=409)
    row=post(client,f"/api/legal/records/{row['id']}/reopen",completion(row))
    assert row['data']['obligation_history'][-1]['previous_status']=='archived'
    row=act(client,row,index=1,action='reopen',occurred_on=None)
    prior=row['data']['obligations'][1]['history']
    revised=intake(client,row['data']['source']+'\n修订：新履约安排',previous_id=row['id'])
    confirm(client,revised)
    old=fresh(client,row)
    assert old['data']['status']=='superseded' and old['data']['obligations'][1]['history']==prior
    act(client,old,index=1,evidence=[ref],expected=409)
    assert all(r['data']['status']=='closed' for r in remind(client))


def test_corrupt_evidence_reopens_notice_and_blocks_archive(client,setup):
    from core.store import encoded
    row,ref=upload(client,plan(client));row=act(client,row,evidence=[ref]);row=act(client,row,index=1,evidence=[ref])
    row=post(client,f"/api/legal/records/{row['id']}/complete",completion(row))
    remind(client)
    store=setup[1].state.domains['legal'].store
    with store.connect() as db:
        original=store.get(ref,db);original['data']['content_base64']='Y2hhbmdlZA=='
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(original['data']),ref))
    assert client.get(f"/api/legal/records/{row['id']}/archive-package").status_code==409
    post(client,f"/api/legal/records/{row['id']}/archive",completion(row),409)
    assert all(r['data']['status']=='open' for r in remind(client))


def test_upload_cannot_change_archived_or_superseded_contract(client):
    from urllib.parse import quote
    row=active(client);row=post(client,f"/api/legal/records/{row['id']}/complete",completion(row))
    response=client.post(f"/api/legal/records/{row['id']}/originals",content=b'test',headers={
        'content-type':'application/octet-stream','x-command-key':str(uuid4()),'x-record-version':str(row['version']),
        'x-file-name':'test.txt','x-change-reason':quote('不能改已完成记录')})
    assert response.status_code==409
    assert fresh(client,row)==row


def test_auth_csrf_and_read_only_tool_boundaries(client):
    row=plan(client)
    client.headers.pop('x-csrf-token')
    post(client,f"/api/legal/records/{row['id']}/reopen",completion(row),403)
    client.cookies.clear()
    assert client.get(f"/api/legal/records/{row['id']}/milestones").status_code==401
    assert client.get(f"/api/legal/records/{row['id']}/archive-package").status_code==401


def test_backup_restore_keeps_items_originals_and_archive(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup,restore
    root=data_root(tmp_path/'source','production',initialize=True);c,app=connect(root)
    from tests.test_flows import TEXT
    row=post(c,'/api/legal/intake',{'text':TEXT,'synthetic':False,'key':str(uuid4())});row=confirm(c,row)
    row=post(c,f"/api/legal/records/{row['id']}/plan",cmd(row,confirmed=True,reason='虚构生产模式测试',items=[item()]))
    row,ref=upload(c,row);row=act(c,row,evidence=[ref]);row=post(c,f"/api/legal/records/{row['id']}/complete",completion(row))
    remind(c)
    before=c.get(f"/api/legal/records/{row['id']}/archive-package");assert before.status_code==200
    package=tmp_path/'backup.zip';backup(root,package);restore(package,tmp_path/'restored')
    again,_=connect(tmp_path/'restored');assert fresh(again,row)==row
    after=again.get(f"/api/legal/records/{row['id']}/archive-package");assert after.status_code==200
    with ZipFile(BytesIO(before.content)) as a,ZipFile(BytesIO(after.content)) as b:
        for name in a.namelist():
            if name!='manifest.json':assert a.read(name)==b.read(name)


def test_document_original_in_contract_archive_and_plan_input_validation(client,tmp_path):
    import base64
    from tests.test_flows import TEXT
    from core.archive_verify import verify
    raw=TEXT.encode('utf-8')
    row=post(client,'/api/legal/documents/intake',{'filename':'虚构合同.txt','content_base64':base64.b64encode(raw).decode(),
        'synthetic':True,'key':str(uuid4())});row=confirm(client,row)
    path=f"/api/legal/records/{row['id']}/plan"
    for bad in [[],[item(kind='payable')],[item(amount='12.00')],[item(responsible=' ')],[item(notice_days=91)]]:
        post(client,path,cmd(row,confirmed=True,reason='虚构核对',items=bad),422)
    row=post(client,path,cmd(row,confirmed=True,reason='核对全文',items=[item()]))
    row,ref=upload(client,row);row=act(client,row,evidence=[ref]);row=post(client,f"/api/legal/records/{row['id']}/complete",completion(row))
    response=client.get(f"/api/legal/records/{row['id']}/archive-package");assert response.status_code==200
    with ZipFile(BytesIO(response.content)) as z:assert z.read('contract/original.txt')==raw
    out=tmp_path/'archive.zip';out.write_bytes(response.content);assert verify(out)['result']=='PASS'


def test_historical_amendment_evidence_damage_cannot_silently_close_followup(client,setup):
    from core.store import encoded
    row,old=upload(client,plan(client),'【测试资料】历史补充协议')
    row=post(client,f"/api/legal/records/{row['id']}/obligations/{row['data']['obligations'][0]['id']}/amend",
        cmd(row,item=item(),reason='依据补充协议更正',evidence=[old],confirmed=True))
    row,ref=upload(client,row)
    row=act(client,row,evidence=[ref]);row=act(client,row,index=1,evidence=[ref]);remind(client)
    store=setup[1].state.domains['legal'].store
    with store.connect() as db:
        o=store.get(old,db);o['data']['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(o['data']),old))
    assert all(r['data']['status']=='open' for r in remind(client))
    post(client,f"/api/legal/records/{row['id']}/complete",completion(row),409)
