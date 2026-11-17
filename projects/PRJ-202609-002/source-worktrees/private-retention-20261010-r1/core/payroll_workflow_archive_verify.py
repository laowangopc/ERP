"""Read-only H10 outer archive and native payroll material verification.

The trusted standalone build integrates the existing native verifier. No code
from an input archive is imported, evaluated, extracted or executed.
"""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from people_domain.payroll_archive_verify import PayrollIntegrity

FORMAT = 'people-payroll-workflow-archive/1'
WF_MAX_BYTES = 256 * 1024 * 1024


def _wf_canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _wf_digest(value):
    return sha256(_wf_canonical(value)).hexdigest()


def _wf_require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _wf_pairs(values):
    result = {}
    for name, value in values:
        _wf_require(name not in result, 'Duplicate JSON field.')
        result[name] = value
    return result


def _wf_json(raw):
    def no_constant(value):
        raise ValueError('Non-finite JSON value.')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_wf_pairs, parse_constant=no_constant)


def _wf_package(package):
    entries = package.infolist(); names = [entry.filename for entry in entries]
    _wf_require(0 < len(entries) <= 5001 and len(names) == len({n.casefold() for n in names}),
                'Duplicate or excessive archive members.')
    _wf_require(sum(e.file_size for e in entries) <= WF_MAX_BYTES + 2 * 1024 * 1024, 'Expanded archive too large.')
    for entry in entries:
        name = entry.filename
        _wf_require(name and not entry.is_dir() and not PurePosixPath(name).is_absolute()
            and not any(part in {'', '.', '..'} for part in name.split('/'))
            and not any(ord(c) < 32 for c in name) and '\\' not in name and ':' not in name
            and not entry.flag_bits & 1 and (entry.external_attr >> 16) & 0o170000 != 0o120000,
            'Unsafe archive member.')
    _wf_require('manifest.json' in names and package.getinfo('manifest.json').file_size <= 2 * 1024 * 1024,
                'Missing or oversized manifest.')
    manifest = _wf_json(package.read('manifest.json'))
    _wf_require(isinstance(manifest['files'], dict) and set(manifest['files']) == set(names) - {'manifest.json'},
                'File membership differs from the manifest.')
    for name, meta in manifest['files'].items():
        _wf_require(type(meta['size']) is int and 0 <= meta['size'] == package.getinfo(name).file_size,
                    'Invalid member size.')
        raw = package.read(name)
        _wf_require(sha256(raw).hexdigest() == meta['sha256'], 'Member digest mismatch.')
        if name.endswith('.json'):
            _wf_json(raw)
    return manifest


def _wf_basis(batch, cycle, key):
    result = dict(batch_id=batch['id'], cycle=cycle['number'], sources=_wf_digest(cycle['sources']),
        employees=_wf_digest(cycle['employees']), time_items=_wf_digest(cycle['time_items']),
        totals=_wf_digest(cycle['totals']), prepared=_wf_digest(cycle['prepared']))
    if key in {'reconcile', 'archive'}:
        result.update(statements=_wf_digest(cycle['statements']), reconciled=_wf_digest(cycle['reconciled']))
    if key == 'archive':
        result['archived'] = _wf_digest(cycle['archived'])
    return result


