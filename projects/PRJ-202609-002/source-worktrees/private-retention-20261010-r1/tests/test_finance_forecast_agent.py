"""Real synthetic finance agent routes, no model-facing money, no business writes or false-zero answers."""
from copy import deepcopy
import importlib
import json
from uuid import uuid4
import httpx
import pytest
from core.store import encoded
from agents.semantic_intent import allowed_intents,route_deterministic
from tests.test_finance_forecast import ready,reopen
from tests.test_finance_planning import plan
from tests.test_cashbook import confirmed
from tests.test_finance_account_agent import snapshot
from tests.test_local_workflow_model import workbench
from tests.test_agent_read_tools import choice

TOOL='finance.funds_forecast'

def ask(client,question='未来三个月资金够不够',**extra):
    response=client.post('/api/agents/finance/ask',json={'question':question,'synthetic':True,**extra})
    assert response.status_code==200,response.text
    return response.json()

def fund(client):
    balance=ready(client)
    plan(client,inflow='500',outflow='2000')
    plan(client,period='2026-10',inflow='0',outflow='100')
    income=confirmed(client,direction='receipt',amount='500',reference='SYN-PRIVATE-income')
    payment=confirmed(client,amount='200',reference='SYN-PRIVATE-payment')
    return balance,income,payment

def private_free(value,*records):
    raw=json.dumps(value,ensure_ascii=False)
    for row in records:
        assert row['id'] not in raw
        for reference in row['data'].get('originals',[]):assert reference not in raw
    for key in ('filename','content_base64','basis_reference','entry_id','account_id','originals','history','fingerprint','actor','reference'):
        assert json.dumps(key)+':' not in raw
    assert 'SYN-PRIVATE-' not in raw

def test_owner_answer_uses_current_projection_and_exact_no_write_snapshot(client,setup):
    rows=fund(client);before=snapshot(setup[1]);reply=ask(client)
    tool=reply['funds_forecast'];assert reply['tool_call']['name']==TOOL
    assert reply['mutated'] is False and reply['model_summary'] is None
    assert tool['available'] and not tool['complete'] and tool['months']==3
    assert [row['ending_balance'] for row in tool['items']]==['-500.00','-600.00',None]
    assert tool['first_gap']=={'period':'2026-09','amount':'500.00'}
    assert '2026-09' in reply['answer'] and '500.00 元' in reply['answer'] and '不能' in reply['answer']
    assert snapshot(setup[1])==before;private_free(reply,*rows)

def test_missing_opening_is_not_money_zero_or_sufficient(client,setup):
    plan(client,inflow='0',outflow='0');before=snapshot(setup[1]);reply=ask(client)
    assert reply['funds_forecast']['initial_balance'] is None
    assert all(row['ending_balance'] is None for row in reply['funds_forecast']['items'])
    assert '不能判断资金是否足够' in reply['answer'] and '暂未推算出资金缺口' not in reply['answer']
    assert snapshot(setup[1])==before

def test_explicit_zero_is_known_and_completed_plan_is_not_bank_promise(client,setup):
    ready(client,balance='0');plan(client,inflow='0',outflow='0')
    before=snapshot(setup[1]);reply=ask(client,'未来1个月资金够不够')
    assert reply['funds_forecast']['complete'] and reply['funds_forecast']['initial_balance']=='0.00'
    assert reply['funds_forecast']['items'][0]['ending_balance']=='0.00'
    assert '到账承诺' in reply['answer'] and snapshot(setup[1])==before

def test_owner_text_selects_two_months_and_future_opening_remains_missing(client):
    fund(client);reply=ask(client,'2026-10起未来两个月资金预测')
    assert reply['funds_forecast']['start_period']=='2026-10' and reply['funds_forecast']['months']==2
    assert reply['funds_forecast']['opening_state']=='missing'
    assert reply['funds_forecast']['initial_balance'] is None

