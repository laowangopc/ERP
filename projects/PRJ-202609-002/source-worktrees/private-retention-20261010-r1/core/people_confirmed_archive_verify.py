"""Trusted standard-library verifier for retained HR facts; never extracts or executes ZIP code."""
import argparse
from collections import Counter
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

# BEGIN TRUSTED EMPLOYEE CONFIRMATION IMPORT
if __package__:
    from .employee_confirmation import (CONFIRMATION_KIND, CONFIRMATION_SCOPE, MAX_CASE_CONFIRMATIONS,
        confirmation_bytes, confirmation_digest, confirmation_id, confirmation_require,
        validate_employee_confirmation_history)
else:
    import importlib.util
    _confirmation_path = Path(__file__).with_name('employee_confirmation.py')
    _confirmation_spec = importlib.util.spec_from_file_location('trusted_employee_confirmation', _confirmation_path)
    _confirmation_module = importlib.util.module_from_spec(_confirmation_spec)
    _confirmation_spec.loader.exec_module(_confirmation_module)
    CONFIRMATION_KIND = _confirmation_module.CONFIRMATION_KIND
    CONFIRMATION_SCOPE = _confirmation_module.CONFIRMATION_SCOPE
    MAX_CASE_CONFIRMATIONS = _confirmation_module.MAX_CASE_CONFIRMATIONS
    confirmation_bytes = _confirmation_module.confirmation_bytes
    confirmation_digest = _confirmation_module.confirmation_digest
    confirmation_id = _confirmation_module.confirmation_id
    confirmation_require = _confirmation_module.confirmation_require
    validate_employee_confirmation_history = _confirmation_module.validate_employee_confirmation_history
# END TRUSTED EMPLOYEE CONFIRMATION IMPORT

FORMAT = 'function-people-confirmed-archive/1'
MAX_BYTES = 256 * 1024 * 1024


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        confirmation_require(key not in result, 'Duplicate JSON property.')
        result[key] = value
    return result


def _loads(raw):
    def nonfinite(value):
        raise ValueError('Nonfinite JSON value.')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object, parse_constant=nonfinite)


def confirmation_original_path(metadata):
    identifier = confirmation_id(metadata['id'])
    ext = PurePosixPath(metadata['filename']).suffix.lower()
    if ext not in {'.txt', '.csv', '.pdf', '.docx', '.png', '.jpg', '.jpeg', '.webp'}:
        ext = '.bin'
    group = 'employee' if metadata['kind'] == 'employee_original' else 'workflow'
    return 'originals/' + group + '/' + identifier + ext


def confirmation_original_index(metadata):
    employee = metadata['kind'] == 'employee_original'
    return {'role': 'employee-original' if employee else 'confirmed-workflow-original',
        'id': metadata['id'], 'kind': metadata['kind'], 'record_version': metadata['record_version'],
        'owner_id': metadata['employee_id'] if employee else metadata['case_id'],
        'filename': metadata['filename'], 'mime': metadata['mime'], 'size': metadata['size'],
        'sha256': metadata['sha256'], **({} if employee else {'material_key': metadata['material_key']})}


def confirmation_sources(case, snapshots, contexts):
    rows = {row['id']: row for row in snapshots}
    return [{'domain': 'people', 'kind': CONFIRMATION_KIND, 'id': item['receipt']['employee_snapshot']['id'],
        'case_id': case['id'], 'employee_id': item['receipt']['id'], 'step': item['step'],
        'relationship': item['location'] + '-step-confirmation', 'version': 1,
        'employee_version': rows[item['receipt']['employee_snapshot']['id']]['data']['after']['version'],
        'sha256': item['receipt']['employee_snapshot']['sha256']} for item in contexts]


