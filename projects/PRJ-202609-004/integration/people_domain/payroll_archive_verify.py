"""Payroll ZIP integrity verifier prototype; stdlib only, read-only, no extraction."""
import argparse
from collections import Counter
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from uuid import UUID
from zipfile import BadZipFile, ZipFile

FORMAT = 'people-payroll-preparation-archive/1'
MAX_BYTES = 256 * 1024 * 1024
MAX_FILES = 5001


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def identifier(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Invalid source identifier.')
    return value


def amount(value, *, total=False):
    digits = 15 if total else 12
    if not isinstance(value, str) or not re.fullmatch(r'(?:0|[1-9][0-9]{0,' + str(digits - 1) + r'})\.[0-9]{2}', value):
        raise ValueError('Noncanonical, negative or oversized amount.')
    return Decimal(value)


def money(value):
    return format(value, '.2f')


def walk(value):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class PayrollIntegrity:
    def __init__(self, package, manifest):
        self.package, self.manifest = package, manifest
        self.files = manifest['files']
        self.originals = {}
        self.used_originals, self.used_paths = set(), set()
        for path, meta in self.files.items():
            if meta['role'] == 'source-original':
                ref = identifier(meta['id'])
                require(ref not in self.originals, 'Repeated original identifier.')
                self.originals[ref] = (path, meta)

    def read(self, path):
        self.used_paths.add(path)
        return json.loads(self.package.read(path).decode('utf-8'))

    def original(self, ref, owner, kind):
        ref, owner = identifier(ref), identifier(owner)
        require(ref in self.originals, 'Missing source original.')
        _, meta = self.originals[ref]
        require(meta['owner_id'] == owner and meta['kind'] == kind, 'Original belongs to another source.')
        self.used_originals.add(ref)
        return meta

    def proof(self, value, owner, kind):
        require(isinstance(value, dict), 'Missing pinned original metadata.')
        meta = self.original(value['id'], owner, kind)
        require(all(meta[key] == value[key] for key in ('id', 'filename', 'size', 'sha256', 'mime')),
                'Retained original differs from its pinned reference.')

    def line(self, value, batch_id, refs):
        require(isinstance(value, dict) and value['category'] in {'earning', 'deduction'}, 'Invalid input line.')
        require(isinstance(value['label'], str) and 2 <= len(value['label']) <= 100
                and isinstance(value['reference'], str) and 2 <= len(value['reference']) <= 200,
                'Input line has no usable label or reference.')
        value_amount = amount(value['amount'])
        require(value['original_id'] in refs and value['original']['id'] == value['original_id'],
                'Input line refers to another batch original.')
        self.proof(value['original'], batch_id, 'payroll_preparation_original')
        return value_amount

    def employees(self, values, batch_id, refs, source):
        require(isinstance(values, dict) and len(values) <= 200, 'Invalid employee input map.')
        require(set(values) == {item['id'] for item in source['employees']}, 'Employee disposition does not cover the retained source.')
        totals = {'gross': Decimal('0'), 'deductions': Decimal('0'), 'net': Decimal('0')}
        per_employee = {}
        for employee_id, item in values.items():
            identifier(employee_id)
            require(type(item['included']) is bool and isinstance(item['lines'], list)
                    and len(item['lines']) <= 40 and bool(item['lines']) == item['included'], 'Invalid inclusion or salary lines.')
            require(item['source_fingerprint'] == source['fingerprint'], 'Input confirmation belongs to another source snapshot.')
            gross, deductions = Decimal('0'), Decimal('0')
            for line in item['lines']:
                line_amount = self.line(line, batch_id, refs)
                if line['category'] == 'earning':
                    gross += line_amount
                else:
                    deductions += line_amount
            require(gross >= deductions and gross < Decimal('1000000000000')
                    and deductions < Decimal('1000000000000'), 'Invalid employee aggregate.')
            if item['included']:
                per_employee[employee_id] = {'gross': money(gross), 'deductions': money(deductions), 'net': money(gross - deductions)}
                totals['gross'] += gross
                totals['deductions'] += deductions
                totals['net'] += gross - deductions
        return {key: money(value) for key, value in totals.items()}, per_employee

    def statements(self, statements, values, per_employee, batch_id, refs, *, reconciled):
        require(isinstance(statements, dict), 'Invalid statement map.')
        input_refs = {line['original_id'] for item in values.values() for line in item['lines']}
        require(set(statements) <= set(per_employee), 'Statement covers an excluded employee.')
        if reconciled:
            require(set(statements) == set(per_employee) and bool(statements), 'Reconciled statement coverage is incomplete.')
        for employee_id, statement in statements.items():
            actual = {key: amount(statement[key]) for key in ('gross', 'deductions', 'net')}
            require(statement['original_id'] in refs and statement['original_id'] not in input_refs
                    and statement['original']['id'] == statement['original_id'], 'Statement is not an independent batch original.')
            self.proof(statement['original'], batch_id, 'payroll_preparation_original')
            if reconciled:
                require(actual['gross'] - actual['deductions'] == actual['net'], 'Reconciled statement is arithmetically inconsistent.')
                require(all(statement[key] == per_employee[employee_id][key] for key in actual),
                        'Reconciled statement differs from prepared inputs.')

    def source(self, value, period, cutoff_on):
        require(isinstance(value, dict) and value['period'] == period and value['cutoff_on'] == cutoff_on,
                'Source period or cutoff does not match the batch.')
        require(re.fullmatch(r'20[0-9]{2}-(?:0[1-9]|1[0-2])', period) is not None
                and date.fromisoformat(cutoff_on).strftime('%Y-%m') == period, 'Invalid source month or cutoff.')
        fingerprint = sha256(canonical({key: item for key, item in value.items() if key != 'fingerprint'})).hexdigest()
        require(value['fingerprint'] == fingerprint, 'Source snapshot fingerprint mismatch.')
        require(self.read('sources/' + fingerprint + '.json') == value, 'Retained source snapshot is missing or different.')
        employees, times = value['employees'], value['time_items']
        require(isinstance(employees, list) and len(employees) <= 200 and isinstance(times, list) and len(times) <= 1000,
                'Source exceeds capacity.')
        employee_ids = set()
        for row in employees:
            employee_id = identifier(row['id'])
            require(employee_id not in employee_ids and row['kind'] == 'employee'
                    and type(row['version']) is int and row['version'] >= 1, 'Invalid or duplicate employee source.')
            employee_ids.add(employee_id)
        time_ids = set()
        for item in times:
            row = item['record']
            request_id = identifier(row['id'])
            require(request_id not in time_ids and row['kind'] == 'time_request'
                    and type(row['version']) is int and row['version'] >= 1
                    and row['data']['employee_id'] in employee_ids and type(item['usable']) is bool,
                    'Invalid or duplicate time source.')
            time_ids.add(request_id)
            require(self.read('sources/time/' + request_id + '/' + str(row['version']) + '.json') == row,
                    'Retained time version differs from its source snapshot.')
            if item['usable']:
                actual = [event for event in row['data']['history'] if event['action'] == 'recorded']
                require(row['data']['status'] == 'recorded' and bool(actual) and actual[-1]['on'] <= cutoff_on
                        and not (item['policy_check'] and item['policy_check']['needs_recheck']), 'Time reference has no usable recorded result.')
            self.time_proofs(row)

    def time_proofs(self, row):
        data, request_id = row['data'], row['id']
        refs = data.get('originals', [])
        require(isinstance(refs, list) and len(refs) <= 160 and len(set(refs)) == len(refs), 'Invalid time original list.')
        for ref in refs:
            self.original(ref, request_id, 'time_request_original')
        policy_proofs = {}
        for item in walk(data):
            if isinstance(item, dict) and 'policy_id' in item and 'citation' in item:
                proof = item['citation']['source']['original']
                owner = identifier(item['policy_id'])
                self.proof(proof, owner, 'hr_policy_original')
                prior = policy_proofs.get(proof['id'])
                require(prior is None or prior == owner, 'Policy reference changes original owner.')
                policy_proofs[proof['id']] = owner
        for item in walk(data):
            if isinstance(item, dict) and isinstance(item.get('original'), dict):
                proof = item['original']
                if proof['id'] in policy_proofs:
                    self.proof(proof, policy_proofs[proof['id']], 'hr_policy_original')
                else:
                    require(proof['id'] in refs, 'Time material refers to another request original.')
                    self.proof(proof, request_id, 'time_request_original')

    def check(self):
        manifest = self.manifest
        require(manifest['format'] == FORMAT and manifest['domain'] == 'people'
                and manifest['mode'] in {'synthetic-only', 'production'}
                and manifest['scope'] == 'payroll-cycles-and-direct-time-policy-evidence'
                and manifest['closed_at_export'] is True and manifest['payment_verified'] is False
                and manifest['professional_approval_verified'] is False, 'Unsupported or misleading payroll archive.')
        identifier(manifest['archive_id'])
        batch_id = identifier(manifest['batch_id'])
        prefix = 'payroll/' + batch_id + '/'
        row = self.read(prefix + 'record.json')
        data = row['data']
        require(row['id'] == batch_id and row['kind'] == 'payroll_preparation'
                and type(row['version']) is int and row['version'] >= 1 and row['version'] == manifest['version']
                and data['status'] == 'archived' and data['currency'] == 'CNY' and data['period'] == manifest['period'],
                'Payroll batch does not match manifest or is not archived.')
        require(isinstance(data['originals'], list) and len(data['originals']) <= 160
                and len(set(data['originals'])) == len(data['originals']), 'Invalid batch original list.')
        refs = set(data['originals'])
        for ref in refs:
            self.original(ref, batch_id, 'payroll_preparation_original')
        cycles = data['cycles']
        require(isinstance(cycles, list) and 0 < len(cycles) <= 20, 'Missing or oversized cycle history.')
        latest = cycles[-1]
        require(latest['reconciled'] and latest['archived'] and latest['reopened'] is None,
                'Latest cycle is not currently reconciled and archived.')
        require(all(data[key] == latest[key] for key in ('sources', 'employees', 'time_items', 'statements')),
                'Current inputs differ from the archived cycle.')
        latest_totals = None
        for number, cycle in enumerate(cycles, 1):
            require(type(cycle['number']) is int and cycle['number'] == number
                    and isinstance(cycle['prepared'], dict) and cycle['prepared']['action'] == 'prepared', 'Invalid cycle sequence or preparation record.')
            source = cycle['sources']
            self.source(source, data['period'], data['cutoff_on'])
            totals, per_employee = self.employees(cycle['employees'], batch_id, refs, source)
            require(cycle['totals'] == totals and bool(per_employee), 'Prepared cycle totals do not match its input lines.')
            for value in cycle['totals'].values():
                amount(value, total=True)
            time_choices = cycle['time_items']
            times = {item['record']['id']: item for item in source['time_items']}
            require(isinstance(time_choices, dict) and set(time_choices) == set(times), 'Time disposition does not cover the prepared source.')
            for request_id, choice in time_choices.items():
                require(type(choice['included']) is bool and choice['source_fingerprint'] == source['fingerprint']
                        and (not choice['included'] or times[request_id]['usable']), 'Time choice is not confirmed or uses unavailable facts.')
            self.statements(cycle['statements'], cycle['employees'], per_employee, batch_id, refs,
                            reconciled=bool(cycle['reconciled'] or cycle['archived']))
            latest_totals = totals
        for item in walk(data):
            if isinstance(item, dict) and {'period', 'cutoff_on', 'employees', 'time_items', 'fingerprint'} <= set(item):
                self.source(item, data['period'], data['cutoff_on'])
            if isinstance(item, dict) and {'label', 'category', 'amount', 'original_id', 'reference', 'original'} <= set(item):
                self.line(item, batch_id, refs)
            if isinstance(item, dict) and {'gross', 'deductions', 'net', 'original_id', 'original'} <= set(item):
                require(item['original_id'] in refs and item['original']['id'] == item['original_id'], 'Historical statement refers to another batch original.')
                self.proof(item['original'], batch_id, 'payroll_preparation_original')
        check = self.read(prefix + 'current-check.json')
        require(check['source_stale'] is False and check['needs_recheck'] is False
                and check['problems'] == [] and check['differences'] == []
                and check['totals'] == latest_totals and check.get('prepared_totals', latest_totals) == latest_totals
                and check['current_sources'] == data['sources'] and check['payment_verified'] is False
                and check['professional_approval_verified'] is False, 'Export check does not prove a current, consistent archive.')
        events = self.read(prefix + 'events.json')
        require(isinstance(events, list) and bool(events) and all(event['object_id'] == batch_id for event in events), 'Invalid batch audit excerpt.')
        own_sources = [source for source in manifest['sources'] if source.get('relationship') == 'archived-payroll-batch']
        require(len(own_sources) == 1 and own_sources[0]['id'] == batch_id
                and own_sources[0]['kind'] == row['kind'] and own_sources[0]['version'] == row['version'], 'Batch source does not match manifest.')
        expected_sources = [{'domain': 'people', 'kind': row['kind'], 'id': batch_id, 'version': row['version'],
                             'relationship': 'archived-payroll-batch'}]
        retained_sources = {}
        for item in walk(data):
            if isinstance(item, dict) and {'period', 'cutoff_on', 'employees', 'time_items', 'fingerprint'} <= set(item):
                retained_sources[item['fingerprint']] = item
        for fingerprint, source in retained_sources.items():
            expected_sources.extend({'domain': 'people', 'kind': item['record']['kind'], 'id': item['record']['id'],
                'version': item['record']['version'], 'relationship': 'historical-time-reference',
                'source_fingerprint': fingerprint} for item in source['time_items'])
        require(Counter(canonical(item) for item in manifest['sources']) == Counter(canonical(item) for item in expected_sources),
                'Manifest source relationships differ from the retained references.')
        require(self.used_originals == set(self.originals), 'Unrelated originals are outside this archive scope.')
        expected_paths = self.used_paths | {self.originals[ref][0] for ref in self.used_originals} | {'README.md', 'Verify-Archive.py'}
        require(set(self.files) == expected_paths, 'Unrelated files are outside this archive scope.')
        return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(self.files),
                'batch_id': batch_id, 'version': row['version'], 'cycles': len(cycles),
                'payment_verified': False, 'professional_approval_verified': False,
                'warning': 'Integrity only; not approval authority, salary entitlement, source authenticity or payment verification.'}


