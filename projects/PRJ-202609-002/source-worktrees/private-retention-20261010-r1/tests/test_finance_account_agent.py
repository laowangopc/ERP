"""Account/bank progress is a bounded read, not balance or payment advice."""
from copy import deepcopy
import json
import sqlite3
from uuid import uuid4

import pytest

from agents.semantic_intent import allowed_intents, route_deterministic
from core.store import encoded
from tests.test_agent_read_tools import choice
from tests.test_bank_import import BANK, CSV, body, change, close, imported, row
from tests.test_cashbook import action, draft, proof
from tests.test_finance_accounts import account, alter, selected_draft, selection
from tests.test_local_workflow_model import active_template, workbench
from tests.conftest import business_stores


TOOL = 'finance.account_summary'
ALIASES = ('账户汇总', '账户登记情况', '银行账户情况', '对账进度',
           '流水核对进度', '流水对账', '账户台账', '暂停账户有几个')


def projection(app):
    return app.state.agent_hub.read_tools.finance_account_summary()


def ask(c, question='账户登记情况和对账进度', **changes):
    response = c.post('/api/agents/finance/ask', json={
        'question': question, 'synthetic': True, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def snapshot(app):
    return [store.export() for store in business_stores(app).values()]


def private_free(value, *records):
    raw = json.dumps(value, ensure_ascii=False)
    for record in records:
        assert record['id'] not in raw
        for key in ('code', 'name', 'bank', 'match_key'):
            secret = record['data'].get(key)
            if secret:
                assert secret not in raw
    for key in ('tail', 'history', 'filename', 'content_base64', 'entry_id',
                'row_ids', 'account_id', 'originals', 'amount', 'fingerprint'):
        assert json.dumps(key) + ':' not in raw


def finished(c):
    a = account(c, name='测试私密账户名称', bank='测试私密银行名称')
    cash = action(c, proof(c, selected_draft(c, a, reference='BANK-001')), 'confirm')
    batch = c.post(BANK+'/imports', json=body(**selection(a))).json()
    assert batch['id']
    change(c, row(c, batch), 'match', entry_id=cash['id'], entry_version=cash['version'])
    return a, cash, close(c, batch)


def test_owner_answer_and_scoped_tool_share_current_counts(client, setup):
    a = account(client)
    before = snapshot(setup[1])
    answer = ask(client)
    assert answer['tool_call']['name'] == TOOL
    token = client.post('/api/tools/token/finance').json()['token']
    response = client.post('/api/finance/tools/run', json={'name': TOOL},
                           headers={'Authorization': 'Bearer '+token})
    assert response.status_code == 200, response.text
    assert answer['account_summary'] == response.json()
    assert answer['account_summary']['summary']['registered_accounts'] == 1
    assert answer['mutated'] is False and answer['requires_human_confirmation'] is True
    assert answer['model_summary'] is None and answer['next_steps']
    assert snapshot(setup[1]) == before
    private_free(answer, a)


def test_empty_is_not_bank_balance_or_whole_business_completion(client, setup):
    old = draft(client, account='测试旧别名账户')
    before = snapshot(setup[1])
    result = projection(setup[1])
    assert result['available'] is True
    s = result['summary']
    assert s['registered_accounts'] == s['statement_batches'] == s['statement_rows'] == 0
    assert s['coverage_complete'] is True
    reply = ask(client)
    assert '不代表' in reply['answer'] and '余额' in reply['warnings'][0]
    assert snapshot(setup[1]) == before
    private_free(result, old)


def test_active_paused_unknown_counts_and_private_details(client, setup):
    a = account(client, name='测试私密甲账户')
    b = alter(client, account(client, name='测试私密乙账户'), 'pause')
    c = account(client, name='测试异常状态账户')
    store = setup[1].state.cashbook.store
    with store.connect() as db:
        data = deepcopy(c['data']); data['status'] = 'private-unknown-state'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), c['id']))
    before = snapshot(setup[1])
    result = projection(setup[1]); s = result['summary']
    assert (s['registered_accounts'], s['active_accounts'], s['paused_accounts'],
            s['unknown_account_status']) == (3, 1, 1, 1)
    assert s['coverage_complete'] is False
    assert 'private-unknown-state' not in json.dumps(result)
    assert snapshot(setup[1]) == before
    private_free(result, a, b, c)


def test_preview_is_not_uploaded_and_pending_import_requires_review(client, setup):
    assert client.post(BANK+'/preview', json=body()).status_code == 200
    assert projection(setup[1])['summary']['statement_batches'] == 0
    batch = imported(client)
    before = snapshot(setup[1])
    result = projection(setup[1]); s = result['summary']
    assert (s['statement_batches'], s['statement_rows'], s['checked_batches'],
            s['closed_current_batches'], s['needs_review_batches'], s['unreadable_batches']) == (1, 1, 1, 0, 1, 0)
    assert s['coverage_complete'] is True
    assert snapshot(setup[1]) == before
    private_free(result, batch)


