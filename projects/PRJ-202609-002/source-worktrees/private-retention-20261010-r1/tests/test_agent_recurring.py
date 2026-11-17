"""Four-domain recurring agent reads: real local routes, scoped tokens, no writes."""
from datetime import date
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from core.workflow_recurring import PeriodStart, PeriodSkip, ScheduleCreate
from tests.test_workflow_recurring import recurring, template, key
from tests.test_workflow_recurring_fairness import enabled, DOMAINS
from tests.test_local_workflow_model import workbench
from tests.test_agent_read_tools import choice


def snapshot(app):
    return {domain: service.store.export() for domain, service in app.state.workflows.items()}


def ask(client, domain, question='周期办理有哪些积压？', **changes):
    response = client.post(f'/api/agents/{domain}/ask', json={
        'question': question, 'synthetic': True, **changes})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['tool_call']['name'] == domain + '.recurring_summary'
    assert body['mutated'] is False and body['requires_human_confirmation'] is True
    assert body['recurring_summary']['available'] is True
    return body


@pytest.mark.parametrize('domain', DOMAINS)
def test_no_rules_is_not_no_business_and_never_generates_on_read(recurring, domain, monkeypatch):
    client, app, _, _ = recurring
    before = snapshot(app)
    service = app.state.workflow_schedules[domain]
    monkeypatch.setattr(type(service), 'advance', lambda *_: pytest.fail('Agent reads cannot advance periods'))
    body = ask(client, domain)
    summary = body['recurring_summary']['summary']
    assert summary['rules']['total'] == summary['periods']['total'] == 0
    assert summary['backlog']['ungenerated_due'] == 0
    assert '没有登记周期规则' in body['answer']
    assert '其他事项' in body['answer']
    assert body['model'] is None
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', DOMAINS)
def test_pending_generation_and_owner_period_actions_have_distinct_counts(recurring, domain):
    client, app, _, _ = recurring
    service = app.state.workflow_schedules[domain]
    tpl = template(client, domain)
    first = enabled(service, tpl, 'PRIVATE-NAME-NOT-FOR-TOOL', start_on='2026-09-01', max_runs=100)
    second = enabled(service, tpl, '合成每月核对', cadence='monthly', start_on='2026-09-01', max_runs=12)
    before = snapshot(app)
    initial = ask(client, domain)['recurring_summary']
    assert initial['summary']['rules']['active'] == 2
    assert initial['summary']['periods']['total'] == 0
    assert initial['summary']['backlog']['ungenerated_due'] == 15
    assert initial['summary']['backlog']['rules_due'] == 2
    assert snapshot(app) == before
    assert service.advance() == 15
    rows = service.periods(first['id'])
    service.start(rows[0]['id'], PeriodStart(
        key=key(), version=rows[0]['version'], confirmed=True, note='PRIVATE-START-NOTE',
        title='PRIVATE-CASE-TITLE', synthetic=True, materials={'basis': 'PRIVATE-RAW-MATERIAL'}), 'admin')
    service.skip(rows[1]['id'], PeriodSkip(
        key=key(), version=rows[1]['version'], confirmed=True, note='PRIVATE-SKIP-NOTE'), 'admin')
    before = snapshot(app)
    body = ask(client, domain)
    tool = body['recurring_summary']
    assert tool['summary']['periods']['waiting'] == 13
    assert tool['summary']['periods']['started'] == tool['summary']['periods']['skipped'] == 1
    assert tool['summary']['backlog']['ungenerated_due'] == 0
    assert tool['summary']['periods']['waiting_actionable'] == 13
    raw = json.dumps(tool, ensure_ascii=False)
    for value in (first['id'], second['id'], tpl['id'], 'PRIVATE-NAME-NOT-FOR-TOOL',
                  'PRIVATE-RAW-MATERIAL', 'PRIVATE-START-NOTE', 'PRIVATE-CASE-TITLE', 'PRIVATE-SKIP-NOTE'):
        assert value not in raw
    assert 'business_completed' not in tool['summary']['periods']
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', DOMAINS)
def test_scoped_harness_tool_requires_domain_token_and_no_arguments(recurring, domain):
    client, app, _, _ = recurring
    enabled(app.state.workflow_schedules[domain], template(client, domain), '合成授权周期规则')
    token = client.post('/api/tools/token/'+domain).json()['token']
    headers = {'Authorization': 'Bearer '+token}
    before = snapshot(app)
    path = f'/api/{domain}/tools/run'
    response = client.post(path, headers=headers, json={'name': domain+'.recurring_summary'})
    assert response.status_code == 200, response.text
    assert response.json()['tool'] == domain+'.recurring_summary'
    assert response.json()['mutated'] is False
    assert client.post(path, json={'name': domain+'.recurring_summary'}).status_code == 403
    for arguments in ({'schedule_id': 'invented'}, {'path': '../other'}, {'advance': True}, {'period': '2026-09'}):
        assert client.post(path, headers=headers, json={
            'name': domain+'.recurring_summary', 'arguments': arguments}).status_code == 403
    other = next(item for item in DOMAINS if item != domain)
    assert client.post(f'/api/{other}/tools/run', headers=headers,
                       json={'name': other+'.recurring_summary'}).status_code == 403
    assert client.post(path, headers=headers, json={'name': domain+'.period.start'}).status_code == 403
    assert snapshot(app) == before
    client.post('/api/logout')
    assert client.post(path, headers=headers, json={'name': domain+'.recurring_summary'}).status_code == 403


