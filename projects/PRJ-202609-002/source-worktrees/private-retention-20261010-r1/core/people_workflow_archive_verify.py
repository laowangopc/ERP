"""Standalone HR material archive verifier. Stdlib only; read-only, no extraction."""
import argparse
import base64
from collections import Counter
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from uuid import UUID
from zipfile import ZipFile, BadZipFile

FORMAT = 'function-people-workflow-archive/1'
SCOPE = 'workflow-materials-and-direct-employee-policy-evidence'
MAX_BYTES = 256 * 1024 * 1024


def require(value, message):
    if not value:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def identifier(value):
    require(isinstance(value, str) and str(UUID(value)) == value, 'Invalid identifier.')
    return value


def applicability(data, definition):
    condition = definition.get('when')
    if not condition:
        return 'active'
    terms = condition['conditions'] if 'conditions' in condition else [condition]
    require(isinstance(terms, list) and 1 <= len(terms) <= 5, 'Invalid bounded condition.')
    fields = {field['key']: field for field in data['definition']['materials']}
    states = []
    for term in terms:
        selected = data['materials'].get(term['material'])
        if not selected:
            states.append('undecided')
            continue
        if 'equals' in term:
            states.append('active' if selected == term['equals'] else 'inactive')
            continue
        kind = fields[term['material']]['kind']
        require(kind in {'money', 'date'}, 'Unsupported condition material.')
        left, right = ((Decimal(selected), Decimal(term['value'])) if kind == 'money'
                       else (date.fromisoformat(selected), date.fromisoformat(term['value'])))
        if kind == 'money':
            require(left.is_finite() and right.is_finite(), 'Nonfinite condition amount.')
        matches = {'eq': left == right, 'ne': left != right, 'gt': left > right,
                   'gte': left >= right, 'lt': left < right, 'lte': left <= right}
        states.append('active' if matches[term['compare']] else 'inactive')
    if condition.get('operator') == 'any':
        return 'active' if 'active' in states else 'undecided' if 'undecided' in states else 'inactive'
    return 'inactive' if 'inactive' in states else 'undecided' if 'undecided' in states else 'active'