def test_close_is_current_after_rename_and_pause(client, setup):
    a, cash, batch = finished(client)
    a = alter(client, a, 'rename', name='测试改名后账户')
    a = alter(client, a, 'pause')
    before = snapshot(setup[1])
    result = projection(setup[1]); s = result['summary']
    assert (s['paused_accounts'], s['checked_batches'], s['closed_current_batches'],
            s['needs_review_batches']) == (1, 1, 1, 0)
    assert snapshot(setup[1]) == before
    private_free(result, a, cash, batch)


def test_changed_cash_original_invalidates_closed_summary(client, setup):
    a, cash, batch = finished(client)
    store = setup[1].state.cashbook.store
    with store.connect() as db:
        original = store.get(cash['data']['originals'][0], db)
        data = deepcopy(original['data']); data['sha256'] = '0'*64
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), original['id']))
    before = snapshot(setup[1])
    result = projection(setup[1]); s = result['summary']
    assert s['closed_current_batches'] == 0 and s['needs_review_batches'] == 1
    assert snapshot(setup[1]) == before
    private_free(result, a, cash, batch, original)


def test_missing_row_is_unreadable_not_complete_or_zero_data(client, setup):
    batch = imported(client)
    store = setup[1].state.cashbook.store
    with store.connect() as db:
        data = deepcopy(batch['data']); data['row_ids'] = [str(uuid4())]
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), batch['id']))
    before = snapshot(setup[1])
    result = projection(setup[1]); s = result['summary']
    assert s['statement_batches'] == s['statement_rows'] == 1
    assert s['checked_batches'] == s['closed_current_batches'] == 0
    assert s['unreadable_batches'] == 1 and s['coverage_complete'] is False
    assert snapshot(setup[1]) == before


@pytest.mark.parametrize('fault', ['no-accounts', 'no-bank', 'bad-json', 'wrong-identity', 'missing-db'])
def test_unavailable_does_not_invent_empty_summary(client, setup, monkeypatch, fault):
    cashbook = setup[1].state.cashbook
    if fault == 'no-accounts': monkeypatch.setattr(cashbook, 'accounts', None)
    elif fault == 'no-bank': monkeypatch.setattr(cashbook, 'bank', None)
    elif fault == 'missing-db': monkeypatch.setattr(cashbook.store, 'path', cashbook.store.root/'not-created.sqlite3')
    else:
        a = account(client)
        with cashbook.store.connect() as db:
            if fault == 'bad-json': db.execute('UPDATE records SET data=? WHERE id=?', ('PRIVATE_BAD_JSON', a['id']))
            else: db.execute('UPDATE identity SET domain=?', ('people:cashbook',))
    result = projection(setup[1])
    assert result['available'] is False and result['summary'] is None
    assert result['items'] == [] and '不代表' in result['message']
    assert 'PRIVATE_BAD_JSON' not in json.dumps(result)
    assert not (cashbook.store.root/'not-created.sqlite3').exists()


def test_batch_bound_marks_omitted_not_fully_reviewed(client, setup, monkeypatch):
    import core.finance_account_summary as module
    monkeypatch.setattr(module, 'MAX_BATCHES', 1)
    imported(client)
    imported(client, CSV.replace('BANK-001', 'BANK-002'))
    result = projection(setup[1]); s = result['summary']
    assert (s['statement_batches'], s['checked_batches'], s['omitted_batches']) == (2, 1, 1)
    assert s['coverage_complete'] is False and s['closed_current_batches'] == 0
    assert '未核对' in ask(client)['answer']


def test_global_row_bound_protects_native_usage_scan(client, setup, monkeypatch):
    import core.finance_account_summary as module
    monkeypatch.setattr(module, 'MAX_ROWS', 1)
    imported(client)
    imported(client, CSV.replace('BANK-001', 'BANK-002'))
    monkeypatch.setattr(setup[1].state.cashbook.bank, 'detail', lambda *args: pytest.fail('over-budget native scan'))
    s = projection(setup[1])['summary']
    assert (s['statement_batches'], s['statement_rows'], s['checked_batches'], s['omitted_batches']) == (2, 2, 0, 2)
    assert s['coverage_complete'] is False


