def test_agent_proposal_approval_and_audit_api(client):
    proposal = client.post('/api/agent-runs/proposals', json={
        'domain':'legal','intent':'legal.contract.review','payload':{'id':'c-1'},'request_key':'review-c-1'}).json()
    assert proposal['status'] == 'ready'
    result = client.post('/api/agent-runs/proposals/%s/execute' % proposal['id']).json()
    assert result['status'] == 'executed'
    assert result['mutated'] is False
    assert result['action_performed'] is False
    assert client.post('/api/agent-runs/proposals/%s/execute' % proposal['id']).json() == result
    events = client.get('/api/agent-runs/audit').json()
    assert events['verified'] and len(events['events']) == 2

def test_agent_mutating_proposal_requires_approval(client):
    proposal = client.post('/api/agent-runs/proposals', json={
        'domain':'finance','intent':'finance.receipt.archive','payload':{'id':'r-1'},'request_key':'archive-r-1'}).json()
    blocked = client.post('/api/agent-runs/proposals/%s/execute' % proposal['id'])
    assert blocked.status_code == 409
    approved = client.post('/api/agent-runs/proposals/%s/approve' % proposal['id'], json={'approver':'admin'}).json()
    assert approved['status'] == 'approved'
    for _ in range(2):
        assert client.post('/api/agent-runs/proposals/%s/execute' % proposal['id']).status_code == 409
    events = client.get('/api/agent-runs/audit').json()['events']
    assert [event['action'] for event in events] == ['proposal.created', 'proposal.approved']


def test_approval_identity_cannot_be_spoofed(client):
    proposal = client.post('/api/agent-runs/proposals', json={
        'domain': 'finance', 'intent': 'finance.receipt.archive', 'payload': {'id': 'r-2'},
        'request_key': 'archive-r-2'}).json()
    forged = client.post('/api/agent-runs/proposals/%s/approve' % proposal['id'], json={'approver': 'forged-ceo'})
    assert forged.status_code == 403
    events = client.get('/api/agent-runs/audit').json()['events']
    assert len(events) == 1
    assert events[0]['actor'] == 'admin'
    assert client.post('/api/agent-runs/proposals/%s/approve' % proposal['id'], json={'approver': 'admin'}).status_code == 200
    events = client.get('/api/agent-runs/audit').json()['events']
    assert events[-1]['actor'] == 'admin'
    assert events[-1]['details']['approver'] == 'admin'


def test_live_audit_tamper_is_rejected_without_leaking_event_body(client, setup):
    import json

    _, _, root = setup
    client.post('/api/agent-runs/proposals', json={
        'domain': 'finance', 'intent': 'finance.receipt.archive',
        'payload': {'id': 'r-private', 'note': 'private-audit-body'}, 'request_key': 'audit-private'})
    path = root / 'agent' / 'audit.jsonl'
    event = json.loads(path.read_text(encoding='utf-8'))
    event['actor'] = 'forged-private-audit-actor'
    path.write_text(json.dumps(event), encoding='utf-8')
    response = client.get('/api/agent-runs/audit')
    assert response.status_code == 422
    assert 'verified' not in response.json()
    assert 'events' not in response.json()
    assert 'private-audit' not in response.text


def _active_record_template(client, domain):
    from uuid import uuid4
    definition = {
        'code': 'AGENT-' + domain.upper(), 'name': '测试助手办理', 'purpose': '测试获批后建立真实流程',
        'materials': [], 'steps': [{'key': 'check', 'title': '人工核对', 'instructions': '核对材料后人工登记结果'}],
    }
    base = '/api/workflows/' + domain
    draft = client.post(base + '/templates', json={'key': str(uuid4()), 'definition': definition}).json()
    assert draft['id']
    published = client.post(base + '/templates/' + draft['id'] + '/action', json={
        'key': str(uuid4()), 'version': draft['version'], 'action': 'publish',
        'confirmed': True, 'note': '测试人员核对后启用',
    })
    assert published.status_code == 200, published.text
    return published.json()


