"""Save native asset confirmation and audit in the same attached workflow transaction."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from core.asset_confirmation import (ASSET_CONFIRMATION_KIND, ASSET_CONFIRMATION_FORMAT,
    MAX_ASSET_CASE_CONFIRMATIONS, confirmation_digest, confirmation_material_keys,
    pinned_asset_original, pinned_confirmation_workflow_original, require, validate_asset_confirmation)
from core.store import Conflict, Store, encoded

def retain_asset_confirmation(business, db, binding, before, worker, receipt, definition, materials, case_id, step, actor, note):
    participant = business.participant(db, 'admin')
    count = db.execute(f'SELECT COUNT(*) FROM {participant.alias}.records WHERE kind=? '
        "AND json_extract(data,'$.case_id')=?", (ASSET_CONFIRMATION_KIND, case_id)).fetchone()[0]
    if count >= MAX_ASSET_CASE_CONFIRMATIONS:
        raise Conflict('本案当时确认资料已达到容量限制，请保留历史另建后续事项。')
    case = Store.row(db.execute('SELECT * FROM records WHERE id=?', (case_id,)).fetchone())
    require(case['kind'] == 'workflow_case' and case['data']['binding'] == binding
        and case['data']['materials'] == materials, 'Case before binding differs.')
    after = deepcopy(participant.get(before['id']))
    keys = confirmation_material_keys(definition)
    fields = [item for item in case['data']['definition']['materials'] if item['key'] in keys]
    originals = [pinned_asset_original(participant.get(ref), before['id'])[0]
        for ref in sorted(set(before['data'].get('originals', [])) | set(after['data'].get('originals', [])))]
    file_refs = {materials[item['key']]: item['key'] for item in fields if item['kind'] == 'file' and materials.get(item['key'])}
    flow_files = [pinned_confirmation_workflow_original(Store.row(db.execute('SELECT * FROM records WHERE id=?',
        (ref,)).fetchone()), case_id, file_refs[ref])[0] for ref in sorted(file_refs)]
    data = {'format': ASSET_CONFIRMATION_FORMAT, 'asset_id': before['id'], 'case_id': case_id, 'step': step, 'action': receipt['action'],
        'actor': actor, 'at': receipt['at'], 'note': note, 'before': before, 'after': after, 'receipt': deepcopy(receipt),
        'bound_asset': deepcopy(binding), 'workflow_version_before': case['version'],
        'action_value': materials.get(definition.get('action_input'), '') or '', 'step_definition': deepcopy(definition),
        'material_definitions': deepcopy(fields), 'workflow_materials': {key: materials.get(key, '') for key in keys},
        'asset_originals': originals, 'workflow_originals': flow_files, 'eligible_employee': deepcopy(worker),
        'business_day': business.service.today().isoformat(), 'template_id': case['data']['template_id'],
        'template_revision': case['data']['template_revision']}
    identifier = str(uuid4())
    reference = {'id': identifier, 'sha256': confirmation_digest(data), 'asset_id': before['id'], 'case_id': case_id,
        'step': step, 'action': receipt['action'], 'version': after['version']}
    result = {**receipt, 'asset_snapshot': reference}
    snapshot = {'id': identifier, 'kind': ASSET_CONFIRMATION_KIND, 'version': 1, 'data': data}
    validate_asset_confirmation(snapshot, reference, result, case_id, step, note)
    db.execute(f'INSERT INTO {participant.alias}.records VALUES(?,?,?,?,NULL)', (identifier, ASSET_CONFIRMATION_KIND, 1, encoded(data)))
    prior = db.execute(f'SELECT digest FROM {participant.alias}.events ORDER BY seq DESC LIMIT 1').fetchone()
    previous, at = prior[0] if prior else '0' * 64, datetime.now(timezone.utc).isoformat()
    hashed = confirmation_digest(['admin', identifier, 'created', 1, at, previous])
    db.execute(f'INSERT INTO {participant.alias}.events(object_id,action,version,at,previous,digest) VALUES(?,?,?,?,?,?)',
        (identifier, 'created', 1, at, previous, hashed))
    return result
