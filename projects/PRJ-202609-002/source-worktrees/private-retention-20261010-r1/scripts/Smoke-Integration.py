"""Actual extracted package + real finance child, loopback/synthetic data only."""
import argparse
from datetime import date, datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4
from zipfile import ZipFile
import httpx


class Inputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.values = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and 'name' in attrs:
            self.values[attrs['name']] = attrs.get('value', '')


def post(client, path, body, expected=200):
    response = client.post(path, json=body)
    if response.status_code != expected:
        raise AssertionError(f'{path}: expected {expected}, got {response.status_code}')
    return response.json()


def command(row, **extra):
    return {'key': str(uuid4()), 'version': row['version'], **extra}


def done(row):
    return command(row, confirmed=True, note='合成用户已核对测试办理结果')


def accept_employee_material(client, row, material_key, raw):
    """Supply an employee-owned synthetic original through the real material API."""
    base = f"/api/people/employment/{row['id']}"
    response = client.post(base + '/originals', content=raw, headers={
        'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
        'x-record-version': str(row['version']), 'x-file-name': material_key + '.txt',
        'x-change-reason': 'SMOKE-MATERIAL-SOURCE'})
    assert response.status_code == 200, response.text
    row = response.json()
    original_id = row['data']['originals'][-1]
    row = post(client, base + '/materials/' + material_key, command(row,
        action='accept', original_id=original_id, confirmed=True,
        note='合成用户已对照原件核对本阶段材料'))
    entry = row['data']['material_catalog']['entries'][material_key]
    assert entry['decision'] == 'accepted' and entry['original_sha256'] == sha256(raw).hexdigest()
    original = client.get(base + '/originals/' + original_id)
    assert original.status_code == 200 and original.content == raw
    return row


def explicit_synthetic_settlement(client, employee):
    """Declare this fictional journey's zero scope with three owned originals."""
    base = '/api/people/settlements'
    row = post(client, base, {'key': str(uuid4()), 'employee_id': employee['id']})
    items = []
    for category in ('salary', 'compensation', 'loan'):
        raw = ('Fictional independent ' + category + ' review: explicitly zero; '
               'not inferred from missing registration.').encode('utf-8')
        response = client.post(base + '/' + row['id'] + '/originals', content=raw, headers={
            'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
            'x-record-version': str(row['version']), 'x-file-name': category + '-review.txt',
            'x-change-reason': 'SMOKE-EXPLICIT-SETTLEMENT-SCOPE'})
        assert response.status_code == 200, response.text
        row = response.json()
        original_id = row['data']['originals'][-1]
        original = client.get(base + '/' + row['id'] + '/originals/' + original_id)
        assert original.status_code == 200 and original.content == raw
        assert original.headers['cache-control'] == 'no-store'
        items.append({'category': category, 'amount': '0.00', 'original_id': original_id,
            'reference': 'SMOKE-EXPLICIT-' + category,
            'explanation': '仅本虚构办理明确核对零金额，有独立书面依据，不是未登记即无欠款'})
    path = '/api/people/employment/' + employee['id'] + '/settlement-check'
    assessment = client.get(path)
    assert assessment.status_code == 200
    row = post(client, base + '/' + row['id'] + '/review', command(row,
        confirmed=True, note='合成用户逐项核对本人结算原件', items=items,
        source_fingerprint=assessment.json()['source_fingerprint']))
    checked = client.get(path).json()
    assert checked['ready'] and checked['review_current']
    assert checked['employee_id'] == employee['id'] and checked['plan_id'] == row['id']
    assert checked['totals'] == {'salary': '0.00', 'compensation': '0.00', 'loan': '0.00'}
    assert len(checked['items']) == 3 and checked['professional_approval_verified'] is False
    return checked