def test_approved_agent_starts_real_workflow_once_in_each_domain(client, setup):
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD

    _, app, root = setup
    for domain in ('finance', 'legal', 'people', 'admin'):
        template = _active_record_template(client, domain)
        proposal = client.post('/api/agent-runs/proposals', json={
            'domain': domain, 'intent': domain + '.workflow.start',
            'payload': {'template_id': template['id']}, 'request_key': 'start-' + domain + '-test',
        })
        assert proposal.status_code == 200, proposal.text
        item = proposal.json()
        assert item['status'] == 'pending_approval'
        assert client.get('/api/workflows/' + domain + '/cases').json() == []
        assert client.post('/api/agent-runs/proposals/' + item['id'] + '/execute').status_code == 409
        assert client.post('/api/agent-runs/proposals/' + item['id'] + '/approve', json={}).status_code == 200
        assert any(row['id'] == item['id'] for row in client.get('/api/agent-runs/proposals').json())
        first = client.post('/api/agent-runs/proposals/' + item['id'] + '/execute')
        assert first.status_code == 200, first.text
        result = first.json()
        assert result['action_performed'] is True and result['mutated'] is True
        case_id = result['business_result']['case_id']
        saved = client.get('/api/workflows/' + domain + '/cases/' + case_id).json()
        assert saved['data']['created_by'] == 'admin'
        assert saved['data']['template_id'] == template['id']
        assert client.post('/api/agent-runs/proposals/' + item['id'] + '/execute').json() == result
        assert len(client.get('/api/workflows/' + domain + '/cases').json()) == 1
        assert item['id'] not in {row['id'] for row in client.get('/api/agent-runs/proposals').json()}

    again = create_app(root, password=PASSWORD)
    second = TestClient(again, base_url='http://127.0.0.1')
    second.headers['x-csrf-token'] = second.post('/api/login', json={
        'username': 'admin', 'password': PASSWORD,
    }).json()['csrf']
    assert len(second.get('/api/workflows/admin/cases').json()) == 1
    assert second.post('/api/agent-runs/proposals/' + item['id'] + '/execute').json() == result
    assert len(second.get('/api/workflows/admin/cases').json()) == 1
    assert second.get('/api/agent-runs/audit').json()['verified'] is True


def test_agent_workflow_proposal_rejects_business_body_and_stopped_template(client):
    template = _active_record_template(client, 'admin')
    base = {'domain': 'admin', 'intent': 'admin.workflow.start'}
    rejected = client.post('/api/agent-runs/proposals', json={
        **base, 'payload': {'template_id': template['id'], 'title': 'private-business-text'},
    })
    assert rejected.status_code == 422
    assert 'private-business-text' not in client.get('/api/agent-runs/audit').text
    retired = client.post('/api/workflows/admin/templates/' + template['id'] + '/action', json={
        'key': 'retire-agent-template', 'version': template['version'], 'action': 'retire',
        'confirmed': True, 'note': '测试停用模板',
    })
    assert retired.status_code == 200
    assert client.post('/api/agent-runs/proposals', json={
        **base, 'payload': {'template_id': template['id']},
    }).status_code == 422