def verify(path):
    if Path(path).stat().st_size > MAX_BYTES + 10 * 1024 * 1024:
        raise ValueError('Archive exceeds size limit.')
    try:
        with ZipFile(path) as package:
            entries = package.infolist()
            names = [entry.filename for entry in entries]
            require(0 < len(entries) <= MAX_FILES and len(set(name.casefold() for name in names)) == len(names),
                    'Duplicate entries or too many files.')
            require(sum(entry.file_size for entry in entries) <= MAX_BYTES + 2 * 1024 * 1024, 'Expanded archive exceeds size limit.')
            for entry in entries:
                name = entry.filename
                require(name and not PurePosixPath(name).is_absolute()
                        and not any(part in {'', '.', '..'} for part in name.split('/'))
                        and '\\' not in name and ':' not in name and not entry.flag_bits & 1
                        and (entry.external_attr >> 16) & 0o170000 != 0o120000, 'Unsafe archive entry.')
            require('manifest.json' in names and package.getinfo('manifest.json').file_size <= 2 * 1024 * 1024, 'Missing or oversized manifest.')
            manifest = json.loads(package.read('manifest.json').decode('utf-8'))
            require(isinstance(manifest['files'], dict) and set(manifest['files']) == set(names) - {'manifest.json'}, 'Missing or unexpected archive files.')
            for name, expected in manifest['files'].items():
                require(type(expected['size']) is int and 0 <= expected['size'] == package.getinfo(name).file_size, 'File size mismatch.')
                digest = sha256()
                with package.open(name) as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                require(digest.hexdigest() == expected['sha256'], 'File digest mismatch.')
            return PayrollIntegrity(package, manifest).check()
    except (BadZipFile, KeyError, TypeError, UnicodeError, json.JSONDecodeError, RuntimeError, ArithmeticError, AttributeError, RecursionError) as error:
        raise ValueError('Archive is incomplete or unreadable.') from error


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Read-only payroll archive verification; no extraction or network calls.')
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.archive), ensure_ascii=True))
    except (ValueError, OSError) as error:
        print(json.dumps({'result': 'FAIL', 'reason': str(error)}, ensure_ascii=True))
        raise SystemExit(1)