def verify(path):
    try:
        if isinstance(path, (str, Path)):
            _wf_require(Path(path).stat().st_size <= WF_MAX_BYTES + 2 * 1024 * 1024, 'Archive too large.')
        with ZipFile(path) as package:
            manifest = _wf_package(package)
            _wf_require(manifest['format'] == FORMAT and manifest['domain'] == 'people'
                and manifest['mode'] in {'synthetic-only', 'production'}
                and manifest['closed_at_export'] is True
                and manifest['payment_verified'] is False and manifest['professional_approval_verified'] is False,
                'Wrong workflow archive identity or claims.')
            roles = {'workflow/record.json': 'workflow-record', 'payroll/materials.zip': 'native-payroll-materials',
                     'README.md': 'instructions', 'Verify-Archive.py': 'verification-tool'}
            _wf_require(set(manifest['files']) == set(roles)
                and all(manifest['files'][n]['role'] == role for n, role in roles.items()), 'Unexpected scope.')
            envelope = _wf_json(package.read('workflow/record.json'))
            payload = envelope['payload']
            _wf_require(envelope['sha256'] == _wf_digest(payload) and payload['domain'] == 'people',
                        'Workflow envelope changed.')
            row = payload['case']; data = row['data']; binding = data['binding']
            _wf_require(str(UUID(row['id'])) == row['id'] and row['kind'] == 'workflow_case'
                and data['status'] == 'completed' and data['definition']['code'] == 'H10-PAYROLL'
                and binding['domain'] == 'people' and binding['kind'] == 'people_payroll'
                and type(row['version']) is int and row['version'] > 0
                and type(binding['expected_cycle']) is int and 1 <= binding['expected_cycle'] <= 20,
                'Wrong linked workflow.')
            _wf_require(manifest['workflow'] == dict(id=row['id'], version=row['version'], status='completed'),
                        'Workflow manifest mismatch.')
            _wf_require(row['business_check']['closed_current'] is True
                and not row['business_check']['stale_steps'] and not row['business_check']['problems'],
                'Workflow is not a current closed payroll execution.')
            with ZipFile(BytesIO(package.read('payroll/materials.zip'))) as native:
                native_manifest = _wf_package(native)
                native_result = PayrollIntegrity(native, native_manifest).check()
                _wf_require(native_result['batch_id'] == binding['id']
                    and native_result['cycles'] == binding['expected_cycle']
                    and native_manifest['mode'] == manifest['mode'], 'Native batch or cycle mismatch.')
                batch = _wf_json(native.read('payroll/' + binding['id'] + '/record.json'))
                cycle = batch['data']['cycles'][-1]
                _wf_require(manifest['batch'] == dict(id=batch['id'], version=batch['version'], cycle=cycle['number']),
                            'Native manifest reference mismatch.')
                definitions = {s['key']: s for s in data['definition']['steps']}
                keys = ('prepare', 'reconcile', 'archive')
                _wf_require(len(data['definition']['steps']) == len(keys)
                    and set(definitions) == set(data['steps']) == set(keys) and not data['definition']['materials'],
                            'Wrong payroll step graph.')
                versions = []
                for index, key in enumerate(keys):
                    definition = definitions[key]; state = data['steps'][key]
                    _wf_require(definition['action'] == 'people.payroll_' + key and not definition['optional']
                        and definition['depends_on'] == ([keys[index-1]] if index else [])
                        and not definition['when'] and not definition['materials'] and not definition['action_input'],
                        'Payroll step graph bypass.')
                    _wf_require(state['status'] == 'done' and state['evidence'] and state['result']['actor'],
                                'Payroll step lacks owner evidence.')
                    proof = state['result']['business']; snapshot = _wf_basis(batch, cycle, key)
                    event = cycle[{'prepare': 'prepared', 'reconcile': 'reconciled', 'archive': 'archived'}[key]]
                    _wf_require(proof['executed_native'] is True and proof.get('observational') is not True
                        and proof['domain'] == 'people' and proof['id'] == batch['id']
                        and proof['action'] == definition['action'] and proof['snapshot'] == snapshot
                        and proof['fingerprint'] == _wf_digest(snapshot)
                        and proof['actor'] == state['result']['actor'] == event['actor']
                        and event['note'] == state['result']['note']
                        and proof['payment_verified'] is False and proof['professional_approval_verified'] is False
                        and all(re.fullmatch(r'[a-f0-9]{64}', proof[n]) for n in ('before_source', 'after_source')),
                        'Payroll step does not match the actual native execution.')
                    _wf_require(type(proof['version']) is int and proof['version'] > 0, 'Invalid native version.')
                    versions.append(proof['version'])
                _wf_require(versions[0] < versions[1] < versions[2] == batch['version'], 'Native execution order mismatch.')
            return dict(result='PASS', workflow_id=row['id'], batch_id=binding['id'], cycle=binding['expected_cycle'],
                payment_verified=False, professional_approval_verified=False,
                warning='Bounded integrity and native execution references only; not authority, wage entitlement, authenticity or payment.')
    except (BadZipFile, KeyError, TypeError, UnicodeError, RuntimeError, ArithmeticError,
            AttributeError, RecursionError) as error:
        raise ValueError('Workflow payroll archive is incomplete or unreadable.') from error


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Read-only payroll workflow verification, no extraction or network.')
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.archive), ensure_ascii=True))
    except (ValueError, OSError) as error:
        print(json.dumps(dict(result='FAIL', reason=str(error)), ensure_ascii=True))
        raise SystemExit(1)
