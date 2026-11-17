"""Trusted-source, standard-library-only renewal SOP verifier. No extraction/code execution."""
import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from uuid import UUID
from zipfile import ZipFile, BadZipFile

MAX_BYTES, MAX_FILES = 256 * 1024 * 1024, 5001
KEYS = ('record', 'start', 'materials', 'decision', 'result', 'closure')
CHINA = timezone(timedelta(hours=8))


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def identity(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Invalid identity.')
    return value


def instant(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError('Timestamp must identify its timezone.')
    return result


def money(value):
    amount = Decimal(value)
    if not isinstance(value, str) or not amount.is_finite() or amount < 0:
        raise ValueError('Invalid recorded amount.')


def referenced_originals(source):
    cycle = source['period']['renewal']
    return set(cycle['materials']) | set((cycle.get('result') or {}).get('evidence_ids', [])) | {
        ref for previous in source['prior_results'] for ref in previous['result']['evidence_ids']}


def cycle_facts(cycle, stage):
    fields = {'start': ('started_at', 'started_by', 'note'),
              'materials': ('materials', 'material_check'),
              'decision': ('decision',), 'result': ('result',)}[stage]
    return {'cycle_id': cycle['id'], **{name: cycle[name] for name in fields}}


def committed_order(source, originals, events=None):
    """Validate bounded committed order; selected audits are not a global chain."""
    order = source['chronology']
    if (set(order) != {'schema', 'owner_id', 'cycle_id', 'period_no', 'stages', 'originals', 'history'}
            or order['schema'] != 'renewal-audit-order/1' or order['owner_id'] != source['id']
            or order['cycle_id'] != source['cycle_id'] or order['period_no'] != source['period_no']
            or type(order['period_no']) is not int or order['period_no'] < 1
            or set(order['stages']) != {'start', 'materials', 'decision', 'result'}
            or set(order['originals']) != set(originals) or order['history'] != source['history']
            or len(order['history']) != 4):
        raise ValueError('Committed cycle order is missing or unrelated.')
    cycle = source['period']['renewal']
    frames = order['stages']
    for name, frame in frames.items():
        if (set(frame) != {'seq', 'version', 'action', 'at', 'previous', 'digest', 'fact_sha256'}
                or type(frame['seq']) is not int or frame['seq'] < 1
                or type(frame['version']) is not int or not 1 <= frame['version'] <= source['version']
                or frame['fact_sha256'] != digest(cycle_facts(cycle, name))
                or frame['action'] != 'renewal.' + (cycle['result']['action'] if name == 'result' else name)):
            raise ValueError('Committed stage differs from selected cycle facts.')
        instant(frame['at'])
    for field in ('seq', 'version'):
        values = [frames[name][field] for name in ('start', 'materials', 'decision', 'result')]
        if values != sorted(set(values)):
            raise ValueError('Committed stage order is not strictly increasing.')
    for ref, proof in order['originals'].items():
        if (set(proof) != {'created_seq', 'uploaded_seq', 'owner_version', 'created_digest',
                          'uploaded_digest', 'metadata_sha256'}
                or any(type(proof[field]) is not int or proof[field] < 1
                       for field in ('created_seq', 'uploaded_seq', 'owner_version'))
                or proof['uploaded_seq'] != proof['created_seq'] + 1
                or proof['metadata_sha256'] != digest(originals[ref])):
            raise ValueError('Committed original upload proof differs.')
    for stage, refs, preceding in [('materials', cycle['materials'], 'start'),
                                   ('result', cycle['result']['evidence_ids'], 'decision')]:
        for ref in refs:
            proof = order['originals'][ref]
            if (not frames[preceding]['seq'] < proof['created_seq'] < proof['uploaded_seq'] < frames[stage]['seq']
                    or not frames[preceding]['version'] < proof['owner_version'] < frames[stage]['version']):
                raise ValueError('Original upload is outside the selected committed stage.')
    if events is None:
        return order
    indexed = {}
    last_seq = 0
    for event in events:
        if (set(event) != {'seq', 'object_id', 'action', 'version', 'at', 'previous', 'digest'}
                or type(event['seq']) is not int or event['seq'] <= last_seq
                or type(event['version']) is not int or event['version'] < 1
                or event['digest'] != digest(['admin', event['object_id'], event['action'],
                                              event['version'], event['at'], event['previous']])):
            raise ValueError('Selected audit event differs or is reordered.')
        instant(event['at'])
        indexed[event['seq']] = event
        last_seq = event['seq']
    owners = [event for event in events if event['object_id'] == source['id']]
    if (not owners or owners[0]['action'] != 'created' or len(owners) != source['version']
            or any(event['version'] != index for index, event in enumerate(owners, 1))):
        raise ValueError('Selected owner audit versions are incomplete.')
    starts = [event for event in owners if event['action'] == 'renewal.start']
    if len(starts) < source['period_no'] or starts[source['period_no'] - 1]['seq'] != frames['start']['seq']:
        raise ValueError('Committed start belongs to another recorded cycle.')
    end = starts[source['period_no']]['seq'] if source['period_no'] < len(starts) else float('inf')
    for frame in frames.values():
        event = indexed[frame['seq']]
        matches = [item for item in owners if frames['start']['seq'] <= item['seq'] < end
                   and item['action'] == frame['action']]
        if (len(matches) != 1 or matches[0] != event or event['object_id'] != source['id']
                or any(event[field] != frame[field] for field in ('seq', 'version', 'action', 'at', 'previous', 'digest'))):
            raise ValueError('Committed stage does not match retained owner audit.')
    for ref, proof in order['originals'].items():
        born, uploaded = indexed[proof['created_seq']], indexed[proof['uploaded_seq']]
        originals_audit = [event for event in events if event['object_id'] == ref]
        if (len(originals_audit) != 1 or originals_audit[0] != born
                or born['object_id'] != ref or born['action'] != 'created' or born['version'] != 1
                or born['digest'] != proof['created_digest'] or uploaded['object_id'] != source['id']
                or uploaded['action'] != 'original.upload' or uploaded['version'] != proof['owner_version']
                or uploaded['digest'] != proof['uploaded_digest'] or uploaded['previous'] != born['digest']):
            raise ValueError('Original differs from its retained committed owner upload.')
    return order


def stages(source, originals):
    period, record = source['period'], source['record']
    cycle = period['renewal']
    if (source['schema'] not in {1, 2} or source['kind'] != 'renewal' or cycle['id'] != source['cycle_id']
            or period['number'] != source['period_no'] or type(period['number']) is not int or period['number'] < 1
            or source['version'] < 1 or cycle['status'] != 'closed'
            or record['category'] not in {'certificate', 'lease', 'service', 'subscription'}
            or any(not isinstance(value, str) or not value.strip() for value in record.values())):
        raise ValueError('Cycle, record and recorded period do not match.')
    identity(source['id']); identity(source['cycle_id'])
    ordered = source['schema'] == 2
    if ordered:
        committed_order(source, originals)
    if date.fromisoformat(period['valid_from']) > date.fromisoformat(period['valid_until']):
        raise ValueError('Old term is invalid.')
    money(period['fee'])
    basis = {'renewal_id': source['id'], 'cycle_id': cycle['id'], 'period_no': period['number'],
             'record': record, 'old_term': {key: period[key] for key in ('valid_from', 'valid_until', 'fee')}}
    result = {'record': json.loads(json.dumps(basis))}
    started = instant(cycle['started_at'])
    if not cycle['started_by'] or not cycle['note']:
        raise ValueError('No explicit cycle start.')
    basis['start'] = {key: cycle[key] for key in ('started_by', 'started_at', 'note')}
    result['start'] = json.loads(json.dumps(basis))
    check = cycle['material_check']; checked_at = instant(check['at'])
    refs = cycle['materials']
    if (not refs or len(set(refs)) != len(refs) or check['action'] != 'materials-confirmed'
            or check not in source['history'] or not check['actor'] or (not ordered and checked_at <= started)):
        raise ValueError('No current-cycle material confirmation.')
    materials = [originals[ref] for ref in refs]
    if not ordered and any(not started < instant(meta['at']) <= checked_at for meta in materials):
        raise ValueError('Preparation did not precede material confirmation.')
    basis.update(materials=materials, material_check=check)
    result['materials'] = json.loads(json.dumps(basis))
    decision = cycle['decision']; decided_at = instant(decision['at'])
    if (decision['action'] != 'decision' or decision['value'] not in {'renew', 'stop'}
            or decision not in source['history'] or not decision['actor'] or not decision['reason']
            or (not ordered and decided_at <= checked_at)):
        raise ValueError('No distinct person-confirmed decision.')
    basis['decision'] = decision
    result['decision'] = json.loads(json.dumps(basis))
    outcome = cycle['result']; recorded_at = instant(outcome['at'])
    if (outcome['action'] != ('renewed' if decision['value'] == 'renew' else 'stopped')
            or outcome not in source['history'] or not outcome['actor'] or not outcome['result_reference']
            or (not ordered and recorded_at <= decided_at) or not outcome['evidence_ids']
            or len(set(outcome['evidence_ids'])) != len(outcome['evidence_ids'])):
        raise ValueError('Result differs from decision or is unfinished.')
    actual = [originals[ref] for ref in outcome['evidence_ids']]
    hashes = [meta['sha256'] for meta in actual]
    previous_numbers, previous_hashes = set(), set()
    for previous in source['prior_results']:
        number = previous['number']; identity(previous['cycle_id'])
        if type(number) is not int or not 1 <= number < period['number'] or number in previous_numbers:
            raise ValueError('Previous comparison cycle is missing or repeated.')
        previous_numbers.add(number)
        previous_hashes.update(originals[ref]['sha256'] for ref in previous['result']['evidence_ids'])
    if previous_numbers != set(range(1, period['number'])):
        raise ValueError('Previous result comparison set is incomplete.')
    if (len(set(hashes)) != len(hashes) or set(hashes) & {meta['sha256'] for meta in materials}
            or set(hashes) & previous_hashes
            or (not ordered and any(not decided_at < instant(meta['at']) <= recorded_at for meta in actual))):
        raise ValueError('Result originals are not independent current-cycle content.')
    basis.update(result=outcome, result_originals=actual)
    result['result'] = json.loads(json.dumps(basis))
    closure = source['closure_source']
    if closure['same_cycle_pending'] is not False:
        raise ValueError('The selected cycle is still pending.')
    if decision['value'] == 'renew':
        term = {'valid_from': outcome['new_from'], 'valid_until': outcome['new_until'], 'fee': outcome['fee']}
        next_period = closure['next_period']
        money(outcome['fee'])
        if (date.fromisoformat(outcome['new_from']) > date.fromisoformat(outcome['new_until'])
                or date.fromisoformat(outcome['new_until']) <= date.fromisoformat(period['valid_until'])
                or next_period['number'] != period['number'] + 1
                or any(next_period[key] != term[key] for key in term)):
            raise ValueError('New term does not match this cycle recorded result.')
        basis['closure'] = {'status': 'renewed', 'new_term': term, 'old_task_closed': True}
    else:
        if (closure['record_stopped'] is not True or closure['open_accounts'] != 0
                or date.fromisoformat(outcome['stopped_on']) > recorded_at.astimezone(CHINA).date()):
            raise ValueError('Stop or account closure is not recorded.')
        basis['closure'] = {'status': 'stopped', 'stopped_on': outcome['stopped_on'],
                            'old_task_closed': True, 'open_accounts': 0}
    result['closure'] = basis
    return result


def _verify(path):
    if Path(path).stat().st_size > MAX_BYTES + 10 * 1024 * 1024:
        raise ValueError('Archive exceeds size limit.')
    with ZipFile(path) as package:
        entries = package.infolist(); names = [entry.filename for entry in entries]
        if (len(entries) > MAX_FILES or len(set(name.casefold() for name in names)) != len(names)
                or sum(entry.file_size for entry in entries) > MAX_BYTES + 2 * 1024 * 1024):
            raise ValueError('Duplicate entries or oversized archive.')
        for entry in entries:
            name = entry.filename
            if (not name or PurePosixPath(name).is_absolute() or any(part in {'', '.', '..'} for part in name.split('/'))
                    or '\\' in name or ':' in name or entry.flag_bits & 1
                    or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError('Unsafe archive entry.')
        def read_json(name):
            if package.getinfo(name).file_size > 8 * 1024 * 1024:
                raise ValueError('Oversized structured evidence.')
            return json.loads(package.read(name).decode('utf-8'))
        manifest = read_json('manifest.json')
        if (manifest['format'] != 'function-admin-renewal-workflow-archive/1' or manifest['domain'] != 'admin'
                or manifest['scope'] != 'linked-renewal-cycle-and-previous-direct-evidence'
                or manifest['closed_at_export'] is not True or manifest['professional_approval_verified'] is not False
                or manifest['source_authenticity_verified'] is not False
                or set(manifest['files']) != set(names) - {'manifest.json'}):
            raise ValueError('Unsupported, unfinished or mismatched package.')
        for name, expected in manifest['files'].items():
            if package.getinfo(name).file_size != expected['size'] or sha256(package.read(name)).hexdigest() != expected['sha256']:
                raise ValueError('File bytes differ from manifest.')
        envelope = read_json('workflow/record.json'); payload = envelope['payload']
        row, data = payload['case'], payload['case']['data']
        binding, check = data['binding'], row['business_check']
        business = manifest['business']
        if (digest(payload) != envelope['sha256'] or payload['format'] != 'function-workflow-case/1'
                or payload['domain'] != 'admin' or payload['mode'] != manifest['mode']
                or data['definition']['code'] != 'B-12-LINKED' or data['definition']['materials']
                or data['status'] != 'completed' or data['external_action_performed'] is not False
                or not data['closed_at'] or not data['closed_by'] or check['closed_current'] is not True
                or check['stale_steps'] or check['problems'] or set(data['steps']) != set(KEYS)
                or set(check['stages']) != set(KEYS)
                or manifest['workflow'] != {'id': row['id'], 'version': row['version'], 'status': 'completed'}
                or business['kind'] != 'renewal' or binding['kind'] != 'renewal' or binding['domain'] != 'admin'
                or business['workflow_binding'] != binding or business['fingerprint'] != check['fingerprint']
                or business['id'] != binding['id'] or business['cycle_id'] != binding['cycle_id']
                or business['period_no'] != binding['period_no']):
            raise ValueError('Workflow and pinned cycle do not match.')
        expected_sources = {(binding['id'], binding['cycle_id']): binding}
        for event in data['history']:
            previous = event.get('previous')
            if event['action'] == 'binding.updated' and isinstance(previous, dict) and previous.get('kind') == 'renewal':
                expected_sources[(previous['id'], previous['cycle_id'])] = previous
        actual_sources = {(item['id'], item['cycle_id']): item for item in manifest['sources']}
        if len(actual_sources) != len(manifest['sources']) or set(actual_sources) != set(expected_sources):
            raise ValueError('Current or previous cycle evidence is missing or unrelated.')
        current_source, current_originals = None, None
        allowed_names = {'manifest.json', 'workflow/record.json', 'README.md', 'Verify-Renewal.py'}
        for (owner, cycle_id), expected_binding in expected_sources.items():
            identity(owner); identity(cycle_id)
            prefix = 'renewal-cycles/' + owner + '/' + cycle_id + '/'
            source = read_json(prefix + 'record.json'); metadata = read_json(prefix + 'originals.json')
            declaration = actual_sources[(owner, cycle_id)]
            expected_fields = {'schema', 'id', 'kind', 'version', 'cycle_id', 'period_no',
                               'record', 'period', 'history', 'prior_results', 'closure_source'}
            if source.get('schema') == 2:
                expected_fields.add('chronology')
            if (set(source) != expected_fields
                    or set(source['record']) != {'code', 'category', 'title', 'provider', 'owner'}
                    or set(source['period']) != {'number', 'valid_from', 'valid_until', 'fee', 'renewal'}
                    or set(source['closure_source']) != {'next_period', 'record_stopped', 'same_cycle_pending', 'open_accounts'}):
                raise ValueError('Unexpected data outside the bounded cycle projection.')
            if (source['id'] != owner or source['kind'] != 'renewal' or source['schema'] not in {1, 2}
                    or source['cycle_id'] != cycle_id or source['period']['renewal']['id'] != cycle_id
                    or source['period_no'] != expected_binding['period_no'] or source['period']['number'] != source['period_no']
                    or declaration['domain'] != 'admin' or declaration['kind'] != 'renewal'
                    or declaration['version'] != source['version'] or declaration['period_no'] != source['period_no']
                    or metadata['owner_id'] != owner):
                raise ValueError('Declared source differs from selected cycle.')
            metas = {}
            for item in metadata['originals']:
                meta = item['metadata']; identifier = identity(item['id'])
                if (identifier in metas or item['kind'] != 'renewal_original' or item['version'] < 1
                        or meta['id'] != identifier or meta['owner_id'] != owner or not 0 < meta['size'] <= 8 * 1024 * 1024):
                    raise ValueError('Original owner or identity is invalid.')
                candidates = [name for name in names if name.startswith(prefix + 'originals/' + identifier + '.')]
                if len(candidates) != 1:
                    raise ValueError('Direct original is missing or repeated.')
                name = candidates[0]; raw = package.read(name)
                if len(raw) != meta['size'] or sha256(raw).hexdigest() != meta['sha256']:
                    raise ValueError('Original metadata differs from actual bytes.')
                instant(meta['at']); metas[identifier] = meta; allowed_names.add(name)
            if set(metas) != referenced_originals(source):
                raise ValueError('Direct evidence or prior result comparison set differs.')
            audit = read_json(prefix + 'audit.json')
            objects = {owner, *metas}
            if (audit['scope'] != 'selected-object-events-not-complete-global-chain'
                    or set(audit['objects']) != objects or len(audit['objects']) != len(objects)
                    or any(event['object_id'] not in objects for event in audit['events'])):
                raise ValueError('Selected audit contains another source object.')
            if source['schema'] == 2:
                committed_order(source, metas, audit['events'])
            allowed_names.update(prefix + part for part in ('record.json', 'originals.json', 'audit.json'))
            if (owner, cycle_id) == (binding['id'], binding['cycle_id']):
                if declaration['relationship'] != 'current-binding' or business['version'] != source['version']:
                    raise ValueError('Current cycle source declaration does not match.')
                current_source, current_originals = source, metas
            elif declaration['relationship'] != 'previous-binding-currently-retained-not-approval':
                raise ValueError('Previous cycle must not claim current approval.')
        if set(names) != allowed_names:
            raise ValueError('Missing required file or unrelated data included.')
        exported = payload['business_snapshot']
        if (exported['kind'] != 'renewal' or set(exported['snapshot']) != {'cycle', 'originals'}
                or exported['snapshot']['cycle'] != current_source
                or {meta['id']: meta for meta in exported['snapshot']['originals']} != current_originals):
            raise ValueError('Workflow source snapshot differs from retained cycle evidence.')
        computed = stages(current_source, current_originals)
        definitions = data['definition']['steps']
        if len(definitions) != len(KEYS) or [step['key'] for step in definitions] != list(KEYS):
            raise ValueError('Missing or reordered required stage.')
        for index, definition in enumerate(definitions):
            key = definition['key']; stage = check['stages'][key]
            receipt = data['steps'][key]['result']['business']
            if (definition['action'] != 'admin.renewal_' + key or definition['optional'] is not False
                    or definition['when'] is not None or definition['materials'] or definition['action_input'] is not None
                    or definition['depends_on'] != ([KEYS[index - 1]] if index else [])
                    or data['steps'][key]['status'] != 'done' or stage['problems']
                    or stage['snapshot'] != computed[key] or stage['fingerprint'] != digest(computed[key])
                    or receipt['snapshot'] != computed[key] or receipt['fingerprint'] != stage['fingerprint']
                    or receipt['observational'] is not True or receipt['domain'] != 'admin'
                    or receipt['id'] != binding['id'] or receipt['cycle_id'] != binding['cycle_id']
                    or receipt['action'] != definition['action']):
                raise ValueError('Stage receipt differs from retained native cycle facts.')
        return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
                'workflow_id': row['id'], 'renewal_id': binding['id'], 'cycle_id': binding['cycle_id'],
                'period_no': binding['period_no'], 'professional_approval_verified': False,
                'warning': 'Integrity and recorded cycle relationships only, not authenticity, authority, payment, notification or actual results.'}


def verify(path):
    try:
        return _verify(path)
    except (BadZipFile, KeyError, TypeError, AttributeError, ArithmeticError, UnicodeError, OSError) as exc:
        raise ValueError('Missing or invalid bounded cycle evidence.') from exc


def main():
    parser = argparse.ArgumentParser(description='Read-only renewal workflow archive verification.')
    parser.add_argument('archive')
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.archive), ensure_ascii=False))
    except ValueError as exc:
        print(json.dumps({'result': 'FAIL', 'reason': str(exc)}, ensure_ascii=False))
        raise SystemExit(2)


if __name__ == '__main__':
    main()
