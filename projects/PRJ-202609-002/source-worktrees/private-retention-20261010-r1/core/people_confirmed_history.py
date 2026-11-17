"""Read retained case confirmations independently of today's employee or policy validity."""
from copy import deepcopy

from core.employee_confirmation import (CONFIRMATION_KIND, CONFIRMATION_SCOPE, MAX_CASE_CONFIRMATIONS,
    pinned_employee_original, pinned_confirmation_workflow_original, validate_employee_confirmation_history)
from core.store import Conflict, Missing


def read_people_confirmed_history(engine, identifier, db):
    if engine.domain != 'people' or not engine.business:
        raise Missing('请从人力流程查看当时确认资料。')
    case = engine._typed(identifier, 'workflow_case', db)
    participant = engine.business.participant(db, 'people')
    try:
        rows = db.execute(f'SELECT * FROM {participant.alias}.records WHERE kind=? '
            "AND json_extract(data,'$.case_id')=? ORDER BY rowid LIMIT ?",
            (CONFIRMATION_KIND, identifier, MAX_CASE_CONFIRMATIONS + 1))
        snapshots = [engine.store.row(row) for row in rows]
        events = [dict(event) for event in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (identifier,))]
        contexts = validate_employee_confirmation_history(case, snapshots, events)
        originals = {}
        for snapshot in snapshots:
            for expected in snapshot['data']['originals']:
                original = participant.get(expected['id'])
                metadata, raw = pinned_employee_original(original, snapshot['data']['employee_id'])
                if metadata != expected:
                    raise ValueError('Pinned original metadata differs.')
                if expected['id'] in originals and originals[expected['id']][0] != original:
                    raise ValueError('Repeated original differs.')
                originals[expected['id']] = (original, raw)
            for expected in snapshot['data']['workflow_originals']:
                original = engine._typed(expected['id'], 'workflow_attachment', db)
                metadata, raw = pinned_confirmation_workflow_original(original, identifier, expected['material_key'])
                if metadata != expected:
                    raise ValueError('Pinned workflow original metadata differs.')
                if expected['id'] in originals and originals[expected['id']][0] != original:
                    raise ValueError('Repeated workflow original differs.')
                originals[expected['id']] = (original, raw)
    except (KeyError, TypeError, ValueError, Missing, RecursionError):
        raise Conflict('当时确认资料未保存完整或已无法核对，请保留旧记录；不要使用今天的员工资料补填。') from None
    payload = {'case_id': identifier, 'case_version': case['version'], 'case_status': case['data']['status'],
        'historical_only': True, 'case_completed': case['data']['status'] == 'completed',
        'current_employee_validated': False, 'professional_approval_verified': False,
        'employee_snapshots': deepcopy(snapshots), 'scope': CONFIRMATION_SCOPE,
        'confirmations': [{'id': context['receipt']['employee_snapshot']['id'],
            'step': context['step'], 'location': context['location'], 'index': context['index']} for context in contexts]}
    return payload, case, events, originals


def people_confirmed_history(engine, identifier):
    with engine._lock(), engine.store.connect() as db:
        return read_people_confirmed_history(engine, identifier, db)[0]


def people_confirmed_original(engine, identifier, original_id):
    with engine._lock(), engine.store.connect() as db:
        _, _, _, originals = read_people_confirmed_history(engine, identifier, db)
        if original_id not in originals:
            raise Missing('这份原件不在当时确认资料中，请返回本次记录重新选择。')
        row, raw = originals[original_id]
        metadata = (pinned_employee_original(row, row['data']['employee_id'])[0] if row['kind'] == 'employee_original'
                    else pinned_confirmation_workflow_original(row, identifier, row['data']['material_key'])[0])
        return metadata, raw