def test_reopen_and_plan_change_recompute_instead_of_using_old_answer(client,setup):
    balance,*_=fund(client);old=ask(client)
    reopen(client,balance);before=snapshot(setup[1]);new=ask(client)
    assert old['funds_forecast']['initial_balance']=='1000.00' and new['funds_forecast']['initial_balance'] is None
    assert new['funds_forecast']['opening_state']=='draft' and snapshot(setup[1])==before

def test_changed_original_is_unknown_without_leaking_raw_error(client,setup):
    balance,*_=fund(client);store=setup[1].state.cashbook.store
    with store.connect() as db:
        row=store.get(balance['data']['originals'][0],db);data=deepcopy(row['data']);data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),row['id']))
    before=snapshot(setup[1]);reply=ask(client)
    assert reply['funds_forecast']['opening_state']=='needs_review' and reply['funds_forecast']['initial_balance'] is None
    assert snapshot(setup[1])==before;private_free(reply,balance,row)

def test_changed_cash_evidence_blocks_complete_forecast(client,setup):
    _,_,cash=fund(client);store=setup[1].state.cashbook.store
    with store.connect() as db:
        row=store.get(cash['data']['originals'][0],db);data=deepcopy(row['data']);data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),row['id']))
    before=snapshot(setup[1]);reply=ask(client)
    assert reply['funds_forecast']['items'][0]['cash_evidence_needs_review']==1
    assert reply['funds_forecast']['items'][0]['ending_balance'] is None
    assert snapshot(setup[1])==before;private_free(reply,cash,row)

def test_scoped_tool_has_fixed_default_and_rejects_model_arguments(client,setup):
    fund(client);before=snapshot(setup[1]);token=client.post('/api/tools/token/finance').json()['token']
    headers={'Authorization':'Bearer '+token}
    good=client.post('/api/finance/tools/run',json={'name':TOOL},headers=headers)
    assert good.status_code==200 and good.json()['months']==6
    for args in ({'months':3},{'start_period':'2026-09'},{'balance':'999999'}, {'path':'../people'}):
        assert client.post('/api/finance/tools/run',json={'name':TOOL,'arguments':args},headers=headers).status_code==403
    assert client.post('/api/finance/tools/run?months=3',json={'name':TOOL},headers=headers).status_code==403
    assert client.post('/api/legal/tools/run',json={'name':TOOL},headers=headers).status_code==403
    assert client.post('/api/finance/tools/run',json={'name':TOOL}).status_code==403
    assert snapshot(setup[1])==before
    assert client.post('/api/logout').status_code==200
    assert client.post('/api/finance/tools/run',json={'name':TOOL},headers=headers).status_code==403

def test_preview_and_execution_use_same_window_and_bad_window_reads_nothing(client,setup,monkeypatch):
    service=setup[1].state.finance_forecast
    def forbidden(*args):raise AssertionError('Ambiguous owner window must not read any business projection')
    monkeypatch.setattr(service,'project',forbidden)
    question='2026-09至2026-11未来六个月资金预测'
    preview=client.post('/api/agents/finance/intent',json={'question':question,'synthetic':True})
    assert preview.status_code==200 and preview.json()['needs_clarification'] and not preview.json()['model_used']
    response=client.post('/api/agents/finance/ask',json={'question':question,'synthetic':True})
    assert response.status_code==422

@pytest.mark.parametrize('question',['资金预测和账户汇总','现金流预测和费用分析','资金缺口和发票收件箱'])
def test_independent_topics_require_selection_before_any_projection(client,setup,monkeypatch,question):
    def forbidden(*args):raise AssertionError('Mixed topics must not read finance balances')
    monkeypatch.setattr(setup[1].state.finance_forecast,'project',forbidden)
    reply=ask(client,question)
    assert reply['mode']=='clarification-local' and TOOL in reply['candidate_intents']
    assert reply['tool_call'] is None and reply['evidence']==[]

