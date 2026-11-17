"""Read retained case confirmations independently of today's asset ledger or personnel validity."""
from copy import deepcopy

from core.asset_confirmation import (ASSET_CONFIRMATION_KIND, ASSET_CONFIRMATION_SCOPE, MAX_ASSET_CASE_CONFIRMATIONS,
    pinned_asset_original, pinned_confirmation_workflow_original, validate_asset_confirmation_history)
from core.store import Conflict, Missing


def read_asset_confirmed_history(engine, identifier, db):
    if engine.domain != 'admin' or not engine.business:
        raise Missing('请从行政资产流程查看当时办理资料。')
    case = engine._typed(identifier, 'workflow_case', db)
    participant = engine.business.participant(db, 'admin')
    try:
        rows = db.execute(f'SELECT * FROM {participant.alias}.records WHERE kind=? '
            "AND json_extract(data,'$.case_id')=? ORDER BY rowid LIMIT ?",
            (ASSET_CONFIRMATION_KIND, identifier, MAX_ASSET_CASE_CONFIRMATIONS + 1))
        snapshots = [engine.store.row(row) for row in rows]
        events = [dict(event) for event in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (identifier,))]
        contexts = validate_asset_confirmation_history(case, snapshots, events)
        originals = {}
        for snapshot in snapshots:
            for expected in snapshot['data']['asset_originals']:
                original = participant.get(expected['id'])
                metadata, raw = pinned_asset_original(original, snapshot['data']['asset_id'])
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
    except (KeyError, TypeError, ValueError, Missing, Conflict, RecursionError):
        raise Conflict('资产当时办理资料未保存完整或已无法核对，请保留旧记录；不能用当前资产台账补造历史。') from None
    payload = {'case_id': identifier, 'case_version': case['version'], 'case_status': case['data']['status'],
        'historical_only': True, 'case_completed': case['data']['status'] == 'completed',
        'current_asset_validated': False, 'professional_approval_verified': False,
        'asset_snapshots': deepcopy(snapshots), 'scope': ASSET_CONFIRMATION_SCOPE,
        'confirmations': [{'id': context['receipt']['asset_snapshot']['id'],
            'step': context['step'], 'location': context['location'], 'index': context['index']} for context in contexts]}
    return payload, case, events, originals


def asset_confirmed_history(engine, identifier):
    with engine._lock(), engine.store.connect() as db:
        return read_asset_confirmed_history(engine, identifier, db)[0]


def asset_confirmed_original(engine, identifier, original_id):
    with engine._lock(), engine.store.connect() as db:
        _, _, _, originals = read_asset_confirmed_history(engine, identifier, db)
        if original_id not in originals:
            raise Missing('这份原件不在当时办理资料中，请返回本次记录重新选择。')
        row, raw = originals[original_id]
        metadata = (pinned_asset_original(row, row['data']['owner_id'])[0] if row['kind'] == 'asset_original'
                    else pinned_confirmation_workflow_original(row, identifier, row['data']['material_key'])[0])
        return metadata, raw