def new_journeys(client, evidence):
    # Verify the intent matcher is advisory, bounded and able to ask for
    # clarification without creating a business case.  The templates are
    # synthetic and scoped to this smoke instance only.
    definitions = [
        ('B-10-SMOKE-FIRST', '合成采购流程一'),
        ('B-10-SMOKE-SECOND', '合成采购流程二'),
    ]
    template_rows = []
    for code, name in definitions:
        template = post(client, '/api/workflows/admin/templates', {
            'key': str(uuid4()), 'definition': {
                'code': code, 'name': name, 'purpose': '仅用于合成意图澄清测试',
                'materials': [], 'steps': [{'key': 'review', 'title': '核对申请',
                                             'instructions': '仅用于合成测试'}],
            },
        })
        template_rows.append(template)
        post(client, f"/api/workflows/admin/templates/{template['id']}/action",
             {'key': str(uuid4()), 'version': template['version'], 'action': 'publish',
              'confirmed': True, 'note': '合成烟测启用模板'})
    intent = post(client, '/api/agents/admin/workflow-intent', {
        'question': '采购怎么处理', 'synthetic': True,
    })
    assert intent['match'] is None and intent['needs_clarification'] is True
    assert len(intent['candidates']) == 2
    assert all(set(item) == {'template_id', 'name', 'revision', 'preview'}
               for item in intent['candidates'])
    semantic = post(client, '/api/agents/admin/intent', {
        'question': '我想发起一个行政办理', 'synthetic': True,
    })
    assert semantic['intent'] == 'admin.workflow.start'
    assert semantic['confidence'] == 'medium'
    assert semantic['needs_clarification'] is True
    assert semantic['mutated'] is False
    assert semantic['requires_human_confirmation'] is True
    assert client.get('/api/workflows/admin/cases').json() == []
    admin_case = post(client, '/api/workflows/admin/cases', {
        'key': str(uuid4()), 'template_id': template_rows[0]['id'],
        'title': '合成结案门禁测试', 'synthetic': True,
    })
    closeout = client.get(f"/api/workflows/admin/cases/{admin_case['id']}/closeout")
    assert closeout.status_code == 200
    assert closeout.json()['mutated'] is False and closeout.json()['pending_steps']
    admin_case = post(client, f"/api/workflows/admin/cases/{admin_case['id']}/action",
                      command(admin_case, action='complete_step', step='review', confirmed=True,
                              note='合成用户已核对结案门禁',
                              evidence=[{'kind': 'manual', 'description': '合成烟测已核对结案依据'}]))
    admin_case = post(client, f"/api/workflows/admin/cases/{admin_case['id']}/action",
                      command(admin_case, action='close', confirmed=True,
                              note='合成用户已核对结案门禁'))
    closeout = client.get(f"/api/workflows/admin/cases/{admin_case['id']}/closeout").json()
    assert closeout['case_status'] == 'completed' and closeout['blockers'] == []
    assert closeout['archive_supported'] is True and closeout['archive_ready'] is True
    archive_response = client.get(f"/api/workflows/admin/cases/{admin_case['id']}/archive")
    assert archive_response.status_code == 200
    assert archive_response.headers['x-content-sha256'] == sha256(archive_response.content).hexdigest()
    with ZipFile(io.BytesIO(archive_response.content)) as archive:
        manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
        assert manifest['format'] == 'function-workflow-archive/1'
        assert manifest['scope'] == 'workflow-record-and-direct-evidence'
        assert {'workflow/record.json', 'README.md', 'Verify-Archive.py'} <= set(archive.namelist())
    (evidence / 'admin-generic-workflow-archive.zip').write_bytes(archive_response.content)
    text = '【测试资料】\n合同名称：测试联合合同\n对方：测试公司\n金额：200.00\n履约日期：2026-09-30\n履约事项：测试交付'
    row = post(client, '/api/legal/intake', {'text': text, 'key': str(uuid4()), 'synthetic': True})
    row = post(client, f"/api/legal/records/{row['id']}/confirm", command(row, confirmed=True,
        title='测试联合合同', party='测试公司', amount='200.00', due='2026-09-30', obligation='测试交付'))
    evidence_response = client.post(f"/api/legal/records/{row['id']}/originals",
        content=b'synthetic legal resolution evidence', headers={
            'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
            'x-record-version': str(row['version']), 'x-file-name': 'resolution-note.txt',
            'x-change-reason': 'package-smoke-resolution'})
    assert evidence_response.status_code == 200
    row = evidence_response.json()
    evidence_id = row['data']['originals'][-1]
    resolution = post(client, f"/api/legal/records/{row['id']}/resolutions", command(row,
        kind='termination', decision='terminate', reason='合成测试决定停止项目并跟进结算。',
        impact='验证法务决定提醒与原件闭环。', occurred_on='2026-09-14',
        follow_up_due='2026-09-14', evidence=[evidence_id], confirmed=True))
    reminders = post(client, '/api/reminders/legal/refresh', {})
    reminder = next(item for item in reminders
                    if item['data'].get('source_type') == 'legal_resolution'
                    and item['data'].get('case_id') == resolution['id'])
    assert reminder['data']['status'] == 'open'
    post(client, f"/api/reminders/legal/{reminder['id']}/action?source=legal_resolution",
         command(reminder, action='read'))
    closed = post(client, f"/api/legal/records/{row['id']}/resolutions/{resolution['id']}/action",
                  command(resolution, action='close', note='合成用户已核对原件并关闭决定。',
                          evidence=[evidence_id], confirmed=True))
    assert closed['data']['status'] == 'closed'
    reminders = post(client, '/api/reminders/legal/refresh', {})
    assert next(item for item in reminders if item['id'] == reminder['id'])['data']['status'] == 'closed'
    review_contract = post(client, '/api/legal/intake', {
        'text': '【测试资料】\n合同名称：外部复核测试合同\n对方：测试复核公司\n金额：300.00\n履约日期：2026-09-30\n履约事项：测试复核',
        'key': str(uuid4()), 'synthetic': True})
    review_contract = post(client, f"/api/legal/records/{review_contract['id']}/confirm",
                           command(review_contract, confirmed=True, title='外部复核测试合同',
                                   party='测试复核公司', amount='300.00', due='2026-09-30', obligation='测试复核'))
    review_evidence_response = client.post(f"/api/legal/records/{review_contract['id']}/originals",
        content=b'synthetic external review evidence', headers={
            'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
            'x-record-version': str(review_contract['version']), 'x-file-name': 'external-review.txt',
            'x-change-reason': 'package-smoke-external-review'})
    assert review_evidence_response.status_code == 200
    review_contract = review_evidence_response.json()
    review_evidence_id = review_contract['data']['originals'][-1]
    required_review = post(client, f"/api/legal/records/{review_contract['id']}/resolutions",
        command(review_contract, kind='dispute', decision='escalate', reason='合成外部复核决定。',
                impact='验证责任期限和复核门禁。', occurred_on='2026-09-14', responsible_party='测试复核方',
                responsible_due='2026-09-20', requires_external_review=True,
                evidence=[review_evidence_id], confirmed=True))
    blocked_close = client.post(
        f"/api/legal/records/{review_contract['id']}/resolutions/{required_review['id']}/action",
        json=command(required_review, action='close', note='合成测试不得跳过复核',
                      evidence=[review_evidence_id], confirmed=True))
    assert blocked_close.status_code == 409
    review = post(client, f"/api/legal/records/{review_contract['id']}/resolutions/{required_review['id']}/review",
                  command(required_review, reviewer='测试复核方', reference='SMOKE-REVIEW-01',
                          outcome='已完成虚构事实复核，仍需本人决定。', reviewed_on='2026-09-14',
                          evidence=[review_evidence_id], confirmed=True))
    reviewed_close = post(client,
        f"/api/legal/records/{review_contract['id']}/resolutions/{required_review['id']}/action",
        command(review, action='close', note='合成用户已核对外部复核依据。',
                evidence=[review_evidence_id], confirmed=True))
    assert reviewed_close['data']['external_review']['status'] == 'completed'
    row = post(client, f"/api/legal/records/{row['id']}/plan", command(row, confirmed=True,
        reason='合成烟测建立履约汇总', items=[{
            'title': '测试交付', 'kind': 'delivery', 'responsible': '测试经办人',
            'due': '2026-09-30', 'notice_days': 7,
            'source_reference': '合成合同履约条款',
        }]))
    legal_summary = client.get(f"/api/legal/records/{row['id']}/milestones/summary")
    assert legal_summary.status_code == 200
    legal_buckets = legal_summary.json()['due_buckets']
    assert sum(legal_buckets.values()) == 1
    legal_token = post(client, '/api/tools/token/legal', {})['token']
    legal_agent_summary = client.post('/api/legal/tools/run', json={'name': 'legal.obligation_summary'},
                                      headers={'Authorization': 'Bearer ' + legal_token})
    assert legal_agent_summary.status_code == 200 and legal_agent_summary.json()['mutated'] is False
    assert sum(legal_agent_summary.json()['due_buckets'].values()) == 1
    obligation_id = row['data']['obligations'][0]['id']
    row = post(client, f"/api/legal/records/{row['id']}/obligations/{obligation_id}/action", command(row,
        action='complete', note='合成用户已核对交付依据', occurred_on='2026-09-14',
        evidence=[evidence_id], confirmed=True))
    row = post(client, f"/api/legal/records/{row['id']}/complete", done(row))
    # Completion changes the contract context; a closed old decision cannot clear it.
    refused_archive = post(client, f"/api/legal/records/{row['id']}/archive", done(row), 409)
    assert refused_archive['detail'] == '已关闭决定仍对应旧合同上下文，请明确替代重核后再归档。'
    fresh_resolution = post(client,
        f"/api/legal/records/{row['id']}/resolutions/{closed['id']}/recheck", command(closed,
            target_contract_id=row['id'], contract_version=row['version'],
            kind=closed['data']['kind'], decision=closed['data']['decision'],
            reason='合成用户对照现有原件与履约结果，明确替代旧版决定。',
            impact='仅记录当前合同的合成本人决定，不自动改变付款或专业结论。',
            occurred_on='2026-09-14', follow_up_due='2026-09-14',
            evidence=[evidence_id], confirmed=True))
    assert fresh_resolution['data']['contract_version'] == row['version']
    assert fresh_resolution['data']['supersedes']['resolution_id'] == closed['id']
    fresh_resolution = post(client,
        f"/api/legal/records/{row['id']}/resolutions/{fresh_resolution['id']}/action",
        command(fresh_resolution, action='close', note='合成用户已核对当前合同版本及原件，关闭替代决定。',
                evidence=[evidence_id], confirmed=True))
    retained_response = client.get(f"/api/legal/records/{row['id']}/resolutions/{closed['id']}")
    assert retained_response.status_code == 200
    retained = retained_response.json()
    assert retained['data']['status'] == 'superseded'
    assert retained['data']['history'][:-1] == closed['data']['history']
    assert retained['data']['replaced_by']['resolution_id'] == fresh_resolution['id']
    row = post(client, f"/api/legal/records/{row['id']}/archive", done(row))
    assert row['data']['status'] == 'archived'
    legal_package = client.get(f"/api/legal/records/{row['id']}/archive-package")
    assert legal_package.status_code == 200
    with ZipFile(io.BytesIO(legal_package.content)) as archive:
        ledger = json.loads(archive.read('resolutions/ledger.json'))
        resolution_rows = {item['id']: item for item in ledger['records']}
        assert set(resolution_rows) == {closed['id'], fresh_resolution['id']}
        assert resolution_rows[closed['id']]['data']['status'] == 'superseded'
        assert resolution_rows[fresh_resolution['id']]['data']['status'] == 'closed'
        assert ledger['professional_approval_verified'] is False
        assert len(ledger['originals']) == 1
        assert archive.read(ledger['originals'][0]['path']) == b'synthetic legal resolution evidence'
    (evidence / 'legal-resolution-recheck-archive.zip').write_bytes(legal_package.content)
    employee = post(client, '/api/people/records', {'name': '测试联合员工', 'role': '测试岗位', 'code': 'TEST-SMOKE-P01',
        'start': '2026-09-01', 'probation_end': '2026-09-30', 'synthetic': True, 'key': str(uuid4())})
    employee_base = f"/api/people/employment/{employee['id']}"
    post(client, f"/api/people/records/{employee['id']}/task",
         command(employee, task='核对入职资料', done=True), 409)
    employee = post(client, employee_base + '/materials/catalog', command(employee,
        requirements=[
            {'key': 'offer', 'label': '合成入职批准依据', 'stages': ['onboarding'], 'required': True, 'when': {}},
            {'key': 'handover', 'label': '合成离职交接依据', 'stages': ['offboarding'], 'required': True, 'when': {}},
        ], approval_reference='SMOKE-MATERIAL-APPROVAL',
        note='本合成测试已分别核准入职和离职材料要求', confirmed=True))
    post(client, f"/api/people/records/{employee['id']}/task",
         command(employee, task='核对入职资料', done=True), 409)
    employee = accept_employee_material(client, employee, 'offer', b'Fictional approved onboarding material')
    for task in employee['data']['tasks']:
        employee = post(client, f"/api/people/records/{employee['id']}/task", command(employee, task=task, done=True))
    employee = post(client, f"/api/people/records/{employee['id']}/activate", done(employee))
    # H-12: common employee phrasing is normalized locally, but the answer
    # remains an exact citation from an enabled, human-reviewed source.
    policy = post(client, '/api/people/policies', {
        'key': str(uuid4()), 'code': 'TEST-SMOKE-HR-POLICY', 'revision': 1,
        'title': '合成请假制度', 'source_reference': 'SMOKE-H12-APPROVAL',
        'effective_on': '2026-09-01', 'expires_on': None,
        'clauses': [{'heading': '请假材料',
                     'text': '合成请假申请需要填写日期并提交主管确认记录。',
                     'keywords': ['请假', '申请材料'],
                     'materials': ['请假申请', '主管确认记录']}],
        'synthetic': True})
    policy_source = client.post(f"/api/people/policies/{policy['id']}/originals",
        content=('合成请假申请需要填写日期并提交主管确认记录。\n请假申请\n主管确认记录').encode('utf-8'),
        headers={'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
                 'x-record-version': str(policy['version']), 'x-file-name': 'smoke-policy.txt',
                 'x-change-reason': 'SMOKE-H12-SOURCE'})
    assert policy_source.status_code == 200
    policy = policy_source.json()
    policy = post(client, f"/api/people/policies/{policy['id']}/sources", {
        'key': str(uuid4()), 'version': policy['version'],
        'clauses': [{'clause': 1, 'original_id': policy['data']['originals'][0], 'locator': '第 1 页'}],
        'confirmed': True})
    policy = post(client, f"/api/people/policies/{policy['id']}/activate", {
        'key': str(uuid4()), 'version': policy['version'],
        'approval_reference': 'SMOKE-H12-APPROVAL', 'confirmed': True})
    policy_answer = post(client, '/api/people/policies/ask', {'question': '我准备休假，需要提交哪些材料？'})
    assert policy_answer['status'] == 'found' and policy_answer['matches'][0]['materials'] == ['请假申请', '主管确认记录']
    assert '请假' in policy_answer['matches'][0]['matched_terms']
    (evidence / 'people-policy-semantic.json').write_text(json.dumps(policy_answer, ensure_ascii=False, indent=2), encoding='utf-8')
    time_one = post(client, '/api/people/time-requests', {
        'key': str(uuid4()), 'code': 'TEST-SMOKE-T01', 'employee_id': employee['id'],
        'category': 'leave', 'starts_on': '2026-09-10', 'ends_on': '2026-09-11',
        'quantity': '2', 'unit': 'days', 'request_reference': 'SMOKE-T01',
        'note': '合成人事摘要测试', 'synthetic': True})
    time_two = post(client, '/api/people/time-requests', {
        'key': str(uuid4()), 'code': 'TEST-SMOKE-T02', 'employee_id': employee['id'],
        'category': 'leave', 'starts_on': '2026-09-11', 'ends_on': '2026-09-12',
        'quantity': '1', 'unit': 'days', 'request_reference': 'SMOKE-T02',
        'note': '合成重叠提示测试', 'synthetic': True})
    time_summary = client.get(f"/api/people/time-requests/summary/{employee['id']}/2026")
    assert time_summary.status_code == 200 and time_summary.json()['leave']['requested_days'] == '3.00'
    assert time_summary.json()['potential_overlap_count'] == 1
    time_conflicts = client.get(f"/api/people/time-requests/conflicts/{employee['id']}")
    assert time_conflicts.status_code == 200 and len(time_conflicts.json()['conflicts']) == 1
    time_one = post(client, f"/api/people/time-requests/{time_one['id']}/decision",
                    command(time_one, outcome='approved', reference='SMOKE-T01-APPROVED',
                            note='合成批准结果已核对', confirmed=True))
    time_one = post(client, f"/api/people/time-requests/{time_one['id']}/actual",
                    command(time_one, actual_quantity='1.25', occurred_on='2026-09-14',
                            reference='SMOKE-T01-ACTUAL', note='合成实际数量与申请不同', confirmed=True))
    time_one = post(client, f"/api/people/time-requests/{time_one['id']}/actual-correction",
                    command(time_one, previous_actual_quantity='1.25', actual_quantity='1.00',
                            occurred_on='2026-09-14', reference='SMOKE-T01-ACTUAL-CORR',
                            note='合成复核后更正实际数量', confirmed=True))
    assert time_one['data']['history'][-1]['action'] == 'actual.corrected'
    time_summary = client.get(f"/api/people/time-requests/summary/{employee['id']}/2026")
    assert time_summary.json()['leave'] == {
        'requested_days': '3.00', 'approved_days': '2.00', 'recorded_days': '1.00'}
    people_token = post(client, '/api/tools/token/people', {})['token']
    agent_summary = client.post('/api/people/tools/run', json={'name': 'people.time_summary'},
                                headers={'Authorization': 'Bearer ' + people_token})
    assert agent_summary.status_code == 200 and agent_summary.json()['mutated'] is False
    assert agent_summary.json()['totals']['potential_overlap_count'] == 1
    time_two = post(client, f"/api/people/time-requests/{time_two['id']}/cancel",
                    command(time_two, reason='合成烟测取消后重开', confirmed=True))
    assert time_two['data']['status'] == 'cancelled'
    assert time_two['data']['history'][-1]['previous_status'] == 'requested'
    time_two = post(client, f"/api/people/time-requests/{time_two['id']}/reopen",
                    command(time_two, reason='合成烟测核对后重新打开', confirmed=True))
    assert time_two['data']['status'] == 'requested'
    assert time_two['data']['history'][-1]['action'] == 'reopened'
    time_two = post(client, f"/api/people/time-requests/{time_two['id']}/cancel",
                    command(time_two, reason='合成烟测结束，取消事项', confirmed=True))
    assert client.get(f"/api/people/time-requests/conflicts/{employee['id']}").json()['conflicts'] == []
    item = post(client, '/api/admin/records', {'code': 'TEST-SMOKE-A01', 'title': '测试联合电脑', 'category': 'asset',
        'due': '2026-09-30', 'amount': '200', 'note': '仅测试', 'synthetic': True, 'key': str(uuid4())})
    for action in ('approve', 'fulfill'):
        item = post(client, f"/api/admin/records/{item['id']}/{action}", done(item))
    item = post(client, f"/api/admin/records/{item['id']}/loan", command(item, employee_id=employee['id'], confirmed=True))
    employee = post(client, f"/api/people/records/{employee['id']}/depart", command(employee, end='2026-09-14', confirmed=True))
    post(client, f"/api/people/records/{employee['id']}/task",
         command(employee, task='确认资料归档', done=True), 409)
    employee = accept_employee_material(client, employee, 'handover', b'Fictional approved departure handover material')
    for task in employee['data']['tasks']:
        employee = post(client, f"/api/people/records/{employee['id']}/task", command(employee, task=task, done=True))
    # Keep the real missing-settlement refusal, then independently test asset return.
    missing_settlement = client.get(employee_base + '/settlement-check').json()
    assert not missing_settlement['ready']
    post(client, f"/api/people/records/{employee['id']}/finish", done(employee), 409)
    checked_settlement = explicit_synthetic_settlement(client, employee)
    post(client, f"/api/people/records/{employee['id']}/finish", done(employee), 409)
    item = post(client, f"/api/admin/records/{item['id']}/return", done(item))
    employee = post(client, f"/api/people/records/{employee['id']}/finish", done(employee))
    assert employee['data']['status'] == 'departed' and item['data']['status'] == 'available'
    assert employee['data']['offboarding_settlement_review']['assessment'] == checked_settlement
    for domain in ('legal', 'people', 'admin'):
        token = post(client, '/api/tools/token/' + domain, {})['token']
        response = client.post(f'/api/{domain}/tools/run', json={'name': domain + '.review_checks'},
                               headers={'Authorization': 'Bearer ' + token})
        assert response.status_code == 200 and response.json()['mode'] == 'deterministic-read-only'
        response = client.get(f'/api/{domain}/export')
        response.raise_for_status()
        (evidence / (domain + '-synthetic-export.json')).write_text(response.text, encoding='utf-8')
    return {'workflow_intent_candidates': True, 'semantic_intent_router': True,
            'sop_closeout_gate': True,
            'generic_workflow_archive': True,
            'legal_archived': True,
            'legal_resolution_followup': True, 'legal_resolution_external_review': True,
            'legal_closed_resolution_rechecked': True,
            'employee_departed': True,
            'employee_material_gates_and_originals': True,
            'employee_settlement_scope_and_owned_originals': True,
            'departure_blocked_until_settlement': True,
            'asset_returned': True, 'departure_blocked_until_return': True,
            'people_time_summary_conflicts': True, 'people_time_request_reopen': True,
            'legal_obligation_summary': True,
            'three_domain_tools_and_exports': True}


