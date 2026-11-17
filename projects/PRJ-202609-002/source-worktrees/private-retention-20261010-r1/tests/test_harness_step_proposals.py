"""Native owner/API/action coverage; controller doubles are not SDK evidence."""
import json
from uuid import uuid4

import pytest

from agents.harness_case_tools import bound_source
from tests.test_harness_case_tools import DOMAINS, selected, tool_client
from tests.test_harness_sessions import controller, begin, ask
from tests.test_workflows import post


def proposal_url(domain='admin', identifier=''):
    return f'/api/agents/{domain}/harness-step-proposals' + ('/' + identifier if identifier else '')


def ready_turn(controller, domain='admin', *, overrides=None, raw=None, row=None, step='review'):
    c, app, root, workers = controller
    row = row or selected(c, domain, materials={'amount': '200.00'})
    session = begin(c, row, domain)
    worker = workers[-1]
    def answer(question):
        current = app.state.workflows[domain].case(row['id'])
        candidate = {'format': 'function-harness-step-proposal/1', 'domain': domain, 'case_id': row['id'],
            'case_version': current['version'], 'source_token': bound_source(domain, current),
            'step': step, 'reason': '材料已填写，可由本人核对后登记结果。', **(overrides or {})}
        return {'status': 'completed', 'answer': raw if raw is not None else json.dumps(candidate, ensure_ascii=False),
            'events': [{'type': 'controller-only'}], 'source_token': bound_source(domain, current), 'case_version': current['version']}
    worker.ask = answer
    session = ask(c, session, domain, question='请为本事项建议一个可核对的步骤。')
    return row, session


def draft(c, session, domain='admin', *, status=200, **extra):
    return post(c, f'/api/agents/{domain}/harness-conversations/{session["id"]}/step-proposals', {
        'version': session['version'], 'turn': len(session['turns']) - 1, 'confirmed': True, 'synthetic': True, **extra}, status)


def approve(c, p, *, status=200, **extra):
    return post(c, proposal_url(p['domain'], p['id']) + '/approve', {
        'version': p['version'], 'confirmed': True, 'synthetic': True,
        'note': '本人已实际核对虚构材料，登记本步结果。',
        'evidence': [{'kind': 'manual', 'description': '已对照这件虚构事项的金额依据。'}], **extra}, status)


def execute(c, p, *, status=200, **extra):
    return post(c, proposal_url(p['domain'], p['id']) + '/execute', {
        'version': p['version'], 'confirmed': True, 'synthetic': True, **extra}, status)


@pytest.mark.parametrize('domain', DOMAINS)
def test_native_successful_turn_owner_approval_and_existing_step_execution(controller, domain):
    c, app, root, workers = controller
    row, session = ready_turn(controller, domain)
    before = c.get(f'/api/workflows/{domain}/export').json()
    suggestion = session['turns'][-1]['step_suggestion']
    assert suggestion['can_propose'] and suggestion['step'] == 'review'
    p = draft(c, session, domain)
    assert p['status'] == 'pending_approval' and p['version'] == 1
    assert draft(c, session, domain)['id'] == p['id']
    assert c.get(f'/api/workflows/{domain}/export').json() == before
    p = approve(c, p)
    assert p['status'] == 'approved' and p['version'] == 2 and p['approved_by'] == 'admin'
    assert c.get(f'/api/workflows/{domain}/export').json() == before
    approved = p
    p = execute(c, approved)
    assert p['status'] == 'executed' and p['version'] == 3
    assert p['result']['action_performed'] is True and p['result']['business_result']['case_id'] == row['id']
    after = c.get(f'/api/workflows/{domain}/export').json()
    assert execute(c, approved) == p
    assert c.get(f'/api/workflows/{domain}/export').json() == after
    native = app.state.workflows[domain].case(row['id'])
    assert native['data']['steps']['review']['status'] == 'done'
    assert native['data']['steps']['review']['result']['actor'] == 'admin'
    assert [e['action'] for e in app.state.agent_orchestrator.audit()] == ['proposal.created', 'proposal.approved', 'proposal.executed']
    assert not (root / domain / 'step-proposals').exists(), 'No parallel proposal store'


def test_native_proposal_never_executes_without_separate_owner_approval(controller):
    c, app, _, _ = controller
    row, session = ready_turn(controller)
    p = draft(c, session)
    before = c.get('/api/workflows/admin/export').json()
    execute(c, p, status=409)
    assert c.get('/api/workflows/admin/export').json() == before
    assert app.state.agent_orchestrator.get_proposal(p['id'])['status'] == 'pending_approval'


def test_native_read_only_capability_cannot_propose_approve_or_execute(controller):
    c, app, _, _ = controller
    row, session = ready_turn(controller)
    p = draft(c, session)
    binding = app.state.harness_sessions.bindings[session['id']]
    with tool_client(app, {'token': binding['token']}) as scoped:
        assert scoped.post(f'/api/agents/admin/harness-conversations/{session["id"]}/step-proposals', json={
            'version': session['version'], 'turn': 0, 'confirmed': True, 'synthetic': True}).status_code == 401
        assert scoped.post(proposal_url('admin', p['id']) + '/approve', json={}).status_code == 401
        assert scoped.post(proposal_url('admin', p['id']) + '/execute', json={}).status_code == 401
    assert app.state.workflows['admin'].case(row['id'])['version'] == row['version']
