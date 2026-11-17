"""Domain-owned employee snapshots written in the existing workflow/domain transaction."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from core.employee_confirmation import (CONFIRMATION_FORMAT, CONFIRMATION_KIND,
    MAX_CONFIRMATION_BYTES, MAX_CASE_CONFIRMATIONS, confirmation_bytes, confirmation_digest,
    pinned_employee_original, pinned_confirmation_workflow_original,
    confirmation_material_keys, validate_employee_confirmation)
from core.store import Conflict, Missing, Store, encoded


def retain_employee_confirmation(business, db, binding, before, receipt, case_id, step_key, actor, note,
                                 value, definition, materials):
    participant = business.participant(db, 'people')
    count = db.execute(f'SELECT COUNT(*) FROM {participant.alias}.records WHERE kind=? '
        "AND json_extract(data,'$.case_id')=?", (CONFIRMATION_KIND, case_id)).fetchone()[0]
    if count >= MAX_CASE_CONFIRMATIONS:
        raise Conflict('本流程已保存较多确认资料，请保留历史并另建关联事项办理。')
    try:
        after = deepcopy(participant.get(before['id']))
        originals = [pinned_employee_original(participant.get(ref), before['id'])[0]
            for ref in sorted(set(before['data'].get('originals', [])) | set(after['data'].get('originals', [])))]
        case = Store.row(db.execute('SELECT * FROM records WHERE id=?', (case_id,)).fetchone())
        if (case['kind'] != 'workflow_case' or case['data'].get('binding') != binding
                or case['data']['materials'] != materials):
            raise ValueError('Wrong original workflow binding.')
        keys = confirmation_material_keys(definition)
        fields = [item for item in case['data']['definition']['materials'] if item['key'] in keys]
        file_refs = {materials[item['key']]: item['key'] for item in fields
                     if item['kind'] == 'file' and materials.get(item['key'])}
        workflow_originals = [pinned_confirmation_workflow_original(
            Store.row(db.execute('SELECT * FROM records WHERE id=?', (ref,)).fetchone()), case_id, file_refs[ref])[0]
            for ref in sorted(file_refs)]
        data = {'format': CONFIRMATION_FORMAT, 'employee_id': before['id'], 'case_id': case_id,
            'step': step_key, 'action': receipt['action'], 'actor': actor, 'at': receipt['at'], 'note': note,
            'before': before, 'after': after, 'receipt': deepcopy(receipt), 'originals': originals,
            'workflow_version_before': case['version'], 'bound_employee': deepcopy(binding), 'action_value': value,
            'step_definition': deepcopy(definition), 'material_definitions': deepcopy(fields),
            'workflow_materials': {key: materials.get(key, '') for key in keys},
            'workflow_originals': workflow_originals, 'template_id': case['data']['template_id'],
            'template_revision': case['data']['template_revision']}
        if len(confirmation_bytes(data)) > MAX_CONFIRMATION_BYTES:
            raise ValueError('Oversized confirmation.')
        identifier = str(uuid4())
        reference = {'id': identifier, 'sha256': confirmation_digest(data), 'employee_id': before['id'],
            'case_id': case_id, 'step': step_key, 'action': receipt['action'], 'version': after['version']}
        row = {'id': identifier, 'kind': CONFIRMATION_KIND, 'version': 1, 'data': data}
        result = {**receipt, 'employee_snapshot': reference}
        validate_employee_confirmation(row, reference, result, case_id, step_key, note)
    except (KeyError, TypeError, ValueError, Missing, RecursionError):
        raise Conflict('当时确认资料未能完整保存，本次办理未保存；请核对原件并重新打开流程。') from None
    db.execute(f'INSERT INTO {participant.alias}.records VALUES(?,?,?,?,NULL)',
               (identifier, CONFIRMATION_KIND, 1, encoded(data)))
    prior = db.execute(f'SELECT digest FROM {participant.alias}.events ORDER BY seq DESC LIMIT 1').fetchone()
    previous = prior[0] if prior else '0' * 64
    at = datetime.now(timezone.utc).isoformat()
    hashed = confirmation_digest(['people', identifier, 'created', 1, at, previous])
    db.execute(f'INSERT INTO {participant.alias}.events(object_id,action,version,at,previous,digest) VALUES(?,?,?,?,?,?)',
               (identifier, 'created', 1, at, previous, hashed))
    return result
