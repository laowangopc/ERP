"""Trusted stdlib-only checks of retained B-08 observations, not current HR facts."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import PurePosixPath
import sys
from uuid import UUID
from zipfile import ZipFile, BadZipFile

KINDS = {'probation', 'assignment', 'labor'}
STEPS = ('prepare', 'decision', 'effective', 'follow')


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def uuid(value):
    if str(UUID(value)) != value: raise ValueError('Noncanonical record identity.')


def references(case):
    result = []
    for key, step in case['data']['steps'].items():
        for location, item in [('current', step), *[('previous', old) for old in step['history']]]:
            confirmation = item.get('result') or {}; proof = confirmation.get('business')
            if not proof: continue
            if (key not in STEPS or item['status'] != 'done' or confirmation['method'] != 'human-confirmed'
                    or confirmation['actor'] != proof['actor'] or proof['action'] != 'people.lifecycle_' + key
                    or proof['domain'] != 'people' or proof['observational'] is not True
                    or proof['fingerprint'] != digest(proof['snapshot'])):
                raise ValueError('Human observation linkage differs.')
            result.append(dict(step=key, location=location, proof=proof, note=confirmation['note']))
    return result


def validate_history(history, read_original):
    case = history['case_record']; identifier = case['id']; data = case['data']; uuid(identifier)
    kind = data['definition']['code'].removeprefix('B-08-').lower()
    if (history['format'] != 'function-people-lifecycle-history/1' or history['domain'] != 'people'
            or history['mode'] not in {'synthetic-only', 'production'} or kind not in KINDS
            or case['kind'] != 'workflow_case' or history['case_id'] != identifier
            or history['case_version'] != case['version'] or history['case_status'] != data['status']
            or history['historical_only'] is not True or history['current_native_validated'] is not False
            or history['professional_approval_verified'] is not False or history['source_authenticity_verified'] is not False):
        raise ValueError('Historical scope or case identity differs.')
    observations = {row['id']: row for row in history['observations']}
    originals = {row['id']: row for row in history['originals']}
    if len(observations) != len(history['observations']) or len(originals) != len(history['originals']):
        raise ValueError('Duplicate retained identity.')
    if len(observations) > 256 or len(originals) > 2048: raise ValueError('Excessive retained history.')
    events = history['events']; by_object = {}
    for event in events:
        if event['digest'] != digest(['people', event['object_id'], event['action'], event['version'], event['at'], event['previous']]):
            raise ValueError('Historical event digest differs.')
        by_object.setdefault(event['object_id'], []).append(event)
    if [event['seq'] for event in events] != sorted({event['seq'] for event in events}):
        raise ValueError('Historical event order differs.')
    case_events = by_object.get(identifier, [])
    if [event['version'] for event in case_events] != list(range(1, case['version'] + 1)):
        raise ValueError('Case event history is incomplete.')
    used_observations, used_originals, confirmations, missing = set(), set(), [], []
    for reference in references(case):
        proof = reference['proof']; retained = proof.get('retained_snapshot')
        if not retained:
            missing.append({key: reference[key] for key in ('step', 'location')} | dict(action=proof['action'], at=proof['at']))
            continue
        uuid(retained['id'])
        row = observations[retained['id']]; body = row['data']; stored = body['receipt']
        native = stored['snapshot']; binding = body['binding']; step = reference['step']
        if (row['kind'] != 'workflow_lifecycle_observation' or row['version'] != 1
                or body['case_id'] != identifier or body['step'] != step or body['note'] != reference['note']
                or retained != dict(id=row['id'], sha256=digest(body), case_id=identifier, step=step)
                or stored != {key: value for key, value in proof.items() if key != 'retained_snapshot'}
                or binding['domain'] != 'people' or binding['kind'] != 'people_lifecycle' or binding['subtype'] != kind
                or binding['id'] != proof['id'] or binding['version'] != proof['version'] or native['kind'] != kind):
            raise ValueError('Retained observation differs from its human confirmation.')
        if row['id'] in used_observations: raise ValueError('One capture is reused by different confirmations.')
        captured_events = by_object.get(row['id'], [])
        linked_event = next((event for event in case_events if event['version'] == body['case_version']), None)
        if (len(captured_events) != 1 or captured_events[0]['action'] != 'created' or captured_events[0]['version'] != 1
                or not linked_event or linked_event['action'] != 'case.complete_step'
                or captured_events[0]['seq'] >= linked_event['seq']):
            raise ValueError('Capture does not precede its original step commit.')
        employee_id = native['employee']['id']; uuid(employee_id)
        if kind == 'probation' and binding['id'] != employee_id: raise ValueError('Probation person differs.')
        if kind == 'assignment' and binding['id'] != native['event']['root']['id']: raise ValueError('Assignment differs.')
        if kind == 'labor' and binding['id'] != native['labor'][0]['id']: raise ValueError('Labor record differs.')
        native_refs = {(item['domain'], item['owner_id'], item['id']): item for item in native['originals']}
        if not native_refs or len(native_refs) != len(native['originals']) or len(body['originals']) != len(native_refs):
            raise ValueError('Historical native originals are missing or duplicated.')
        seen_refs = set()
        for ref in body['originals']:
            uuid(ref['id']); uuid(ref['native_id']); uuid(ref['owner_id'])
            original = originals[ref['id']]
            linked = native_refs[(ref['source_domain'], ref['owner_id'], ref['native_id'])]
            signature = (ref['source_domain'], ref['owner_id'], ref['native_id'])
            if (original != ref or signature in seen_refs or ref['case_id'] != identifier
                    or ref['source_domain'] not in {'people', 'legal'}
                    or any(ref[key] != linked[key] for key in ('sha256', 'size', 'filename', 'mime'))
                    or ref['source_domain'] == 'people' and ref['owner_id'] != employee_id):
                raise ValueError('Historical original ownership differs.')
            if ref['source_domain'] == 'legal':
                sources = [record for record in native['labor'] if record and record['data']['legal']['id'] == ref['owner_id']]
                if not sources or not any(any(old['id'] == ref['native_id'] and all(old[key] == ref[key] for key in ('sha256', 'size', 'filename'))
                    for old in record['data']['legal']['originals']) for record in sources):
                    raise ValueError('Historical signed evidence belongs to another contract.')
            original_events = by_object.get(ref['id'], [])
            if (len(original_events) != 1 or original_events[0]['action'] != 'created' or original_events[0]['version'] != 1
                    or original_events[0]['seq'] >= captured_events[0]['seq']):
                raise ValueError('Original was not retained before the observation.')
            metadata, raw = read_original(ref['id'])
            if metadata != ref or not 0 < len(raw) <= 8 * 1024 * 1024 or len(raw) != ref['size'] or sha256(raw).hexdigest() != ref['sha256']:
                raise ValueError('Historical original bytes differ.')
            seen_refs.add(signature); used_originals.add(ref['id'])
        used_observations.add(row['id'])
        confirmations.append(dict(id=row['id'], step=step, location=reference['location']))
    if set(observations) != used_observations or set(originals) != used_originals:
        raise ValueError('Unlinked retained material exists in this history.')
    if history['confirmations'] != confirmations or history['missing_retention'] != missing:
        raise ValueError('Historical coverage differs from actual confirmations.')
    if set(by_object) != {identifier, *observations, *originals}: raise ValueError('Foreign historical events.')
    return dict(passed=True, workflow_id=identifier, observations=len(observations), originals=len(originals),
        missing_retention=len(missing), historical_only=True, current_native_validated=False,
        professional_approval_verified=False, source_authenticity_verified=False)


def verify(archive):
    with ZipFile(archive) as package:
        info = package.infolist(); names = [item.filename for item in info]
        if len(names) != len(set(names)) or len(names) > 5000 or sum(item.file_size for item in info) > 256 * 1024 * 1024:
            raise ValueError('Duplicate or excessive historical package.')
        if any(PurePosixPath(name).is_absolute() or any(part in {'', '.', '..'} for part in name.split('/')) or '\\' in name or ':' in name for name in names):
            raise ValueError('Unsafe historical package path.')
        manifest = json.loads(package.read('manifest.json')); files = manifest['files']
        if set(names) != set(files) | {'manifest.json'}: raise ValueError('Historical file set differs.')
        for name, pin in files.items():
            raw = package.read(name)
            if len(raw) != pin['size'] or sha256(raw).hexdigest() != pin['sha256']: raise ValueError('Historical package bytes differ.')
        history = json.loads(package.read('history/record.json'))
        if (manifest['format'] != 'function-people-lifecycle-history-archive/1' or manifest['domain'] != 'people'
                or manifest['scope'] != 'retained-human-observations-and-direct-originals'
                or manifest['case_id'] != history['case_id'] or manifest['case_version'] != history['case_version']
                or manifest['mode'] != history['mode'] or manifest['historical_only'] is not True
                or manifest['current_native_validated'] is not False or manifest['professional_approval_verified'] is not False
                or manifest['source_authenticity_verified'] is not False):
            raise ValueError('Historical package scope differs.')
        if manifest['sources'] != [dict(domain='people',kind='workflow_case',id=history['case_id'],version=history['case_version'])]:
            raise ValueError('Historical package source identity differs.')
        ref_map = {ref['id']: ref for ref in history['originals']}
        def read(identifier):
            ref = ref_map[identifier]
            expected = 'history/originals/' + identifier + PurePosixPath(ref['filename']).suffix.lower()
            matches = [(name, pin) for name, pin in files.items() if pin['role'] == 'retained-original' and pin.get('id') == identifier]
            if len(matches) != 1 or matches[0][0] != expected: raise ValueError('Historical original path differs.')
            if any(matches[0][1].get(key) != value for key, value in ref.items()): raise ValueError('Historical package ownership differs.')
            return ref, package.read(expected)
        result = validate_history(history, read)
        if {pin['id'] for pin in files.values() if pin['role'] == 'retained-original'} != set(ref_map):
            raise ValueError('Unreferenced historical package original.')
        return result


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2: raise ValueError('Provide one historical package path.')
        print(json.dumps(verify(sys.argv[1]), ensure_ascii=False))
    except (ValueError, KeyError, TypeError, OSError, BadZipFile, RuntimeError) as exc:
        print('FAIL: ' + str(exc), file=sys.stderr); raise SystemExit(1)
