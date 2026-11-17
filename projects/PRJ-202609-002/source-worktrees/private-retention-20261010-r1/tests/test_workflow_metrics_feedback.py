"""SOP performance signals and version-pinned feedback stay traceable and local."""

from copy import deepcopy
from datetime import date, datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app import create_app
from core.workflow_metrics import execution_metrics
from tests.test_workflows import BASE, PASSWORD, action, case, command, complete, definition, post, template


def feedback(client, case_id, *, category='missing_step', note='缺少实际验收核对环节',
             domain='admin', key=None, synthetic=True, status=200):
    return post(client, f'/api/workflows/{domain}/feedback', {
        'key': key or str(uuid4()), 'case_id': case_id, 'category': category,
        'note': note, 'confirmed': True, 'synthetic': synthetic,
    }, status)


def feedback_action(client, row, name, *, template_id=None, status=200, domain='admin'):
    return post(client, f'/api/workflows/{domain}/feedback/{row["id"]}/action',
                command(row, action=name, note='本人已核对改版处理',
                        resolution_template_id=template_id, confirmed=True), status)


def test_feedback_is_pinned_to_case_version_and_resolved_only_by_published_newer_template(client):
    first = template(client)
    run = case(client, first)
    item = feedback(client, run['id'])
    assert item['data']['template_id'] == first['id']
    assert item['data']['template_revision'] == 1
    assert item['data']['case_version'] == run['version']
    assert feedback_action(client, item, 'resolve', template_id=first['id'], status=409)['detail']

    revised = deepcopy(definition())
    revised['purpose'] = '改进后的采购流程核对说明'
    draft = template(client, spec=revised, publish=False, previous=first['id'])
    assert feedback_action(client, item, 'resolve', template_id=draft['id'], status=409)['detail']
    published = post(client, BASE + f'/templates/{draft["id"]}/action',
                     command(draft, action='publish', confirmed=True, note='本人核对后启用新版'))
    resolved = feedback_action(client, item, 'resolve', template_id=published['id'])
    assert resolved['data']['status'] == 'resolved'
    assert resolved['data']['resolution_template_id'] == published['id']
    assert resolved['data']['history'][0]['actor'] == 'admin'
    assert client.get(BASE + f'/cases/{run["id"]}').json()['data']['template_revision'] == 1
    assert feedback_action(client, resolved, 'resolve', template_id=published['id'], status=409)['detail']
    reopened = feedback_action(client, resolved, 'reopen')
    assert reopened['data']['status'] == 'open'
    dismissed = feedback_action(client, reopened, 'dismiss')
    assert dismissed['data']['status'] == 'dismissed'
    assert len(dismissed['data']['history']) == 3

    exported = client.get(BASE + f'/cases/{run["id"]}/export').json()
    assert exported['payload']['feedback'][0]['id'] == item['id']
    assert len(exported['payload']['feedback_events']) == 4


def test_feedback_is_idempotent_private_to_domain_and_mode_checked(client, setup):
    run = case(client, template(client))
    reused_key = str(uuid4())
    first = feedback(client, run['id'], key=reused_key)
    assert feedback(client, run['id'], key=reused_key)['id'] == first['id']
    assert feedback(client, run['id'], key=reused_key, note='不同的流程问题', status=409)['detail']
    assert feedback(client, run['id'], synthetic=False, status=422)['detail']
    assert feedback(client, str(uuid4()), status=404)['detail']
    assert feedback(client, run['id'], domain='legal', status=404)['detail']
    assert client.get(f'/api/workflows/legal/feedback/{first["id"]}').status_code == 404
    assert client.get('/api/workflows/legal/feedback', params={'case_id': run['id']}).status_code == 404
    assert client.get(BASE + '/feedback', params={'case_id': run['id']}).json()[0]['id'] == first['id']
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    assert outsider.get(BASE + '/feedback').status_code == 401
    assert outsider.post(BASE + '/feedback', json={}).status_code == 401
    csrf = client.headers.pop('x-csrf-token')
    assert client.post(BASE + '/feedback', json={}).status_code == 403
    client.headers['x-csrf-token'] = csrf


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
def test_each_domain_has_own_feedback_and_review_snapshot(client, domain):
    base = '/api/workflows/' + domain
    run = case(client, template(client, base), base)
    item = feedback(client, run['id'], domain=domain)
    report = client.get(base + '/metrics').json()
    assert report['domain'] == domain and report['total'] == 1
    assert report['feedback_counts']['open'] == 1
    assert report['feedback'][0]['id'] == item['id']
    assert client.get(base + '/feedback', params={'case_id': run['id']}).json()[0]['id'] == item['id']
    for other in {'finance', 'legal', 'people', 'admin'} - {domain}:
        assert client.get(f'/api/workflows/{other}/feedback/{item["id"]}').status_code == 404


def test_feedback_resolution_replay_and_stale_version_are_guarded(client):
    run = case(client, template(client))
    item = feedback(client, run['id'])
    body = command(item, action='dismiss', note='本人核对后暂不采纳',
                   resolution_template_id=None, confirmed=True)
    path = BASE + f'/feedback/{item["id"]}/action'
    first = post(client, path, body)
    assert post(client, path, body) == first
    assert post(client, path, {**body, 'note': '同一请求改成另一说明'}, 409)['detail']
    assert post(client, path, {**body, 'key': str(uuid4())}, 409)['detail']


