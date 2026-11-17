"""Auditable, source-bound decisions for monthly spending-plan differences."""
from datetime import date

from fastapi.testclient import TestClient

from app import create_app
from tests.test_flows import key, post
from tests.test_cashbook import confirmed
from tests.test_finance_planning import BASE, classify, line, overview, plan


def decide(client, issue, *, action='accept', version=None, fingerprint=None,
           command_key=None, status=200, synthetic=True, owner='', cause='',
           corrective_action='', evidence_note='', verification_note=''):
    body = {'key': command_key or key(),
            'version': version if version is not None else
            (issue['case']['version'] if issue.get('case') else 0),
            'issue_fingerprint': fingerprint or issue['issue_fingerprint'],
            'action': action, 'note': '虚构计划差异已由本人核对并说明原因',
            'owner': owner, 'cause': cause, 'corrective_action': corrective_action,
            'evidence_note': evidence_note, 'verification_note': verification_note,
            'confirmed': True, 'synthetic': synthetic}
    return post(client, BASE+'/issues/2026-09/'+issue['issue_id']+'/decision', body, status)


def overspend(client, *, amount='120', planned='100'):
    payment = confirmed(client, amount=amount)
    classify(client, payment, [line('technology', amount)])
    plan(client, outflow=planned, lines=[line('technology', planned)])
    issue = overview(client)['issues'][0]
    assert issue['kind'] == 'over_plan'
    return payment, issue


def test_accept_reopen_and_plan_change_recheck_without_changing_cash(client):
    payment, issue = overspend(client)
    first = decide(client, issue)
    assert first['version'] == 1 and first['data']['status'] == 'closed'
    accepted = overview(client)
    assert accepted['actual']['gross_outflow'] == '120.00'
    assert accepted['issues'][0]['case_status'] == 'closed'
    assert accepted['issues'][0]['amount'] == '20.00'
    assert accepted['entries'][0]['id'] == payment['id']
    plan(client, outflow='110', lines=[line('technology', '110')], version=2)
    changed = overview(client)['issues'][0]
    assert changed['issue_id'] == issue['issue_id']
    assert changed['case_status'] == 'stale'
    assert changed['amount'] == '10.00'
    decide(client, changed, fingerprint=issue['issue_fingerprint'], status=409)
    renewed = decide(client, changed)
    assert renewed['version'] == 2 and len(renewed['data']['history']) == 1
    current = overview(client)['issues'][0]
    assert current['case_status'] == 'closed'
    reopened = decide(client, current, action='reopen')
    assert reopened['version'] == 3 and reopened['data']['status'] == 'open'
    assert len(reopened['data']['history']) == 2
    assert overview(client)['issues'][0]['case_status'] == 'open'


def test_unclassified_or_changed_source_cannot_be_dismissed(client):
    payment = confirmed(client, amount='50')
    plan(client, outflow='40', lines=[line('office', '40')])
    report = overview(client)
    assert report['issues'][0]['kind'] == 'missing'
    assert 'issue_id' not in report['issues'][0]
    body = {'key': key(), 'version': 0, 'issue_fingerprint': '0'*64,
            'action': 'accept', 'note': '虚构资料已核对差异',
            'confirmed': True, 'synthetic': True}
    post(client, BASE+'/issues/2026-09/'+'0'*64+'/decision', body, 409)
    classify(client, payment, [line('office', '50')])
    issue = overview(client)['issues'][0]
    assert issue['kind'] == 'over_plan'
    decide(client, issue)
    attribution = client.get(BASE+'/entries/'+payment['id']).json()['attribution']
    classify(client, payment, [line('office', '50')], version=attribution['version'])
    assert overview(client)['issues'][0]['case_status'] == 'stale'


