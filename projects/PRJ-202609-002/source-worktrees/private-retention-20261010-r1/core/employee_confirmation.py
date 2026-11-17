"""Standard-library semantic checks for retained HR confirmations, never current HR facts."""
import base64
from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
import json
from uuid import UUID

CONFIRMATION_FORMAT = 'employee-workflow-confirmation/1'
CONFIRMATION_KIND = 'employee_workflow_snapshot'
MAX_CONFIRMATION_BYTES = 1024 * 1024
MAX_CASE_CONFIRMATIONS = 200
MAX_EMPLOYEE_ORIGINAL_BYTES = 8 * 1024 * 1024
CONFIRMATION_SCOPE = 'all-retained-case-confirmations-and-direct-originals-only-not-full-employee-history'
_CONFIRMATION_TASKS = dict(zip(
    ('documents', 'arrangements', 'accounts', 'handover', 'close_accounts', 'archive_files'),
    ('核对入职资料', '记录入职安排', '确认账号办理', '确认工作交接', '确认账号关闭', '确认资料归档')))


def confirmation_require(condition, message):
    if not condition:
        raise ValueError(message)


def confirmation_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def confirmation_digest(value):
    return sha256(confirmation_bytes(value)).hexdigest()


def confirmation_id(value):
    confirmation_require(isinstance(value, str) and str(UUID(value)) == value, 'Invalid confirmation identity.')
    return value


def _confirmation_time(value):
    confirmation_require(isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None,
                         'Confirmation time must be recorded with a timezone.')