def inspect(package, manifest):
    require(manifest['format'] == FORMAT and manifest['scope'] == SCOPE and manifest['domain'] == 'people'
            and manifest['mode'] in {'synthetic-only', 'production'}
            and manifest['closed_at_export'] is True and manifest['professional_approval_verified'] is False,
            'Unsupported scope, mode or approval claim.')
    checked_on = date.fromisoformat(manifest['checked_on'])
    used = {'README.md', 'Verify-Archive.py', 'workflow/record.json'}
    originals = {}
    for path, meta in manifest['files'].items():
        if meta['role'] in {'workflow-original', 'source-original'}:
            identifier(meta['id']); identifier(meta['owner_id'])
            require(meta['id'] not in originals, 'Repeated original identifier.')
            originals[meta['id']] = (path, meta)
    original_ids = set()

    def proof(ref, owner, kind):
        require(ref['id'] in originals, 'Missing retained original.')
        path, meta = originals[ref['id']]
        require(meta['owner_id'] == owner and meta['kind'] == kind
                and all(meta[key] == ref[key] for key in ('id', 'filename', 'size', 'sha256', 'mime')),
                'Retained original differs from pinned evidence or owner.')
        used.add(path); original_ids.add(ref['id'])
        return path

    envelope = json.loads(package.read('workflow/record.json'))
    payload = envelope['payload']
    require(sha256(canonical(payload)).hexdigest() == envelope['sha256']
            and payload['format'] == 'function-workflow-case/1'
            and payload['domain'] == 'people' and payload['mode'] == manifest['mode'], 'Workflow payload differs.')
    row = payload['case']; data = row['data']; workflow = manifest['workflow']
    identifier(row['id'])
    require(row['kind'] == 'workflow_case' and workflow == {
        'id': row['id'], 'version': row['version'], 'status': 'completed'}
        and data['status'] == 'completed' and data['closed_at'] and data['closed_by'], 'Workflow is not closed.')
    definitions = {step['key']: step for step in data['definition']['steps']}
    require(0 < len(definitions) == len(data['definition']['steps']) <= 60
            and set(data['steps']) == set(definitions), 'Invalid step definition or state coverage.')
    current_applicability = {key: applicability(data, step) for key, step in definitions.items()}
    require(row['applicability'] == current_applicability and 'undecided' not in current_applicability.values(),
            'Step applicability has changed or is unresolved.')
    fields = {field['key']: field for field in data['definition']['materials']}
    require(not row['missing_materials'] and all(not field['required'] or data['materials'].get(key)
            for key, field in fields.items()), 'Required material is missing.')
    native_receipts = []
    native_states = {'people.documents': 'onboarding', 'people.arrangements': 'onboarding',
                     'people.accounts': 'onboarding', 'people.activate': 'active',
                     'people.depart': 'offboarding', 'people.handover': 'offboarding',
                     'people.close_accounts': 'offboarding', 'people.archive_files': 'offboarding',
                     'people.finish': 'departed'}
    for key, definition in definitions.items():
        step = data['steps'][key]
        require(step['status'] in {'pending', 'done', 'skipped'}, 'Invalid step status.')
        if current_applicability[key] == 'active':
            require(step['status'] in {'done', 'skipped'} and step['result']
                    and step['result']['actor'] and step['result']['at'], 'Applicable step has no confirmed result.')
            if step['status'] == 'skipped':
                require(definition['optional'] and not step['result'].get('business'), 'Required step was skipped or has a native result.')
            else:
                require(step['evidence'] and all(data['materials'].get(name) for name in definition['materials']),
                        'Completed step lacks its materials or evidence.')
                expected_action = definition.get('action', 'record')
                receipt = step['result'].get('business')
                if expected_action == 'record':
                    require(receipt is None, 'A recording step claims a native action.')
                else:
                    binding = data.get('binding')
                    require(expected_action in {*native_states, 'people.labor_review'}
                            and binding and binding['domain'] == 'people' and isinstance(receipt, dict)
                            and receipt['domain'] == 'people' and receipt['id'] == binding['id']
                            and receipt['action'] == expected_action and type(receipt['version']) is int
                            and 0 < receipt['version'] <= binding['version']
                            and receipt['actor'] == step['result']['actor'] and receipt['at'],
                            'Native result belongs to another employee, action, version or actor.')
                    if expected_action == 'people.labor_review':
                        require(receipt.get('observational') is True
                                and receipt['status'] in {'onboarding', 'offboarding'}
                                and receipt['fingerprint'] == receipt['assessment']['fingerprint'],
                                'Labor review is not an observational, internally consistent result.')
                    else:
                        require(not receipt.get('observational') and receipt['status'] == native_states[expected_action],
                                'Native action status or observation claim differs.')
                        native_receipts.append((key, receipt, step['result']))
    attachments = {item['id']: item for item in payload['attachments']}
    require(len(attachments) == len(payload['attachments']) <= 160, 'Repeated or excessive workflow originals.')
    for ref, attachment in attachments.items():
        content = attachment['data']; raw = base64.b64decode(content['content_base64'], validate=True)
        require(attachment['kind'] == 'workflow_attachment' and content['case_id'] == row['id']
                and content['material_key'] in fields and len(raw) == content['size']
                and sha256(raw).hexdigest() == content['sha256'], 'Invalid workflow original bytes or owner.')
        path = proof({'id': ref, **content}, row['id'], 'workflow_attachment')
        require(package.read(path) == raw, 'Retained workflow original differs from its payload.')
    for key, field in fields.items():
        ref = data['materials'].get(key)
        if field['kind'] == 'file' and ref:
            require(ref in attachments and attachments[ref]['data']['material_key'] == key, 'Current material borrows another file.')
    for event in data['history']:
        if event['action'] == 'attachment.uploaded':
            require(event['attachment_id'] in attachments and (not event.get('previous_id')
                    or event['previous_id'] in attachments), 'Historical workflow original is missing.')

    policy = payload.get('policy_snapshot')
    references = [*data.get('policy_links', []), *(link for event in data['history']
                  if event['action'] == 'policies.updated' for link in event.get('previous', []))]
    require(bool(policy) == bool(references), 'Policy snapshot coverage differs.')
    if policy:
        require(policy['links'] == data.get('policy_links', []) and policy['references'] == references,
                'Current or historical policy references differ.')
        policies = {item['id']: item for item in policy['policies']}
        policy_originals = {item['id']: item for item in policy['originals']}
        require(set(policies) == {link['policy_id'] for link in references}
                and set(policy_originals) == {link['citation']['source']['original']['id'] for link in references},
                'Missing or unrelated policy source.')
        check = row['policy_check']
        require(not check['problems'] and not check['stale_steps']
                and all(item['status'] == 'provided' for item in check['requirements']), 'Policy or material needs recheck.')
        current_requirements = []
        for link in references:
            citation = link['citation']; ref = citation['source']['original']; original = policy_originals[ref['id']]
            require(link['step'] in definitions and policies[link['policy_id']]['kind'] == 'hr_policy'
                    and original['kind'] == 'hr_policy_original' and original['data']['owner_id'] == link['policy_id'],
                    'Policy citation belongs to another source.')
            raw = base64.b64decode(original['data']['content_base64'], validate=True)
            path = proof(ref, link['policy_id'], 'hr_policy_original')
            proof({'id': original['id'], **original['data']}, link['policy_id'], 'hr_policy_original')
            require(package.read(path) == raw, 'Policy original payload differs from retained bytes.')
            clause = policies[link['policy_id']]['data']['clauses'][link['clause'] - 1]
            require(citation['policy_id'] == link['policy_id'] and citation['policy_version'] == link['policy_version']
                    and citation['clause'] == link['clause'] and citation['heading'] == clause['heading']
                    and citation['text'] == clause['text'] and citation['materials'] == clause['materials']
                    and citation['text_sha256'] == sha256(clause['text'].encode()).hexdigest(), 'Citation differs from the retained clause.')
            require(set(link['material_map']) == set(citation['materials'])
                    and len(set(link['material_map'].values())) == len(link['material_map'])
                    and set(link['material_map'].values()) <= set(definitions[link['step']]['materials']), 'Policy mapping lacks material coverage.')
        for link in data.get('policy_links', []):
            if current_applicability[link['step']] != 'active':
                continue
            saved_policy = policies[link['policy_id']]
            policy_data = saved_policy['data']
            require(saved_policy['version'] == link['policy_version'] and policy_data['status'] == 'active'
                    and date.fromisoformat(policy_data['effective_on']) <= checked_on
                    and (not policy_data['expires_on'] or date.fromisoformat(policy_data['expires_on']) >= checked_on),
                    'Current policy is not valid at export.')
            for label, key in link['material_map'].items():
                require(data['materials'].get(key), 'Policy-required material is absent.')
                current_requirements.append({'step': link['step'], 'key': key, 'label': fields[key]['label'],
                    'policy_material': label, 'status': 'provided', 'error': None, 'citation': link['citation']})
        require(check['requirements'] == current_requirements, 'Cached material coverage differs from actual mappings.')
        require(len(check['sources']) == len(data.get('policy_links', [])), 'Cached policy sources differ.')
        fingerprints = []
        for link, source in zip(data.get('policy_links', []), check['sources']):
            applicable = current_applicability[link['step']] == 'active'
            require(source['step'] == link['step'] and source['citation'] == link['citation']
                    and source['applicable'] == applicable, 'Cached policy applicability differs.')
            if applicable:
                saved_policy = policies[link['policy_id']]
                require(not source['problems'] and source['current'] == {
                    'version': saved_policy['version'], 'status': saved_policy['data']['status'],
                    'current': True, 'source_ready': True}, 'Cached current policy differs.')
            fingerprints.append([link['policy_id'], link['clause'], link['step'], applicable,
                                 source['current'], source['problems']])
        require(check['fingerprint'] == sha256(canonical(fingerprints)).hexdigest(), 'Policy review fingerprint differs.')
        for key, step in data['steps'].items():
            if current_applicability[key] == 'active':
                require(step['result']['policy_fingerprint'] == check['fingerprint'], 'Completed step uses an earlier policy review.')
    references = ([('current-binding', data['binding'])] if data.get('binding') else [])
    references += [('previous-binding', event['previous']) for event in data['history']
                   if event['action'] == 'binding.updated' and event.get('previous')]
    expected_sources = []
    for relationship, binding in references:
        person_id = identifier(binding['id']); path = 'people/' + person_id + '/record.json'
        person = json.loads(package.read(path)); used.add(path)
        require(binding['domain'] == 'people' and person['id'] == person_id and person['kind'] == 'employee'
                and type(binding['version']) is int and 0 < binding['version'] <= person['version'], 'Invalid employee reference.')
        if relationship == 'current-binding':
            require(person['version'] == binding['version'], 'Current employee changed after closure.')
            for key, receipt, result in native_receipts:
                matches = [event for event in person['data'].get('workflow_history', [])
                           if event['case_id'] == row['id'] and event['step'] == key
                           and event['action'] == receipt['action'] and event['actor'] == receipt['actor']
                           and event['at'] == receipt['at'] and event['note'] == result['note']]
                require(len(matches) == 1, 'Native result has no matching employee workflow history.')
        expected_sources.append({'domain': 'people', 'kind': 'employee', 'id': person_id,
            'version': person['version'], 'bound_version': binding['version'], 'relationship': relationship})
        for ref in person['data'].get('originals', []):
            require(ref in originals, 'Missing employee original.')
            path, meta = originals[ref]
            proof(meta, person_id, 'employee_original')
    require(Counter(canonical(source) for source in manifest['sources']) == Counter(canonical(source) for source in expected_sources),
            'Unexpected source relationships.')
    require(original_ids == set(originals) and used == set(manifest['files']), 'Unrelated or omitted archive evidence.')
    return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'workflow_id': row['id'],
            'files': len(manifest['files']), 'professional_approval_verified': False,
            'warning': 'Integrity only; not source authenticity, approval authority or proof of off-system HR actions.'}


