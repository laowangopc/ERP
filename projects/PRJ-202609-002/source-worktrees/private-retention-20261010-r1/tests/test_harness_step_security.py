"""Saved-turn, HTTP identity, exact action and native source boundaries."""
from contextlib import closing
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import create_app
from tests.test_harness_sessions import controller, ask
from tests.test_harness_step_proposals import ready_turn, draft, approve, execute, proposal_url
from tests.test_workflows import command, post, PASSWORD, template, case


@pytest.mark.parametrize('overrides', [
    pytest.param({'domain': 'legal'}, id='other-domain'),
    pytest.param({'case_id': '00000000-0000-4000-8000-000000000042'}, id='other-case'),
    pytest.param({'case_version': True}, id='boolean-version'),
    pytest.param({'case_version': '1'}, id='string-version'),
    pytest.param({'case_version': 999}, id='old-version'),
    pytest.param({'source_token': 'a' * 64}, id='wrong-source'),
    pytest.param({'step': 'approve'}, id='dependent-step'),
    pytest.param({'step': 'unknown'}, id='unknown-step'),
    pytest.param({'actor': 'admin'}, id='forged-actor'),
    pytest.param({'approved': True}, id='forged-approval'),
    pytest.param({'reason': ' '}, id='empty-reason'),
    pytest.param({'reason': '甲' * 1001}, id='long-reason'),
])
def test_native_invalid_model_suggestion_never_creates_proposal(controller, overrides):
    c, app, _, _ = controller
    row, session = ready_turn(controller, overrides=overrides)
    before = app.state.workflows['admin'].store.export()
    draft(c, session, status=409 if overrides.get('step') in {'approve', 'unknown'} else 422)
    assert app.state.agent_orchestrator.proposals() == []
    assert app.state.workflows['admin'].store.export() == before


@pytest.mark.parametrize('raw', [
    pytest.param('{"format":"a","format":"b"}', id='duplicate-key'),
    pytest.param('{"case_version":NaN}', id='nonfinite'),
    pytest.param('```json\n{}\n```', id='code-fence'),
    pytest.param('这只是普通答复，不是步骤建议。', id='ordinary-answer'),
])
def test_native_ambiguous_or_ordinary_answer_keeps_chat_without_business_authority(controller, raw):
    c, app, _, _ = controller
    _, session = ready_turn(controller, raw=raw)
    assert session['turns'][-1]['answer'] == raw and 'step_suggestion' not in session['turns'][-1]
    draft(c, session, status=422)
    assert app.state.agent_orchestrator.proposals() == []


@pytest.mark.parametrize('extra', [
    pytest.param({'version': True}, id='boolean-version'),
    pytest.param({'turn': True}, id='boolean-turn'),
    pytest.param({'turn': 99}, id='outside-turn-range'),
    pytest.param({'confirmed': False}, id='unconfirmed'),
    pytest.param({'confirmed': 1}, id='integer-not-confirmation'),
    pytest.param({'synthetic': False}, id='other-data-mode'),
    pytest.param({'step': 'review'}, id='browser-substituted-step'),
])
def test_native_draft_has_no_browser_supplied_model_or_action_fields(controller, extra):
    c, app, _, _ = controller
    _, session = ready_turn(controller)
    draft(c, session, status=422, **extra)
    assert not app.state.agent_orchestrator.proposals()


@pytest.mark.parametrize('reason', ['expiry', 'closed', 'newer-turn', 'stopped-turn'])
def test_native_new_proposal_requires_latest_success_and_live_selected_owner_permission(controller, reason):
    c, app, _, workers = controller
    row, session = ready_turn(controller)
    url = f'/api/agents/admin/harness-conversations/{session["id"]}'
    if reason == 'expiry':
        binding = app.state.harness_sessions.bindings[session['id']]
        app.state.harness_case_tools.grants[binding['grant_id']]['expires'] = 0
    elif reason == 'closed':
        post(c, url + '/close', {})
    elif reason == 'newer-turn':
        latest = ask(c, session, question='再核对一次这个步骤。')
        session = {**latest, 'turns': session['turns']}
    else:
        store = app.state.harness_sessions._store('admin')
        stored = store.get(session['id'])
        post(c, url + '/close', {})
        # Explicit old receipt fixture, not a simulated successful SDK turn.
        def cancelled(current, db):
            current['data']['turns'][-1].update(status='cancelled', answer='')
            return current['data']
        store.change(stored['id'], stored['version'], 'fixture.cancelled', str(uuid4()), [], cancelled)
    draft(c, session, status=422 if reason == 'stopped-turn' else 409)
    assert app.state.agent_orchestrator.proposals() == []
    assert app.state.workflows['admin'].case(row['id'])['version'] == row['version']


