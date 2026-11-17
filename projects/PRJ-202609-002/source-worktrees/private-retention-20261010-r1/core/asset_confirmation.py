"""Standard-library checks for retained asset facts, never reconstructed from today's ledger."""
import base64
from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path

# BEGIN TRUSTED ASSET SHARED IMPORT
from core.employee_confirmation import (confirmation_bytes, confirmation_digest, confirmation_id,
    confirmation_material_keys, confirmation_require, pinned_confirmation_workflow_original)
# END TRUSTED ASSET SHARED IMPORT

require = confirmation_require
ASSET_CONFIRMATION_KIND = 'asset_workflow_snapshot'
ASSET_CONFIRMATION_FORMAT = 'asset-workflow-confirmation/1'
ASSET_ACTIONS = {'admin.approve', 'admin.reject', 'admin.fulfill', 'admin.loan', 'admin.return', 'admin.archive'}
MAX_ASSET_CASE_CONFIRMATIONS = 200
MAX_ASSET_CONFIRMATION_BYTES = 1024 * 1024
MAX_ASSET_ORIGINAL_BYTES = 8 * 1024 * 1024
ASSET_CONFIRMATION_SCOPE = 'saved-case-asset-confirmations-and-direct-originals-not-full-asset-history'


def pinned_asset_original(row, asset_id):
    confirmation_id(row['id']); confirmation_id(asset_id)
    require(row['kind'] == 'asset_original' and type(row['version']) is int and row['version'] == 1
        and row['data']['owner_id'] == asset_id, 'Pinned asset original identity, owner or version differs.')
    data = row['data']; content = data['content_base64']
    require(isinstance(content, str) and len(content) <= 4 * ((MAX_ASSET_ORIGINAL_BYTES + 2) // 3),
        'Pinned asset original exceeds the byte limit.')
    raw = base64.b64decode(content, validate=True)
    require(0 < len(raw) <= MAX_ASSET_ORIGINAL_BYTES and type(data['size']) is int
        and len(raw) == data['size'] and sha256(raw).hexdigest() == data['sha256'],
        'Pinned asset original differs from the retained metadata.')
    return {**{key: value for key, value in data.items() if key != 'content_base64'},
        'id': row['id'], 'kind': row['kind'], 'record_version': row['version']}, raw


def time_value(value):
    require(isinstance(value, str), 'Retained time must be text.')
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None, 'Retained time is not zoned.')
    return parsed


def facts(data):
    return {key: data.get(key, default) for key, default in
        [('status', None), ('employee_id', None), ('location', ''), ('condition', 'working')]}


