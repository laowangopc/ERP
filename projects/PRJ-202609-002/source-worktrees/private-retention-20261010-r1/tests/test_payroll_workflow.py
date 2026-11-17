"""H10 must execute original payroll transitions atomically, not merely a checklist."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZipFile

import pytest

from core.store import Conflict, encoded
from tests.test_finance_account_agent import snapshot
from tests.test_flows import active, cmd, key, post
from tests.test_payroll_preparation import BASE as PAY, batch, context, inputs, line, source_cmd, statement, upload
from tests.test_workflows import case, template

BASE = '/api/workflows/people'
CODE = 'H10-PAYROLL'
STEPS = ('prepare', 'reconcile', 'archive')


def definition(client):
    rows = client.get(BASE + '/linked-templates').json()
    assert CODE in [r['definition']['code'] for r in rows], 'H10 native payroll SOP is absent'
    return next(r['definition'] for r in rows if r['definition']['code'] == CODE)


def ready(client):
    person = active(client)
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [line(ref), line(ref, '10.10', 'deduction', '测试扣款')])
    return row, person


def start(client, row, **changes):
    return case(client, template(client, BASE, definition(client)), BASE,
                subject_id='payroll:' + row['id'], **changes)


def get(client, flow):
    response = client.get(BASE + '/cases/' + flow['id'])
    assert response.status_code == 200, response.text
    return response.json()


def command(client, flow, *, step=None, action='complete_step', **changes):
    fresh = get(client, flow)
    result = cmd(fresh, action=action, confirmed=True, note='本人已核对虚构工资资料，确认保存本步',
        source_fingerprint=fresh['business_check']['fingerprint'])
    if step:
        result.update(step=step, evidence=[{'kind': 'manual', 'description': '已核对本批原件与独立资料'}])
    return {**result, **changes}


def do(client, flow, step=None, *, status=200, **changes):
    return post(client, BASE + '/cases/' + flow['id'] + '/action', command(client, flow, step=step, **changes), status)


def comparison(client, row, person, **changes):
    fresh = client.get(PAY + '/' + row['id']).json()
    fresh, ref = upload(client, fresh, '测试独立结算表.txt', b'FICTIONAL-INDEPENDENT-PAYROLL')
    return statement(client, fresh, person, ref, **changes)


def test_three_steps_change_native_payroll_then_close_and_export_real_materials(client, setup):
    row, person = ready(client)
    flow = start(client, row)
    before = snapshot(setup[1])
    assert get(client, flow)['ready_steps'] == ['prepare']
    assert client.get(PAY + '/' + row['id']).json()['data']['status'] == 'draft'
    assert snapshot(setup[1]) == before
    flow = do(client, flow, 'prepare')
    native = client.get(PAY + '/' + row['id']).json()
    assert native['data']['status'] == 'prepared' and len(native['data']['cycles']) == 1
    receipt = flow['data']['steps']['prepare']['result']['business']
    assert receipt['executed_native'] is True and receipt.get('observational') is not True
    assert receipt['action'] == 'people.payroll_prepare' and receipt['id'] == row['id']
    assert native['data']['history'][-1]['actor'] == receipt['actor'] == 'admin'
    do(client, flow, 'reconcile', status=409)
    native = comparison(client, native, person)
    flow = get(client, flow)
    assert not flow['business_check']['stale_steps'] and flow['ready_steps'] == ['reconcile']
    flow = do(client, flow, 'reconcile')
    assert client.get(PAY + '/' + row['id']).json()['data']['status'] == 'reconciled'
    flow = do(client, flow, 'archive')
    assert client.get(PAY + '/' + row['id']).json()['data']['status'] == 'archived'
    assert not flow['business_check']['stale_steps']
    flow = do(client, flow, action='close')
    assert flow['data']['status'] == 'completed' and flow['business_check']['closed_current']
    before_archive = snapshot(setup[1])
    response = client.get(BASE + '/cases/' + flow['id'] + '/archive')
    assert response.status_code == 200, response.text
    assert sha256(response.content).hexdigest() == response.headers['X-Content-SHA256']
    with ZipFile(BytesIO(response.content)) as package:
        manifest = json.loads(package.read('manifest.json'))
        assert manifest['format'] == 'people-payroll-workflow-archive/1'
        assert manifest['payment_verified'] is False and manifest['professional_approval_verified'] is False
        assert 'payroll/materials.zip' in package.namelist()
        with ZipFile(BytesIO(package.read('payroll/materials.zip'))) as payroll:
            assert json.loads(payroll.read('manifest.json'))['format'] == 'people-payroll-preparation-archive/1'
    assert snapshot(setup[1]) == before_archive


@pytest.mark.parametrize('missing', ['employee-input', 'original', 'source-change', 'statement-difference'])
def test_original_native_guards_still_block_real_step_writes(client, setup, missing):
    row, person = ready(client)
    flow = start(client, row)
    if missing == 'employee-input':
        service = setup[1].state.domains['people_admin']
        with service.people.connect() as db:
            db.execute("UPDATE records SET data=json_set(data,'$.employees',json('{}')) WHERE id=?", (row['id'],))
    elif missing == 'original':
        service = setup[1].state.domains['people_admin']
        with service.people.connect() as db:
            db.execute("UPDATE records SET data=json_set(data,'$.content_base64',?) WHERE id=?",
                ('DAMAGED-ORIGINAL', row['data']['originals'][0]))
    elif missing == 'source-change':
        active(client)
    else:
        flow = do(client, flow, 'prepare')
        comparison(client, row, person, net='88.00')
    before = snapshot(setup[1])
    do(client, flow, 'reconcile' if missing == 'statement-difference' else 'prepare', status=409)
    assert snapshot(setup[1]) == before


def test_native_change_after_owner_screen_fingerprint_refuses_old_command(client, setup):
    row, person = ready(client); flow = start(client, row)
    body = command(client, flow, step='prepare')
    current = client.get(PAY + '/' + row['id']).json()
    upload(client, current, '测试后补资料.txt', b'FURTHER-FICTIONAL-ORIGINAL')
    before = snapshot(setup[1])
    post(client, BASE + '/cases/' + flow['id'] + '/action', body, 409)
    assert snapshot(setup[1]) == before


def test_native_write_and_workflow_result_roll_back_together_if_final_check_fails(client, setup, monkeypatch):
    row, person = ready(client); flow = start(client, row)
    actions = setup[1].state.workflows['people'].business
    assert hasattr(actions, 'validate_transaction_result')
    def refuse(*args, **kwargs):
        raise Conflict('测试最终核对失败，必须完整回退')
    monkeypatch.setattr(actions, 'validate_transaction_result', refuse)
    before = snapshot(setup[1])
    do(client, flow, 'prepare', status=409)
    assert snapshot(setup[1]) == before
    assert client.get(PAY + '/' + row['id']).json()['data']['status'] == 'draft'


def test_a_single_workflow_key_cannot_duplicate_prepared_cycles(client, setup):
    row, person = ready(client); flow = start(client, row)
    body = command(client, flow, step='prepare')
    first = post(client, BASE + '/cases/' + flow['id'] + '/action', body)
    before = snapshot(setup[1])
    assert post(client, BASE + '/cases/' + flow['id'] + '/action', body) == first
    assert snapshot(setup[1]) == before
    assert len(client.get(PAY + '/' + row['id']).json()['data']['cycles']) == 1


def test_future_statement_upload_does_not_erase_preparation_but_source_reopen_invalidates_it(client, setup):
    row, person = ready(client); flow = do(client, start(client, row), 'prepare')
    row = comparison(client, row, person)
    assert not get(client, flow)['business_check']['stale_steps']
    row = post(client, PAY + '/' + row['id'] + '/reopen', cmd(row, confirmed=True, note='测试另开纠正轮次'))
    before = snapshot(setup[1])
    fresh = get(client, flow)
    assert set(fresh['business_check']['stale_steps']) == set(STEPS)
    do(client, flow, 'reconcile', status=409)
    assert snapshot(setup[1]) == before


@pytest.mark.parametrize('tamper', ['optional', 'action', 'order', 'material', 'code'])
def test_native_payroll_template_cannot_bypass_required_business_steps(client, tamper):
    spec = definition(client)
    if tamper == 'optional': spec['steps'][0]['optional'] = True
    elif tamper == 'action': spec['steps'][0]['action'] = 'record'
    elif tamper == 'order': spec['steps'][1]['depends_on'] = []
    elif tamper == 'material': spec['materials'] = [{'key': 'wage', 'label': '不应由模型填写的金额', 'kind': 'money'}]
    else: spec['code'] = 'TEST-NATIVE-IMPERSONATION'
    response = client.post(BASE + '/templates', json={'key': key(), 'definition': spec})
    assert response.status_code == 422, response.text


def test_payroll_binding_is_not_an_employee_or_other_domain_subject(client):
    row, person = ready(client)
    tpl = template(client, BASE, definition(client))
    for selected in (person['id'], 'probation:' + person['id']):
        post(client, BASE + '/cases', {'key': key(), 'template_id': tpl['id'], 'title': '测试错误对象',
            'materials': {}, 'subject_id': selected, 'synthetic': True}, 409)
    listed = client.get(BASE + '/subjects').json()
    assert any(r['id'] == 'payroll:' + row['id'] and r['kind'] == 'people_payroll' for r in listed)


def test_step_results_and_model_case_context_never_contain_employee_or_wages(client, setup):
    from tests.test_harness_case_tools import tool_client
    row, person = ready(client); flow = start(client, row)
    grant = post(client, '/api/agents/people/case-tools/grants', {
        'case_id': flow['id'], 'case_version': flow['version'], 'confirmed': True})
    with tool_client(setup[1], grant) as scoped:
        response = scoped.get('/api/harness-workflows/people/context')
        assert response.status_code == 200
        raw = json.dumps(response.json(), ensure_ascii=False)
        assert person['id'] not in raw and person['data']['name'] not in raw
        assert all(field not in raw for field in ('100.00', '89.90', 'content_base64', 'original_id'))
    flow = do(client, flow, 'prepare')
    receipt = json.dumps(flow['data']['steps']['prepare']['result']['business'], ensure_ascii=False)
    assert person['id'] not in receipt and '100.00' not in receipt and '89.90' not in receipt


def test_oversized_note_refuses_without_truncating_owner_approval(client, setup):
    row, person = ready(client); flow = start(client, row)
    before = snapshot(setup[1])
    do(client, flow, 'prepare', note='测' * 501, status=409)
    assert snapshot(setup[1]) == before