def test_agent_workflow_retry_after_audit_interruption_does_not_duplicate_case(client, setup, monkeypatch):
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD

    _, app, root = setup
    template = _active_record_template(client, 'admin')
    item = client.post('/api/agent-runs/proposals', json={
        'domain': 'admin', 'intent': 'admin.workflow.start',
        'payload': {'template_id': template['id']},
    }).json()
    client.post('/api/agent-runs/proposals/' + item['id'] + '/approve', json={})
    audit = app.state.agent_orchestrator
    original = audit._audit

    def interrupted(action, *args, **kwargs):
        if action == 'proposal.executed':
            raise ValueError('audit interrupted')
        return original(action, *args, **kwargs)

    monkeypatch.setattr(audit, '_audit', interrupted)
    uncertain = client.post('/api/agent-runs/proposals/' + item['id'] + '/execute')
    assert uncertain.status_code == 503
    assert '可能已建立' in uncertain.json()['detail']
    assert len(client.get('/api/workflows/admin/cases').json()) == 1
    retired = client.post('/api/workflows/admin/templates/' + template['id'] + '/action', json={
        'key': 'retire-after-agent-case', 'version': template['version'],
        'action': 'retire', 'confirmed': True, 'note': '恢复审计前停用模板',
    })
    assert retired.status_code == 200, retired.text
    again = create_app(root, password=PASSWORD)
    second = TestClient(again, base_url='http://127.0.0.1')
    second.headers['x-csrf-token'] = second.post('/api/login', json={
        'username': 'admin', 'password': PASSWORD,
    }).json()['csrf']
    open_item = next(row for row in second.get('/api/agent-runs/proposals').json() if row['id'] == item['id'])
    assert open_item['status'] == 'approved' and open_item['template_active'] is False
    completed = second.post('/api/agent-runs/proposals/' + item['id'] + '/execute')
    assert completed.status_code == 200, completed.text
    assert len(second.get('/api/workflows/admin/cases').json()) == 1
    assert second.post('/api/agent-runs/proposals/' + item['id'] + '/execute').json() == completed.json()


def test_agent_proposal_can_be_withdrawn_before_business_write(client, setup):
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD

    _, _, root = setup
    template = _active_record_template(client, 'admin')
    item = client.post('/api/agent-runs/proposals', json={
        'domain': 'admin', 'intent': 'admin.workflow.start',
        'payload': {'template_id': template['id']},
    }).json()
    assert client.post('/api/agent-runs/proposals/' + item['id'] + '/cancel').status_code == 200
    assert client.post('/api/agent-runs/proposals/' + item['id'] + '/execute').status_code == 409
    assert client.get('/api/workflows/admin/cases').json() == []
    assert client.get('/api/agent-runs/audit').json()['events'][-1]['action'] == 'proposal.cancelled'
    again = create_app(root, password=PASSWORD)
    second = TestClient(again, base_url='http://127.0.0.1')
    second.headers['x-csrf-token'] = second.post('/api/login', json={
        'username': 'admin', 'password': PASSWORD,
    }).json()['csrf']
    assert not second.get('/api/agent-runs/proposals').json()
    assert second.post('/api/agent-runs/proposals/' + item['id'] + '/execute').status_code == 409


def test_agent_workflow_start_in_fictional_production_mode(tmp_path):
    from app import create_app
    from core.mode import data_root
    from fastapi.testclient import TestClient

    password = 'Fictional-Production-Password-2026!'
    root = data_root(tmp_path / 'fictional-real', 'production', initialize=True)
    app = create_app(root, password=password, mode='production')
    client = TestClient(app, base_url='http://127.0.0.1')
    client.headers['x-csrf-token'] = client.post('/api/login', json={
        'username': 'admin', 'password': password,
    }).json()['csrf']
    template = _active_record_template(client, 'admin')
    item = client.post('/api/agent-runs/proposals', json={
        'domain': 'admin', 'intent': 'admin.workflow.start',
        'payload': {'template_id': template['id']},
    }).json()
    assert client.post('/api/agent-runs/proposals/' + item['id'] + '/approve', json={}).status_code == 200
    created = client.post('/api/agent-runs/proposals/' + item['id'] + '/execute')
    assert created.status_code == 200, created.text
    case_id = created.json()['business_result']['case_id']
    saved = client.get('/api/workflows/admin/cases/' + case_id).json()
    assert saved['data']['created_by'] == 'admin'
    assert (root / 'admin' / 'workflows' / 'records.sqlite3').is_file()
    assert not (root / 'admin' / 'workflows' / 'test.sqlite3').exists()
    assert client.get('/api/agent-runs/audit').json()['verified'] is True
