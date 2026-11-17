"""Source-bound local-model contract fact suggestions never confirm business facts."""
import base64
from copy import deepcopy
from datetime import date
from hashlib import sha256
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD

TEXT = ('【测试资料】\n办公服务协议\n甲方：测试采购方有限公司\n乙方：测试交付方有限公司\n'
        '合同总价人民币 12,600.00 元，预付款人民币 3,000.00 元。\n'
        '乙方于2026年11月30日之前交付办公材料。\n'
        '争议提交约定机构处理。')
FACTS = [
    {'field': 'title', 'quote': '办公服务协议', 'line': 2},
    {'field': 'party', 'quote': '测试交付方有限公司', 'line': 4},
    {'field': 'amount', 'quote': '12,600.00', 'line': 5},
    {'field': 'due', 'quote': '2026年11月30日', 'line': 6},
    {'field': 'obligation', 'quote': '交付办公材料', 'line': 6},
]


def completion(value):
    content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return httpx.Response(200, json={'choices':[{'message':{'content':content}}]})


def setup_workbench(tmp_path, answer=None, *, configured=True, mode='synthetic-only', responder=None):
    root = tmp_path / 'run'
    if mode == 'production':
        data_root(root, mode, initialize=True)
    else:
        root.mkdir(parents=True)
        (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    seen = []

    def respond(request):
        seen.append(request)
        return responder(request) if responder else completion(answer if answer is not None else {'candidates':FACTS})

    options = {'local_model_origin':'http://127.0.0.1:19437', 'local_model_id':'local/Qwen3-8B',
               'local_model_transport':httpx.MockTransport(respond)} if configured else {}
    app = create_app(root, password=PASSWORD, mode=mode, today=lambda:date(2026,10,9), **options)
    client = TestClient(app, base_url='http://127.0.0.1')
    csrf = client.post('/api/login', json={'username':'admin','password':PASSWORD}).json()['csrf']
    client.headers['x-csrf-token'] = csrf
    return client, app, seen


def contract(client, *, text=TEXT, document=False, mode='synthetic-only'):
    data = {'key':str(uuid4()), 'synthetic':mode!='production'}
    if document:
        data.update(filename='synthetic-contract.txt', content_base64=base64.b64encode(text.encode('utf-8')).decode('ascii'))
        response = client.post('/api/legal/documents/intake', json=data)
    else:
        response = client.post('/api/legal/intake', json={**data,'text':text})
    assert response.status_code == 200, response.text
    return response.json()


def query(client, row, **changes):
    payload = {'version':row['version'], 'source_sha256':row['data']['source_sha256'],
               'confirmed_local_processing':True, **changes}
    return client.post(f"/api/legal/records/{row['id']}/fact-candidates", json=payload)


@pytest.mark.parametrize('mode', ['synthetic-only','production'])
def test_unlabelled_contract_gets_located_candidates_without_mutation(tmp_path, mode):
    client, app, seen = setup_workbench(tmp_path, mode=mode)
    row = contract(client, mode=mode, document=True)
    store = app.state.domains['legal'].store
    before = store.export()
    assert row['data']['candidates'] == {}
    response = query(client, row)
    assert response.status_code == 200, response.text
    reply = response.json()
    assert reply['schema'] == 'legal-fact-candidates/1'
    assert reply['mutated'] is False and reply['requires_human_confirmation'] is True
    assert reply['record_id'] == row['id'] and reply['version'] == row['version']
    assert reply['source_sha256'] == sha256(TEXT.encode('utf-8')).hexdigest()
    assert [fact['value'] for fact in reply['candidates']] == [
        '办公服务协议','测试交付方有限公司','12600.00','2026-11-30','交付办公材料']
    for fact in reply['candidates']:
        assert TEXT[fact['start']:fact['end']] == fact['quote']
        assert fact['method'] == 'same-host-model-source-validated'
        assert fact['locator']['part'] == 'text'
        assert fact['locator']['line'] == fact['line']
        assert 'confidence' not in fact
    assert store.export() == before
    assert len(seen) == 1 and str(seen[0].url) == 'http://127.0.0.1:19437/v1/chat/completions'
    sent = json.loads(seen[0].content)
    assert row['id'] not in json.dumps(sent, ensure_ascii=False)
    assert 'content_base64' not in json.dumps(sent)
    source = json.loads(sent['messages'][1]['content'])
    assert source['lines'][1] == {'line':2,'text':'办公服务协议'}
    assert store.get(row['id'])['data']['fields'] is None


def test_multiple_parties_and_amounts_are_options_not_automatic_choices(tmp_path):
    facts = FACTS + [{'field':'party','quote':'测试采购方有限公司','line':3},
                     {'field':'amount','quote':'3,000.00','line':5}]
    client, app, _ = setup_workbench(tmp_path, {'candidates':facts})
    row = contract(client)
    result = query(client,row)
    assert result.status_code == 200, result.text
    values = result.json()['candidates']
    assert [item['value'] for item in values if item['field']=='amount'] == ['12600.00','3000.00']
    assert all(item['requires_owner_selection'] is True for item in values)
    assert app.state.domains['legal'].store.get(row['id']) == row


@pytest.mark.parametrize('quote,value', [('100','100.00'),('100.5','100.50'),('1,234.56','1234.56')])
def test_amount_normalization_is_derived_from_the_cited_source(tmp_path, quote, value):
    text = '【测试资料】\n服务合同总价人民币 '+quote+' 元。'
    client, _, _ = setup_workbench(tmp_path, {'candidates':[{'field':'amount','quote':quote,'line':2}]})
    row = contract(client,text=text)
    result = query(client,row)
    assert result.status_code == 200, result.text
    assert result.json()['candidates'][0]['value'] == value


@pytest.mark.parametrize('quote', ['2026年11月30日','2026-11-30','2026/11/30'])
def test_dates_are_validated_from_literal_dates_not_inferred_durations(tmp_path, quote):
    text = '【测试资料】\n约定于'+quote+'交付办公用品。'
    client, _, _ = setup_workbench(tmp_path, {'candidates':[{'field':'due','quote':quote,'line':2}]})
    row = contract(client,text=text)
    result = query(client,row)
    assert result.status_code == 200, result.text
    assert result.json()['candidates'][0]['value'] == '2026-11-30'


@pytest.mark.parametrize('decision', [
    {'candidates':[{'field':'title','quote':'不存在的名称','line':2}]},
    {'candidates':[{'field':'title','quote':'办公服务协议','line':3}]},
    {'candidates':[{'field':'title','quote':'办公服务协议','line':True}]},
    {'candidates':[{'field':'title','quote':'办公服务协议','line':0}]},
    {'candidates':[{'field':'title','quote':'办公服务协议','line':2,'value':'伪造值'}]},
    {'candidates':[{'field':'bank_account','quote':'办公服务协议','line':2}]},
    {'candidates':FACTS,'confirmed':True},
    {'candidates':'not-a-list'},
    {'candidates':[FACTS[0]]*2},
    {'candidates':FACTS*5},
    {'candidates':[{'field':'obligation','quote':'','line':6}]},
    '{"candidates":[],"candidates":[]}',
    'not JSON',
])
def test_invalid_model_output_is_rejected_without_partial_or_business_success(tmp_path, decision):
    client, app, _ = setup_workbench(tmp_path, decision)
    row = contract(client)
    before = app.state.domains['legal'].store.export()
    response = query(client,row)
    assert response.status_code == 503, response.text
    assert app.state.domains['legal'].store.export() == before
    assert '不存在的名称' not in response.text and 'bank_account' not in response.text


@pytest.mark.parametrize('text,field,quote', [
    ('合同价款为 USD 100 美元。','amount','100'),
    ('预定价款人民币 1,23.45 元。','amount','1,23.45'),
    ('合同价款人民币 1.234 元。','amount','1.234'),
    ('合同价款人民币 -100 元。','amount','100'),
    ('于2026年02月30日交付。','due','2026年02月30日'),
    ('于签订后三十日内交付。','due','三十日'),
])
def test_invalid_money_currency_and_dates_do_not_become_business_values(tmp_path, text, field, quote):
    client, app, _ = setup_workbench(tmp_path, {'candidates':[{'field':field,'quote':quote,'line':2}]})
    row = contract(client,text='【测试资料】\n'+text)
    before = app.state.domains['legal'].store.export()
    response = query(client,row)
    assert response.status_code == 503, response.text
    assert app.state.domains['legal'].store.export() == before


def test_no_evidence_is_manual_review_not_all_facts_found(tmp_path):
    client, app, _ = setup_workbench(tmp_path, {'candidates':[]})
    row = contract(client)
    response = query(client,row)
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'manual-review'
    assert response.json()['candidates'] == []
    assert app.state.domains['legal'].store.get(row['id']) == row


def test_unconfigured_model_preserves_manual_confirmation_path(tmp_path):
    client, app, seen = setup_workbench(tmp_path, configured=False)
    row = contract(client)
    response = query(client,row)
    assert response.status_code == 503, response.text
    assert seen == []
    confirmed = client.post(f"/api/legal/records/{row['id']}/confirm",json={
        'key':str(uuid4()),'version':row['version'],'confirmed':True,'title':'办公服务协议',
        'party':'测试交付方有限公司','amount':'12600.00','due':'2026-11-30','obligation':'交付办公材料'})
    assert confirmed.status_code == 200, confirmed.text


@pytest.mark.parametrize('changes', [{'confirmed_local_processing':False},
                                     {'source_sha256':'0'*64}, {'version':999}])
def test_explicit_owner_choice_and_exact_source_version_are_required(tmp_path, changes):
    client, _, seen = setup_workbench(tmp_path)
    row = contract(client)
    response = query(client,row,**changes)
    assert response.status_code == (422 if changes.get('confirmed_local_processing') is False else 409), response.text
    assert seen == []


@pytest.mark.parametrize('corruption', ['text','original'])
def test_corrupt_source_or_original_is_refused_before_model(tmp_path, corruption):
    client, app, seen = setup_workbench(tmp_path)
    row = contract(client,document=True)
    store = app.state.domains['legal'].store
    with store.connect() as db:
        data = deepcopy(row['data'])
        if corruption=='text': data['source'] += '\n伪造条款'
        else: data['source_document']['content_base64'] = base64.b64encode(b'altered').decode('ascii')
        db.execute('UPDATE records SET data=? WHERE id=?',(json.dumps(data,ensure_ascii=False),row['id']))
    assert query(client,row).status_code == 409
    assert seen == []


def test_source_change_during_model_call_invalidates_entire_response(tmp_path):
    holder = {}
    def responder(_):
        row,store = holder['row'],holder['store']
        store.change(row['id'],row['version'],'test.fixture_updated',str(uuid4()),{},
                     lambda current,db:{**current['data'],'fixture_revision':1})
        return completion({'candidates':FACTS})
    client, app, _ = setup_workbench(tmp_path,responder=responder)
    row = contract(client)
    holder.update(row=row,store=app.state.domains['legal'].store)
    response = query(client,row)
    assert response.status_code == 409, response.text
    assert holder['store'].get(row['id'])['version'] == row['version']+1
    assert holder['store'].get(row['id'])['data']['fields'] is None


@pytest.mark.parametrize('boundary', ['logout','csrf','bearer'])
def test_read_inference_endpoint_requires_owner_session_and_csrf(tmp_path,boundary):
    client, app, seen = setup_workbench(tmp_path)
    row = contract(client)
    if boundary=='logout':
        client.post('/api/logout')
    elif boundary=='csrf':
        client.headers['x-csrf-token'] = ''
    else:
        token = client.post('/api/tools/token/legal').json()['token']
        client.cookies.clear()
        client.headers['authorization'] = 'Bearer '+token
    response = query(client,row)
    assert response.status_code == (403 if boundary=='csrf' else 401), response.text
    assert seen == []


def test_oversize_contract_not_silently_truncated_for_model(tmp_path):
    client, app, seen = setup_workbench(tmp_path)
    row = contract(client,text='【测试资料】\n'+('待人工核对的合同原文。'*2300))
    before = app.state.domains['legal'].store.export()
    response = query(client,row)
    assert response.status_code == 422, response.text
    assert seen == []
    assert app.state.domains['legal'].store.export() == before
