"""Trusted-source stdlib document SOP checker; never execute ZIP members."""
import argparse
from datetime import date
from decimal import Decimal
from hashlib import sha256
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile, BadZipFile, ZIP_STORED, ZIP_DEFLATED

if __name__ == '__main__':
    # The isolated read-only CLI must not write a cache beside its trusted companion.
    sys.dont_write_bytecode = True

try:
    from . import legal_document_archive_verify as documents
except ImportError:
    # Only a fixed companion next to this trusted source, never a ZIP/CWD path.
    companion = Path(__file__).with_name('Verify-Contract-Documents.py'
        if Path(__file__).name == 'Verify-Contract-Workflow.py' else 'legal_document_archive_verify.py')
    spec = importlib.util.spec_from_file_location('trusted_contract_documents', companion)
    documents = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(documents)

FORMAT = 'function-legal-document-workflow-archive/1'
ACTIONS = ('legal.document_review', 'legal.document_final', 'legal.document_sign',
           'legal.document_match', 'legal.document_materials')
HISTORY_AUDIT_ACTIONS = {
    'binding.updated': 'case.binding',
    'materials.updated': 'case.materials',
    'attachment.uploaded': 'case.attachment',
    'deadline.changed': 'case.deadline',
}
require, parse, digest = documents.require, documents.parse, documents.digest


def read_zip(raw):
    require(isinstance(raw, bytes) and len(raw) <= documents.MAX_BYTES, 'Archive exceeds limit.')
    with ZipFile(BytesIO(raw)) as packet:
        entries = packet.infolist()
        require(0 < len(entries) <= documents.MAX_FILES and len({item.filename for item in entries}) == len(entries)
                and sum(item.file_size for item in entries) <= documents.MAX_BYTES, 'Duplicate or oversized archive members.')
        result = {}
        for item in entries:
            documents.safe_name(item.filename)
            require(not item.is_dir() and not item.flag_bits & 1 and item.compress_type in {ZIP_STORED, ZIP_DEFLATED}
                    and (item.external_attr >> 16) & 0o170000 != 0o120000, 'Linked or encrypted member.')
            result[item.filename] = packet.read(item)
    manifest = parse(result['manifest.json'])
    require(set(result) == {'manifest.json', *manifest['files']}, 'Unlisted archive member.')
    for name, metadata in manifest['files'].items():
        require(type(metadata['size']) is int and len(result[name]) == metadata['size']
                and sha256(result[name]).hexdigest() == metadata['sha256'], 'Archive member bytes differ.')
    return result, manifest


def audit(events, rows):
    versions, last_seq, last = {}, 0, None
    for event in events:
        require(set(event) == {'seq', 'object_id', 'action', 'version', 'at', 'previous', 'digest'}
            and event['object_id'] in rows and type(event['seq']) is int and event['seq'] > last_seq
            and type(event['version']) is int and event['version'] == versions.get(event['object_id'], 0) + 1,
            'Incomplete or unordered workflow audit.')
        documents.instant(event['at'])
        require(re.fullmatch('[0-9a-f]{64}', event['previous'])
            and event['digest'] == digest(['legal', event['object_id'], event['action'], event['version'], event['at'], event['previous']]), 'Workflow audit hash differs.')
        if last and event['seq'] == last_seq + 1:
            require(event['previous'] == last['digest'], 'Adjacent workflow audit differs.')
        if event['version'] == 1:
            require(event['action'] == 'created', 'Workflow creation audit missing.')
        versions[event['object_id']] = event['version']
        last_seq, last = event['seq'], event
    require(versions == {identifier: row['version'] for identifier, row in rows.items()}, 'Workflow final audit versions differ.')


def applicable(step, data, fields):
    def condition(value):
        if 'conditions' in value:
            require(value['operator'] in {'all', 'any'}, 'Invalid branch operator.')
            values = [condition(item) for item in value['conditions']]
            return all(values) if value['operator'] == 'all' else any(values)
        field = fields[value['material']]
        actual = data['materials'].get(value['material'])
        require(field['required'] and actual, 'Branch input missing.')
        if 'equals' in value:
            require(field['kind'] == 'choice' and value['equals'] in field['choices'] and actual in field['choices'], 'Invalid choice branch.')
            return actual == value['equals']
        require(field['kind'] in {'date', 'money'}, 'Invalid comparison branch.')
        cast = date.fromisoformat if field['kind'] == 'date' else Decimal
        a, b = cast(actual), cast(value['value'])
        op = value['compare']
        require(op in {'eq', 'ne', 'gt', 'gte', 'lt', 'lte'}, 'Invalid comparison operator.')
        return {'eq': a == b, 'ne': a != b, 'gt': a > b, 'gte': a >= b, 'lt': a < b, 'lte': a <= b}[op]
    return True if step.get('when') is None else condition(step['when'])