def validate_asset_confirmation(snapshot, ref, receipt, case_id, step, note):
    data = snapshot['data']
    confirmation_id(snapshot['id']); confirmation_id(data['asset_id']); confirmation_id(case_id)
    require(snapshot['kind'] == ASSET_CONFIRMATION_KIND and type(snapshot['version']) is int and snapshot['version'] == 1 and ref['id'] == snapshot['id']
        and data['format'] == ASSET_CONFIRMATION_FORMAT and len(confirmation_bytes(data)) <= MAX_ASSET_CONFIRMATION_BYTES
        and confirmation_digest(data) == ref['sha256'], 'Snapshot kind, size or fixed digest differs.')
    require(data['receipt'] == {key: value for key, value in receipt.items() if key != 'asset_snapshot'}
        and data['case_id'] == case_id and data['step'] == step and data['note'] == note
        and data['actor'] == receipt['actor'] and data['at'] == receipt['at']
        and all(data[key] == ref[key] for key in ('asset_id', 'case_id', 'step', 'action'))
        and 2 <= len(note) <= 1000 and 0 < len(data['actor']) <= 128, 'Snapshot native receipt relation differs.')
    time_value(data['at'])
    confirmation_id(data['template_id'])
    require(type(data['template_revision']) is int and data['template_revision'] > 0
        and type(data['workflow_version_before']) is int and data['workflow_version_before'] > 0
        and type(receipt['version']) is int and type(ref['version']) is int
        and isinstance(data['actor'], str) and isinstance(note, str),
        'Invalid retained template, workflow or receipt version.')
    for key in ('asset_originals', 'workflow_originals'):
        originals = data[key]
        require(isinstance(originals, list) and len(originals) <= 160
            and all('content_base64' not in item and type(item['record_version']) is int
                and type(item['size']) is int and 0 < item['size'] <= MAX_ASSET_ORIGINAL_BYTES
                and isinstance(item['filename'], str) and isinstance(item['mime'], str)
                and isinstance(item['sha256'], str) and len(item['sha256']) == 64 for item in originals),
            'Invalid bounded retained original metadata.')
        for item in originals:
            confirmation_id(item['id'])
    before, after, binding = data['before'], data['after'], data['bound_asset']
    require(set(before) == set(after) == {'id', 'kind', 'version', 'data'}
        and before['id'] == after['id'] == data['asset_id'] == receipt['id'] == binding['id']
        and before['kind'] == after['kind'] == 'asset' and binding['domain'] == receipt['domain'] == 'admin'
        and type(before['version']) is type(after['version']) is int and before['version'] > 0
        and before['version'] == binding['version'] and after['version'] == before['version'] + 1
        and after['version'] == ref['version'] == receipt['version']
        and after['data']['status'] == receipt['status']
        and before['data']['title'] == binding['label'] and before['data']['code'] == binding['code']
        and data['action'] == receipt['action'] and data['action'] in ASSET_ACTIONS,
        'Snapshot asset version or original binding differs.')
    definition = data['step_definition']; keys = confirmation_material_keys(definition)
    fields = {item['key']: item for item in data['material_definitions']}
    require(definition['key'] == step and definition['action'] == data['action']
        and len(fields) == len(data['material_definitions']) and set(fields) == set(keys)
        and set(data['workflow_materials']) == set(keys)
        and data['action_value'] == (data['workflow_materials'].get(definition.get('action_input'), '') or ''),
        'Snapshot step or consumed input differs.')
    file_refs = {data['workflow_materials'][key]: key for key in keys
        if fields[key]['kind'] == 'file' and data['workflow_materials'][key]}
    require([item['id'] for item in data['workflow_originals']] == sorted(file_refs)
        and all(item['case_id'] == case_id and item['material_key'] == file_refs[item['id']]
                and item['kind'] == 'workflow_attachment' and item['record_version'] == 1
                for item in data['workflow_originals']), 'Snapshot direct workflow originals differ.')
    action = data['action'].removeprefix('admin.')
    expected = deepcopy(before['data'])
    initial = expected['status']
    value = data['action_value']
    if action in {'loan', 'return', 'archive'}:
        require(not expected.get('inventory_id') and expected.get('inventory_issue', {}).get('status') != 'open'
            and expected.get('disposal', {}).get('status') not in {'requested', 'approved'}, 'Invalid retained custody prerequisite.')
    if action in {'approve', 'reject'}:
        require(initial == 'requested' and not value, 'Invalid retained request approval/rejection.')
        expected.update(status='approved' if action == 'approve' else 'rejected')
        expected['approval_note' if action == 'approve' else 'result'] = note
    elif action == 'fulfill':
        require(initial == 'approved' and not value, 'Invalid retained asset receipt.')
        expected.update(status='available', result=note)
    elif action == 'loan':
        worker = data['eligible_employee']
        require(initial == 'available' and expected.get('condition', 'working') == 'working'
            and worker['id'] == value and worker['status'] == 'active' and type(worker['version']) is int
            and worker['version'] > 0 and set(worker) == {'id', 'version', 'code', 'name', 'status'},
            'Invalid retained loan or unnecessary HR content.')
        confirmation_id(value)
        expected.update(status='loaned', employee_id=value)
    elif action == 'return':
        require(initial == 'loaned' and not value, 'Invalid retained return.')
        expected.update(status='available', employee_id=None, return_note=note)
    elif action == 'archive':
        require(initial in {'completed', 'rejected', 'disposed'} and not value, 'Invalid retained archive.')
        expected.update(status='archived', archive_note=note)
    if action != 'loan':
        require(data['eligible_employee'] is None, 'Unrelated HR content entered asset confirmation.')
    if action in {'fulfill', 'loan', 'return', 'archive'}:
        previous = before['data'].get('asset_history', [])
        actual = after['data'].get('asset_history', [])
        require(len(actual) == len(previous) + 1 and actual[:-1] == previous, 'Asset history prefix was rewritten.')
        event = actual[-1]
        require(time_value(event['at']) <= time_value(data['at'])
            and event == {'action': action, 'at': event['at'], 'note': note,
                'before': facts(before['data']), 'after': facts(expected), 'source': 'confirmed-form-or-workflow',
                'occurred_on': data['business_day'], 'actor': data['actor']}, 'Retained custody event differs.')
        expected['asset_history'] = deepcopy(actual)
    date.fromisoformat(data['business_day'])
    expected['workflow_history'] = [*expected.get('workflow_history', []),
        {'case_id': case_id, 'step': step, 'action': data['action'], 'actor': data['actor'], 'at': data['at'], 'note': note}]
    require(expected == after['data'], 'Retained action rewrites unrelated asset data.')
    refs = sorted(set(before['data'].get('originals', [])) | set(after['data'].get('originals', [])))
    require([item['id'] for item in data['asset_originals']] == refs and all(item['owner_id'] == data['asset_id']
        and item['kind'] == 'asset_original' and item['record_version'] == 1 for item in data['asset_originals']),
        'Pinned asset original coverage differs.')
    return snapshot