@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('question', ['周期办理进度', '定期办理还有什么没做？', '周期积压有多少？'])
def test_deterministic_intent_and_ask_agree_without_a_model(recurring, domain, question):
    client, app, _, _ = recurring
    before = snapshot(app)
    response = client.post(f'/api/agents/{domain}/intent', json={'question': question, 'synthetic': True})
    assert response.status_code == 200, response.text
    assert response.json()['intent'] == domain+'.recurring_summary'
    assert response.json()['confidence'] == 'high' and response.json()['needs_clarification'] is False
    ask(client, domain, question)
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', DOMAINS)
def test_model_can_select_only_summary_name_never_receives_summary_or_identifiers(tmp_path, domain):
    sent = []

    def responder(request):
        sent.append(json.loads(request.content))
        assert len(sent) == 1, 'Recurring summaries must not be sent for a second model rewrite'
        return choice(domain+'.recurring_summary')

    client, app = workbench(tmp_path, responder)
    tpl = template(client, domain)
    rule = enabled(app.state.workflow_schedules[domain], tpl, 'PRIVATE-RULE-FOR-MODEL-BOUNDARY')
    before = snapshot(app)
    body = ask(client, domain, '这部分登记情况如何？')
    assert body['mode'] == 'local-model-read-tool' and body['model'] == 'local/Qwen3-8B'
    assert len(sent) == 1
    raw = json.dumps(sent, ensure_ascii=False)
    assert domain+'.recurring_summary' in raw
    assert rule['id'] not in raw and tpl['id'] not in raw and 'PRIVATE-RULE-FOR-MODEL-BOUNDARY' not in raw
    assert 'summary' not in json.loads(sent[0]['messages'][1]['content'])
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', DOMAINS)
def test_explicit_period_question_skips_configured_model_entirely(tmp_path, domain):
    client, app = workbench(tmp_path, lambda *_: pytest.fail('Explicit recurring query needs no model request'))
    before = snapshot(app)
    body = ask(client, domain)
    assert body['mode'] == 'deterministic-local' and body['model'] is None
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', DOMAINS)
def test_missing_connection_is_unavailable_not_zero(recurring, domain, monkeypatch):
    client, app, _, _ = recurring
    before = snapshot(app)
    readers = app.state.agent_hub.read_tools
    monkeypatch.setattr(readers, 'workflows', {**readers.workflows, domain: None})
    response = client.post(f'/api/agents/{domain}/ask', json={'question': '周期办理还有哪些？', 'synthetic': True})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['tool_call']['name'] == domain+'.recurring_summary'
    assert body['recurring_summary']['available'] is False
    assert body['recurring_summary']['summary'] is None
    assert '暂不可读取' in body['answer'] and '没有登记周期规则' not in body['answer']
    assert body['evidence'] == [] and snapshot(app) == before