def definition(data):
    value = data['definition']
    steps = value['steps']
    require(isinstance(steps, list) and 5 <= len(steps) <= 40 and isinstance(value['materials'], list), 'Invalid workflow definition.')
    graph = {s['key']: s['depends_on'] for s in steps}
    fields = {item['key']: item for item in value['materials']}
    require(len(graph) == len(steps) and len(fields) == len(value['materials']) and len(fields) <= 40
            and set(data['steps']) == set(graph), 'Duplicate or missing workflow steps/materials.')
    controls = [s for s in steps if s.get('action', 'record') != 'record']
    require(sorted(s['action'] for s in controls) == sorted(ACTIONS)
        and all(s.get('optional') is False and s.get('when') is None and s.get('action_input') is None for s in controls), 'Document checkpoint omitted, duplicated, skipped or mixed with fulfillment.')
    def ancestors(key, active):
        require(key not in active, 'Cyclic workflow dependency.')
        dependencies = graph[key]
        require(isinstance(dependencies, list) and len(set(dependencies)) == len(dependencies)
                and set(dependencies) <= set(graph), 'Invalid workflow dependency.')
        result = set(dependencies)
        for parent in dependencies:
            result.update(ancestors(parent, active | {key}))
        return result
    for key in graph:
        ancestors(key, set())
    by_action = {s['action']: s['key'] for s in controls}
    for previous, current in zip(ACTIONS, ACTIONS[1:]):
        require(by_action[previous] in ancestors(by_action[current], set()), 'Document checkpoint order differs.')
    for field in fields.values():
        require(field['kind'] in {'text', 'date', 'money', 'file', 'choice'} and type(field['required']) is bool, 'Invalid material definition.')
        if field['required']:
            require(data['materials'].get(field['key']), 'Required workflow material missing.')
    require(set(data['materials']) <= set(fields), 'Foreign workflow material.')
    for step in steps:
        require(set(step['materials']) <= set(fields), 'Unknown step material.')
        if not applicable(step, data, fields):
            continue
        saved = data['steps'][step['key']]
        require(saved['status'] == 'done' or saved['status'] == 'skipped' and step['optional'], 'Incomplete required workflow step.')
        if saved['status'] == 'done':
            result = saved['result']
            require(result['method'] == 'human-confirmed' and saved['evidence'], 'Human step evidence missing.')
            documents.text(result['actor']); documents.text(result['note'], 2, 1000); documents.instant(result['at'])
            for evidence in saved['evidence']:
                require(evidence['kind'] == 'manual', 'Unsupported evidence type.')
                documents.text(evidence['description'], 2, 2000)
            require(all(data['materials'].get(key) for key in step['materials']), 'Step material missing.')
    return by_action, fields


def commands_for(files, row, events):
    values = parse(files['workflow/commands.json'])
    require(isinstance(values, list), 'Workflow command proof missing.')
    by_version, keys = {}, set()
    for item in values:
        require(set(item) == {'key', 'fingerprint', 'result'} and item['key'] not in keys
            and isinstance(item['key'], str) and 8 <= len(item['key']) <= 128
            and re.fullmatch('[0-9a-f]{64}', item['fingerprint']), 'Invalid workflow command proof.')
        keys.add(item['key']); saved = item['result']; version = saved['version']
        require(saved['id'] == row['id'] and saved['kind'] == 'workflow_case' and type(version) is int
                and 1 <= version <= row['version'], 'Foreign workflow command result.')
        require(version not in by_version or by_version[version]['result'] == saved, 'Conflicting workflow version snapshots.')
        by_version[version] = item
    require(set(by_version) == set(range(1, row['version'] + 1)), 'Incomplete workflow version cache.')
    require(by_version[row['version']]['result']['data'] == row['data'], 'Current workflow differs from committed command result.')
    for version in range(2, row['version'] + 1):
        current, previous = by_version[version]['result'], by_version[version-1]['result']
        require(current['data']['history'][:-1] == previous['data']['history'], 'Workflow history is not append-only.')
        event = current['data']['history'][-1]
        expected_action = HISTORY_AUDIT_ACTIONS.get(event['action'], 'case.' + event['action'])
        require(next(e['action'] for e in events if e['version'] == version) == expected_action, 'Workflow action history and audit differ.')
    return by_version