def verify(path):
    if isinstance(path, (str, Path)):
        require(Path(path).stat().st_size <= MAX_BYTES + 10 * 1024 * 1024, 'Archive is too large.')
    try:
        with ZipFile(path) as package:
            entries = package.infolist(); names = [entry.filename for entry in entries]
            require(0 < len(entries) <= 5001 and len({name.casefold() for name in names}) == len(names), 'Duplicate or excessive entries.')
            require(sum(entry.file_size for entry in entries) <= MAX_BYTES + 2 * 1024 * 1024, 'Expanded archive is too large.')
            for entry in entries:
                name = entry.filename
                require(name and not PurePosixPath(name).is_absolute() and not any(part in {'', '.', '..'} for part in name.split('/'))
                        and '\\' not in name and ':' not in name and not entry.flag_bits & 1
                        and (entry.external_attr >> 16) & 0o170000 != 0o120000, 'Unsafe path, encryption or link.')
            require('manifest.json' in names and package.getinfo('manifest.json').file_size <= 2 * 1024 * 1024, 'Missing or oversized manifest.')
            manifest = json.loads(package.read('manifest.json'))
            require(set(manifest['files']) == set(names) - {'manifest.json'}, 'Missing or unexpected files.')
            for name, meta in manifest['files'].items():
                require(type(meta['size']) is int and meta['size'] == package.getinfo(name).file_size, 'Size differs.')
                digest = sha256()
                with package.open(name) as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                require(digest.hexdigest() == meta['sha256'], 'File digest differs.')
            return inspect(package, manifest)
    except (BadZipFile, KeyError, TypeError, UnicodeError, RuntimeError, ArithmeticError, AttributeError, RecursionError) as error:
        raise ValueError('Archive is incomplete or unreadable.') from error


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Read-only HR material package verification; no extraction or network.')
    parser.add_argument('archive', type=Path)
    try:
        print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=True))
    except (ValueError, OSError) as error:
        print(json.dumps({'result': 'FAIL', 'reason': str(error)}, ensure_ascii=True))
        raise SystemExit(1)
