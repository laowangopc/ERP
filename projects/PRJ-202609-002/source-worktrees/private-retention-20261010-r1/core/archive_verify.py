"""Standalone, read-only ZIP verifier. Standard library only; no extraction."""
import argparse
from hashlib import sha256
import json
if __package__:
    from .reimbursement_expense_verify import verify_reimbursement_expense_scope
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, BadZipFile

# BEGIN TRUSTED FINANCE CORRECTION IMPORT
if __package__:
    from .receipt_correction_verify import verify_finance_correction_scope
else:
    def verify_finance_correction_scope(*args,**kwargs):
        # Non-finance legacy packages still contain only this script. Read a
        # trusted adjacent helper lazily only for finance; new finance packages
        # use source() below to deliver one fully assembled standard-lib script.
        import importlib.util
        path = Path(__file__).with_name('receipt_correction_verify.py')
        spec = importlib.util.spec_from_file_location('trusted_finance_corrections',path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.verify_finance_correction_scope(*args,**kwargs)
# END TRUSTED FINANCE CORRECTION IMPORT

MAX_BYTES = 256 * 1024 * 1024
MAX_FILES = 5001

# BEGIN TRUSTED LEGAL WORKFLOW IMPORT
if __package__:
    from .legal_workflow_resolution import verify_legal_workflow_resolutions
else:
    def verify_legal_workflow_resolutions(*args, **kwargs):
        import importlib.util
        path = Path(__file__).with_name('legal_workflow_resolution.py')
        spec = importlib.util.spec_from_file_location('trusted_legal_workflow', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.verify_legal_workflow_resolutions(*args, **kwargs)
# END TRUSTED LEGAL WORKFLOW IMPORT


# BEGIN TRUSTED INVENTORY WORKFLOW IMPORT
if __package__:
    from .asset_inventory_workflow_verify import verify_asset_inventory_workflow
elif 'verify_asset_inventory_workflow' not in globals():
    def verify_asset_inventory_workflow(*args, **kwargs):
        raise ValueError('Trusted inventory workflow helper is required; use the complete trusted verifier.')
# END TRUSTED INVENTORY WORKFLOW IMPORT


def verify_generic_workflow(package, manifest, payload, names, envelope):
    """Verify a workflow-only package without relying on a business connector."""
    row = payload['case']; data = row['data']; binding = data.get('binding')
    workflow = manifest['workflow']; business = manifest['business']
    payload_hash = sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()
    if payload_hash != envelope['sha256']:
        raise ValueError('Workflow snapshot digest does not match.')
    if (manifest['format'] != 'function-workflow-archive/1'
            or manifest['scope'] != 'workflow-record-and-direct-evidence'
            or manifest['closed_at_export'] is not True
            or manifest.get('professional_approval_verified') is not False
            or manifest.get('source_authenticity_verified') is not False
            or manifest['domain'] != payload['domain']
            or row['id'] != workflow['id'] or row['version'] != workflow['version']
            or workflow['status'] != 'completed' or data['status'] != 'completed'
            or row.get('missing_materials') or any(value == 'undecided'
                                                   for value in row.get('applicability', {}).values())):
        raise ValueError('Generic workflow is unfinished or does not match manifest.')
    if binding:
        if (business.get('id') != binding.get('id') or business.get('kind') != binding.get('kind')
                or business.get('version') != binding.get('version')
                or business.get('workflow_binding') != binding):
            raise ValueError('Workflow binding does not match manifest.')
    elif any(business.get(key) is not None for key in ('id', 'kind', 'version', 'workflow_binding')):
        raise ValueError('Unbound workflow has an unexpected business reference.')

    business_check = row.get('business_check') or row.get('binding_check')
    if business_check and (business_check.get('closed_current') is False
                           or business_check.get('current') is False
                           or business_check.get('stale_steps')
                           or business_check.get('problems')):
        raise ValueError('Workflow business check is stale.')
    policy_check = row.get('policy_check')
    if policy_check and (policy_check.get('stale_steps') or policy_check.get('problems')):
        raise ValueError('Workflow policy check is stale.')

    definitions = {item['key']: item for item in data['definition']['steps']}
    for key, definition in definitions.items():
        state = data['steps'].get(key)
        applicability = row.get('applicability', {}).get(key, 'active')
        if state is None:
            raise ValueError('Workflow step is missing.')
        if applicability == 'inactive':
            continue
        if state['status'] == 'done' and not state.get('evidence'):
            raise ValueError('Completed workflow step has no evidence.')
        if state['status'] == 'skipped' and not definition.get('optional'):
            raise ValueError('Required workflow step was skipped.')
        if state['status'] not in {'done', 'skipped'}:
            raise ValueError('Workflow step is unfinished.')

    attachments = payload.get('attachments', [])
    attachment_ids = set()
    for attachment in attachments:
        attachment_id = attachment['id']
        attachment_ids.add(attachment_id)
        paths = [name for name in names if name.startswith('workflow/originals/' + attachment_id + '.')]
        if len(paths) != 1:
            raise ValueError('Workflow original is missing or duplicated.')
        entry = manifest['files'][paths[0]]
        if (entry.get('role') != 'workflow-original'
                or entry.get('attachment_id') != attachment_id
                or entry.get('size') != attachment['data']['size']
                or entry.get('sha256') != attachment['data']['sha256']):
            raise ValueError('Workflow original metadata does not match.')
    for name in names:
        if name.startswith('workflow/originals/'):
            attachment_id = name.removeprefix('workflow/originals/').split('.', 1)[0]
            if attachment_id not in attachment_ids:
                raise ValueError('Unexpected workflow original.')
    incidents = payload.get('incidents', [])
    incident_events = payload.get('incident_events', [])
    incident_ids = set()
    for incident in incidents:
        if (incident.get('kind') != 'workflow_incident'
                or incident.get('data', {}).get('case_id') != row['id']
                or incident['id'] in incident_ids
                or incident.get('version', 0) < 1
                or incident['data'].get('status') not in {'open', 'retry_pending', 'human_takeover', 'resolved'}
                or incident['data'].get('external_action_performed') is not False):
            raise ValueError('Workflow incident does not match the parent case.')
        resolution = incident['data'].get('resolution')
        evidence = resolution.get('evidence') if isinstance(resolution, dict) else None
        if (incident['data']['status'] != 'resolved'
                or incident['data'].get('resolution_confirmed') is not True
                or not isinstance(resolution, dict)
                or not isinstance(evidence, list) or not evidence
                or any(not isinstance(item, dict)
                       or not isinstance(item.get('description'), str)
                       or not item['description'].strip() for item in evidence)):
            raise ValueError('Workflow incident is unresolved or lacks confirmed resolution evidence.')
        incident_ids.add(incident['id'])
        events = sorted((event for event in incident_events if event.get('object_id') == incident['id']),
                        key=lambda event: event.get('seq', 0))
        if len(events) != incident['version'] or any(event.get('version') != index
                                                     for index, event in enumerate(events, 1)):
            raise ValueError('Workflow incident audit history is incomplete.')
    if any(event.get('object_id') not in incident_ids for event in incident_events):
        raise ValueError('Unexpected workflow incident audit event.')
    required = {'workflow/record.json', 'README.md', 'Verify-Archive.py'}
    if not required <= set(names):
        raise ValueError('Generic workflow package is missing required files.')
    if manifest['domain'] == 'admin' and data['definition']['code'] == 'B-11-INVENTORY':
        verify_asset_inventory_workflow(package, manifest, payload, names)
    if manifest['domain'] == 'admin' and data['definition']['code'] == 'B-11-REPAIR':
        verify_asset_repair_workflow(package, manifest, payload, names)
    return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
            'workflow_id': row['id'], 'workflow_version': row['version'],
            'warning': 'Integrity and recorded workflow references only; not professional approval, '
                       'source authenticity or proof of an external business result.'}


def verify_asset_repair_workflow(package, manifest, payload, names):
    """Exact B-11 repair relationship checks; no code from the ZIP is executed."""
    row = payload['case']; data = row['data']; binding = data['binding']
    if binding.get('kind') != 'asset_repair' or set(data['steps']) != {'start', 'finish', 'reconcile'}:
        raise ValueError('Repair workflow binding or mandatory stages differ.')
    native_path = 'asset/' + binding['id'] + '/record.json'
    if native_path not in names:
        raise ValueError('Repair asset record is missing.')
    native = json.loads(package.read(native_path))
    if (native['kind'] != 'asset' or native['id'] != binding['id']
            or native['version'] != binding['version']):
        raise ValueError('Repair asset version differs from the workflow.')
    receipts = {key: data['steps'][key]['result']['business'] for key in data['steps']}
    repair = native['data']['repair']
    if (repair['status'] != 'closed' or repair.get('workflow_case_id') != row['id']
            or native['data']['status'] not in {'available', 'loaned'}
            or repair['outcome'] != native['data']['condition']
            or native['data'].get('inventory_id')
            or native['data'].get('inventory_issue', {}).get('status') == 'open'):
        raise ValueError('Repair facts are incomplete or awaiting difference resolution.')
    for key, receipt in receipts.items():
        expected = {'start':'admin.asset_repair_start','finish':'admin.asset_repair_finish',
                    'reconcile':'admin.asset_repair_review'}[key]
        if (data['steps'][key]['status'] != 'done' or receipt['action'] != expected
                or receipt['id'] != native['id'] or receipt['domain'] != 'admin'
                or receipt['repair_id'] != repair['id']
                or receipt['actor'] != data['steps'][key]['result']['actor']):
            raise ValueError('Repair receipt belongs to another asset, case or stage.')
        if key != 'reconcile':
            before, after = receipt['before'], receipt['after']
            if (receipt['observational'] is not False or not (before['id'] == after['id'] == native['id'])
                    or before['kind'] != after['kind'] or after['kind'] != 'asset'
                    or after['version'] not in {before['version']+1,before['version']+2}
                    or receipt['version'] != after['version']
                    or after['data']['repair']['workflow_case_id'] != row['id']):
                raise ValueError('Repair receipt does not contain a native transition.')
    if receipts['finish']['after'] != native or receipts['reconcile']['snapshot'] != repair:
        raise ValueError('Repair closeout does not match its actual result.')
    fields = data['materials']
    if (repair['workflow_start_inputs'] != {k:fields[k] for k in ('vendor','started','due','approval','approval_original')}
            or repair['closed_on'] != fields['finished'] or repair['cost'] != fields['cost']
            or repair['outcome'] != {'正常可用':'working','仍有损坏':'damaged'}[fields['outcome']]
            or repair['workflow_result_source'] != fields['result_original']):
        raise ValueError('Repair confirmed materials do not match the actual facts.')
    proofs = [repair['workflow_approval_original'], repair['workflow_result_original']]
    if proofs[0]['id'] == proofs[1]['id'] or proofs[0]['sha256'] == proofs[1]['sha256']:
        raise ValueError('Repair result is not independent of its approval original.')
    for proof in proofs:
        prefix = 'asset/' + native['id'] + '/originals/' + proof['id'] + '.'
        matching = [name for name in names if name.startswith(prefix)]
        if (len(matching) != 1 or proof['owner_id'] != native['id']
                or proof['id'] not in native['data']['originals']):
            raise ValueError('Direct repair original is missing or belongs to another asset.')
        entry = manifest['files'][matching[0]]
        if (entry['sha256'] != proof['sha256'] or entry['size'] != proof['size']
                or entry.get('role') != 'repair-original' or entry.get('original_id') != proof['id']):
            raise ValueError('Repair original differs from the confirmed evidence.')


def verify_meeting_workflow(package, manifest, payload, names):
    """Check bounded outer relationships; do not execute a nested ZIP's code."""
    row = payload['case']; data = row['data']; business = manifest['business']
    identifier = business['id']; binding = data['binding']
    native = payload['business_snapshot']['snapshot']['meeting']
    check = row['business_check']
    actions = {key: 'admin.meeting_' + key for key in
               ('record', 'minutes', 'decisions', 'progress', 'acceptance', 'archive')}
    definitions = {step['key']: step for step in data['definition']['steps']}
    if (manifest['scope'] != 'linked-meeting-and-previous-source-evidence'
            or manifest['domain'] != 'admin' or payload['domain'] != 'admin'
            or data['definition']['code'] != 'B-13-LINKED'
            or business['kind'] != 'meeting' or binding['kind'] != 'meeting'
            or binding['domain'] != 'admin' or business['workflow_binding'] != binding
            or business['fingerprint'] != check['fingerprint'] or check['stale_steps']
            or manifest['professional_approval_verified'] is not False
            or manifest['source_authenticity_verified'] is not False
            or payload['business_snapshot']['kind'] != 'meeting'
            or native['id'] != identifier or native['kind'] != 'meeting'
            or native['version'] != business['version'] or native['data']['status'] != 'archived'
            or native['data']['meeting_schema'] != 1 or native['data']['meeting_evidence_schema'] != 1
            or set(definitions) != set(actions) or len(definitions) != len(data['definition']['steps'])
            or set(data['steps']) != set(actions) or set(check['stages']) != set(actions)):
        raise ValueError('Meeting and workflow do not match.')
    for index, (key, action) in enumerate(actions.items()):
        definition = definitions[key]; stage = check['stages'][key]
        receipt = data['steps'][key]['result']['business']
        snapshot_hash = sha256(json.dumps(stage['snapshot'], ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode('utf-8')).hexdigest()
        if (definition['action'] != action or definition['optional']
                or definition['depends_on'] != ([list(actions)[index - 1]] if index else [])
                or data['steps'][key]['status'] != 'done' or stage['problems']
                or receipt['id'] != identifier or receipt['action'] != action
                or receipt['observational'] is not True
                or receipt['snapshot'] != stage['snapshot']
                or receipt['fingerprint'] != stage['fingerprint'] or stage['fingerprint'] != snapshot_hash):
            raise ValueError('Meeting stage receipt is missing or does not match.')
    path = 'meeting/' + identifier + '/materials.zip'
    if (path not in names or manifest['files'][path]['role'] != 'current-native-meeting-materials'
            or manifest['files'][path]['meeting_id'] != identifier):
        raise ValueError('Current native meeting materials are missing.')
    previous = {event['previous']['id'] for event in data['history']
                if event['action'] == 'binding.updated' and isinstance(event.get('previous'), dict)
                and event['previous'].get('kind') == 'meeting'} - {identifier}
    for old_id in previous:
        prefix = 'previous-meeting/' + old_id + '/'
        old = json.loads(package.read(prefix + 'record.json').decode('utf-8'))
        if (old['id'] != old_id or old['kind'] != 'meeting'
                or old['data']['meeting_schema'] != 1 or old['data']['meeting_evidence_schema'] != 1
                or not all(any(name.startswith(prefix + 'originals/' + ref + '.') for name in names)
                           for ref in old['data']['originals'])):
            raise ValueError('Previous meeting or its originals are missing.')
    return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
            'workflow_id': row['id'], 'workflow_version': row['version'], 'meeting_id': identifier,
            'warning': 'Outer integrity and recorded references only; verify the nested meeting ZIP separately. '
                       'Not source authenticity, approval authority or proof of actual results.'}



def verify_resolution_ledger(package, manifest, contract, names):
    """Recorded closure and direct evidence only, never legal/source authenticity."""
    marker = contract.get('resolution_ledger')
    path = 'resolutions/ledger.json'
    if marker is None and path not in names and manifest['format'] == 'contract-obligations/1':
        return 0  # Historical packages did not claim the new ledger scope.
    if (not isinstance(marker, dict) or path not in names
            or marker.get('schema') != 'function-legal-resolution-ledger/1'
            or manifest['files'][path].get('role') != 'closed-legal-resolution-ledger'):
        raise ValueError('Missing legal resolution ledger or contract marker.')
    ledger = json.loads(package.read(path).decode('utf-8'))
    rows, contracts, originals = ledger['records'], ledger['contracts'], ledger['originals']
    if (ledger['schema'] != marker['schema'] or ledger['contract_id'] != contract['id']
            or ledger['professional_approval_verified'] is not False
            or ledger['source_authenticity_verified'] is not False
            or not isinstance(rows, list) or len(rows) > 2000
            or not isinstance(contracts, list) or not 1 <= len(contracts) <= 100
            or not isinstance(originals, list) or type(marker['count']) is not int
            or marker['count'] != len(rows)):
        raise ValueError('Legal resolution scope or count does not match.')
    by_id = {row['id']: row for row in rows}
    owners = {row['id']: row for row in contracts}
    if (len(by_id) != len(rows) or len(owners) != len(contracts)
            or len(set(marker['record_ids'])) != len(marker['record_ids'])
            or set(marker['record_ids']) != set(by_id)):
        raise ValueError('Legal resolution identities do not match.')
    current = dict(contract); current.pop('resolution_ledger')
    if contracts[0] != current:
        raise ValueError('Legal resolution contract snapshot does not match.')
    for index, owner in enumerate(contracts):
        data = owner['data']
        if (owner['kind'] != 'contract' or not isinstance(data['source'], str)
                or sha256(data['source'].encode('utf-8')).hexdigest() != data['source_sha256']):
            raise ValueError('Legal resolution source snapshot is invalid.')
        previous = data.get('previous_id')
        if index + 1 < len(contracts):
            prior = contracts[index + 1]
            if (previous != prior['id'] or prior['data'].get('replaced_by') != owner['id']
                    or prior['data'].get('status') != 'superseded'):
                raise ValueError('Legal resolution contract lineage is broken.')
        elif previous:
            raise ValueError('Legal resolution previous contract is missing.')
    referenced = set()
    for row in rows:
        data = row['data']
        owner_id = data.get('contract_id')
        if (row['kind'] != 'legal-resolution' or type(row['version']) is not int or row['version'] < 1
                or data.get('schema') != 'legal-resolution/1' or owner_id not in owners
                or data.get('status') not in {'closed', 'superseded'} or not data.get('history')):
            raise ValueError('Unfinished or invalid legal resolution.')
        review = data.get('external_review') or {}
        if type(review.get('required')) is not bool:
            raise ValueError('Invalid legal professional review requirement.')
        refs = [*data.get('evidence', []), *review.get('evidence', [])]
        if any(ref not in owners[owner_id]['data'].get('originals', []) for ref in refs):
            raise ValueError('Legal resolution refers to a foreign original.')
        referenced.update((owner_id, ref) for ref in refs)
        if data['status'] == 'closed':
            closed = data.get('closed')
            expected_version = contract['version'] - (1 if contract['data'].get('status') == 'archived' else 0)
            if (owner_id != contract['id'] or data.get('contract_version') != expected_version
                    or data.get('contract_source_sha256') != contract['data'].get('source_sha256')):
                raise ValueError('Closed legal resolution belongs to an obsolete contract context.')
            if (not isinstance(closed, dict) or not all(closed.get(key) for key in ('by', 'at', 'note'))
                    or not data.get('evidence') or data['history'][-1].get('action') != 'closed'):
                raise ValueError('Legal resolution has no confirmed closing fact.')
            if review['required'] and (review.get('status') != 'completed'
                    or not review.get('evidence')
                    or not all(review.get(key) for key in ('reviewer', 'reference', 'outcome', 'reviewed_on'))):
                raise ValueError('Required legal professional review is unfinished.')
        else:
            seen, current_row = set(), row
            while current_row['data'].get('status') == 'superseded':
                if current_row['id'] in seen:
                    raise ValueError('Legal resolution replacement cycle.')
                seen.add(current_row['id'])
                replacement = current_row['data'].get('replaced_by') or {}
                newer = by_id.get(replacement.get('resolution_id'))
                previous = newer['data'].get('supersedes') if newer else None
                old_review = current_row['data'].get('external_review') or {}
                new_review = newer['data'].get('external_review') if newer else None
                if (not isinstance(new_review, dict) or type(new_review.get('required')) is not bool
                        or old_review.get('required') is True and new_review['required'] is not True):
                    raise ValueError('Inherited legal professional review cannot be waived by a replacement.')
                if (not newer or newer['data'].get('contract_id') != replacement.get('contract_id')
                        or not isinstance(previous, dict)
                        or previous.get('resolution_id') != current_row['id']
                        or previous.get('contract_id') != current_row['data']['contract_id']
                        or previous.get('resolution_version') != current_row['version'] - 1
                        or previous.get('contract_version') != current_row['data'].get('contract_version')
                        or previous.get('contract_source_sha256') != current_row['data'].get('contract_source_sha256')
                        or current_row['data']['history'][-1].get('action') != 'superseded'
                        or current_row['data']['history'][-1].get('replacement_id') != newer['id']):
                    raise ValueError('Legal resolution replacement references do not match.')
                current_row = newer
            if current_row['data'].get('status') != 'closed':
                raise ValueError('Replacement legal resolution is unfinished.')
    supplied = set()
    for original in originals:
        pair = (original['contract_id'], original['id'])
        original_path = original['path']
        if (pair in supplied or pair not in referenced
                or original_path != 'resolutions/originals/' + pair[0] + '/' + pair[1] + '.bin'
                or original_path not in names):
            raise ValueError('Unexpected or duplicate legal resolution evidence.')
        supplied.add(pair)
        expected = manifest['files'][original_path]
        if (expected.get('role') != 'legal-resolution-original'
                or expected.get('contract_id') != pair[0] or expected.get('original_id') != pair[1]
                or type(original['bytes']) is not int or original['bytes'] != expected['size']
                or original['sha256'] != expected['sha256']):
            raise ValueError('Legal resolution original digest does not match ledger.')
    actual_paths = {name for name in names if name.startswith('resolutions/originals/')}
    if supplied != referenced or actual_paths != {item['path'] for item in originals}:
        raise ValueError('Legal resolution original evidence is incomplete.')
    return len(rows)


def verify(path):
    if Path(path).stat().st_size > MAX_BYTES + 10 * 1024 * 1024:
        raise ValueError('Archive exceeds size limit.')
    try:
        with ZipFile(path) as package:
            entries = package.infolist(); names = [e.filename for e in entries]
            if len(entries) > MAX_FILES or len(set(n.casefold() for n in names)) != len(names):
                raise ValueError('Duplicate entries or too many files.')
            if sum(e.file_size for e in entries) > MAX_BYTES + 2 * 1024 * 1024:
                raise ValueError('Expanded archive exceeds size limit.')
            for entry in entries:
                name = entry.filename
                if (not name or PurePosixPath(name).is_absolute() or any(p in {'', '.', '..'} for p in name.split('/'))
                        or '\\' in name or ':' in name or entry.flag_bits & 1
                        or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                    raise ValueError('Unsafe archive entry.')
            if 'manifest.json' not in names or package.getinfo('manifest.json').file_size > 2 * 1024 * 1024:
                raise ValueError('Missing or oversized manifest.')
            manifest = json.loads(package.read('manifest.json').decode('utf-8'))
            if manifest['format'] == 'function-bank-reconciliation-archive/1':
                from core.bank_reconciliation_verify import verify as verify_bank
                return verify_bank(path)
            if manifest['format'] == 'function-admin-purchase-workflow-archive/1':
                from core.purchase_archive_verify import verify as verify_purchase
                return verify_purchase(path)
            native_time = manifest['format'] == 'people-time-request/1'
            native_expense=manifest['format']=='reimbursement-archive/v2'
            closed_formats = {'function-workflow-archive/1','function-finance-workflow-archive/1','function-finance-subject-archive/1','function-legal-workflow-archive/1','function-legal-workflow-archive/2',
                'function-admin-workflow-archive/1','contract-obligations/1','contract-obligations/2','seal-file/1',
                'admin-document/1','admin-service-request/1'}
            if (not native_time and not native_expense and (manifest['format'] not in closed_formats or manifest['closed_at_export'] is not True)
                    or native_time and (type(manifest['closed_at_export']) is not bool
                                        or manifest['professional_approval_verified'] is not False)):
                raise ValueError('Unsupported or unfinished archive.')
            if set(manifest['files']) != set(names) - {'manifest.json'}:
                raise ValueError('Missing or unexpected archive files.')
            for name, expected in manifest['files'].items():
                if package.getinfo(name).file_size != expected['size']:
                    raise ValueError('File size mismatch: ' + name)
                digest = sha256()
                with package.open(name) as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                if digest.hexdigest() != expected['sha256']:
                    raise ValueError('File digest mismatch: ' + name)
            if native_expense:
                verify_reimbursement_expense_scope(package,manifest,native=True)
                return {'result':'PASS','claim_id':manifest['claim_id'],'files':len(manifest['files']),
                    'warning':'Declared expense identity, owner review and retained proofs only; not source authenticity, invoice/tax acceptance or professional approval.'}
            if manifest['format'] == 'function-finance-subject-archive/1':
                if (manifest.get('domain') != 'finance' or manifest.get('scope') != 'linked-finance-and-direct-source-evidence'
                        or manifest.get('professional_approval_verified') is not False
                        or manifest.get('source_authenticity_verified') is not False):
                    raise ValueError('Unsupported finance correction subject claims.')
                verify_finance_correction_scope(package,manifest)
                return {'result':'PASS','archive_id':manifest['archive_id'],'files':len(manifest['files']),
                    'subject_id':manifest['business']['id'],'professional_approval_verified':False,
                    'warning':'Recorded current invoice correction basis and direct evidence only; not authenticity, tax or authority.'}
            if native_time:
                request_id = manifest['request_id']
                prefix = 'time-request/' + request_id + '/'
                row = json.loads(package.read(prefix + 'record.json').decode('utf-8'))
                data = row['data']
                own_source = [source for source in manifest['sources']
                              if source.get('relationship') == 'native-time-request']
                if (row['id'] != request_id or row['kind'] != 'time_request'
                        or data['status'] not in {'requested', 'approved', 'recorded', 'rejected', 'cancelled'}
                        or manifest['closed_at_export'] != (data['status'] in {'recorded', 'rejected', 'cancelled'})
                        or len(own_source) != 1 or own_source[0]['id'] != request_id
                        or own_source[0]['version'] != row['version']):
                    raise ValueError('Native time request does not match its manifest or recorded state.')
                refs = set(data.get('originals', []))
                if len(refs) != len(data.get('originals', [])) or not all(
                        any(name.startswith(prefix + 'originals/' + ref + '.') for name in names) for ref in refs):
                    raise ValueError('Native time request original is missing or repeated.')
                snapshot = json.loads(package.read(prefix + 'policy-snapshot.json').decode('utf-8'))
                proofs = [proof for link in snapshot['references'] for proof in link['material_refs'].values() if proof]
                proofs.extend(proof for event in data['history'] if event['action'] == 'material.compared'
                              for proof in (event.get('previous'), event.get('current')) if proof)
                for proof in proofs:
                    ref = proof['original']
                    if ref['id'] not in refs:
                        raise ValueError('Material comparison refers to another request original.')
                    path = next(name for name in names if name.startswith(prefix + 'originals/' + ref['id'] + '.'))
                    if any(manifest['files'][path][key] != ref[key] for key in ('size', 'sha256')):
                        raise ValueError('Compared material differs from the retained original.')
                for link in snapshot['references']:
                    ref = link['citation']['source']['original']
                    original = next(item for item in snapshot['originals'] if item['id'] == ref['id'])
                    if (original['kind'] != 'hr_policy_original'
                            or original['data']['owner_id'] != link['policy_id']):
                        raise ValueError('Referenced policy original belongs to another record.')
                    path = next(name for name in names if name.startswith(prefix + 'policy-originals/' + ref['id'] + '.'))
                    if any(manifest['files'][path][key] != ref[key] for key in ('size', 'sha256')):
                        raise ValueError('Historical policy source differs from the retained original.')
                return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
                        'request_id': request_id, 'closed_at_export': manifest['closed_at_export'],
                        'professional_approval_verified': False,
                        'warning': 'Integrity only; not approval authority, policy applicability or proof of actual attendance.'}
            if manifest['format'] == 'admin-service-request/1':
                request_id = manifest['request_id']
                prefix = 'service-request/' + request_id + '/'
                row = json.loads(package.read(prefix + 'record.json').decode('utf-8'))
                data = row['data']
                rounds = data['rounds']
                own_source = [source for source in manifest['sources']
                              if source.get('relationship') == 'accepted-request']
                if (row['id'] != request_id or row['kind'] != 'service_request'
                        or data['service_request_schema'] != 1 or data['status'] != 'accepted'
                        or not rounds or len(own_source) != 1
                        or own_source[0].get('id') != request_id
                        or own_source[0].get('version') != row['version']
                        or not rounds[-1]['review'] or rounds[-1]['review']['decision'] != 'accept'
                        or any(not item['review'] or item['review']['decision'] != 'return'
                               for item in rounds[:-1])):
                    raise ValueError('Service request is not accepted or does not match manifest.')
                refs = set(data['originals'])
                for item in rounds:
                    if not set(item['result']['evidence_ids']) <= refs:
                        raise ValueError('Service result refers to another request original.')
                if not all(any(name.startswith(prefix + 'originals/' + ref + '.') for name in names)
                           for ref in refs):
                    raise ValueError('Service request original is missing.')
                return {'result': 'PASS', 'archive_id': manifest['archive_id'],
                        'files': len(manifest['files']), 'request_id': request_id,
                        'warning': 'Integrity only; not proof that off-system repair or service was performed.'}
            if manifest['format'] == 'admin-document/1':
                document_id = manifest['document_id']
                record = json.loads(package.read('document/' + document_id + '/record.json').decode('utf-8'))
                data = record['data']
                if (record['id'] != document_id or record['kind'] != 'document_archive'
                        or data['document_schema'] != 1 or data['status'] not in {'archived', 'superseded'}
                        or data['borrow'] or not data['archive']['number'] or not data['retention_until']
                        or data['archive']['original_id'] not in data['originals']):
                    raise ValueError('Document archive is unfinished.')
                if not all(any(name.startswith('document/' + document_id + '/originals/' + ref + '.') for name in names)
                           for ref in data['originals']):
                    raise ValueError('Document original or history evidence is missing.')
                return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
                        'document_id': document_id,
                        'warning': 'Integrity only; not a retention ruling or legal approval.'}
            if manifest['format'] == 'seal-file/1':
                seal_id = manifest['seal_id']
                seal = json.loads(package.read('seal/' + seal_id + '/record.json').decode('utf-8'))
                if (seal['id'] != seal_id or seal['kind'] != 'seal' or seal['data']['seal_schema'] != 1
                        or seal['data']['status'] != 'archived' or seal['data']['borrow']
                        or not seal['data']['archive']['number']):
                    raise ValueError('Seal archive is unfinished.')
                data = seal['data']; refs = [data['approval']['document_original_id'],
                    *data['approval']['authorization_evidence'], *data['result']['result_evidence']]
                if not all(any(name.startswith('seal/' + seal_id + '/originals/' + ref + '.') for name in names)
                           for ref in refs):
                    raise ValueError('Seal evidence is missing.')
                if data['contract_binding']:
                    linked = json.loads(package.read('seal/' + seal_id + '/contract/record.json').decode('utf-8'))
                    if linked['id'] != data['contract_binding']['contract_id']:
                        raise ValueError('Linked contract does not match seal record.')
                return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
                        'seal_id': seal_id,
                        'warning': 'Integrity only; not authorization, stamping, or signature verification.'}
            if manifest['format'] in {'contract-obligations/1', 'contract-obligations/2'}:
                row=json.loads(package.read('contract/record.json').decode('utf-8'))
                verify_resolution_ledger(package, manifest, row, names)
                if (row['kind']!='contract' or row['id']!=manifest['contract_id'] or row['version']!=manifest['version']
                        or row['data']['status'] not in {'completed','archived'} or not row['data']['obligations']):
                    raise ValueError('Contract snapshot does not match manifest.')
                for item in row['data']['obligations']:
                    if item['status'] not in {'completed','waived'} or not item['result']['evidence']:
                        raise ValueError('Contract obligation is unfinished.')
                    for ref in item['result']['evidence']:
                        if not any(n.startswith('originals/'+ref+'.') for n in names):
                            raise ValueError('Obligation evidence is missing.')
                seal_id = (row['data'].get('execution') or {}).get('seal_id')
                if seal_id:
                    seal = json.loads(package.read('seal/' + seal_id + '/record.json').decode('utf-8'))
                    if (seal['id'] != seal_id or seal['kind'] != 'seal' or seal['data']['seal_schema'] != 1
                            or seal['data']['status'] not in {'completed', 'archived'}
                            or seal['data']['contract_binding']['contract_id'] != row['id']):
                        raise ValueError('Contract seal does not match.')
                    refs = [seal['data']['approval']['document_original_id'],
                        *seal['data']['approval']['authorization_evidence'],
                        *seal['data']['result']['result_evidence']]
                    if not all(any(name.startswith('seal/' + seal_id + '/originals/' + ref + '.') for name in names)
                               for ref in refs):
                        raise ValueError('Contract seal evidence is missing.')
                return {'result':'PASS','archive_id':manifest['archive_id'],'files':len(manifest['files']),
                        'contract_id':row['id'],'contract_version':row['version'],
                        'warning':'Integrity only; not a signature, legal opinion, or payment verification.'}
            workflow = json.loads(package.read('workflow/record.json').decode('utf-8'))
            payload = workflow['payload']; row = payload['case']
            if manifest['format'] == 'function-workflow-archive/1':
                return verify_generic_workflow(package, manifest, payload, names, workflow)
            encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
            if (sha256(encoded).hexdigest() != workflow['sha256'] or row['id'] != manifest['workflow']['id']
                    or row['version'] != manifest['workflow']['version'] or row['data']['status'] != 'completed'
                    or not row['business_check']['closed_current'] or row['data']['binding']['id'] != manifest['business']['id']):
                raise ValueError('Workflow snapshot does not match manifest.')
            if manifest['format'] == 'function-finance-workflow-archive/1':
                # Required source verification follows the bound subject, never
                # a member an attacker can remove and then rehash away.
                if row['data']['binding']['kind'] in {'reimbursement','obligation'}:
                    verify_finance_correction_scope(package,manifest,payload)
                elif any(n.startswith('receipts/') for n in names):
                    raise ValueError('Unexpected invoice evidence for this finance subject.')
            if manifest['format'] == 'function-admin-workflow-archive/1':
                if (manifest['business'].get('kind') == 'meeting'
                        or row['data']['definition']['code'] == 'B-13-LINKED'):
                    return verify_meeting_workflow(package, manifest, payload, names)
                document_id = manifest['business']['id']
                document = json.loads(package.read('document/' + document_id + '/record.json').decode('utf-8'))
                data = document['data']
                if (row['data']['definition']['code'] != 'B-14-LINKED' or document['id'] != document_id
                        or document['kind'] != 'document_archive' or data['document_schema'] != 1
                        or data['status'] != 'archived' or data['borrow'] or not data['archive']['number']
                        or data['archive']['original_id'] not in data['originals']):
                    raise ValueError('Document and workflow do not match.')
                if not all(any(name.startswith('document/' + document_id + '/originals/' + ref + '.') for name in names)
                           for ref in data['originals']):
                    raise ValueError('Document original or historical evidence is missing.')
                prior_documents = {event['previous']['id'] for event in row['data']['history']
                    if event['action'] == 'binding.updated' and isinstance(event.get('previous'), dict)
                    and event['previous'].get('kind') == 'document_archive'}
                for prior_id in prior_documents - {document_id}:
                    prior = json.loads(package.read('document/' + prior_id + '/record.json').decode('utf-8'))
                    if (prior['id'] != prior_id or prior['kind'] != 'document_archive'
                            or prior['data']['document_schema'] != 1
                            or not all(any(name.startswith('document/' + prior_id + '/originals/' + ref + '.')
                                           for name in names) for ref in prior['data']['originals'])):
                        raise ValueError('Prior document or its originals are missing.')
                seal_id = manifest['business']['seal_id']
                handling = row['data']['materials']['handling']
                if bool(seal_id) != (handling == '需要用印') or row['data']['materials'].get('seal_id') != (seal_id or ''):
                    raise ValueError('Seal selection and workflow branch do not match.')
                prior_seals = {event['previous']['seal_id'] for event in row['data']['history']
                    if event['action'] == 'materials.updated' and isinstance(event.get('previous'), dict)
                    and event['previous'].get('seal_id')}
                for prior_id in prior_seals - ({seal_id} if seal_id else set()):
                    prior = json.loads(package.read('seal/' + prior_id + '/record.json').decode('utf-8'))
                    if (prior['id'] != prior_id or prior['kind'] != 'seal' or prior['data']['seal_schema'] != 1
                            or not all(any(name.startswith('seal/' + prior_id + '/originals/' + ref + '.')
                                           for name in names) for ref in prior['data']['originals'])):
                        raise ValueError('Prior seal or its originals are missing.')
                if seal_id:
                    seal = json.loads(package.read('seal/' + seal_id + '/record.json').decode('utf-8'))
                    sd = seal['data']
                    if (seal['id'] != seal_id or seal['kind'] != 'seal' or sd['seal_schema'] != 1
                            or sd['status'] != 'archived' or sd['borrow'] or not sd['archive']['number']
                            or sd['document_version'] != data['version_label']):
                        raise ValueError('Seal and document do not match.')
                    references = [sd['approval']['document_original_id'],
                        *sd['approval']['authorization_evidence'], *sd['result']['result_evidence']]
                    if not all(any(name.startswith('seal/' + seal_id + '/originals/' + ref + '.') for name in names)
                               for ref in references):
                        raise ValueError('Seal authorization or result evidence is missing.')
                    selected = next(name for name in names if name.startswith('document/' + document_id + '/originals/' + data['archive']['original_id'] + '.'))
                    sealed = next(name for name in names if name.startswith('seal/' + seal_id + '/originals/' + sd['approval']['document_original_id'] + '.'))
                    if manifest['files'][selected]['sha256'] != manifest['files'][sealed]['sha256']:
                        raise ValueError('Approved seal original differs from archived document.')
                return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
                        'workflow_id': row['id'], 'workflow_version': row['version'],
                        'warning': 'Integrity only; not real-world authorization or proof of stamping.'}
            if manifest['format'] in {'function-legal-workflow-archive/1','function-legal-workflow-archive/2'}:
                native=json.loads(package.read('contracts/'+manifest['business']['id']+'/record.json').decode('utf-8'))
                if (native['kind']!='contract' or native['id']!=row['data']['binding']['id'] or native['version']!=manifest['business']['version']
                        or native['data']['status']!='archived' or not native['data']['obligations']):
                    raise ValueError('Contract and workflow do not match.')
                for item in native['data']['obligations']:
                    if item['status'] not in {'completed','waived'} or not item['result']['evidence']:
                        raise ValueError('Contract obligation is unfinished.')
                    for ref in item['result']['evidence']:
                        if not any(n.startswith('contracts/'+native['id']+'/originals/'+ref+'.') for n in names):
                            raise ValueError('Contract evidence is missing.')
                if manifest['format']=='function-legal-workflow-archive/2':
                    verify_legal_workflow_resolutions(package,manifest,payload,names)
            return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
                    'workflow_id': row['id'], 'workflow_version': row['version'],
                    'warning': 'Integrity only; not a signature or proof that the business is still closed.'}
    except (BadZipFile, KeyError, StopIteration, TypeError, AttributeError, ArithmeticError, RecursionError, UnicodeError, json.JSONDecodeError, RuntimeError) as exc:
        raise ValueError('Archive is incomplete or unreadable.') from exc