def pinned_employee_original(row, employee_id):
    """Keep native employee_id ownership and exact metadata, not a later employee record."""
    confirmation_id(row['id']); confirmation_id(employee_id)
    confirmation_require(row['kind'] == 'employee_original' and type(row['version']) is int
        and row['version'] == 1 and row['data']['employee_id'] == employee_id,
        'Employee original identity, kind, owner or version differs.')
    data = row['data']; content = data['content_base64']
    confirmation_require(isinstance(content, str) and len(content) <= 4 * ((MAX_EMPLOYEE_ORIGINAL_BYTES + 2) // 3),
                         'Employee original exceeds the retained limit.')
    raw = base64.b64decode(content, validate=True)
    confirmation_require(0 < len(raw) <= MAX_EMPLOYEE_ORIGINAL_BYTES and type(data['size']) is int
        and len(raw) == data['size'] and sha256(raw).hexdigest() == data['sha256'],
        'Employee original bytes differ from the retained metadata.')
    return {**{key: value for key, value in data.items() if key != 'content_base64'},
            'id': row['id'], 'kind': row['kind'], 'record_version': row['version']}, raw


def pinned_confirmation_workflow_original(row, case_id, material_key):
    confirmation_id(row['id']); confirmation_id(case_id)
    data = row['data']
    confirmation_require(row['kind'] == 'workflow_attachment' and type(row['version']) is int
        and row['version'] == 1 and data['case_id'] == case_id and data['material_key'] == material_key,
        'Workflow original kind, owner, material or version differs.')
    content = data['content_base64']
    confirmation_require(isinstance(content, str) and len(content) <= 4 * ((MAX_EMPLOYEE_ORIGINAL_BYTES + 2) // 3),
                         'Workflow original exceeds the retained limit.')
    raw = base64.b64decode(content, validate=True)
    confirmation_require(0 < len(raw) <= MAX_EMPLOYEE_ORIGINAL_BYTES and type(data['size']) is int
        and len(raw) == data['size'] and sha256(raw).hexdigest() == data['sha256'],
        'Workflow original differs from its retained bytes.')
    return {**{key: value for key, value in data.items() if key != 'content_base64'},
            'id': row['id'], 'kind': row['kind'], 'record_version': row['version']}, raw


def confirmation_material_keys(definition):
    condition = definition.get('when')
    terms = (condition.get('conditions', [condition]) if condition else [])
    return sorted(set(definition['materials']) | {term['material'] for term in terms}
                  | ({definition['action_input']} if definition.get('action_input') else set()))


def _confirmation_assessment(value):
    keys = ('stage', 'status', 'record_id', 'record_version', 'source_current', 'source_problem', 'end_result')
    confirmation_require(value['stage'] in {'onboarding', 'offboarding'}
        and value['status'] in {'current', 'ended', 'missing', 'date_mismatch'}
        and value['ready'] is True and value['exception'] is (value['status'] in {'missing', 'date_mismatch'})
        and confirmation_digest({key: value[key] for key in keys}) == value['fingerprint'],
        'Retained labor observation is inconsistent, not a professional approval.')


def validate_employee_confirmation(row, reference, receipt, case_id, step, result_note):
    """Validate an immutable receipt, exact native transition, history prefix and original IDs."""
    confirmation_id(row['id']); confirmation_id(case_id); confirmation_id(reference['employee_id'])
    confirmation_require(row['kind'] == CONFIRMATION_KIND and type(row['version']) is int
        and row['version'] == 1 and reference['id'] == row['id'], 'Invalid confirmation kind or version.')
    data = row['data']
    confirmation_require(len(confirmation_bytes(data)) <= MAX_CONFIRMATION_BYTES
        and data['format'] == CONFIRMATION_FORMAT and confirmation_digest(data) == reference['sha256'],
        'Retained confirmation content differs from its fixed reference.')
    original_receipt = {key: value for key, value in receipt.items() if key != 'employee_snapshot'}
    confirmation_require(data['receipt'] == original_receipt and data['case_id'] == case_id
        and data['step'] == step and data['note'] == result_note
        and all(data[key] == reference[key] for key in ('employee_id', 'case_id', 'step', 'action'))
        and data['actor'] == receipt['actor'] and data['at'] == receipt['at']
        and isinstance(data['actor'], str) and 0 < len(data['actor']) <= 128
        and isinstance(data['note'], str) and 2 <= len(data['note']) <= 1000,
        'Retained employee, case, step, action, actor or note differs from its native receipt.')
    _confirmation_time(data['at'])
    definition = data['step_definition']; keys = confirmation_material_keys(definition)
    fields = {field['key']: field for field in data['material_definitions']}
    confirmation_require(definition['key'] == step and definition['action'] == data['action']
        and len(fields) == len(data['material_definitions']) and set(fields) == set(keys)
        and set(data['workflow_materials']) == set(keys)
        and data['action_value'] == (data['workflow_materials'].get(definition.get('action_input'), '') or '')
        and type(data['template_revision']) is int and data['template_revision'] > 0,
        'Retained step definition, inputs or template revision differs.')
    confirmation_id(data['template_id'])
    file_refs = {data['workflow_materials'][key]: key for key in keys
                 if fields[key]['kind'] == 'file' and data['workflow_materials'][key]}
    workflow_originals = data['workflow_originals']
    confirmation_require(isinstance(workflow_originals, list) and len(workflow_originals) <= 160
        and [item['id'] for item in workflow_originals] == sorted(file_refs)
        and all(item['kind'] == 'workflow_attachment' and item['record_version'] == 1
            and item['case_id'] == case_id and item['material_key'] == file_refs[item['id']]
            for item in workflow_originals), 'Retained step file coverage differs.')
    before, after = data['before'], data['after']; binding = data['bound_employee']
    confirmation_require(set(before) == set(after) == {'id', 'kind', 'version', 'data'}
        and before['id'] == after['id'] == data['employee_id'] == receipt['id'] == binding['id']
        and before['kind'] == after['kind'] == 'employee' and receipt['domain'] == binding['domain'] == 'people'
        and type(before['version']) is type(after['version']) is type(receipt['version']) is int
        and before['version'] > 0 and after['version'] == reference['version'] == receipt['version']
        and before['version'] == binding['version'] and before['data']['code'] == binding['code']
        and before['data']['name'] == binding['label']
        and type(data['workflow_version_before']) is int and data['workflow_version_before'] > 0
        and after['data']['status'] == receipt['status'] and data['action'] == receipt['action'],
        'Retained employee version or original binding differs.')
    action = data['action'].removeprefix('people.')
    confirmation_require(data['action'].startswith('people.'), 'Non-HR confirmation is not supported.')
    if receipt.get('observational') is True:
        confirmation_require(action == 'labor_review' and before == after
            and receipt['fingerprint'] == receipt['assessment']['fingerprint']
            and receipt['assessment']['stage'] == before['data']['status']
            and data['action_value'] == '', 'An observation cannot claim an actual employee change.')
        _confirmation_assessment(receipt['assessment'])
    else:
        confirmation_require(not receipt.get('observational') and after['version'] == before['version'] + 1,
                             'An employee change must advance the recorded version exactly once.')
        expected = deepcopy(before['data']); value = data['action_value']
        if action in _CONFIRMATION_TASKS:
            task = _CONFIRMATION_TASKS[action]
            confirmation_require(expected['status'] in {'onboarding', 'offboarding'}
                and task in expected['tasks'] and value == '', 'Invalid retained employee task.')
            expected['tasks'][task] = True
        elif action == 'activate':
            confirmation_require(expected['status'] == 'onboarding' and expected['tasks']
                and all(expected['tasks'].values()) and value == '', 'Invalid retained activation prerequisites.')
            expected.update(status='active', activation_note=data['note'])
        elif action == 'depart':
            confirmation_require(expected['status'] == 'active' and isinstance(value, str)
                and date.fromisoformat(value) >= date.fromisoformat(expected['start']),
                'Invalid retained departure prerequisites or effective date.')
            expected.update(status='offboarding', end=value,
                tasks={task: False for task in ('确认工作交接', '确认账号关闭', '确认资料归档')})
        elif action == 'finish':
            confirmation_require(expected['status'] == 'offboarding' and expected['tasks']
                and all(expected['tasks'].values()) and value == '', 'Invalid retained departure completion.')
            expected.update(status='departed', departure_note=data['note'])
        else:
            raise ValueError('Unsupported retained employee action.')
        if after['data'].get('labor_review') != before['data'].get('labor_review'):
            review = after['data']['labor_review']
            confirmation_require(action in {'activate', 'finish'} and review['case_id'] == case_id
                and review['step'] == step and review['actor'] == data['actor'] and review['note'] == data['note']
                and review['via'] == 'linked-sop' and review['stage'] == ('onboarding' if action == 'activate' else 'offboarding'),
                'Retained labor assessment does not belong to this action.')
            _confirmation_assessment(review)
            expected['labor_review'] = deepcopy(review)
        if after['data'].get('offboarding_expense_review') != before['data'].get('offboarding_expense_review'):
            expense = after['data']['offboarding_expense_review']
            confirmation_require(action == 'finish' and expense['case_id'] == case_id
                and expense['step'] == step and expense['actor'] == data['actor']
                and expense['note'] == data['note'] and expense['via'] == 'linked-sop',
                'Retained expense observation belongs to another action.')
            _confirmation_expense_assessment(expense['assessment'], data['employee_id'])
            expected['offboarding_expense_review'] = deepcopy(expense)
        if after['data'].get('offboarding_settlement_review') != before['data'].get('offboarding_settlement_review'):
            settlement = after['data']['offboarding_settlement_review']
            confirmation_require(action == 'finish' and settlement['case_id'] == case_id
                and settlement['step'] == step and settlement['actor'] == data['actor']
                and settlement['note'] == data['note'] and settlement['via'] == 'linked-sop',
                'Retained settlement belongs to another action.')
            _confirmation_settlement_assessment(settlement['assessment'], data['employee_id'], before['version'])
            expected['offboarding_settlement_review'] = deepcopy(settlement)
        expected['workflow_history'] = [*expected.get('workflow_history', []),
            {'case_id': case_id, 'step': step, 'action': data['action'],
             'actor': data['actor'], 'at': data['at'], 'note': data['note']}]
        confirmation_require(expected == after['data'],
                             'Retained employee change affects unrelated data or rewrites earlier history.')
    refs = sorted(set(before['data'].get('originals', [])) | set(after['data'].get('originals', [])))
    originals = data['originals']
    confirmation_require(isinstance(originals, list) and len(originals) <= 160
        and [item['id'] for item in originals] == refs
        and all(item['employee_id'] == data['employee_id'] and item['kind'] == 'employee_original'
            and item['record_version'] == 1 and type(item['size']) is int
            and 0 < item['size'] <= MAX_EMPLOYEE_ORIGINAL_BYTES for item in originals),
        'Retained direct employee original coverage differs.')
    for item in originals:
        confirmation_id(item['id'])
    return row


def _confirmation_expense_assessment(value, employee_id):
    """Only the pinned reimbursement subset, never total salary/financial clearance."""
    confirmation_require(value['format'] == 'offboarding-expense-assessment/1'
        and value['scope'] == 'employee-linked-reimbursements-only'
        and value['employee_id'] == employee_id and value['ready'] is True
        and value['professional_approval_verified'] is False
        and isinstance(value['items'], list) and len(value['items']) <= 500
        and confirmation_digest({k: v for k, v in value.items() if k != 'fingerprint'}) == value['fingerprint'],
        'Retained expense observation is not complete or belongs to another employee.')
    identifiers = set()
    for item in value['items']:
        confirmation_id(item['id'])
        confirmation_require(item['id'] not in identifiers and type(item['version']) is int
            and item['version'] > 0 and item['ready'] is True and item['problems'] == []
            and item['status'] in {'closed', 'cancelled'}
            and item['cancelled'] is (item['status'] == 'cancelled')
            and (item['remaining'] == '0.00' if not item['cancelled'] else item['net'] == '0.00'),
            'Retained expense has an unresolved financial result.')
        identifiers.add(item['id'])


def _confirmation_settlement_assessment(value, employee_id, employee_version):
    from decimal import Decimal
    kinds = {'salary', 'compensation', 'loan'}
    confirmation_require(value['format'] == 'offboarding-settlement-assessment/1'
        and value['scope'] == 'declared-salary-compensation-employee-loans-and-current-month-payroll'
        and value['employee_id'] == employee_id and value['employee_version'] == employee_version
        and value['employee_status'] == 'offboarding' and value['ready'] is True
        and value['review_current'] is True and value['problems'] == []
        and value['professional_approval_verified'] is False
        and confirmation_digest({k:v for k,v in value.items() if k!='fingerprint'}) == value['fingerprint'],
        'Retained employee settlement is not complete or belongs to another employee.')
    confirmation_id(value['plan_id'])
    source = {k:value[k] for k in ('employee_id','employee_version','employee_status','end','financial','payroll')}
    confirmation_require(confirmation_digest(source) == value['source_fingerprint']
        and type(value['plan_version']) is int and value['plan_version'] > 0
        and len(value['items']) == 3 and {i['category'] for i in value['items']} == kinds,
        'Retained settlement source or category coverage differs.')
    totals = dict.fromkeys(kinds, Decimal(0))
    identifiers = set()
    for item in value['financial']:
        confirmation_id(item['id'])
        confirmation_require(item['id'] not in identifiers and item['ready'] is True
            and item['category'] in kinds and item['status'] in {'closed','cancelled'}
            and (item['remaining']=='0.00' if item['status']=='closed' else item['net']=='0.00'),
            'Retained settlement has unresolved or repeated money facts.')
        identifiers.add(item['id'])
        if item['status'] == 'closed':
            totals[item['category']] += Decimal(item['amount'])
    for item in value['items']:
        confirmation_id(item['original_id'])
        confirmation_require(item['original']['owner_id'] == value['plan_id']
            and item['original']['id'] == item['original_id'] and item['original']['size'] > 0
            and item['reference'] and item['explanation'] and Decimal(item['amount']) == totals[item['category']]
            and Decimal(value['totals'][item['category']]) == totals[item['category']],
            'Retained settlement amount or evidence ownership differs.')
    salary = sum((Decimal(p['amount']) for p in value['payroll']), Decimal(0))
    confirmation_require(all(p['ready'] is True for p in value['payroll']) and salary == totals['salary'],
                         'Retained salary inputs differ from settlement.')


def employee_confirmation_contexts(case):
    """Enumerate actual current and invalidated step receipts without reconstructing missing facts."""
    confirmation_id(case['id'])
    data = case['data']; definitions = {item['key']: item for item in data['definition']['steps']}
    confirmation_require(case['kind'] == 'workflow_case' and type(case['version']) is int and case['version'] > 0
        and data['status'] in {'active', 'paused', 'completed', 'cancelled'}
        and 0 < len(definitions) == len(data['definition']['steps']) <= 60
        and set(definitions) == set(data['steps']), 'Invalid HR workflow case or step coverage.')
    contexts = []
    for key, step in data['steps'].items():
        previous = step['history']
        confirmation_require(isinstance(previous, list) and len(previous) <= MAX_CASE_CONFIRMATIONS,
                             'Excessive retained step history.')
        entries = [('previous', index, value) for index, value in enumerate(previous)]
        entries.append(('current', None, step))
        for location, index, value in entries:
            result = value.get('result') or {}; receipt = result.get('business')
            if receipt is None:
                continue
            confirmation_require(isinstance(receipt, dict) and receipt['domain'] == 'people'
                and receipt['action'] == definitions[key]['action'] and value['status'] == 'done'
                and result['method'] == 'human-confirmed' and result['actor'] == receipt['actor']
                and isinstance(value['evidence'], list) and value['evidence']
                and all(isinstance(item['description'], str) and item['description'] for item in value['evidence']),
                'Retained confirmation belongs to another action, actor or recorded result.')
            confirmation_require(isinstance(receipt.get('employee_snapshot'), dict),
                                 'Legacy confirmation has no retained employee snapshot; do not backfill it.')
            contexts.append({'step': key, 'location': location, 'index': index,
                             'receipt': receipt, 'result': result})
    confirmation_require(0 < len(contexts) <= MAX_CASE_CONFIRMATIONS,
                         'No retained employee confirmations, or excessive case history.')
    ids = [item['receipt']['employee_snapshot']['id'] for item in contexts]
    confirmation_require(len(set(ids)) == len(ids), 'Repeated confirmation reference.')
    return contexts


def validate_employee_confirmation_history(case, snapshots, events):
    contexts = employee_confirmation_contexts(case)
    rows = {row['id']: row for row in snapshots}
    confirmation_require(len(rows) == len(snapshots) == len(contexts)
        and set(rows) == {item['receipt']['employee_snapshot']['id'] for item in contexts},
        'Missing, unreferenced or duplicate employee confirmation.')
    bindings = ([case['data']['binding']] if case['data'].get('binding') else [])
    bindings += [event['previous'] for event in case['data']['history']
                 if event['action'] == 'binding.updated' and event.get('previous')]
    employee_ids = {item['id'] for item in bindings if item['domain'] == 'people'}
    for context in contexts:
        receipt = context['receipt']; ref = receipt['employee_snapshot']; snapshot = rows[ref['id']]
        validate_employee_confirmation(snapshot, ref, receipt, case['id'], context['step'], context['result']['note'])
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
                   and datetime.fromisoformat(event['at']) >= datetime.fromisoformat(data['at'])]
        confirmation_require(data['employee_id'] in employee_ids and version <= case['version']
            and len(matches) == 1 and history
            and datetime.fromisoformat(matches[0]['at']) >= datetime.fromisoformat(data['at']),
            'Retained confirmation has no matching original binding or workflow commit.')
        if context['location'] == 'current':
            binding = case['data']['binding']
            confirmation_require(receipt['id'] == binding['id'] and receipt['version'] <= binding['version'],
                                 'Current step receipt belongs to a previously bound employee.')
    return contexts