@pytest.mark.parametrize('moment', ['before-approve', 'after-approve'])
def test_native_source_change_invalidates_old_suggestion_or_approval(controller, moment):
    c, app, _, _ = controller
    row, session = ready_turn(controller)
    p = draft(c, session)
    if moment == 'after-approve': p = approve(c, p)
    post(c, f'/api/workflows/admin/cases/{row["id"]}/materials',
        command(row, materials={'amount': '300.00'}, confirmed=True, reason='虚构材料更新'))
    before = app.state.workflows['admin'].store.export()
    shown = c.get(proposal_url('admin', p['id'])).json()
    assert shown['needs_recheck'] and not shown['can_approve'] and not shown['can_execute']
    if moment == 'before-approve': approve(c, p, status=409)
    else: execute(c, p, status=409)
    assert app.state.workflows['admin'].store.export() == before


@pytest.mark.parametrize('extra', [
    pytest.param({'evidence': []}, id='no-evidence'),
    pytest.param({'note': ' '}, id='no-note'),
    pytest.param({'evidence': [{'description': ' '}]}, id='blank-evidence'),
    pytest.param({'actor': 'admin'}, id='body-actor'),
    pytest.param({'action': 'close'}, id='other-action'),
    pytest.param({'version': True}, id='boolean-version'),
    pytest.param({'confirmed': False}, id='unconfirmed'),
    pytest.param({'confirmed': 1}, id='integer-not-confirmation'),
])
def test_native_owner_approval_requires_separate_actual_facts(controller, extra):
    c, app, _, _ = controller
    _, session = ready_turn(controller)
    p = draft(c, session)
    approve(c, p, status=422, **extra)
    assert app.state.agent_orchestrator.get_proposal(p['id'])['status'] == 'pending_approval'


def test_native_shared_audit_keeps_opaque_references_and_exact_domain_local_approval(controller):
    c, app, root, _ = controller
    row, session = ready_turn(controller)
    pending = draft(c, session)
    approved = approve(c, pending, note='OWNER-PRIVATE-FACT-实际已核对', evidence=[{'description': 'OWNER-PRIVATE-EVIDENCE-实际依据'}])
    reference = approved['approval_ref']
    attachment = app.state.harness_sessions._store('admin').get(reference['id'])
    assert attachment['kind'] == 'harness_step_approval' and attachment['version'] == 1
    assert attachment['data']['actor'] == 'admin' and attachment['data']['proposal_id'] == pending['id']
    audit_text = (root / 'agent/audit.jsonl').read_text(encoding='utf-8')
    assert 'OWNER-PRIVATE' not in audit_text and '材料已填写' not in audit_text
    assert approve(c, pending, note='OWNER-PRIVATE-FACT-实际已核对', evidence=[{'description': 'OWNER-PRIVATE-EVIDENCE-实际依据'}]) == approved
    approve(c, pending, note='不能替换已经批准的事实', status=409)
    assert len(app.state.harness_sessions._store('admin').list('harness_step_approval')) == 1