@pytest.mark.parametrize('changes,today,expected', [
    ({'cadence': 'daily', 'start_on': '2026-09-01'}, date(2026, 9, 14), 14),
    ({'cadence': 'weekly', 'start_on': '2026-09-01'}, date(2026, 9, 14), 2),
    ({'cadence': 'monthly', 'start_on': '2026-01-31'}, date(2026, 9, 14), 8),
    ({'cadence': 'monthly', 'start_on': '2026-01-31', 'end_on': '2026-03-30'}, date(2026, 9, 14), 2),
    ({'cadence': 'yearly', 'start_on': '2024-02-29'}, date(2026, 2, 28), 3),
    ({'cadence': 'daily', 'start_on': '2026-09-01', 'interval': 3}, date(2026, 9, 14), 5),
    ({'cadence': 'daily', 'start_on': '2026-09-01', 'max_runs': 2}, date(2026, 9, 14), 2),
    ({'cadence': 'daily', 'start_on': '2026-09-01', 'end_on': '2026-09-04'}, date(2026, 9, 14), 4),
    ({'cadence': 'monthly', 'start_on': '2026-09-30'}, date(2026, 9, 14), 0),
    ({'cadence': 'daily', 'start_on': '0001-01-01'}, date(9999, 12, 31), 3652059),
])
def test_backlog_math_preserves_calendar_anchor_without_unbounded_generation(recurring, changes, today, expected):
    client, app, _, clock = recurring
    service = app.state.workflow_schedules['admin']
    enabled(service, template(client), '合成日期边界', **{'max_runs': None, **changes})
    clock[0] = today
    before = snapshot(app)
    tool = ask(client, 'admin')['recurring_summary']
    assert tool['summary']['backlog']['ungenerated_due'] == expected
    assert tool['summary']['periods']['total'] == 0
    assert snapshot(app) == before


def test_summary_limits_output_rows_without_losing_totals(recurring):
    client, app, _, _ = recurring
    service = app.state.workflow_schedules['admin']
    tpl = template(client)
    for index in range(100):
        enabled(service, tpl, f'输出上限合成规则-{index:03d}', start_on='2026-09-01', max_runs=100)
    before = snapshot(app)
    tool = ask(client, 'admin')['recurring_summary']
    assert tool['summary']['rules']['total'] == 100
    assert tool['summary']['backlog']['ungenerated_due'] == 1400
    assert len(tool['items']) == 20 and tool['omitted_rules'] == 80
    assert len(json.dumps(tool, ensure_ascii=False).encode('utf-8')) < 32*1024
    assert snapshot(app) == before


def test_legacy_legal_scoped_read_still_uses_native_boundary(recurring):
    client, app, _, _ = recurring
    token = client.post('/api/tools/token/legal').json()['token']
    headers = {'Authorization': 'Bearer '+token}
    before = snapshot(app)
    response = client.post('/api/legal/tools/run', headers=headers, json={'name': 'legal.review_checks'})
    assert response.status_code == 200, response.text
    assert response.json() == {'mode': 'deterministic-read-only', 'items': app.state.agent_hub.legal.checks()}
    assert client.post('/api/legal/tools/run', headers=headers,
                       json={'name': 'legal.attention'}).status_code == 403
    assert snapshot(app) == before


@pytest.mark.parametrize('domain', DOMAINS)
def test_paused_retired_and_changed_templates_do_not_look_actionable(recurring, domain):
    from core.workflow_recurring import ScheduleAction
    client, app, _, clock = recurring
    service = app.state.workflow_schedules[domain]
    tpl = template(client, domain)
    paused = enabled(service, tpl, '合成暂停规则', cadence='monthly', start_on='2026-09-01')
    blocked = enabled(service, tpl, '合成旧版本规则', cadence='monthly', start_on='2026-09-01')
    retired = enabled(service, tpl, '合成停用规则', cadence='monthly', start_on='2027-01-01')
    assert service.advance() == 2
    for row, action in ((paused, 'pause'), (retired, 'retire')):
        current = service.get(row['id'])
        service.act(row['id'], ScheduleAction(key=key(), version=current['version'],
                    action=action, confirmed=True, note='本人核对合成调整'), 'admin')
    template(client, domain, previous_id=tpl['id'])
    clock[0] = date(2026, 10, 1)
    before = snapshot(app)
    tool = ask(client, domain)['recurring_summary']
    assert tool['summary']['rules']['paused'] == tool['summary']['rules']['retired'] == 1
    assert tool['summary']['rules']['blocked_active'] == 1
    assert tool['summary']['periods']['waiting_suspended'] == 1
    assert tool['summary']['periods']['waiting_blocked'] == 1
    assert tool['summary']['periods']['waiting_actionable'] == 0
    assert tool['summary']['backlog']['blocked_due'] == 1
    assert tool['summary']['backlog']['ungenerated_due'] == 0
    assert blocked['id'] not in json.dumps(tool)
    assert snapshot(app) == before
