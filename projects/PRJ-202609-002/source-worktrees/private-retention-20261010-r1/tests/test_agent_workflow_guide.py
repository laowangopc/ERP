"""The assistant must answer from one selected SOP case, never a generic guess."""

from datetime import date

from fastapi.testclient import TestClient

from app import create_app
from agents.workflow_guide import guide_case
from tests.test_workflows import PASSWORD, BASE, action, case, command, definition, post, template


def ask(client, case_id=None, question='下一步做什么？', focus=None, domain='admin', status=200):
    payload = {'question': question, 'synthetic': True}
    if case_id is not None:
        payload['case_id'] = case_id
    if focus is not None:
        payload['focus'] = focus
    response = client.post('/api/agents/' + domain + '/ask', json=payload)
    assert response.status_code == status, response.text
    return response.json()


def test_selected_case_changes_advice_after_real_material_update(client):
    row = case(client, template(client, BASE, definition()))
    first = ask(client, row['id'])
    assert first['mode'] == 'workflow-guided-local' and first['mutated'] is False
    assert first['focus'] == 'next' and first['case']['id'] == row['id']
    assert '还不能' in first['answer'] and '金额' in first['answer']
    assert first['evidence'][0]['kind'] == 'workflow_step'

    row = post(client, BASE + '/cases/' + row['id'] + '/materials',
               command(row, materials={'amount': '200.00'}, reason='补齐测试金额', confirmed=True))
    again = ask(client, row['id'])
    assert again['case']['version'] == row['version']
    assert '下一步可核对“核对申请”' in again['answer']
    assert again['evidence'][0]['key'] == 'review'
    missing = ask(client, row['id'], '还缺什么材料？')
    assert '到货日期' in missing['answer']
    assert '选办说明' not in missing['answer']
    row = post(client, BASE + '/cases/' + row['id'] + '/materials',
               command(row, materials={'arrival': '2026-09-30'}, reason='补齐测试到货日期', confirmed=True))
    no_missing = ask(client, row['id'], '还缺什么材料？')
    assert '没有发现未填写的必填或当前步骤所需材料' in no_missing['answer']
    assert '下一步可核对“核对申请”' in no_missing['answer']
    assert no_missing['evidence'][0]['key'] == 'review'
    can_continue = ask(client, row['id'], '为什么不能继续？')
    assert can_continue['focus'] == 'blockers'
    assert '可以继续核对“核对申请”' in can_continue['answer']
    assert can_continue['evidence'][0]['key'] == 'review'
    assert client.get(BASE + '/cases/' + row['id']).json()['version'] == row['version']


def test_case_question_focus_missing_blockers_progress_and_clarification(client):
    row = case(client, template(client, BASE, definition()))
    missing = ask(client, row['id'], '还缺什么材料？')
    assert missing['focus'] == 'missing'
    assert '采购金额' in missing['answer'] and '到货日期' in missing['answer']
    assert {item['key'] for item in missing['evidence']} == {'amount', 'arrival'}

    blocked = ask(client, row['id'], '为什么不能继续？')
    assert blocked['focus'] == 'blockers' and '核对申请' in blocked['answer']
    progress = ask(client, row['id'], '现在的进度？')
    assert progress['focus'] == 'progress' and '0 / 4' in progress['answer']
    assert progress['evidence'][0]['kind'] == 'workflow_case'

    unclear = ask(client, row['id'], '请评估合同条款的法律风险。')
    assert unclear['focus'] == 'clarify'
    assert '还不能可靠判断' in unclear['answer']
    assert '法律风险' not in unclear['answer']
    forced = ask(client, row['id'], '请评估合同条款的法律风险。', focus='next')
    assert forced['focus'] == 'next' and '还不能' in forced['answer']


def test_case_list_contains_only_scoped_summary_and_cross_domain_is_rejected(client):
    row = case(client, template(client, BASE, definition()))
    choices = client.get('/api/agents/admin/workflow-cases')
    assert choices.status_code == 200
    selected = next(item for item in choices.json() if item['id'] == row['id'])
    assert set(selected) == {'id', 'title', 'status', 'version'}
    assert ask(client, row['id'], domain='legal', status=404)['detail']
    assert ask(client, 'not-a-uuid', status=422)['detail']
    payload = {'question': '下一步', 'synthetic': True, 'case_id': row['id'], 'record_id': row['id']}
    assert client.post('/api/agents/admin/ask', json=payload).status_code == 422
    assert client.get('/api/agents/unknown/workflow-cases').status_code == 404


def test_no_case_does_not_answer_unrelated_question_as_current_to_do(client):
    unknown = ask(client, question='帮我审查合同风险。')
    assert '选择一条具体的流程' in unknown['answer']
    assert unknown['evidence'] == []
    generic = ask(client, question='现在最需要处理什么？')
    assert generic['mode'] == 'deterministic-local'


def test_paused_or_cancelled_case_explains_status_before_step_blockers(client):
    row = case(client, template(client, BASE, definition()))
    paused = action(client, row, 'pause')
    result = ask(client, paused['id'], '为什么材料齐了也不能继续？')
    assert result['focus'] == 'blockers'
    assert '已暂停' in result['answer']
    assert '由你决定是否恢复' in result['answer']
    cancelled = action(client, paused, 'cancel')
    result = ask(client, cancelled['id'], '为什么不能继续？')
    assert result['focus'] == 'blockers'
    assert '已取消' in result['answer']


def test_selected_case_can_be_rechecked_from_same_store_after_new_app(client, setup):
    row = case(client, template(client, BASE, definition()))
    before = ask(client, row['id'], '当前进度？')
    again_app = create_app(setup[2], password=PASSWORD, today=lambda: date(2026, 9, 14))
    again = TestClient(again_app, base_url='http://127.0.0.1')
    login = again.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert login.status_code == 200
    again.headers['x-csrf-token'] = login.json()['csrf']
    after = ask(again, row['id'], '当前进度？')
    assert after['case'] == before['case']
    assert after['answer'] == before['answer']


def test_business_change_is_not_mistaken_for_valid_closed_case():
    row = {'id': 'fictional-case', 'version': 8,
           'data': {'title': '虚构用印流程', 'status': 'completed',
                    'definition': {'materials': [], 'steps': [{'key': 'verify', 'title': '核对原件'}]},
                    'steps': {'verify': {'status': 'done'}}},
           'applicability': {'verify': 'active'}, 'progress': {'handled': 1, 'total': 1},
           'ready_steps': [], 'missing_materials': [], 'step_checks': {'verify': []},
           'business_check': {'stale_steps': ['verify'], 'closed_current': False}}
    result = guide_case(row, '办结了吗？', None)
    assert result['focus'] == 'progress'
    assert '需要重新核对' in result['answer']
    assert result['evidence'][0]['key'] == 'verify'