def test_native_http_identity_csrf_origin_cross_domain_and_old_route_cannot_bypass_step_review(controller):
    c, app, _, _ = controller
    row, session = ready_turn(controller)
    p = draft(c, session)
    body = {'version': 1, 'confirmed': True, 'synthetic': True, 'note': '本人虚构核对', 'evidence': [{'description': '本人虚构依据'}]}
    url = proposal_url('admin', p['id']) + '/approve'
    csrf = c.headers.pop('x-csrf-token')
    assert c.post(url, json=body).status_code == 403
    c.headers['x-csrf-token'] = csrf
    assert c.post(url, json=body, headers={'Origin': 'https://untrusted.invalid'}).status_code == 403
    assert c.post(url + '?scope=all', json=body).status_code == 422
    with closing(TestClient(app, base_url='http://127.0.0.1')) as other:
        assert other.post(url, json=body).status_code == 401
        login = other.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
        other.headers['x-csrf-token'] = login.json()['csrf']
        assert other.post(f'/api/agents/admin/harness-conversations/{session["id"]}/step-proposals', json={
            'version': session['version'], 'turn': 0, 'confirmed': True, 'synthetic': True}).json()['id'] == p['id'], 'Replay is read-only'
        # A different login cannot turn a not-yet-proposed selected-case turn into a proposal.
        new_session = ask(c, session, question='另外再核对一次步骤。')
        assert other.post(f'/api/agents/admin/harness-conversations/{session["id"]}/step-proposals', json={
            'version': new_session['version'], 'turn': 1, 'confirmed': True, 'synthetic': True}).status_code == 409
    assert c.get(proposal_url('legal', p['id'])).status_code == 404
    assert c.post(proposal_url('people', p['id']) + '/approve', json=body).status_code == 404
    assert c.post('/api/agent-runs/proposals', json={'domain': 'admin', 'intent': 'admin.workflow.complete_step', 'payload': p['payload']}).status_code == 409
    for operation in ('approve', 'execute', 'cancel'):
        assert c.post('/api/agent-runs/proposals/' + p['id'] + '/' + operation, json={}).status_code == 409
    assert app.state.workflows['admin'].case(row['id'])['version'] == row['version']


def test_native_interrupted_approval_attachment_alone_cannot_execute(controller, monkeypatch):
    c, app, _, _ = controller
    row, session = ready_turn(controller)
    p = draft(c, session)
    orchestrator = app.state.agent_orchestrator
    audit = orchestrator._audit
    def fail(action, *args, **kwargs):
        if action == 'proposal.approved': raise ValueError('isolated approval audit interruption')
        return audit(action, *args, **kwargs)
    monkeypatch.setattr(orchestrator, '_audit', fail)
    approve(c, p, status=422)
    assert len(app.state.harness_sessions._store('admin').list('harness_step_approval')) == 1
    execute(c, p, status=409)
    assert app.state.workflows['admin'].case(row['id'])['version'] == row['version']
    monkeypatch.setattr(orchestrator, '_audit', audit)
    approved = approve(c, p)
    assert approved['status'] == 'approved'
    assert execute(c, approved)['status'] == 'executed'


def test_native_business_commit_before_result_audit_replays_without_second_action_or_false_cancel(controller, monkeypatch):
    c, app, _, _ = controller
    row, session = ready_turn(controller)
    p = approve(c, draft(c, session))
    orchestrator = app.state.agent_orchestrator
    audit = orchestrator._audit
    def fail(action, *args, **kwargs):
        if action == 'proposal.executed': raise ValueError('isolated execution audit interruption')
        return audit(action, *args, **kwargs)
    monkeypatch.setattr(orchestrator, '_audit', fail)
    execute(c, p, status=503)
    before = app.state.workflows['admin'].store.export()
    shown = c.get(proposal_url('admin', p['id'])).json()
    assert shown['status'] == 'approved' and shown['can_execute'] and not shown['can_cancel']
    post(c, proposal_url('admin', p['id']) + '/cancel', {'version': p['version'], 'confirmed': True, 'synthetic': True}, 409)
    monkeypatch.setattr(orchestrator, '_audit', audit)
    done = execute(c, p)
    assert execute(c, p) == done
    assert app.state.workflows['admin'].store.export() == before
    assert len([r for r in app.state.workflows['admin'].store.export()['payload']['commands'] if r['key'] == 'harness-step-' + p['id']]) == 1


def test_native_concurrent_execute_and_cancel_after_saved_result(controller):
    c, app, _, _ = controller
    _, session = ready_turn(controller)
    p = approve(c, draft(c, session))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: execute(c, p), range(2)))
    assert results[0] == results[1]
    post(c, proposal_url('admin', p['id']) + '/cancel', {'version': results[0]['version'], 'confirmed': True, 'synthetic': True}, 409)
    assert len([e for e in app.state.agent_orchestrator.audit() if e['action'] == 'proposal.executed']) == 1