def legal_workflow_source():
    """Assemble only trusted local B06 checker source, never archive content."""
    own=Path(__file__).read_text(encoding='utf-8')
    shared=Path(__file__).with_name('legal_workflow_resolution.py').read_text(encoding='utf-8')
    begin='# BEGIN TRUSTED LEGAL WORKFLOW IMPORT'
    end='# END TRUSTED LEGAL WORKFLOW IMPORT'
    if own.count(begin)!=2 or own.count(end)!=2:
        raise ValueError('Trusted B06 source assembly boundaries changed.')
    first,last=own.index(begin),own.index(end)+len(end)
    return (own[:first]+shared+own[last:]).encode('utf-8')


def source():
    """Assemble trusted owned standard-library source, never ZIP content."""
    own = Path(__file__).read_text(encoding='utf-8')
    if __package__:
        from . import receipt_correction_verify,reimbursement_expense_verify
        shared=Path(receipt_correction_verify.__file__).read_text(encoding='utf-8')+'\n\n'+Path(reimbursement_expense_verify.__file__).read_text(encoding='utf-8')
    else:
        shared = Path(__file__).with_name('receipt_correction_verify.py').read_text(encoding='utf-8')+'\n\n'+Path(__file__).with_name('reimbursement_expense_verify.py').read_text(encoding='utf-8')
    begin = '# BEGIN TRUSTED FINANCE CORRECTION IMPORT'
    end = '# END TRUSTED FINANCE CORRECTION IMPORT'
    if own.count(begin) != 2 or own.count(end) != 2:
        raise ValueError('Trusted finance source assembly boundaries changed.')
    first,last = own.index(begin),own.index(end)+len(end)
    return (own[:first]+shared+own[last:]).encode('utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Verify a business SOP archive without extracting files.')
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.archive), ensure_ascii=True))
    except (ValueError, OSError) as error:
        print(json.dumps({'result': 'FAIL', 'reason': str(error)}, ensure_ascii=True))
        raise SystemExit(1)
