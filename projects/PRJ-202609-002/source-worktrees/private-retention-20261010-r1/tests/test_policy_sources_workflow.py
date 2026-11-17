"""H-12 originals, explicit SOP material mappings and stale-answer protection."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.store import encoded
from tests.test_agent_conversations import start, turn
from tests.test_flows import cmd, employee, key, post
from tests.test_people_policies import BASE, ask, draft, enable, review, upload
from tests.test_workflows import template, case, PASSWORD


FLOW = '/api/workflows/people'


def specification(**step_changes):
    return {'code': 'TEST-POLICY-SOP', 'name': '测试制度材料办理', 'purpose': '核对制度来源与补件',
            'materials': [{'key': 'application', 'label': '申请记录', 'required': False},
                          {'key': 'approval', 'label': '主管确认原件', 'kind': 'file', 'required': False}],
            'steps': [{'key': 'review', 'title': '核对申请材料', 'instructions': '对照制度核对实际材料',
                       'materials': ['application', 'approval'], **step_changes},
                      {'key': 'finish', 'title': '记录办理结果', 'instructions': '确认实际结果并保留依据',
                       'depends_on': ['review']}]}


def run(client, **changes):
    return case(client, template(client, FLOW, specification(**changes)), FLOW)


def link(policy, **changes):
    return {'policy_id': policy['id'], 'policy_version': policy['version'], 'clause': 1, 'step': 'review',
            'material_map': {'请假申请': 'application', '主管确认记录': 'approval'}, **changes}


def bind(client, row, links, status=200, **changes):
    return post(client, FLOW + '/cases/' + row['id'] + '/policies',
                cmd(row, links=links, reason='测试已逐项对照制度及流程材料', confirmed=True, **changes), status)


def fill(client, row):
    row = post(client, FLOW + '/cases/' + row['id'] + '/materials',
               cmd(row, materials={'application': '测试书面申请已经核对'}, reason='补齐虚构申请', confirmed=True))
    response = client.post(FLOW + '/cases/' + row['id'] + '/attachments/approval', content=b'Fictional approval', headers={
        'content-type': 'application/octet-stream', 'x-command-key': key(), 'x-record-version': str(row['version']),
        'x-file-name': 'approval.txt', 'x-change-reason': 'fictional-approval'})
    assert response.status_code == 200, response.text
    return response.json()


def action(client, row, name='complete_step', status=200, fingerprint=True, **changes):
    body = cmd(row, action=name, note='测试已线下核对结果', confirmed=True,
               step='review' if name == 'complete_step' else None,
               evidence=[{'description': '虚构材料已人工核对'}] if name == 'complete_step' else [])
    if fingerprint and row.get('policy_check'):
        body['policy_fingerprint'] = row['policy_check']['fingerprint']
    return post(client, FLOW + '/cases/' + row['id'] + '/action', {**body, **changes}, status)


def test_policy_requires_original_and_full_source_review_before_enable(client):
    row = draft(client)
    post(client, BASE + '/' + row['id'] + '/activate', cmd(row, approval_reference='虚构批准', confirmed=True), 409)
    row = upload(client, row)
    check = client.get(BASE + '/' + row['id'] + '/sources').json()
    assert check['source_check']['ready'] is False
    assert 'content_base64' not in check['originals'][0]
    row = review(client, row)
    body = cmd(row, approval_reference='虚构批准', confirmed=True)
    active = post(client, BASE + '/' + row['id'] + '/activate', body)
    assert post(client, BASE + '/' + row['id'] + '/activate', body) == active
    upload(client, active, status=409)
    post(client, BASE + '/' + row['id'] + '/sources', cmd(active, clauses=[], confirmed=True), 422)
    ref = active['data']['originals'][0]
    result = client.get(BASE + '/' + row['id'] + '/originals/' + ref)
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
    assert 'attachment' in result.headers['content-disposition']
    assert sha256(result.content).hexdigest() == active['data']['source_reviews'][0]['original']['sha256']


def test_exact_text_mismatch_foreign_source_and_incomplete_clause_review_are_rejected(client):
    one = upload(client, draft(client), raw='这是不同的虚构制度原文，不能支持所登记摘录。'.encode())
    post(client, BASE + '/' + one['id'] + '/sources', cmd(one, clauses=[{
        'clause': 1, 'original_id': one['data']['originals'][0], 'locator': '第1页'}], confirmed=True), 409)
    two = upload(client, draft(client, code='TEST-HR-SECOND'))
    post(client, BASE + '/' + one['id'] + '/sources', cmd(one, clauses=[{
        'clause': 1, 'original_id': two['data']['originals'][0], 'locator': '第1页'}], confirmed=True), 404)
    row = upload(client, draft(client, code='TEST-HR-MULTI', clauses=[
        {'heading': '测试第一条', 'text': '这是需要逐条对照的第一条虚构制度内容。', 'keywords': ['第一条']},
        {'heading': '测试第二条', 'text': '这是需要逐条对照的第二条虚构制度内容。', 'keywords': ['第二条']}]))
    post(client, BASE + '/' + row['id'] + '/sources', cmd(row, clauses=[{
        'clause': 1, 'original_id': row['data']['originals'][0], 'locator': '第1页'}], confirmed=True), 422)
    reviewed = review(client, row)
    assert len(reviewed['data']['source_reviews']) == 2


def test_nontext_original_records_human_comparison_not_automatic_content_validation(client):
    from PIL import Image
    buffer = BytesIO()
    Image.new('RGB', (2, 2), color='white').save(buffer, format='PNG')
    row = review(client, upload(client, draft(client), raw=buffer.getvalue(), name='fictional.png'))
    active = enable(client, row)
    assert ask(client)['matches'][0]['source']['method'] == 'human-compared'
    assert active['data']['source_reviews'][0]['actor'] == 'admin'


@pytest.mark.parametrize('damage', ['bytes', 'excerpt', 'missing_original', 'legacy', 'review_shape'])
def test_damaged_or_legacy_source_fails_closed_without_returning_text(client, setup, damage):
    row = enable(client, draft(client))
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        if damage in {'excerpt', 'legacy', 'review_shape'}:
            data = deepcopy(row['data'])
            if damage == 'excerpt':data['clauses'][0]['text'] = '被修改的虚构制度正文，不能继续作为原文使用。'
            elif damage == 'legacy':data.pop('source_reviews')
            else:data['source_reviews'] = 'invalid-review-shape'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
        elif damage == 'missing_original':
            db.execute('DELETE FROM records WHERE id=?', (row['data']['originals'][0],))
        else:
            original = store.get(row['data']['originals'][0], db)
            original['data']['content_base64'] = 'YnJva2Vu'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    result = ask(client)
    assert result['status'] == 'source_unavailable' and not result['matches']
    assert client.get(BASE + '/' + row['id'] + '/sources').json()['source_check']['ready'] is False


def test_workflow_links_missing_optional_fields_guidance_fill_confirm_close_and_export(client, setup):
    policy = enable(client, draft(client))
    row = bind(client, run(client), [link(policy)])
    assert row['missing_materials'] == []  # Template fields were deliberately optional.
    assert not row['ready_steps']
    assert len(row['policy_check']['requirements']) == 2
    action(client, row, status=409)
    before = setup[1].state.workflows['people'].store.export()
    guide = post(client, '/api/agents/people/ask', {'case_id': row['id'], 'question': '还缺什么材料',
                                                'focus': 'missing', 'synthetic': True})
    assert '申请记录' in guide['answer'] and '主管确认原件' in guide['answer']
    cite = next(item['citation'] for item in guide['evidence'] if item['kind'] == 'hr_policy_clause')
    assert cite['text'] == policy['data']['clauses'][0]['text'] and cite['source']['original']['sha256']
    assert guide['mutated'] is False
    assert setup[1].state.workflows['people'].store.export() == before
    row = fill(client, row)
    assert row['ready_steps'] == ['review']
    action(client, row, status=409, fingerprint=False)
    row = action(client, row)
    row = action(client, row, step='finish')
    row = action(client, row, name='close')
    assert row['data']['status'] == 'completed'
    bundle = client.get(FLOW + '/cases/' + row['id'] + '/export').json()
    snapshot = bundle['payload']['policy_snapshot']
    assert [item['id'] for item in snapshot['policies']] == [policy['id']]
    assert len(snapshot['originals']) == 1
    assert snapshot['links'][0]['citation']['text'] == policy['data']['clauses'][0]['text']
    assert bundle['sha256'] == sha256(encoded(bundle['payload']).encode()).hexdigest()


@pytest.mark.parametrize('changes', [{'material_map': {}}, {'material_map': {'请假申请': 'application'}},
    {'material_map': {'请假申请': 'application', '主管确认记录': 'application'}},
    {'material_map': {'请假申请': 'application', '主管确认记录': 'unknown'}},
    {'step': 'finish'}, {'policy_version': 1}])
def test_incomplete_invented_or_stale_mapping_cannot_bypass_policy(client, changes):
    policy = enable(client, draft(client))
    row = run(client)
    response = client.post(FLOW + '/cases/' + row['id'] + '/policies', json=cmd(row,
        links=[link(policy, **changes)], reason='测试错误映射', confirmed=True))
    assert response.status_code == (409 if 'policy_version' in changes else 422), response.text
    assert client.get(FLOW + '/cases/' + row['id']).json()['version'] == row['version']


def test_replaced_policy_blocks_downstream_and_marks_saved_advice_stale_without_auto_adoption(client):
    old = enable(client, draft(client))
    row = action(client, fill(client, bind(client, run(client), [link(old)])))
    session = turn(client, start(client, row['id'], domain='people'), domain='people', question='下一步是什么')
    new = enable(client, draft(client, revision=2))
    current = client.get(FLOW + '/cases/' + row['id']).json()
    assert current['version'] == row['version']
    assert current['policy_check']['stale_steps'] == ['review'] and current['policy_check']['problems']
    assert current['data']['policy_links'][0]['citation']['revision'] == 1
    action(client, current, step='finish', status=409)
    loaded = client.get('/api/agents/people/conversations/' + session['id']).json()
    assert loaded['data']['turns'][0]['needs_recheck'] is True
    updated = turn(client, loaded, domain='people', question='继续')
    assert '制度依据暂不能沿用' in updated['data']['turns'][-1]['answer']
    assert not any(item['kind'] == 'hr_policy_clause' for item in updated['data']['turns'][-1]['evidence'])
    row = bind(client, current, [link(new)])
    assert row['data']['steps']['review']['status'] == 'pending'
    assert row['data']['steps']['review']['history'][0]['result']['policy_fingerprint']
    assert row['data']['history'][-1]['previous'][0]['citation']['revision'] == 1
    row = action(client, row)
    assert row['ready_steps'] == ['finish']


def test_closed_case_retirement_recheck_reminder_restart_and_source_download(client, setup):
    policy = enable(client, draft(client))
    row = action(client, fill(client, bind(client, run(client), [link(policy)])))
    row = action(client, row, step='finish')
    row = action(client, row, name='close')
    post(client, BASE + '/' + policy['id'] + '/retire', cmd(policy, reason='虚构制度已撤销', confirmed=True))
    current = client.get(FLOW + '/cases/' + row['id']).json()
    assert current['policy_check']['stale_steps'] == ['review']
    tasks = client.get(FLOW + '/tasks').json()
    assert len(tasks) == 1 and tasks[0]['needs_review'] is True and not tasks[0]['ready']
    app = create_app(setup[2], password=PASSWORD, today=lambda: date(2026, 9, 14))
    again = TestClient(app, base_url='http://127.0.0.1')
    again.headers['x-csrf-token'] = again.post('/api/login', json={'username': 'admin', 'password': PASSWORD}).json()['csrf']
    assert again.get(FLOW + '/cases/' + row['id']).json()['policy_check'] == current['policy_check']
    assert again.get(BASE + '/' + policy['id'] + '/originals/' + policy['data']['originals'][0]).status_code == 200
    assert again.get(FLOW + '/cases/' + row['id'] + '/export').status_code == 200
    with app.state.workflows['people'].store.connect() as db:
        sources = app.state.workflows['people'].reminder_sources(db)
        assert sources[0]['data']['status'] == 'active' and sources[0]['data']['steps']['review']['status'] == 'pending'


def test_source_hash_change_blocks_workflow_even_if_policy_record_version_unchanged(client, setup):
    policy = enable(client, draft(client))
    row = fill(client, bind(client, run(client), [link(policy)]))
    store = setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        original = store.get(policy['data']['originals'][0], db)
        original['data']['content_base64'] = 'YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    current = client.get(FLOW + '/cases/' + row['id']).json()
    assert current['policy_check']['problems']
    assert current['policy_check']['fingerprint'] != row['policy_check']['fingerprint']
    action(client, row, status=409)
    assert client.get(FLOW + '/cases/' + row['id'] + '/export').status_code == 409


def test_policy_change_cannot_silently_undo_irreversible_employee_action(client, setup):
    person = employee(client)
    policy = enable(client, draft(client))
    spec = specification(action='people.documents')
    row = case(client, template(client, FLOW, spec), FLOW, subject_id=person['id'])
    row = action(client, fill(client, bind(client, row, [link(policy)])))
    before = setup[1].state.domains['people_admin'].people.get(person['id'])
    assert before['version'] > person['version']
    bind(client, row, [], status=409)
    assert setup[1].state.domains['people_admin'].people.get(person['id']) == before


def test_policy_recheck_failure_rolls_back_workflow_and_attached_employee_write(client, setup, monkeypatch):
    person = employee(client)
    policy = enable(client, draft(client))
    row = case(client, template(client, FLOW, specification(action='people.documents')), FLOW, subject_id=person['id'])
    row = fill(client, bind(client, row, [link(policy)]))
    engine = setup[1].state.workflows['people']
    original = engine.policy_context.inspect
    calls = 0
    def changed(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = original(*args, **kwargs)
        if calls == 2:result['fingerprint'] = 'a' * 64
        return result
    monkeypatch.setattr(engine.policy_context, 'inspect', changed)
    before = setup[1].state.domains['people_admin'].people.get(person['id'])
    action(client, row, status=409)
    assert setup[1].state.domains['people_admin'].people.get(person['id']) == before
    assert engine.store.get(row['id'])['version'] == row['version']


def test_policy_links_are_authorized_typed_and_explicitly_removed(client, setup):
    policy = enable(client, draft(client))
    row = bind(client, run(client), [link(policy)])
    post(client, FLOW + '/cases/' + row['id'] + '/policies', cmd(row, links=[link(policy)] * 2,
         reason='重复条目', confirmed=True), 422)
    post(client, '/api/workflows/admin/cases/' + row['id'] + '/policies', cmd(row, links=[],
         reason='错误职能', confirmed=True), 404)
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    post(outsider, FLOW + '/cases/' + row['id'] + '/policies', cmd(row, links=[], reason='未登录', confirmed=True), 401)
    removed = bind(client, row, [])
    assert removed['data']['policy_links'] == [] and 'policy_check' not in removed
    assert removed['data']['history'][-1]['previous'][0]['citation']['revision'] == 1
    bundle = client.get(FLOW + '/cases/' + row['id'] + '/export').json()
    assert bundle['payload']['policy_snapshot']['links'] == []
    assert bundle['payload']['policy_snapshot']['originals'][0]['id'] == policy['data']['originals'][0]
    client.headers.pop('x-csrf-token')
    post(client, FLOW + '/cases/' + row['id'] + '/policies', cmd(removed, links=[link(policy)],
         reason='缺少登录确认', confirmed=True), 403)
