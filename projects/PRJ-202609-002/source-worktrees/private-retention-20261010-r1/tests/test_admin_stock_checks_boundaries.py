"""Fictional boundary checks for the small admin stock read overlay."""
from copy import deepcopy
import json
import sqlite3
from uuid import uuid4

import pytest
from tests.conftest import setup, client  # noqa: F401
from tests.test_stock import opening, act, lot, BASE
from core.admin_stock_checks import admin_stock_checks, MAX_ITEMS, MAX_STOCK_ROWS
from core.store import encoded


def service(setup):
    return setup[1].state.domains['people_admin']


def ask(c):
    r=c.post('/api/agents/admin/ask',json={'question':'行政有哪些待办？','synthetic':True})
    assert r.status_code==200,r.text
    return r.json()


def token_tool(c,**extra):
    token=c.post('/api/tools/token/admin').json()['token']
    return c.post('/api/admin/tools/run',headers={'Authorization':'Bearer '+token},
                  json={'name':'admin.review_checks',**extra})


def test_direct_checks_tool_and_answer_share_native_stock_item(client):
    row=opening(client,'1')
    direct=client.get('/api/admin/checks');assert direct.status_code==200
    tool=token_tool(client);assert tool.status_code==200
    answer=ask(client)
    for items in (direct.json(),tool.json()['items'],answer['evidence']):
        match=[r for r in items if r.get('id')==row['id']]
        assert len(match)==1 and match[0]['kind']=='stock' and match[0]['source']=='stock'
        assert '补货' in match[0]['message']
    native=client.get(BASE+'/'+row['id']);assert native.status_code==200
    assert native.json()['item']['id']==row['id'] and native.json()['quantity']=='1'


def test_pending_stocktake_is_not_lost_when_quantity_is_sufficient(client):
    row=opening(client,'10')
    row=act(client,row,'count',reference='TEST-BOUNDARY-COUNT',lot_id=lot(row),counted='8')
    result=ask(client)
    match=next(item for item in result['evidence'] if item.get('id')==row['id'])
    assert match['kind']=='stock' and match['step']=='count' and '盘点' in match['message']
    assert client.get(BASE+'/'+row['id']).json()['quantity']=='10'


def test_existing_replenishment_is_followed_not_suggested_as_another_order(client):
    row=opening(client,'1')
    row=act(client,row,'replenish',reference='TEST-BOUNDARY-REPLENISH',quantity='9',code='TEST-BOUNDARY-ORDER',
            due='2026-09-20',estimated_unit_price='1',approval_reference='虚构补货建单确认')
    result=ask(client)
    match=next(item for item in result['evidence'] if item.get('id')==row['id'])
    assert '已有补货采购在办' in match['message']
    assert len(client.get(BASE+'/'+row['id']).json()['item']['data']['replenishment']['purchase_ids'])==1


@pytest.mark.parametrize('damage',['missing_original','corrupt_original','wrong_original_kind'])
def test_original_failure_is_actionable_not_empty_or_completed(client,setup,damage):
    row=opening(client,'1');host=service(setup)
    with host.admin.connect() as db:
        ref=row['data']['originals'][0]
        original=host.admin.get(ref,db)
        if damage=='missing_original':
            db.execute('UPDATE records SET id=? WHERE id=?',(str(uuid4()),ref))
        elif damage=='wrong_original_kind':
            db.execute("UPDATE records SET kind='document_archive_original' WHERE id=?",(ref,))
        else:
            value=deepcopy(original['data']);value['sha256']='0'*64
            db.execute('UPDATE records SET data=? WHERE id=?',(encoded(value),ref))
    result=ask(client)
    assert '没有发现需要跟进' not in result['answer']
    assert any(r.get('id')==row['id'] and r['step']=='review' for r in result['evidence'])
    assert '不能' in result['answer'] and '原记录' in result['answer']


@pytest.mark.parametrize('mode',['missing_source','wrong_identity'])
def test_source_unavailable_does_not_create_database_or_claim_no_tasks(client,setup,mode):
    host=service(setup)
    original_path=host.admin.path
    if mode=='missing_source':
        host.admin.path=original_path.parent/'absent-probe'/'test.sqlite3'
    else:
        with host.admin.connect() as db:db.execute("UPDATE identity SET domain='people'")
    try:
        result=token_tool(client);assert result.status_code==200,result.text
        assert result.json()['available'] is False and result.json()['items'][0]['kind']=='stock_status'
        answer=ask(client)
        assert '不能据此认定没有事项' in answer['answer'] and '没有发现需要跟进' not in answer['answer']
        if mode=='missing_source':assert not host.admin.path.exists()
    finally:
        host.admin.path=original_path