def test_native_read_connection_is_read_only_and_no_scan_or_commands(client, setup, monkeypatch):
    imported(client)
    cashbook = setup[1].state.cashbook
    native = cashbook.bank.detail
    seen = []
    def detail(identifier, db):
        assert db.execute('PRAGMA query_only').fetchone()[0] == 1
        assert db.in_transaction
        with pytest.raises(sqlite3.OperationalError):
            db.execute('INSERT INTO identity VALUES(?)', ('forbidden-write',))
        seen.append(identifier)
        return native(identifier, db)
    def fail(*args, **kwargs): pytest.fail('query must not mutate or run a reminder scan')
    monkeypatch.setattr(cashbook.bank, 'detail', detail)
    monkeypatch.setattr(cashbook.store, 'command', fail)
    monkeypatch.setattr(type(setup[1].state.reminders.domains['finance']), 'scan', fail)
    before = snapshot(setup[1])
    assert projection(setup[1])['summary']['checked_batches'] == 1
    assert len(seen) == 1 and snapshot(setup[1]) == before


@pytest.mark.parametrize('question', ALIASES)
def test_alias_is_deterministic_without_model_data_or_calls(tmp_path, question):
    calls = []
    c, app = workbench(tmp_path, lambda r: calls.append(r) or choice(TOOL))
    a = account(c)
    before = snapshot(app)
    answer = ask(c, question)
    assert answer['tool_call']['name'] == TOOL
    assert answer['mode'] == 'deterministic-local' and not calls
    assert route_deterministic('finance', question)['intent'] == TOOL
    assert snapshot(app) == before
    private_free(answer, a)


def test_optional_model_only_selects_name_never_receives_ledger_or_rewrites(tmp_path):
    calls = []
    c, app = workbench(tmp_path, lambda r: calls.append(json.loads(r.content)) or choice(TOOL))
    a = account(c, name='测试不能发送到模型的账户')
    imported(c)
    before = snapshot(app)
    answer = ask(c, '帮我查看资金资料核实到哪一步了')
    assert answer['tool_call']['name'] == TOOL and answer['mode'] == 'local-model-read-tool'
    assert len(calls) == 1 and answer['model_summary'] is None
    decision_input = json.loads(calls[0]['messages'][1]['content'])
    assert set(decision_input) == {'domain', 'question', 'has_selected_case', 'allowed_tools'}
    assert TOOL in decision_input['allowed_tools']
    private_free(calls, a)
    assert 'statement_batches' not in json.dumps(calls)
    assert answer['account_summary']['summary']['statement_batches'] == 1
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', ['legal', 'people', 'admin'])
def test_other_domains_cannot_select_or_call_account_tool(client, domain):
    assert TOOL not in allowed_intents(domain)
    assert route_deterministic(domain, '账户汇总和对账进度')['intent'] != TOOL
    token = client.post('/api/tools/token/'+domain).json()['token']
    assert client.post('/api/finance/tools/run', json={'name': TOOL},
                       headers={'Authorization': 'Bearer '+token}).status_code == 403
    assert client.post('/api/'+domain+'/tools/run', json={'name': TOOL},
                       headers={'Authorization': 'Bearer '+token}).status_code == 403


def test_selected_case_is_not_replaced_by_global_account_query(tmp_path):
    calls = []
    c, app = workbench(tmp_path, lambda r: calls.append(json.loads(r.content)) or choice(TOOL))
    template = active_template(c, 'finance')
    response = c.post('/api/workflows/finance/cases', json={
        'key': str(uuid4()), 'template_id': template['id'],
        'title': '测试指定办理记录', 'materials': {}, 'synthetic': True})
    assert response.status_code == 200, response.text
    selected = response.json()
    answer = ask(c, '对账进度', case_id=selected['id'])
    assert answer['tool_call']['name'] == 'finance.workflow_status'
    assert TOOL not in allowed_intents('finance', has_case=True)
    for call in calls:
        if 'allowed_tools' in call['messages'][1]['content']:
            assert TOOL not in json.loads(call['messages'][1]['content'])['allowed_tools']
    assert 'account_summary' not in answer


@pytest.mark.parametrize('arguments,query', [({'account_id': str(uuid4())}, ''),
                                            ({}, '?account_id=private'), ({}, '?limit=1')])
def test_model_arguments_and_query_parameters_are_rejected(client, arguments, query):
    token = client.post('/api/tools/token/finance').json()['token']
    assert client.post('/api/finance/tools/run'+query,
                       json={'name': TOOL, 'arguments': arguments},
                       headers={'Authorization': 'Bearer '+token}).status_code == 403


def test_cookie_only_csrf_and_logout_boundaries(client):
    assert client.post('/api/finance/tools/run', json={'name': TOOL}).status_code == 403
    csrf = client.headers.pop('x-csrf-token')
    assert client.post('/api/agents/finance/ask', json={'question': '账户汇总', 'synthetic': True}).status_code == 403
    client.headers['x-csrf-token'] = csrf
    token = client.post('/api/tools/token/finance').json()['token']
    assert client.post('/api/logout').status_code == 200
    assert client.post('/api/finance/tools/run', json={'name': TOOL},
                       headers={'Authorization': 'Bearer '+token}).status_code == 403