def test_unplanned_expense_decision_and_actual_fix(client):
    payment = confirmed(client, amount='50')
    classify(client, payment, [line('professional', '50')])
    plan(client, outflow='100', lines=[])
    issue = overview(client)['issues'][0]
    assert issue['kind'] == 'unplanned' and issue['amount'] == '50.00'
    decide(client, issue)
    assert overview(client)['issues'][0]['case_status'] == 'closed'
    plan(client, outflow='100', lines=[line('professional', '50')], version=2)
    report = overview(client)
    assert report['issues'] == []
    assert report['breakdown'][0]['actual'] == '50.00'


def test_decision_idempotency_auth_mode_and_restart(client, setup):
    _, issue = overspend(client)
    token = key()
    first = decide(client, issue, command_key=token)
    assert decide(client, issue, command_key=token) == first
    decide(client, issue, command_key=token, action='reopen', status=409)
    decide(client, issue, version=0, status=409)
    decide(client, issue, synthetic=False, status=422)
    anon = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anon.get(BASE+'/overview?period=2026-09').status_code == 401
    csrf = client.headers.pop('x-csrf-token')
    body = {'key': key(), 'version': 1, 'issue_fingerprint': issue['issue_fingerprint'],
            'action': 'reopen', 'note': '虚构差异重新打开核对',
            'confirmed': True, 'synthetic': True}
    assert client.post(BASE+'/issues/2026-09/'+issue['issue_id']+'/decision', json=body).status_code == 403
    client.headers['x-csrf-token'] = csrf
    other = create_app(setup[2], password='Synthetic-Test-2026!', today=lambda: date(2026, 9, 14))
    restarted = TestClient(other, base_url='http://127.0.0.1')
    login = restarted.post('/api/login', json={'username': 'admin', 'password': 'Synthetic-Test-2026!'})
    assert login.status_code == 200
    after = restarted.get(BASE+'/overview?period=2026-09').json()['issues'][0]
    assert after['case_status'] == 'closed'
    assert after['case']['version'] == 1


def test_issue_owner_correction_and_post_fix_verification(client):
    _, issue = overspend(client)
    first = decide(client, issue, owner='测试财务负责人',
                   cause='虚构费用归属超过本月计划，需要补齐差异原因',
                   corrective_action='虚构补充月度计划并重新核对付款原件',
                   evidence_note='虚构计划说明、付款凭据和归类记录')
    assert first['data']['status'] == 'closed'
    assert first['data']['owner'] == '测试财务负责人'
    assert first['data']['corrective_action'].startswith('虚构补充')
    closed = overview(client)['issues'][0]
    assert closed['case']['evidence_note'].startswith('虚构计划说明')

    reopened = decide(client, closed, action='reopen')
    assert reopened['data']['status'] == 'open'
    current = overview(client)['issues'][0]
    verified = decide(client, current, action='verify',
                      verification_note='已重新核对本月计划、付款原件和归类结果，整改结果符合记录')
    assert verified['data']['status'] == 'closed'
    assert verified['data']['verified_by'] == 'admin'
    assert verified['data']['verified_at']
    assert verified['data']['verification_note'].startswith('已重新核对')
    assert len(verified['data']['history']) == 2
    final = overview(client)['issues'][0]
    assert final['case_status'] == 'closed'
    assert final['case']['verification_note'].startswith('已重新核对')


def test_post_fix_verification_rejects_stale_current_issue(client):
    _, issue = overspend(client)
    decide(client, issue, owner='测试负责人', cause='虚构计划差异原因已核对',
           corrective_action='虚构补充依据并调整归属', evidence_note='虚构付款原件与计划说明')
    closed = overview(client)['issues'][0]
    reopened = decide(client, closed, action='reopen')
    plan(client, outflow='110', lines=[line('technology', '110')], version=2)
    stale = overview(client)['issues'][0]
    assert stale['case_status'] == 'stale'
    decide(client, stale, action='verify', version=reopened['version'],
           verification_note='虚构整改后复核说明已完成并与最新记录核对', status=409)