def test_metrics_trace_returns_corrections_exceptions_and_feedback(client):
    run = case(client, template(client), materials={'amount': '200'})
    run = complete(client, run, 'review')
    run = post(client, BASE + f'/cases/{run["id"]}/materials', command(run,
        materials={'amount': '300'}, reason='人工修正已核对的金额', confirmed=True))
    run = complete(client, run, 'review')
    run = action(client, run, 'reopen_step', step='review')
    run = post(client, BASE + f'/cases/{run["id"]}/deadline', command(run,
        step='review', due='2026-09-01', reason='重新确定办理期限', confirmed=True))
    run = action(client, run, 'pause')
    feedback(client, run['id'])
    metrics = client.get(BASE + '/metrics').json()
    assert metrics['domain'] == 'admin' and metrics['total'] == 1
    assert metrics['paused'] == 1 and metrics['pending_steps'] == 0
    assert metrics['reopened_steps'] == 1
    assert metrics['activity']['return_events'] == 1
    assert metrics['activity']['invalidated_steps'] >= 2
    assert metrics['activity']['manual_corrections'] == 2
    assert metrics['exceptions']['paused_cases'] == 1
    assert metrics['feedback_counts']['open'] == 1
    insight = metrics['case_insights'][0]
    assert insight['case_id'] == run['id']
    assert insight['return_events'] == 1 and insight['manual_corrections'] == 2
    assert {'reopen_step', 'materials.updated', 'deadline.changed', 'pause'} <= {
        ref['action'] for ref in insight['history_refs']}
    assert metrics['by_template'][0]['case_ids'] == [run['id']]
    assert metrics['by_template'][0]['template_revision'] == 1
    assert metrics['by_template'][0]['open_feedback'] == 1


def test_metrics_include_bounded_workflow_incidents(client):
    run = case(client, template(client))
    incident = post(client, BASE + f'/cases/{run["id"]}/incidents', {
        **command(run, kind='failure', step='review', note='测试依赖暂时不可用',
                  evidence=[], confirmed=True)
    })
    incident = post(client, BASE + f'/cases/{run["id"]}/incidents/{incident["id"]}/action', {
        **command(incident, action='retry', note='本人确认只登记一次重试请求',
                  evidence=[], confirmed=True)
    })
    post(client, BASE + f'/cases/{run["id"]}/incidents/{incident["id"]}/action', {
        **command(incident, action='takeover', note='本人接管后线下核对',
                  evidence=[], confirmed=True)
    })
    metrics = client.get(BASE + '/metrics').json()
    incident_metrics = metrics['exceptions']['workflow_incidents']
    assert incident_metrics['total'] == 1
    assert incident_metrics['unresolved'] == 1
    assert incident_metrics['human_takeover'] == 1
    assert incident_metrics['retry_requests'] == 1
    assert incident_metrics['takeover_events'] == 1
    assert incident_metrics['external_action_performed'] == 0
    insight = metrics['case_insights'][0]
    assert insight['incident_count'] == 1
    assert insight['open_incidents'] == 1
    assert insight['retry_attempts'] == 1
    assert insight['human_takeovers'] == 1
    assert '有未解决异常' in insight['exception_flags']
    version = metrics['by_template'][0]
    assert version['incident_count'] == 1
    assert version['open_incidents'] == 1
    assert version['retry_attempts'] == 1
    assert version['human_takeovers'] == 1


def test_duration_is_calendar_time_with_explainable_case_refs():
    base = {'id': 'case-a', 'data': {'title': '虚构办理', 'status': 'completed',
        'template_id': 'template-a', 'template_revision': 1,
        'definition': {'code': 'TEST-01', 'name': '虚构流程'},
        'created_at': '2026-09-20T00:00:00+00:00',
        'closed_at': '2026-09-20T12:00:00+00:00', 'history': [], 'steps': {}}}
    snapshot = execution_metrics('admin', [base], [], [],
        now=datetime(2026, 9, 21, tzinfo=timezone.utc))
    assert snapshot['duration']['completed_cases'] == 1
    assert snapshot['duration']['average_completed_calendar_hours'] == 12
    assert snapshot['duration']['median_completed_calendar_hours'] == 12
    assert snapshot['case_insights'][0]['elapsed_calendar_hours'] == 12
    assert snapshot['by_template'][0]['average_completed_calendar_hours'] == 12
    stale = deepcopy(base)
    stale['business_check'] = {'stale_steps': ['verify']}
    current = execution_metrics('admin', [stale], [], [],
        now=datetime(2026, 9, 21, tzinfo=timezone.utc))
    assert current['exceptions']['stale_business_cases'] == 1
    assert current['case_insights'][0]['exception_flags'] == ['关联业务结果待重核']


def test_production_backup_restores_feedback_and_metrics(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore

    root = data_root(tmp_path / 'real', 'production', initialize=True)
    app = create_app(root, password=PASSWORD, mode='production', today=lambda: date(2026, 9, 14))
    original = TestClient(app, base_url='http://127.0.0.1')
    original.headers['x-csrf-token'] = post(original, '/api/login',
        {'username': 'admin', 'password': PASSWORD})['csrf']
    run = case(original, template(original), synthetic=False)
    item = feedback(original, run['id'], synthetic=False)
    source = original.get(BASE + '/metrics').json()
    archive = tmp_path / 'feedback-cold-backup.zip'
    backup(root, archive)
    restored_root = tmp_path / 'restored'
    restore(archive, restored_root)
    restored = create_app(restored_root, password=PASSWORD, mode='production',
                          today=lambda: date(2026, 9, 14))
    after = TestClient(restored, base_url='http://127.0.0.1')
    after.headers['x-csrf-token'] = post(after, '/api/login',
        {'username': 'admin', 'password': PASSWORD})['csrf']
    assert after.get(BASE + f'/feedback/{item["id"]}').json() == item
    current = after.get(BASE + '/metrics').json()
    assert current['feedback_counts'] == source['feedback_counts']
    assert current['by_template'][0]['case_ids'] == [run['id']]