def verify_bytes(raw):
    try:
        return _verify(raw)
    except (KeyError, TypeError, AttributeError, IndexError, UnicodeError, BadZipFile, OSError, RuntimeError, RecursionError, StopIteration) as error:
        raise ValueError('Malformed or incomplete document workflow materials.') from error


def _verify(raw):
    files, manifest = read_zip(raw)
    require(manifest['format'] == FORMAT and manifest['domain'] == 'legal'
        and manifest['mode'] in {'production', 'synthetic-only'} and manifest['closed_at_export'] is True
        and manifest['document_current_at_export'] is True
        and all(manifest[key] is False for key in ('fulfillment_closed_verified', 'professional_approval_verified', 'source_authenticity_verified')), 'Unsupported workflow type or assurance claim.')
    envelope = parse(files['workflow/record.json'])
    payload = envelope['payload']
    require(envelope['sha256'] == digest(payload) and payload['format'] == 'function-workflow-case/1'
            and payload['domain'] == 'legal' and payload['mode'] == manifest['mode'], 'Workflow envelope differs.')
    row, data = payload['case'], payload['case']['data']
    identifier = documents.identity(row['id'])
    require(row['kind'] == 'workflow_case' and type(row['version']) is int and row['version'] >= 1
        and data['status'] == 'completed' and manifest['workflow'] == {'id': identifier, 'version': row['version'], 'status': 'completed'}, 'Workflow is not completed.')
    documents.text(data['closed_by']); documents.instant(data['closed_at'])
    binding = data['binding']
    current_id = documents.identity(binding['id'])
    require(binding['kind'] == 'contract_document' and binding['domain'] == 'legal', 'Wrong native document binding.')
    selected = {current_id}
    for event in data['history']:
        if event['action'] == 'binding.updated' and event.get('previous'):
            previous = event['previous']
            require(previous['domain'] == 'legal' and previous['kind'] == 'contract_document', 'Foreign historical binding.')
            selected.add(documents.identity(previous['id']))
    require(1 <= len(selected) <= 500, 'Invalid document binding scope.')
    sources = manifest['sources']
    require(isinstance(sources, list) and len(sources) == len(selected) and {item['id'] for item in sources} == selected, 'Missing, duplicate or unrelated document materials.')
    expected = {'manifest.json', 'workflow/record.json', 'workflow/commands.json', 'README.md',
                'Verify-Contract-Workflow.py', 'Verify-Contract-Documents.py'}
    inner_rows, inner_manifests = {}, {}
    for selected_id in sorted(selected):
        name = 'documents/' + selected_id + '/materials.zip'
        documents.verify_bytes(files[name], historical=selected_id != current_id)
        inner_files, inner_manifest = read_zip(files[name])
        require(inner_manifest['mode'] == manifest['mode'] and inner_manifest['contract']['id'] == selected_id, 'Nested document belongs to another binding/mode.')
        source = next(item for item in sources if item['id'] == selected_id)
        require(source == {'domain': 'legal', 'kind': 'contract_document', 'id': selected_id,
                          'version': inner_manifest['contract']['version'],
                          'relationship': 'current-binding' if selected_id == current_id else 'previous-binding'}, 'Historical/current document relationship differs.')
        inner_rows[selected_id] = parse(inner_files['contracts/' + selected_id + '/record.json'])
        inner_manifests[selected_id] = inner_manifest
        expected.add(name)
    current, inner_manifest = inner_rows[current_id], inner_manifests[current_id]
    require(manifest['business'] == {'id': current_id, 'kind': 'contract_document', 'version': current['version'],
            'workflow_binding': binding, 'fingerprint': row['business_check']['fingerprint']}
            and binding['version'] == current['version'], 'Current workflow/document version differs.')
    snapshot = payload['business_snapshot']
    require(snapshot['kind'] == 'contract_document' and snapshot['snapshot']['contract'] == current, 'Native document export differs.')
    audit(payload['events'], {identifier: row})
    commands = commands_for(files, row, payload['events'])
    by_action, fields = definition(data)
    final, signed = current['data']['document_versions']['finalization'], current['data']['document_versions']['signed']
    risk = documents.risk_review_facts(current['data']['source'], current['data']['source_sha256'],
        current['data'].get('risk_review'), present='risk_review' in current['data'])
    require(final['facts'].get('risk_review') == risk, 'Document SOP risk-review basis is stale or missing.')
    stages = [final['facts'], final, {'finalization_id': final['id'], 'execution': current['data']['execution']}, signed,
              {key: inner_manifest[key] for key in ('format', 'contract', 'files', 'sources')}]
    confirmed_versions = []
    for action, native in zip(ACTIONS, stages):
        key = by_action[action]
        step = data['steps'][key]; result, receipt = step['result'], step['result']['business']
        require(step['status'] == 'done' and receipt['domain'] == 'legal' and receipt['id'] == current_id
            and receipt['action'] == action and receipt['observational'] is True and receipt['actor'] == result['actor']
            and type(receipt['version']) is int and 1 <= receipt['version'] <= current['version']
            and receipt['snapshot'] == native and receipt['fingerprint'] == digest(native), 'Document step is not tied to current native fact.')
        documents.instant(receipt['at'])
        matches = []
        for version, item in commands.items():
            cached = item['result']['data']
            history = cached['history'][-1] if cached['history'] else {}
            if history.get('action') != 'complete_step' or history.get('step') != key or cached['steps'][key]['result'] != result:
                continue
            body = {'version': version-1, 'key': item['key'], 'action': 'complete_step', 'step': key,
                    'note': result['note'], 'evidence': step['evidence'], 'confirmed': True,
                    'source_fingerprint': receipt['source_fingerprint']}
            if result.get('policy_fingerprint'):
                body['policy_fingerprint'] = result['policy_fingerprint']
            require(history['actor'] == result['actor'] and history['note'] == result['note']
                and item['fingerprint'] == digest([identifier, version-1, 'case.complete_step', [body, result['actor']]]), 'Step human confirmation has no matching command proof.')
            matches.append(version)
        require(len(matches) == 1, 'Current step has no unique committed confirmation.')
        confirmed_versions.append(matches[0])
        projected = row['business_check']['stages'][key]
        require(projected['snapshot'] == native and projected['fingerprint'] == digest(native) and not projected['problems'], 'Current step projection differs.')
    require(confirmed_versions == sorted(confirmed_versions) and len(set(confirmed_versions)) == 5
        and row['business_check']['closed_current'] is True and not row['business_check']['stale_steps']
        and not row['business_check']['problems'], 'Document checks out of order or stale.')
    require(snapshot['snapshot']['document']['finalization']['record'] == final
        and snapshot['snapshot']['document']['signed']['record'] == signed
        and snapshot['snapshot']['document']['package_available'] is True, 'Current document snapshot differs.')
    attachments = payload['attachments']
    attachment_rows = {}
    require(isinstance(attachments, list), 'Invalid workflow originals.')
    for attachment in attachments:
        ref, metadata = documents.identity(attachment['id']), attachment['data']
        require(ref not in attachment_rows and attachment['kind'] == 'workflow_attachment' and attachment['version'] == 1
            and metadata['case_id'] == identifier and metadata['material_key'] in fields
            and fields[metadata['material_key']]['kind'] == 'file', 'Foreign workflow original.')
        name = 'workflow/originals/' + ref + documents.file_suffix(metadata['filename'])
        require(type(metadata['size']) is int and len(files[name]) == metadata['size']
                and sha256(files[name]).hexdigest() == metadata['sha256'], 'Workflow original bytes differ.')
        attachment_rows[ref] = attachment
        expected.add(name)
    for field in fields.values():
        if field['kind'] == 'file' and data['materials'].get(field['key']):
            attachment = attachment_rows[data['materials'][field['key']]]
            require(attachment['data']['material_key'] == field['key'], 'Workflow material reference differs.')
    audit(payload['attachment_events'], attachment_rows)
    for collection, kind, events in (('reminders', 'workflow_reminder', 'reminder_events'),
                                     ('feedback', 'workflow_feedback', 'feedback_events'),
                                     ('incidents', 'workflow_incident', 'incident_events')):
        rows = payload[collection]
        require(isinstance(rows, list) and len({value['id'] for value in rows}) == len(rows)
            and all(value['kind'] == kind and value['data']['case_id'] == identifier for value in rows), 'Foreign workflow supporting record.')
        audit(payload[events], {value['id']: value for value in rows})
    require(set(files) == expected, 'Unexpected member outside this document workflow.')
    return {'workflow_id': identifier, 'contract_id': current_id, 'document_checkpoints': 5,
            'historical_bindings': len(selected)-1, 'fulfillment_closed_verified': False,
            'professional_approval_verified': False, 'source_authenticity_verified': False}


def main():
    parser = argparse.ArgumentParser(description='Read-only document SOP materials check, not signature authentication.')
    parser.add_argument('archive')
    arguments = parser.parse_args()
    try:
        path = Path(arguments.archive)
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= documents.MAX_BYTES, 'Invalid archive input.')
        result = verify_bytes(path.read_bytes())
    except (ValueError, OSError) as error:
        print('FAIL: ' + str(error))
        return 2
    print('PASS: ' + json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