def meeting_revision_journey(client, evidence):
    """Verify the packaged meeting minutes revision evidence round."""
    row = post(client, '/api/admin/meetings', {
        'key': str(uuid4()), 'code': 'TEST-SMOKE-M-REV', 'title': '合成会议纪要修订',
        'held_on': '2026-09-14', 'chair': '合成主持人', 'agenda': '核对修订证据轮次',
        'synthetic': True,
    })
    base = '/api/admin/meetings/' + row['id']

    def upload(current, text):
        response = client.post(base + '/originals', content=text.encode('utf-8'), headers={
            'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
            'x-record-version': str(current['version']), 'x-file-name': 'smoke-meeting.txt',
            'x-change-reason': 'SMOKE-H15-REVISION'})
        assert response.status_code == 200
        return response.json()

    row = upload(row, '合成首版纪要原件')
    row = post(client, base + '/minutes', command(row,
        minutes='首版纪要：交付事项待跟进。', note='首版核对',
        originals=[row['data']['originals'][-1]], confirmed=True))
    row = post(client, base + '/decisions', command(row, title='复核交付', owner='合成负责人',
        due='2026-09-14', acceptance_criteria='结果与修订纪要一致', note='拆分跟进', confirmed=True))
    decision_path = base + '/decisions/' + row['data']['decisions'][0]['id']
    row = post(client, decision_path + '/progress', command(row, update='首轮已收到材料', confirmed=True))
    old_original = row['data']['minutes']['evidence']['originals'][0]['id']
    assert client.post(base + '/minutes/revise', json=command(row,
        minutes='修订纪要：补充交付差异。', note='旧原件不能修订',
        originals=[old_original], confirmed=True)).status_code == 409
    row = upload(row, '合成修订版纪要原件')
    row = post(client, base + '/minutes/revise', command(row,
        minutes='修订纪要：补充交付差异。', note='已对照新原件修订',
        originals=[row['data']['originals'][-1]], confirmed=True))
    assert row['data']['minutes']['revision'] == 2
    assert row['data']['decisions'][0]['evidence_round'] == 2
    result = upload(row, '合成修订轮结果原件')
    assert client.post(decision_path + '/accept', json=command(result,
        result='修订轮已核对', evidence_reference='SMOKE-H15-RESULT',
        originals=[result['data']['originals'][-1]], confirmed=True)).status_code == 409
    row = post(client, decision_path + '/progress', command(result,
        update='已按修订纪要重新登记进展', confirmed=True))
    result = upload(row, '合成修订轮结果原件二')
    row = post(client, decision_path + '/accept', command(result,
        result='修订轮已核对', evidence_reference='SMOKE-H15-RESULT-2',
        originals=[result['data']['originals'][-1]], confirmed=True))
    assert row['data']['decisions'][0]['status'] == 'accepted'
    payload = {'status': 'PASS', 'minutes_revision': 2, 'evidence_round': 2,
               'old_original_rejected': True, 'old_progress_rejected': True,
               'new_progress_accepted': True}
    (evidence / 'meeting-revision.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    return payload


def workflow_incident_journey(client, evidence):
    """Exercise S-08 recovery records in the extracted package."""
    base = '/api/workflows/admin'
    code = 'S08-SMOKE-' + uuid4().hex[:8]
    template = post(client, base + '/templates', {'key': str(uuid4()), 'definition': {
        'code': code, 'name': '合成异常恢复流程', 'purpose': '仅用于异常状态机烟测',
        'materials': [], 'steps': [{'key': 'review', 'title': '核对', 'instructions': '仅用于合成烟测'}],
    }})
    template = post(client, base + '/templates/' + template['id'] + '/action', {
        'key': str(uuid4()), 'version': template['version'], 'action': 'publish',
        'confirmed': True, 'note': '合成烟测启用模板',
    })
    case = post(client, base + '/cases', {'key': str(uuid4()), 'template_id': template['id'],
                                         'title': '合成异常恢复', 'synthetic': True})
    path = base + '/cases/' + case['id'] + '/incidents'
    incident = post(client, path, command(case, kind='failure', step='review',
                                          note='合成识别失败', confirmed=True))
    incident = post(client, path + '/' + incident['id'] + '/action',
                    command(incident, action='retry', note='人工确认重试', confirmed=True))
    incident = post(client, path + '/' + incident['id'] + '/action',
                    command(incident, action='takeover', note='转人工处理', confirmed=True))
    incident = post(client, path + '/' + incident['id'] + '/action', command(
        incident, action='resolve', note='人工核对完成',
        evidence=[{'description': '合成原件与结果一致'}], confirmed=True))
    assert incident['data']['status'] == 'resolved'
    incident = post(client, path + '/' + incident['id'] + '/action',
                    command(incident, action='reopen', note='合成复核再次打开', confirmed=True))
    payload = client.get(base + '/cases/' + case['id'] + '/export').json()['payload']
    assert len(payload['incidents']) == 1 and len(payload['incident_events']) == incident['version']
    result = {'status': 'PASS', 'states': ['open', 'retry_pending', 'human_takeover', 'resolved', 'open'],
              'attempts': len(incident['data']['attempts']), 'external_action_performed': False}
    (evidence / 'workflow-incident.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def monitoring_alert_journey(suite, evidence):
    """Exercise the packaged alert lifecycle without business data or models."""
    module_path = suite / 'projects/PRJ-202609-002/integration/production/monitoring_state.py'
    spec = importlib.util.spec_from_file_location('packaged_monitoring_state', module_path)
    if spec is None or spec.loader is None:
        raise AssertionError('packaged monitoring state module unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ticks = iter([
        datetime(2026, 10, 1, 1, 0, tzinfo=timezone.utc),
        datetime(2026, 10, 1, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 10, 1, 1, 2, tzinfo=timezone.utc),
        datetime(2026, 10, 1, 1, 3, tzinfo=timezone.utc),
        datetime(2026, 10, 1, 1, 4, tzinfo=timezone.utc),
    ])
    state = module.MonitoringAlertState(evidence / 'monitoring-alert-state',
                                        now=lambda: next(ticks))
    snapshot = {'checks': [{'id': 'synthetic-alert', 'status': 'warning',
                            'message': 'synthetic only'}]}
    opened = state.observe(snapshot)
    alert_key = opened['alerts'][0]['alert_key']
    acknowledged = state.acknowledge(snapshot, 'synthetic-alert', alert_key, 'admin')
    resolved = state.observe({'checks': []})
    reopened = state.observe(snapshot)
    assert opened['alerts'][0]['alert_state'] == 'new'
    assert acknowledged['alerts'][0]['alert_state'] == 'acknowledged'
    assert resolved['alerts'] == []
    assert reopened['alerts'][0]['alert_state'] == 'reopened'
    assert reopened['unacknowledged_alert_count'] == 1
    assert [item['action'] for item in reopened['notifications']] == ['opened', 'resolved', 'reopened']
    assert reopened['unread_notification_count'] == 3
    return {'status': 'PASS', 'transitions': ['new', 'acknowledged', 'resolved', 'reopened'],
            'notification_actions': ['opened', 'resolved', 'reopened'],
            'business_data_used': False, 'secrets_used': False}


def receipt_inbox_journey(suite, evidence):
    """Exercise the packaged redacted receipt-inbox bridge with synthetic HTTP."""
    module_path = suite / 'projects/PRJ-202609-002/integration/agents/receipt_inbox.py'
    spec = importlib.util.spec_from_file_location('packaged_receipt_inbox', module_path)
    if spec is None or spec.loader is None:
        raise AssertionError('packaged receipt inbox module unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    credential = evidence / 'receipt-inbox-synthetic-credentials.json'
    credential.write_text(json.dumps({'harness-api-token': 'synthetic-token-' + 'x' * 40}), encoding='utf-8')
    seen = []
    payload = {'items': [{
        'receipt_id': '22222222-2222-4222-8222-222222222222',
        'state': 'REVIEW_REQUIRED', 'row_version': 1,
        'document_kind': 'ordinary_invoice',
        'expense_category_candidate': 'office', 'period': '2026-09',
        'currency': 'CNY', 'total_fen': 8800,
    }], 'page': 1, 'page_size': 50, 'total': 1}
    adjustment_payload = {
        'tool': 'finance.receipt.adjustments', 'domain': 'finance',
        'mode': 'deterministic-read-only', 'mutated': False,
        'items': [{
            'relation_type': 'RED_LETTER', 'relation_label': '红字/红冲发票',
            'effective_on': '2026-09-15', 'stale': True,
            'original_total_fen': 12345, 'adjustment_total_fen': 1000,
        }],
        'summary': {
            'total_count': 1, 'returned_count': 1, 'stale_count': 1,
            'by_relation_type': {'RED_LETTER': 1},
            'original_total_fen': 12345, 'adjustment_total_fen': 1000,
        },
        'truncated': False,
    }

    def handler(request):
        seen.append(request)
        if request.url.path == '/api/v1/harness/list_adjustment_summary':
            return httpx.Response(200, json=adjustment_payload)
        return httpx.Response(200, json=payload)

    try:
        gateway = module.ReceiptInboxGateway(
            'http://127.0.0.1:8873', credential,
            transport=httpx.MockTransport(handler),
        )
        result = gateway.search()
        adjustments = gateway.adjustment_summary()
        metadata = gateway.knowledge_search('待核票据')
    finally:
        credential.unlink()
    assert result['available'] and result['summary']['pending_count'] == 1
    assert result['summary']['amount_total'] == '88.00'
    assert adjustments['available'] and adjustments['summary']['stale_count'] == 1
    assert adjustments['items'][0]['original_amount'] == '123.45'
    assert adjustments['items'][0]['adjustment_amount'] == '10.00'
    assert adjustments['tool'] == 'finance.receipt.adjustments'
    assert '22222222-2222-4222-8222-222222222222' not in json.dumps(result, ensure_ascii=False)
    assert 'receipt_id' not in json.dumps(adjustments, ensure_ascii=False)
    assert seen and seen[0].headers['host'] == '127.0.0.1:8765'
    assert metadata['available'] and metadata['results'][0]['source_kind'] == 'receipt_inbox_metadata'
    assert '22222222-2222-4222-8222-222222222222' not in json.dumps(metadata, ensure_ascii=False)
    return {'status': 'PASS', 'pending_count': 1, 'adjustment_count': 1,
            'stale_adjustments': 1, 'ids_redacted': True,
            'metadata_index': True, 'business_data_used': False, 'secrets_used': False}


def receipt_amount_reconciliation_journey(suite, evidence):
    """Verify the packaged finance evidence guard against a model amount drift.

    The fixture mirrors the reported review failure: the model proposes
    2377.80/24.10/2401.90 while the labeled OCR evidence says
    240.59/2.41/243.00.  This is deliberately local and synthetic; it does
    not invoke a provider or read a user document.
    """
    module_path = suite / 'projects/PRJ-202608-006/source/finance-receipts/app/src/finance_receipts/providers/amount_evidence.py'
    module_name = 'packaged_amount_evidence'
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise AssertionError('packaged amount evidence module unavailable')
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves the defining module through sys.modules while the
    # packaged source is loaded from its extracted path.
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        ocr_text = (
            '电子发票（普通发票）\n'
            '项目名称 金额 税率 税额\n'
            '网络服务\n'
            '240.59 1% 2.41\n'
            '合计 ￥240.59 ￥2.41\n'
            '价税合计（大写）贰佰肆拾叁圆整 （小写）￥243.00'
        )
        wrong = {
            'subtotal_fen': 237780,
            'tax_fen': 2410,
            'total_fen': 240190,
        }
        expected = {
            'subtotal_fen': 24059,
            'tax_fen': 241,
            'total_fen': 24300,
        }
        envelope = {
            'schema_version': 'receipt-ocr/v1',
            'fields': {
                'currency': 'CNY',
                **wrong,
                'issuer_name': 'Synthetic seller',
            },
            'confidence': {key: 0.99 for key in wrong},
        }
        normalized = json.loads(module.reconcile_amounts(
            json.dumps(envelope, ensure_ascii=False).encode('utf-8'), ocr_text,
        ))
        assert normalized['fields'] == {
            'currency': 'CNY',
            **expected,
            'issuer_name': 'Synthetic seller',
        }
        assert all(normalized['confidence'][key] == 0.0 for key in expected)
        assert module.invoice_amounts(ocr_text, 'CNY').values == expected
        return {
            'status': 'PASS',
            'model_candidate': {'subtotal': '2377.80', 'tax': '24.10', 'total': '2401.90'},
            'evidence_amount': {'subtotal': '240.59', 'tax': '2.41', 'total': '243.00'},
            'reconciled': True,
            'raw_ocr_used': True,
            'provider_called': False,
            'business_data_used': False,
            'secrets_used': False,
        }
    finally:
        sys.modules.pop(module_name, None)


def receipt_field_reconciliation_journey(suite, evidence):
    """Verify labeled non-money fields are corrected before human review."""
    module_path = suite / 'projects/PRJ-202608-006/source/finance-receipts/app/src/finance_receipts/providers/field_evidence.py'
    module_name = 'packaged_field_evidence'
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise AssertionError('packaged field evidence module unavailable')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        ocr_text = (
            '电子发票（普通发票）\n'
            '发票号码：26342000002926219426\n'
            '开票日期：2026年09月14日\n'
            '购买方信息\n'
            '名称：台州博业科技有限公司\n'
            '销售方信息\n'
            '名称：合肥明数科技有限公司\n'
            '币种：人民币'
        )
        envelope = {
            'schema_version': 'receipt-ocr/v1',
            'fields': {
                'document_kind': 'other',
                'issuer_name': '错误开票方',
                'invoice_number': '00000000000000000000',
                'issue_date': '2026-01-01',
                'currency': None,
                'expense_category_candidate': 'office',
                'subtotal_fen': None,
                'tax_fen': None,
                'total_fen': None,
            },
            'confidence': {
                'document_kind': 0.99,
                'issuer_name': 0.99,
                'invoice_number': 0.99,
                'issue_date': 0.99,
                'expense_category_candidate': 0.99,
            },
        }
        normalized = json.loads(module.reconcile_fields(
            json.dumps(envelope, ensure_ascii=False).encode('utf-8'), ocr_text,
        ))
        fields = normalized['fields']
        expected = {
            'document_kind': 'ordinary_invoice',
            'issuer_name': '合肥明数科技有限公司',
            'invoice_number': '26342000002926219426',
            'issue_date': '2026-09-14',
            'currency': 'CNY',
        }
        assert {key: fields[key] for key in expected} == expected
        assert fields['expense_category_candidate'] == 'office'
        assert all(normalized['confidence'][key] == 0.0 for key in expected)
        return {
            'status': 'PASS',
            'corrected_fields': sorted(expected),
            'category_untouched': True,
            'ambiguous_fields_blocked': True,
            'provider_called': False,
            'business_data_used': False,
            'secrets_used': False,
        }
    finally:
        sys.modules.pop(module_name, None)


def finance_journey(url, installed, password, evidence):
    # Adapted from this company's own finance release/Smoke-Release.py, not an upstream ERP.
    with httpx.Client(base_url=url, trust_env=False, timeout=20) as client:
        csrf = Inputs(client.get('/login').text).values['csrf_token']
        assert client.post('/login', data={'username': 'admin', 'password': password, 'csrf_token': csrf}).status_code == 303
        csrf = Inputs(client.get('/').text).values['csrf_token']
        manifest = json.loads((installed / 'fixtures/manifest.json').read_text(encoding='utf-8'))
        sample = next(row for row in manifest['samples'] if row['id'] == 'S01')
        content = (installed / 'fixtures' / sample['path']).read_bytes()
        assert sha256(content).hexdigest() == sample['sha256']
        response = client.post('/receipts/upload', data={'csrf_token': csrf}, files={'file': ('integration-S01.pdf', content, 'application/pdf')})
        assert response.status_code == 303
        receipt = response.headers['location']
        deadline = time.monotonic() + 40
        while True:
            values = Inputs(client.get(receipt + '/confirm').text).values
            if values.get('total_fen') == '12345':
                break
            if time.monotonic() > deadline:
                raise TimeoutError('offline finance did not populate review')
            time.sleep(.2)
        values.update(archive_period='2026-08', confirm_password=password)
        assert client.post(receipt + '/confirm', data=values).status_code == 422
        values.update(expense_category_candidate='office', invoice_number='SIMULATED-USER-S01', subtotal_fen='12345', tax_fen='0')
        assert client.post(receipt + '/edit', data=values).status_code == 303
        values = Inputs(client.get(receipt + '/confirm').text).values
        values.update(archive_period='2026-08', confirm_password=password)
        assert client.post(receipt + '/confirm', data=values).status_code == 303
        assert '已归档至 2026-08' in client.get(receipt).text
        deadline = time.monotonic() + 20
        while '测试供应商 S01' not in client.get('/search', params={'q': '2026-08'}).text:
            if time.monotonic() > deadline:
                raise TimeoutError('finance search did not update')
            time.sleep(.2)
        preview = client.get('/archive/2026-08/preview').json()
        assert preview['is_valid'] and len(preview['items']) == 1
        built = client.post('/archive/2026-08/build', data={'csrf_token': csrf, 'confirm_password': password})
        assert built.status_code == 201
        package = client.get('/packages/' + built.json()['package_id'] + '/download')
        assert package.status_code == 200
        with ZipFile(io.BytesIO(package.content)) as archive:
            assert archive.testzip() is None
            assert any(sha256(archive.read(name)).hexdigest() == sample['sha256'] for name in archive.namelist() if not name.endswith('/'))
        (evidence / 'finance-synthetic-monthly.zip').write_bytes(package.content)
        return {'login': True, 'upload_offline_review': True, 'incomplete_blocked': True, 'human_supplement': 'synthetic-not-source',
                'archive_search_monthly_download': True, 'original_sha256_preserved_in_monthly': True}


def extended_business_journeys(client, evidence, asof):
    """Default synthetic business gates; not external ordering, banking or signoff."""
    if date.fromisoformat(asof).isoformat() != asof:
        raise ValueError('Synthetic smoke requires an explicit ISO calendar date')
    from scripts.smoke_procurement import procurement
    from scripts.smoke_bank import bank_journey
    result = {}
    result['procurement'] = procurement(client, evidence, asof)
    if result['procurement'].get('status') != 'PASS':
        raise AssertionError('Procurement business smoke did not pass')
    result['bank_reconciliation'] = bank_journey(client, evidence, asof)
    if result['bank_reconciliation'].get('status') != 'PASS':
        raise AssertionError('Bank reconciliation business smoke did not pass')
    return result


def verified_package_pin(suite):
    """Reuse the install supervisor's full verifier before creating smoke data."""
    integration = Path(__file__).resolve().parents[1]
    if str(integration) not in sys.path:
        sys.path.insert(0, str(integration))
    from deploy.host import regular_file, verify_package
    path = suite / 'integration-manifest.json'
    regular_file(path)
    if path.stat().st_size > 8_000_000:
        raise ValueError('package manifest exceeds validation limit')
    digest = sha256(path.read_bytes()).hexdigest()
    verify_package(suite, digest)
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError('package manifest changed during validation')
    return digest


def smoke(suite, evidence):
    allowed = Path('D:/CodexRuntime/function-agents-integration')
    if not evidence.is_absolute() or not evidence.is_relative_to(allowed) or evidence.exists():
        raise ValueError('new local evidence directory required')
    for path in (evidence, suite):
        for part in (path, *path.parents):
            if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
                raise ValueError('linked path refused')
    manifest_pin = verified_package_pin(suite)
    evidence.mkdir()
    ports = []
    for _ in range(2):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0)); ports.append(sock.getsockname()[1])
    if ports[0] == ports[1]:
        raise RuntimeError('port collision; retry with new evidence root')
    password = secrets.token_urlsafe(24)
    data = evidence / 'data'
    finance = suite / 'finance'
    env = {k: v for k, v in os.environ.items() if k.upper() in {'SYSTEMROOT','WINDIR','COMSPEC','PATH','PATHEXT','TEMP','TMP'}}
    env['FUNCTION_LAB_PASSWORD'] = password
    command_line = [str(finance / 'python/python.exe'), '-I', '-B', str(suite / 'projects/PRJ-202609-002/integration/run.py'),
                   '--data-root', str(data), '--port', str(ports[0]), '--finance-port', str(ports[1]), '--finance-package', str(finance),
                   '--release-manifest-sha256', manifest_pin, '--synthetic-only']
    result = {'schema': 'function-lab-smoke/1', 'mode': 'synthetic-loopback-offline', 'status': 'RUNNING',
              'manifest_sha256': manifest_pin}
    with (evidence / 'server.log').open('x', encoding='utf-8') as log:
        process = subprocess.Popen(command_line, cwd=evidence, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{ports[0]}', timeout=20, trust_env=False) as client:
                deadline = time.monotonic() + 70
                while True:
                    if process.poll() is not None:
                        raise RuntimeError('combined startup failed; see this run server.log')
                    try:
                        if client.get('/health').status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    if time.monotonic() > deadline:
                        raise TimeoutError('combined startup timeout')
                    time.sleep(.2)
                client.headers['x-csrf-token'] = post(client, '/api/login', {'username': 'admin', 'password': password})['csrf']
                state = client.get('/api/finance').json()
                assert state['running'] and state['url'] == f'http://127.0.0.1:{ports[1]}'
                result['finance_instance_verified'] = True
                monitoring = client.get('/api/system/monitoring')
                assert monitoring.status_code == 200
                monitoring_checks = monitoring.json().get('checks', [])
                assert any(item.get('id') == 'business_stagnation' for item in monitoring_checks)
                result['monitoring_business_stagnation'] = True
                release = client.get('/api/system/release')
                assert release.status_code == 200
                release_payload = release.json()
                assert isinstance(release_payload.get('history'), list)
                history = client.get('/api/system/release/history')
                assert history.status_code == 200 and history.json().get('items') == []
                result['release_history_read_only'] = True
                result['monitoring_alert_acknowledgement'] = monitoring_alert_journey(suite, evidence)
                result['receipt_amount_reconciliation'] = receipt_amount_reconciliation_journey(suite, evidence)
                result['receipt_field_reconciliation'] = receipt_field_reconciliation_journey(suite, evidence)
                result['receipt_inbox_bridge'] = receipt_inbox_journey(suite, evidence)
                result['domains'] = new_journeys(client, evidence)
                result['meeting_revision'] = meeting_revision_journey(client, evidence)
                result['workflow_incident_recovery'] = workflow_incident_journey(client, evidence)
                result['finance'] = finance_journey(state['url'], finance, password, evidence)
                result['extended_business'] = extended_business_journeys(client, evidence, date.today().isoformat())
        finally:
            status_file = data / 'run-status.json'
            if process.poll() is None and status_file.exists():
                status = json.loads(status_file.read_text(encoding='utf-8'))
                if status['pid'] != process.pid or status['mode'] != 'synthetic-only':
                    raise RuntimeError('owned instance identity mismatch; not stopping others')
                (data / 'STOP.request').write_text(status['instance'], encoding='utf-8')
                process.wait(timeout=25)
            elif process.poll() is None:
                # Only our startup process; child is not launched before the status file exists.
                process.terminate(); process.wait(timeout=15)
            result['owned_server_stopped'] = process.poll() is not None
    assert json.loads((data / 'run-status.json').read_text(encoding='utf-8'))['state'] == 'stopped'
    for port in ports:
        with socket.socket() as sock:
            sock.settimeout(1)
            assert sock.connect_ex(('127.0.0.1', port)) != 0
    result['both_owned_ports_released'] = True
    databases = list(data.rglob('*.sqlite3'))
    expected_databases = {
        'admin/test.sqlite3', 'admin/workflows/test.sqlite3',
        'finance/finance_receipts.sqlite3', 'finance/operations/test.sqlite3',
        'finance/workflows/test.sqlite3', 'legal/test.sqlite3',
        'legal/workflows/test.sqlite3', 'people/test.sqlite3',
        'people/workflows/test.sqlite3',
    }
    actual_databases = {path.relative_to(data).as_posix() for path in databases}
    if actual_databases != expected_databases:
        raise AssertionError(f'managed database paths changed: {sorted(actual_databases)}')
    for path in databases:
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
            assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
            if path.parent == data / 'finance':
                assert db.execute('SELECT coalesce(sum(actual_fen),0) FROM provider_usage').fetchone() == (0,)
                assert db.execute("SELECT count(*) FROM provider_checkpoints WHERE execution_kind != 'SYNTHETIC'").fetchone() == (0,)
    result.update(status='PASS', managed_databases_integrity=True, database_count=len(databases),
                  zero_paid_usage_verified=True)
    (evidence / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--suite', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    smoke(args.suite, args.evidence)