def asset_confirmation_contexts(case):
    """Enumerate actual current and invalidated step receipts without reconstructing missing facts."""
    confirmation_id(case['id'])
    data = case['data']; definitions = {item['key']: item for item in data['definition']['steps']}
    confirmation_require(case['kind'] == 'workflow_case' and type(case['version']) is int and case['version'] > 0
        and data['status'] in {'active', 'paused', 'completed', 'cancelled'}
        and 0 < len(definitions) == len(data['definition']['steps']) <= 60
        and set(definitions) == set(data['steps']), 'Invalid asset workflow case or step coverage.')
    contexts = []
    for key, step in data['steps'].items():
        previous = step['history']
        confirmation_require(isinstance(previous, list) and len(previous) <= MAX_ASSET_CASE_CONFIRMATIONS,
                             'Excessive retained step history.')
        entries = [('previous', index, value) for index, value in enumerate(previous)]
        entries.append(('current', None, step))
        for location, index, value in entries:
            result = value.get('result') or {}; receipt = result.get('business')
            if receipt is None:
                continue
            confirmation_require(isinstance(receipt, dict) and receipt['domain'] == 'admin'
                and receipt['action'] in ASSET_ACTIONS and receipt['action'] == definitions[key]['action'] and value['status'] == 'done'
                and result['method'] == 'human-confirmed' and result['actor'] == receipt['actor']
                and isinstance(value['evidence'], list) and value['evidence']
                and all(isinstance(item['description'], str) and item['description'] for item in value['evidence']),
                'Retained confirmation belongs to another action, actor or recorded result.')
            confirmation_require(isinstance(receipt.get('asset_snapshot'), dict),
                                 'Legacy confirmation has no retained asset snapshot; do not backfill it.')
            contexts.append({'step': key, 'location': location, 'index': index,
                             'receipt': receipt, 'result': result})
    confirmation_require(0 < len(contexts) <= MAX_ASSET_CASE_CONFIRMATIONS,
                         'No retained asset confirmations, or excessive case history.')
    ids = [item['receipt']['asset_snapshot']['id'] for item in contexts]
    confirmation_require(len(set(ids)) == len(ids), 'Repeated confirmation reference.')
    return contexts


def validate_asset_confirmation_history(case, snapshots, events):
    require(isinstance(events, list) and [item['version'] for item in events] == list(range(1, case['version'] + 1))
        and all(item['object_id'] == case['id'] and type(item['version']) is int
            and type(item['seq']) is int and item['seq'] > 0 for item in events)
        and [item['seq'] for item in events] == sorted(set(item['seq'] for item in events)),
        'Asset workflow commit coverage differs.')
    for event in events:
        time_value(event['at'])
        require(confirmation_digest(['admin', event['object_id'], event['action'], event['version'],
            event['at'], event['previous']]) == event['digest'], 'Asset workflow commit digest differs.')
    contexts = asset_confirmation_contexts(case)
    rows = {row['id']: row for row in snapshots}
    confirmation_require(len(rows) == len(snapshots) == len(contexts)
        and set(rows) == {item['receipt']['asset_snapshot']['id'] for item in contexts},
        'Missing, unreferenced or duplicate asset confirmation.')
    bindings = ([case['data']['binding']] if case['data'].get('binding') else [])
    bindings += [event['previous'] for event in case['data']['history']
                 if event['action'] == 'binding.updated' and event.get('previous')]
    asset_ids = {item['id'] for item in bindings if item['domain'] == 'admin'}
    for context in contexts:
        receipt = context['receipt']; ref = receipt['asset_snapshot']; snapshot = rows[ref['id']]
        validate_asset_confirmation(snapshot, ref, receipt, case['id'], context['step'], context['result']['note'])
        data = snapshot['data']; version = data['workflow_version_before'] + 1
        definition = next(item for item in case['data']['definition']['steps'] if item['key'] == context['step'])
        keys = confirmation_material_keys(definition)
        confirmation_require(data['step_definition'] == definition
            and data['template_id'] == case['data']['template_id']
            and data['template_revision'] == case['data']['template_revision']
            and data['material_definitions'] == [item for item in case['data']['definition']['materials']
                                                 if item['key'] in keys],
            'Retained confirmation borrows another template or material definition.')
        matches = [event for event in events if event['object_id'] == case['id']
                   and event['action'] == 'case.complete_step' and event['version'] == version]
        history = [event for event in case['data']['history'] if event['action'] == 'complete_step'
                   and event['step'] == context['step'] and event['actor'] == data['actor']
                   and event['note'] == data['note']
                   and time_value(event['at']) >= time_value(data['at'])]
        confirmation_require(data['asset_id'] in asset_ids and version <= case['version']
            and len(matches) == 1 and history
            and time_value(matches[0]['at']) >= time_value(data['at']),
            'Retained confirmation has no matching original binding or workflow commit.')
        if context['location'] == 'current':
            binding = case['data']['binding']
            confirmation_require(receipt['id'] == binding['id'] and receipt['version'] <= binding['version'],
                                 'Current step receipt belongs to a previously bound asset.')
    return contexts
