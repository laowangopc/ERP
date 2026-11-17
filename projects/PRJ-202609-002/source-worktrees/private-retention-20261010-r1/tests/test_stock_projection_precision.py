"""Exact follow-ups from independent review of the completed R1 overlay."""
from copy import deepcopy
from datetime import date
import pytest
from tests.conftest import setup, client  # noqa: F401
from tests.test_stock import opening, act, lot, item, proof
from core.admin_stock_checks import admin_stock_checks, MAX_ITEMS
from core.store import encoded, Conflict, Missing


@pytest.mark.parametrize('kind',['low_stock','count'])
def test_pending_due_preserves_native_historical_source_date(client,setup,kind):
    row=opening(client,'1' if kind=='low_stock' else '10')
    if kind=='count':
        row=act(client,row,'count',reference='TEST-PRECISION-COUNT',lot_id=lot(row),counted='8')
    host=setup[1].state.domains['people_admin']
    value=deepcopy(row['data'])
    if kind=='low_stock':
        value['created_on']='2026-09-10';value['replenishment']['due']='2026-09-10'
    else:value['count']['occurred_on']='2026-09-10'
    with host.admin.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(value),row['id']))
    projected=admin_stock_checks(host)
    current=next(item for item in projected['items'] if item.get('id')==row['id'])
    assert current['due']=='2026-09-10','Do not rewrite the native pending date to the check date.'


def test_omission_count_includes_the_space_used_by_the_overview_item(client,setup):
    from uuid import uuid4
    row=opening(client,'1');host=setup[1].state.domains['people_admin']
    with host.admin.connect() as db:
        for index in range(MAX_ITEMS):
            value=deepcopy(row['data']);value.update(code='TEST-PRECISION-'+str(index),lots=[],history=[],originals=[])
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(str(uuid4()),'stock_item',1,encoded(value)))
    projected=admin_stock_checks(host)
    shown=sum(item['kind']=='stock' for item in projected['items'])
    assert projected['items'][0]['kind']=='stock_status'
    assert projected['omitted_records']==MAX_ITEMS+1-shown


def test_duplicate_json_minimum_is_unknown_even_when_last_value_would_look_sufficient(client,setup):
    row=opening(client,'10');host=setup[1].state.domains['people_admin']
    malformed='{"minimum":"0",'+encoded(row['data'])[1:]
    with host.admin.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(malformed,row['id']))
    result=admin_stock_checks(host)
    assert result['coverage_complete'] is False and result['unreadable_records']==1
    assert result['items'] and result['items'][0]['step']=='review'
    reply=client.post('/api/agents/admin/ask',json={'question':'行政有哪些待办？','synthetic':True})
    assert reply.status_code==200 and '没有发现需要跟进' not in reply.json()['answer']


def test_actual_original_byte_content_failure_is_unknown_not_http_500(client,setup):
    row=opening(client,'1');host=setup[1].state.domains['people_admin']
    assert issubclass(Conflict,ValueError) and issubclass(Missing,ValueError)
    with host.admin.connect() as db:
        original=host.admin.get(row['data']['originals'][0],db)
        value=deepcopy(original['data']);value['content_base64']='!!!not-valid-base64!!!'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(value),original['id']))
    direct=client.get('/api/admin/checks')
    assert direct.status_code==200 and any(item.get('id')==row['id'] and item['step']=='review' for item in direct.json())
    token=client.post('/api/tools/token/admin').json()['token']
    tool=client.post('/api/admin/tools/run',headers={'Authorization':'Bearer '+token},json={'name':'admin.review_checks'})
    assert tool.status_code==200 and tool.json()['items']
    answer=client.post('/api/agents/admin/ask',json={'question':'行政有哪些待办？','synthetic':True})
    assert answer.status_code==200 and '不能核对' in answer.json()['answer']


def test_api_accepted_whitespace_label_is_normalized_for_display_not_marked_damaged(client,setup):
    row=proof(client,item(client,title='  测试\n打印纸  ',unit='  件  '))
    row=act(client,row,'opening',quantity='1',reference='TEST-PRECISION-LABEL',approval_reference='虚构核准')
    assert row['data']['title']=='测试\n打印纸' and row['data']['unit']=='件'
    result=admin_stock_checks(setup[1].state.domains['people_admin'])
    assert result['coverage_complete'] is True and result['items'][0]['step']=='low_stock'
    assert '测试 打印纸' in result['items'][0]['message']


def test_query_only_refuses_an_accidentally_writing_native_proof_reader(client,setup,monkeypatch):
    row=opening(client,'1');host=setup[1].state.domains['people_admin']
    before=host.admin.get(row['id'])
    def writing(owner,refs,db):db.execute("UPDATE records SET version=999 WHERE id=?",(row['id'],))
    monkeypatch.setattr(host.stock,'proof_check',writing)
    result=admin_stock_checks(host)
    assert result['available'] is False and result['items'][0]['kind']=='stock_status'
    assert host.admin.get(row['id'])==before