def _inspect(package, manifest):
    confirmation_require(manifest['format'] == FORMAT and manifest['domain'] == 'people'
        and manifest['mode'] in {'production', 'synthetic-only'} and manifest['scope'] == CONFIRMATION_SCOPE
        and manifest['historical_only'] is True and manifest['current_employee_validated'] is False
        and manifest['professional_approval_verified'] is False, 'Unsupported historical scope or approval claim.')
    confirmation_id(manifest['archive_id'])
    date.fromisoformat(manifest['checked_on'])
    confirmation_require(datetime.fromisoformat(manifest['created_at']).tzinfo is not None,
                         'Invalid archive creation time.')
    envelope = _loads(package.read('workflow/record.json'))
    payload = envelope['payload']; case = payload['case']; events = payload['events']; summary = payload['summary']
    confirmation_require(envelope['sha256'] == confirmation_digest(payload)
        and payload['format'] == 'function-people-confirmed-case/1'
        and payload['domain'] == 'people' and payload['mode'] == manifest['mode'], 'Retained workflow payload differs.')
    expected_summary = {'case_id': case['id'], 'case_version': case['version'], 'case_status': case['data']['status'],
        'historical_only': True, 'case_completed': case['data']['status'] == 'completed',
        'current_employee_validated': False, 'professional_approval_verified': False, 'scope': CONFIRMATION_SCOPE}
    confirmation_require({key: summary[key] for key in expected_summary} == expected_summary
        and manifest['workflow'] == {'id': case['id'], 'version': case['version'], 'status': case['data']['status']}
        and manifest['case_completed'] is expected_summary['case_completed'],
        'Historical summary must not claim current validity or a different closure state.')
    if case['data']['status'] == 'completed':
        confirmation_require(case['data']['closed_at'] and case['data']['closed_by']
            and case['data']['history'][-1]['action'] == 'close', 'Closed case has no recorded closure.')
    confirmation_require(isinstance(events, list) and [event['version'] for event in events] == list(range(1, case['version'] + 1))
        and all(event['object_id'] == case['id'] and type(event['seq']) is int and event['seq'] > 0 for event in events)
        and [event['seq'] for event in events] == sorted(set(event['seq'] for event in events)),
        'Retained workflow commit coverage differs.')
    for event in events:
        confirmation_require(confirmation_digest(['people', event['object_id'], event['action'], event['version'],
            event['at'], event['previous']]) == event['digest'], 'Retained workflow commit digest differs.')
    snapshots = []
    used = {'README.md', 'Verify-Archive.py', 'workflow/record.json'}
    for path, metadata in manifest['files'].items():
        if metadata['role'] != 'employee-confirmation':
            continue
        confirmation_require(len(snapshots) < MAX_CASE_CONFIRMATIONS, 'Excessive retained confirmations.')
        snapshot = _loads(package.read(path))
        confirmation_require(path == 'confirmations/' + confirmation_id(snapshot['id']) + '/record.json'
            and metadata['id'] == snapshot['id'] and metadata['kind'] == CONFIRMATION_KIND
            and metadata['role'] == 'employee-confirmation', 'Retained confirmation path or role differs.')
        snapshots.append(snapshot); used.add(path)
    contexts = validate_employee_confirmation_history(case, snapshots, events)
    expected_contexts = [{'id': item['receipt']['employee_snapshot']['id'], 'step': item['step'],
                         'location': item['location'], 'index': item['index']} for item in contexts]
    confirmation_require(summary['confirmations'] == expected_contexts
        and Counter(confirmation_bytes(item) for item in manifest['sources']) == Counter(
            confirmation_bytes(item) for item in confirmation_sources(case, snapshots, contexts)),
        'Missing or unrelated retained confirmation relationships.')
    originals = {}
    for snapshot in snapshots:
        for original in [*snapshot['data']['originals'], *snapshot['data']['workflow_originals']]:
            identifier = original['id']
            confirmation_require(identifier not in originals or originals[identifier] == original,
                                 'Repeated original has inconsistent fixed metadata.')
            originals[identifier] = original
            path = confirmation_original_path(original)
            confirmation_require(manifest['files'][path] == confirmation_original_index(original),
                                 'Original belongs to another employee, material or retained version.')
            used.add(path)
    confirmation_require(manifest['files']['workflow/record.json']['role'] == 'confirmed-workflow-record'
        and manifest['files']['README.md']['role'] == 'instructions'
        and manifest['files']['Verify-Archive.py']['role'] == 'verification-tool'
        and set(manifest['files']) == used, 'Unrelated or omitted archive files.')
    return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'workflow_id': case['id'],
        'case_status': case['data']['status'], 'case_completed': expected_summary['case_completed'],
        'confirmations': len(snapshots), 'originals': len(originals), 'files': len(used),
        'historical_only': True, 'current_employee_validated': False, 'professional_approval_verified': False,
        'warning': 'Retained facts and integrity only; not current employee validity, source authenticity, approval authority or off-system HR actions.'}


