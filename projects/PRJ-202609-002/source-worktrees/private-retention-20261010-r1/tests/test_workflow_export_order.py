"""Supporting audit is globally ordered, complete and read-only on export."""
from copy import deepcopy
from uuid import uuid4

import pytest
from core.workflows import Workflows
from core.workflow_models import TemplateCreate, TemplateAction, CaseCreate
from core.legal_document_workflow_verify import audit
from tests import test_legal_document_workflows as documents
from tests.test_workflows import case, template, command, post
from tests.test_workflow_evidence import file_spec, upload


@pytest.mark.parametrize('collection,kind,event_field', [
    ('reminders', 'workflow_reminder', 'reminder_events'),
    ('feedback', 'workflow_feedback', 'feedback_events'),
    ('incidents', 'workflow_incident', 'incident_events'),
])
def test_supporting_histories_keep_every_event_in_global_sequence(tmp_path, collection, kind, event_field):
    engine = Workflows(tmp_path / 'workflow', 'legal')
    rule = engine.create_template(TemplateCreate(key=str(uuid4()), definition={
        'code': 'AUDIT-SUPPORT', 'name': '合成材料核对', 'purpose': '合成顺序回归测试',
        'steps': [{'key': 'review', 'title': '核对合成材料', 'instructions': '逐项核对合成测试资料'}]}), 'admin')
    rule = engine.act_template(rule['id'], TemplateAction(key=str(uuid4()), version=rule['version'],
        action='publish', confirmed=True, note='核对合成测试规则。'), 'admin')
    row = engine.create_case(CaseCreate(key=str(uuid4()), template_id=rule['id'],
        title='合成顺序核验', synthetic=True), 'admin')
    with engine.store.connect() as db:
        retained = [engine._insert(db, kind, {'case_id': row['id'], 'note': '合成辅助记录'}) for _ in range(2)]
        engine._insert(db, kind, {'case_id': 'other-synthetic-case', 'note': '不相关合成记录'})
    for value in retained:
        engine.store.change(value['id'], value['version'], 'test.support.updated', str(uuid4()), {},
            lambda previous, db: {**previous['data'], 'note': '合成辅助记录更新'})
    before = deepcopy(engine.store.export())
    payload = engine.export_case(row['id'])['payload']
    events = payload[event_field]
    assert [event['seq'] for event in events] == sorted(event['seq'] for event in events)
    assert len(events) == 4 and len({event['seq'] for event in events}) == 4
    assert {event['object_id'] for event in events} == {value['id'] for value in retained}
    audit(events, {value['id']: value for value in payload[collection]})
    assert engine.store.export() == before


def test_actual_original_uploads_keep_attachment_audit_and_bytes(client, setup):
    base = '/api/workflows/admin'
    row = case(client, template(client, spec=file_spec()))
    for number in range(2):
        row = upload(client, row, raw=f'Synthetic original {number}'.encode(), filename=f'合成附件{number}.txt')
    before = documents.snapshot(setup)
    response = client.get(base + '/cases/' + row['id'] + '/export')
    assert response.status_code == 200
    payload = response.json()['payload']; events = payload['attachment_events']
    assert len(payload['attachments']) == len(events) == 2
    assert [event['seq'] for event in events] == sorted(event['seq'] for event in events)
    assert len({event['object_id'] for event in events}) == 2
    assert documents.snapshot(setup) == before


def test_document_archive_survives_multiple_reminder_resolutions(client, setup):
    native, _ = documents.prepared(client)
    row = documents.begin(client, native)
    row = documents.act(client, row, step='review')
    for step in documents.STEPS[1:]:
        row = post(client, documents.BASE + '/cases/' + row['id'] + '/deadline', command(row,
            step=step, due='2026-09-14', confirmed=True, reason='合成多提醒回归安排。'))
    reminders = post(client, '/api/reminders/legal/refresh', {})
    assert len([r for r in reminders if r['data'].get('case_id') == row['id']]) >= 2
    for step in documents.STEPS[1:]:
        row = documents.act(client, row, step=step)
    row = documents.act(client, row, 'close')
    post(client, '/api/reminders/legal/refresh', {})
    before = documents.snapshot(setup)
    raw = documents.archive(client, row)
    assert documents.trusted(raw)['document_checkpoints'] == 5
    exported = client.get(documents.BASE + '/cases/' + row['id'] + '/export').json()['payload']
    events = exported['reminder_events']
    assert len(events) >= 4 and [e['seq'] for e in events] == sorted(e['seq'] for e in events)
    assert documents.snapshot(setup) == before