@pytest.mark.parametrize('question',['滚动资金计划','资金预测','资金缺口','资金够不够','钱够不够','现金流预测','多月资金预测'])
def test_specific_forecast_aliases_do_not_become_spending_or_write_intents(question):
    result=route_deterministic('finance',question)
    assert result['intent']==TOOL and not result['needs_clarification']
    assert TOOL in allowed_intents('finance') and TOOL not in allowed_intents('finance',has_case=True)
    for domain in ('people','legal','admin'):assert TOOL not in allowed_intents(domain)

def test_local_model_may_choose_name_but_never_receives_balance_or_rewrites_answer(tmp_path):
    calls=[]
    def responder(request):calls.append(json.loads(request.content));return choice(TOOL)
    client,app=workbench(tmp_path,responder);rows=fund(client);before=snapshot(app)
    reply=ask(client,'公司的周转余量怎么样')
    assert len(calls)==1 and reply['tool_call']['name']==TOOL and reply['mode']=='local-model-read-tool'
    assert reply['model_summary'] is None and snapshot(app)==before
    model_text=json.dumps(calls,ensure_ascii=False)
    assert '1000.00' not in model_text and '500.00' not in model_text and 'SYN-PRIVATE-' not in model_text
    for row in rows:assert row['id'] not in model_text
    assert '资金数字' in reply['data_boundary']

def test_model_supplied_selection_or_money_is_not_accepted(tmp_path):
    def responder(request):
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({
            'tool':TOOL,'focus':None,'confidence':'high','months':12,'balance':'999999.99'})}}]})
    client,app=workbench(tmp_path,responder)
    before=snapshot(app);reply=ask(client,'公司的周转余量怎么样')
    assert reply.get('funds_forecast') is None and snapshot(app)==before

def test_native_read_attempted_write_is_refused_by_readonly_transaction(client,setup,monkeypatch):
    module=importlib.import_module('core.finance_forecast_summary')
    service=setup[1].state.finance_forecast;before=snapshot(setup[1])
    def writing(start,months,db):db.execute('DELETE FROM records')
    monkeypatch.setattr(service,'project',writing)
    result=module.funds_forecast_summary(service,'2026-09',3)
    assert not result['available'] and result['initial_balance'] is None
    assert snapshot(setup[1])==before

def test_window_budget_overflow_is_unavailable_not_zero_and_does_not_read_origins(client,setup,monkeypatch):
    module=importlib.import_module('core.finance_forecast_summary');fund(client)
    monkeypatch.setattr(module,'MAX_CASH_RECORDS',0)
    before=snapshot(setup[1]);reply=ask(client)
    assert not reply['funds_forecast']['available'] and reply['funds_forecast']['initial_balance'] is None
    assert '不代表' in reply['answer'] and snapshot(setup[1])==before

def test_identity_mismatch_does_not_return_other_store_data(client,setup):
    module=importlib.import_module('core.finance_forecast_summary');service=setup[1].state.finance_forecast
    with service.store.connect() as db:db.execute("UPDATE identity SET domain='legal'")
    before=service.store.export();result=module.funds_forecast_summary(service,'2026-09',3)
    assert not result['available'] and service.store.export()==before

def test_missing_projection_and_missing_database_are_unavailable_not_created(tmp_path,client,setup,monkeypatch):
    module=importlib.import_module('core.finance_forecast_summary')
    assert not module.funds_forecast_summary(None,'2026-09',3)['available']
    service=setup[1].state.finance_forecast;missing=tmp_path/'absent.sqlite3'
    monkeypatch.setattr(service.store,'path',missing)
    assert not module.funds_forecast_summary(service,'2026-09',3)['available'] and not missing.exists()

def test_extra_owner_write_arguments_and_no_csrf_are_rejected(client,setup):
    before=snapshot(setup[1])
    assert client.post('/api/agents/finance/ask',json={'question':'资金预测','synthetic':True,'balance':'1000'}).status_code==422
    token=client.headers.pop('x-csrf-token')
    assert client.post('/api/agents/finance/ask',json={'question':'资金预测','synthetic':True}).status_code==403
    client.headers['x-csrf-token']=token;assert snapshot(setup[1])==before