def _verify(path):
    if isinstance(path, (str, Path)):
        confirmation_require(Path(path).stat().st_size <= MAX_BYTES + 10 * 1024 * 1024, 'Archive exceeds the byte limit.')
    with ZipFile(path) as package:
        entries = package.infolist(); names = [entry.filename for entry in entries]
        confirmation_require(0 < len(entries) <= 5001 and len({name.casefold() for name in names}) == len(names)
            and sum(entry.file_size for entry in entries) <= MAX_BYTES + 2 * 1024 * 1024,
            'Duplicate, excessive or oversized archive entries.')
        for entry in entries:
            name = entry.filename
            confirmation_require(name and not PurePosixPath(name).is_absolute()
                and not any(part in {'', '.', '..'} for part in name.split('/')) and '\\' not in name and ':' not in name
                and not entry.flag_bits & 1 and (entry.external_attr >> 16) & 0o170000 != 0o120000,
                'Unsafe path, encrypted entry or symbolic link.')
        confirmation_require('manifest.json' in names and package.getinfo('manifest.json').file_size <= 2 * 1024 * 1024,
                             'Missing or oversized archive manifest.')
        manifest = _loads(package.read('manifest.json'))
        confirmation_require(set(manifest['files']) == set(names) - {'manifest.json'}, 'Missing or unexpected files.')
        for name, metadata in manifest['files'].items():
            confirmation_require(type(metadata['size']) is int and metadata['size'] == package.getinfo(name).file_size,
                                 'Archive file size differs.')
            digest = sha256()
            with package.open(name) as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            confirmation_require(digest.hexdigest() == metadata['sha256'], 'Archive file digest differs.')
        return _inspect(package, manifest)


def verify(path):
    try:
        return _verify(path)
    except (BadZipFile, KeyError, TypeError, AttributeError, ArithmeticError, UnicodeError, OSError,
            StopIteration, RecursionError, RuntimeError, NotImplementedError) as error:
        raise ValueError('Missing or invalid bounded retained employee evidence.') from error


def source():
    """One trusted standalone script, assembled only from these two owned source files."""
    own = Path(__file__).read_text(encoding='utf-8')
    shared = Path(__file__).with_name('employee_confirmation.py').read_text(encoding='utf-8')
    begin = '# BEGIN TRUSTED EMPLOYEE CONFIRMATION IMPORT'
    end = '# END TRUSTED EMPLOYEE CONFIRMATION IMPORT'
    if own.count(begin) != 2 or own.count(end) != 2:
        raise ValueError('Trusted source assembly boundaries changed.')
    first, last = own.index(begin), own.index(end) + len(end)
    return (own[:first] + shared + own[last:]).encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description='Read-only retained HR material verification; no extraction or network.')
    parser.add_argument('archive')
    try:
        print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=True))
    except ValueError as error:
        print(json.dumps({'result': 'FAIL', 'reason': str(error)}, ensure_ascii=True))
        raise SystemExit(2)


if __name__ == '__main__':
    main()