@pytest.mark.parametrize('field',['id','status','quantity','owner'])
def test_invalid_stock_facts_are_unknown_not_silently_omitted(client,setup,field):
    row=opening(client,'1');host=service(setup)
    with host.admin.connect() as db:
        value=deepcopy(row['data'])
        if field=='id':db.execute('UPDATE records SET id=? WHERE id=?',('not-a-uuid',row['id']))
        else:
            if field=='status':value['status']='completed'
            elif field=='quantity':value['lots'][0]['remaining']='NaN'
            else:value['lots'][0]['source']['id']=str(uuid4())
            db.execute('UPDATE records SET data=? WHERE id=?',(encoded(value),row['id']))
    projected=admin_stock_checks(host)
    assert projected['coverage_complete'] is False and projected['unreadable_records']==1
    assert projected['items'] and projected['items'][0]['step']=='review'


def test_many_native_objects_return_bounded_items_and_explicit_omission(client,setup):
    row=opening(client,'1');host=service(setup)
    with host.admin.connect() as db:
        for index in range(MAX_ITEMS+5):
            value=deepcopy(row['data']);value['code']='TEST-BOUND-'+str(index)
            value['lots']=[];value['history']=[];value['originals']=[]
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(str(uuid4()),'stock_item',1,encoded(value)))
    projected=admin_stock_checks(host)
    assert len(projected['items'])==MAX_ITEMS and projected['coverage_complete'] is False
    assert projected['items'][0]['kind']=='stock_status' and projected['omitted_records']>0


def test_record_read_budget_refuses_unbounded_inventory(client,setup):
    row=opening(client,'1');host=service(setup)
    with host.admin.connect() as db:
        for index in range(MAX_STOCK_ROWS):
            value=deepcopy(row['data']);value['code']='TEST-LIMIT-'+str(index)
            value['lots']=[];value['history']=[];value['originals']=[]
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(str(uuid4()),'stock_item',1,encoded(value)))
    projected=admin_stock_checks(host)
    assert projected['available'] is False and projected['omitted_records']==MAX_STOCK_ROWS+1
    assert projected['items'][0]['kind']=='stock_status'


def test_agent_projection_does_not_expose_raw_originals_lots_or_vendor_fields(client):
    row=opening(client,'1')
    projected=token_tool(client).json()
    payload=json.dumps(projected,ensure_ascii=False)
    assert row['data']['originals'][0] not in payload and lot(row) not in payload
    assert all(key not in payload for key in ('content_base64','sha256','filename','history','location','evidence_ids'))
    assert projected['mutated'] is False


def test_scoped_stock_checks_reject_missing_foreign_or_argument_tokens(client):
    opening(client,'1')
    assert client.post('/api/admin/tools/run',json={'name':'admin.review_checks'}).status_code==403
    foreign=client.post('/api/tools/token/people').json()['token']
    assert client.post('/api/admin/tools/run',headers={'Authorization':'Bearer '+foreign},json={'name':'admin.review_checks'}).status_code==403
    assert token_tool(client,arguments={'stock_id':str(uuid4())}).status_code==403
    csrf=client.headers.pop('x-csrf-token')
    assert client.post('/api/agents/admin/ask',json={'question':'行政有哪些待办？','synthetic':True}).status_code==403
    client.headers['x-csrf-token']=csrf


def test_session_revocation_during_native_read_prevents_result_return(client,setup,monkeypatch):
    opening(client,'1');app=setup[1]
    # Keep the actual reader and revoke only this fictional session after it returns.
    hub=app.state.agent_hub
    original=hub.read_tools.checks
    def revoke(domain):
        result=original(domain)
        app.state.auth.sessions.clear()
        return result
    monkeypatch.setattr(hub.read_tools,'checks',revoke)
    response=client.post('/api/agents/admin/ask',json={'question':'行政有哪些待办？','synthetic':True})
    assert response.status_code==401,response.text


def test_tool_revocation_after_native_check_does_not_return_stock_facts(client,setup,monkeypatch):
    opening(client,'1');app=setup[1]
    original=app.state.agent_hub.read_tools.checks
    def revoke(domain):
        result=original(domain)
        app.state.auth.sessions.clear()
        return result
    monkeypatch.setattr(app.state.agent_hub.read_tools,'checks',revoke)
    assert token_tool(client).status_code==403