def asset_case(c):
    from tests.test_flows import active, available
    from tests.test_asset_confirmation import original
    from tests.test_workflow_evidence import business_spec
    person, asset = active(c), original(c, available(c))
    spec = business_spec('admin.loan')
    spec['materials'] = [{'key': 'employee', 'label': '领用员工'}]
    spec['steps'][0].update(action_input='employee', materials=['employee'])
    row = case(c, template(c, '/api/workflows/admin', spec), subject_id=asset['id'], materials={'employee': person['id']})
    return row, asset, person


def test_native_approved_step_uses_actual_asset_executor_and_one_immutable_snapshot(controller):
    c, app, _, _ = controller
    row, asset, person = asset_case(c)
    _, session = ready_turn(controller, row=row, step='execute')
    approved = approve(c, draft(c, session))
    done = execute(c, approved)
    current = next(r for r in c.get('/api/admin/records').json() if r['id'] == asset['id'])
    assert current['data']['status'] == 'loaned' and current['data']['employee_id'] == person['id']
    native = app.state.workflows['admin'].case(row['id'])
    assert native['data']['steps']['execute']['result']['business']['asset_snapshot']
    assert execute(c, approved) == done
    assert len(app.state.domains['people_admin'].admin.list('asset_workflow_snapshot')) == 1


def test_native_linked_asset_change_invalidates_approval_without_workflow_version_change(controller):
    c, app, _, _ = controller
    row, asset, person = asset_case(c)
    _, session = ready_turn(controller, row=row, step='execute')
    p = approve(c, draft(c, session))
    post(c, '/api/admin/records/' + asset['id'] + '/loan', command(asset, employee_id=person['id'], confirmed=True))
    current = app.state.workflows['admin'].case(row['id'])
    assert current['version'] == row['version']
    assert current['binding_check']['current'] is False and 'execute' not in current['ready_steps']
    shown = c.get(proposal_url('admin', p['id'])).json()
    assert shown['needs_recheck'] and not shown['can_execute']
    before = app.state.domains['people_admin'].admin.export()
    execute(c, p, status=409)
    assert app.state.domains['people_admin'].admin.export() == before


def test_native_approval_and_result_survive_controller_restart_without_worker_authority(controller):
    c, app, root, _ = controller
    row, session = ready_turn(controller)
    p = approve(c, draft(c, session))
    app.state.harness_sessions.close_all()
    again = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    with TestClient(again, base_url='http://127.0.0.1') as owner:
        owner.headers['x-csrf-token'] = owner.post('/api/login', json={'username': 'admin', 'password': PASSWORD}).json()['csrf']
        saved = owner.get(proposal_url('admin', p['id'])).json()
        assert saved == p
        done = execute(owner, saved)
        assert execute(owner, p) == done
        assert not again.state.harness_sessions.bindings and again.state.harness_sessions.factory is None
    assert again.state.workflows['admin'].case(row['id'])['data']['steps']['review']['status'] == 'done'


def test_generic_binding_observation_changes_source_without_rewriting_unbound_legacy_digest():
    from agents.conversations import _source_token
    from core.store import encoded
    from hashlib import sha256
    base = {'version': 1, 'data': {'status': 'active', 'steps': {}}, 'applicability': {},
        'ready_steps': [], 'missing_materials': [], 'step_checks': {}}
    basis = {'case_version': 1, 'status': 'active', 'steps': {}, 'applicability': {},
        'ready_steps': [], 'missing_materials': [], 'step_checks': {}, 'business_check': None}
    assert _source_token(base) == sha256(encoded(basis).encode('utf-8')).hexdigest()
    valid = {**base, 'binding_check': {'current': True, 'id': 'selected-only', 'version': 2, 'problems': []}}
    changed = {**valid, 'binding_check': {'current': False, 'id': 'selected-only', 'problems': ['已变化']}}
    assert _source_token(valid) != _source_token(changed)
