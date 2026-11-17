"""Standalone meeting material verifier: stdlib, read-only, no extraction/network."""
import argparse
from collections import Counter
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from uuid import UUID
from zipfile import ZipFile, BadZipFile

FORMAT = 'function-meeting-material-archive/1'
SCOPE = 'meeting-materials-decision-history-selected-audit'
MAX_BYTES = 256 * 1024 * 1024
AUDIT_SCOPE = 'selected-object-events-not-complete-global-chain'


def require(value, message):
    if not value:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return sha256(canonical(value)).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'Duplicate JSON key.')
        result[key] = value
    return result


def load(raw):
    def constant(_value):
        raise ValueError('Nonfinite JSON number.')
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=constant)


def identifier(value):
    require(isinstance(value, str) and str(UUID(value)) == value, 'Invalid identifier.')
    return value


def positive(value):
    require(type(value) is int and value > 0, 'Invalid positive integer.')
    return value


def timestamp(value):
    require(isinstance(value, str), 'Missing timestamp.')
    result = datetime.fromisoformat(value)
    require(result.utcoffset() is not None, 'Naive timestamp.')
    return result


def text(value):
    require(isinstance(value, str) and bool(value.strip()), 'Missing human-recorded text.')
    return value


def validate_decisions(data, proof, *, require_closed=False):
    """Replay immutable rounds for both live guards and the offline package check."""
    minutes = data['minutes_history']
    minute_hashes = {original['sha256'] for record in minutes for original in record['evidence']['originals']}
    decisions = data['decisions']; decision_ids = [identifier(item['id']) for item in decisions]
    require((1 if require_closed else 0) <= len(decisions) <= 60 and len(set(decision_ids)) == len(decision_ids), 'Invalid decision coverage.')
    for decision in decisions:
        text(decision['owner']); text(decision['title']); text(decision['acceptance_criteria'])
        events = decision['history']; require(bool(events), 'Missing decision history.')
        first = events[0]
        require(first['action'] == 'decision-added' and type(first['evidence_round']) is int and first['evidence_round'] == 1, 'Decision creation differs.')
        revision = positive(first['minutes_revision']); require(revision <= len(minutes), 'Unknown minutes revision.')
        require(first['minutes_fingerprint'] == digest(minutes[revision - 1])
                and timestamp(first['at']) >= timestamp(minutes[revision - 1]['confirmed_at']), 'Initial decision context differs.')
        cycle, status, receipt, boundary = 1, 'open', None, first
        progress, result_hashes = [], set()
        previous_time = timestamp(first['at']); text(first['actor']); text(first['note'])
        for event in events[1:]:
            current_time = timestamp(event['at']); text(event['actor'])
            require(current_time >= previous_time, 'Reordered decision history.'); previous_time = current_time
            action = event['action']
            if action == 'decision-reopened':
                require(status == 'accepted' and type(event['evidence_round']) is int and type(event['minutes_revision']) is int
                        and event['evidence_round'] == cycle + 1
                        and event['minutes_revision'] == revision, 'Invalid reopen context.')
                text(event['reason']); cycle += 1; status = 'open'; receipt = None; boundary = event
            elif action == 'minutes-revised':
                require(status == 'open' and type(event['evidence_round']) is int and type(event['minutes_revision']) is int
                        and type(event['previous_revision']) is int and event['evidence_round'] == cycle + 1 and event['previous_revision'] == revision
                        and event['minutes_revision'] == revision + 1, 'Amendment revoked an accepted decision or skipped context.')
                revision += 1; cycle += 1; require(revision <= len(minutes), 'Unknown amended minutes.')
                require(event['minutes_fingerprint'] == digest(minutes[revision - 1])
                        and event['at'] == minutes[revision - 1]['confirmed_at']
                        and event['actor'] == minutes[revision - 1]['confirmed_by']
                        and event['note'] == minutes[revision - 1]['note'], 'Decision amendment differs from minutes.')
                boundary = event
            elif action in {'progress-recorded', 'decision-accepted'}:
                require(status == 'open' and type(event['evidence_round']) is int and event['evidence_round'] == cycle
                        and type(event['minutes_revision']) is int and event['minutes_revision'] == revision
                        and event['minutes_fingerprint'] == digest(minutes[revision - 1])
                        and current_time >= timestamp(minutes[revision - 1]['confirmed_at']), 'Stale decision evidence context.')
                if action == 'progress-recorded':
                    text(event['text']); progress.append(event)
                else:
                    text(event['result']); text(event['evidence_reference'])
                    require(any(item['evidence_round'] == cycle and item['minutes_revision'] == revision
                                for item in progress), 'No current-round progress.')
                    hashes = proof(event['evidence'])
                    require(not hashes & minute_hashes, 'Minutes original substituted for result evidence.')
                    if cycle > 1:
                        require(any(ref['sha256'] not in result_hashes and timestamp(ref['at']) >= timestamp(boundary['at'])
                                    for ref in event['evidence']['originals']), 'Prior result reused without a new round source.')
                    result_hashes.update(hashes); receipt = event; status = 'accepted'
            else:
                raise ValueError('Unknown decision history action.')
        require(decision['status'] == status and decision['accepted'] == receipt
                and decision['progress'] == progress and positive(decision['evidence_round']) == cycle
                and positive(decision['minutes_revision']) == revision == minutes[-1]['revision'], 'Current acceptance differs from retained history.')
        if require_closed:
            require(status == 'accepted', 'Decision is not accepted.')
    return decision_ids


def validate_acknowledgements(data, proof, *, require_closed=False):
    """Validate owner-recorded attendee responses for the current minutes.

    The result is deliberately limited: it proves that the recorded response
    points to the retained meeting evidence. It does not prove identity,
    delivery, consent, or the truth of an offline response.
    """
    schema = data.get('meeting_acknowledgement_schema')
    if schema is None:
        if require_closed:
            raise ValueError('Attendee acknowledgement roster is missing.')
        return {'schema': 0, 'registered': False, 'closed': False,
                'total': 0, 'acknowledged': 0, 'correction_requested': 0,
                'pending': [], 'warning': 'No attendee acknowledgement roster was recorded.'}
    require(schema == 1, 'Unsupported attendee acknowledgement schema.')
    attendees = data.get('attendees')
    require(isinstance(attendees, list) and 1 <= len(attendees) <= 60,
            'Invalid attendee roster.')
    attendee_ids = set(); names = set()
    for attendee in attendees:
        identifier(attendee.get('id'))
        require(attendee['id'] not in attendee_ids, 'Duplicate attendee id.')
        attendee_ids.add(attendee['id'])
        text(attendee.get('name'))
        folded = attendee['name'].casefold()
        require(folded not in names, 'Duplicate attendee name.')
        names.add(folded)
    registration = data.get('attendee_registration')
    require(isinstance(registration, dict) and registration.get('action') == 'attendee-roster-recorded',
            'Missing attendee roster receipt.')
    text(registration.get('actor')); timestamp(registration.get('at')); text(registration.get('note'))
    require(registration.get('attendees') == attendees, 'Attendee roster receipt differs.')
    history = data.get('history') or []
    roster_events = [event for event in history if event.get('action') == 'attendee-roster-recorded']
    require(len(roster_events) == 1 and roster_events[0] == registration,
            'Attendee roster history differs.')
    responses = data.get('attendee_responses')
    require(isinstance(responses, list) and len(responses) <= 2000, 'Invalid attendee response list.')
    response_ids = set(); response_events = []
    minutes = data.get('minutes')
    minutes_history = data.get('minutes_history') or []
    require(isinstance(minutes, dict) and minutes_history and minutes == minutes_history[-1],
            'Attendee responses require current minutes.')
    for response in responses:
        identifier(response.get('id'))
        require(response['id'] not in response_ids, 'Duplicate attendee response id.')
        response_ids.add(response['id'])
        attendee_id = response.get('attendee_id')
        require(attendee_id in attendee_ids, 'Response points to an unknown attendee.')
        text(response.get('attendee_name'))
        require(response['attendee_name'] == next(item['name'] for item in attendees if item['id'] == attendee_id),
                'Response attendee name differs from roster.')
        revision = response.get('minutes_revision')
        require(type(revision) is int and 1 <= revision <= len(minutes_history), 'Unknown minutes revision.')
        minute = minutes_history[revision - 1]
        require(response.get('minutes_fingerprint') == digest(minute), 'Response minutes fingerprint differs.')
        text(response.get('actor')); timestamp(response.get('at')); text(response.get('reference')); text(response.get('note'))
        received = response.get('received_on')
        require(isinstance(received, str), 'Missing attendee response date.')
        response_date = datetime.fromisoformat(received).date() if 'T' in received else date.fromisoformat(received)
        held_on = date.fromisoformat(data['held_on'])
        require(response_date >= held_on, 'Response predates the meeting.')
        require(response.get('outcome') in {'acknowledged', 'correction_requested'}, 'Unknown attendee response outcome.')
        require(response.get('external_identity_verified') is False and response.get('external_delivery_verified') is False,
                'Unsupported delivery or identity claim.')
        hashes = proof(response.get('evidence'))
        require(hashes, 'Attendee response evidence is empty.')
        require(response.get('at') >= minute['confirmed_at'], 'Response predates the minutes confirmation.')
        matching = [event for event in history if event.get('action') == 'attendee-response-recorded'
                    and event.get('id') == response['id']]
        require(len(matching) == 1 and matching[0] == response, 'Attendee response history differs.')
        response_events.append(response)
    latest = {}
    for response in response_events:
        prior = latest.get(response['attendee_id'])
        if prior is None or response['at'] >= prior['at']:
            latest[response['attendee_id']] = response
    current_revision = minutes['revision']
    acknowledged = sum(1 for attendee in attendees
                       if latest.get(attendee['id'], {}).get('minutes_revision') == current_revision
                       and latest[attendee['id']].get('outcome') == 'acknowledged')
    corrections = sum(1 for attendee in attendees
                      if latest.get(attendee['id'], {}).get('minutes_revision') == current_revision
                      and latest[attendee['id']].get('outcome') == 'correction_requested')
    pending = [attendee['id'] for attendee in attendees
               if latest.get(attendee['id'], {}).get('minutes_revision') != current_revision]
    closed = acknowledged == len(attendees) and corrections == 0 and not pending
    require(not require_closed or closed, 'All attendees must acknowledge the current minutes before archive.')
    return {'schema': 1, 'registered': True, 'closed': closed, 'total': len(attendees),
            'acknowledged': acknowledged, 'correction_requested': corrections,
            'pending': pending, 'current_minutes_revision': current_revision,
            'warning': 'Recorded response evidence only; identity, delivery and consent are not verified.'}


def inspect(package, manifest):
    require(manifest['format'] == FORMAT and manifest['scope'] == SCOPE and manifest['domain'] == 'admin'
            and manifest['mode'] in {'synthetic-only', 'production'} and manifest['closed_at_export'] is True
            and manifest['professional_approval_verified'] is False and manifest['source_authenticity_verified'] is False
            and manifest['reminder_snapshot_may_need_refresh'] is True,
            'Unsupported scope, mode or approval claim.')
    identifier(manifest['archive_id']); timestamp(manifest['created_at'])
    used = {'meeting/record.json', 'meeting/originals.json', 'meeting/reminders.json',
            'meeting/audit.json', 'README.md', 'Verify-Archive.py'}
    roles = {'meeting/record.json': 'meeting-record', 'meeting/originals.json': 'original-metadata',
             'meeting/reminders.json': 'reminder-snapshot', 'meeting/audit.json': 'selected-audit',
             'README.md': 'instructions', 'Verify-Archive.py': 'verification-tool'}
    require(all(manifest['files'][name]['role'] == role for name, role in roles.items()), 'Unexpected payload role.')
    row = load(package.read('meeting/record.json')); data = row['data']; owner = identifier(row['id'])
    require(row['kind'] == 'meeting' and positive(row['version']) and type(data['meeting_schema']) is int and data['meeting_schema'] == 1
            and type(data['meeting_evidence_schema']) is int and data['meeting_evidence_schema'] == 1 and data['status'] == 'archived'
            and manifest['meeting'] == {'id': owner, 'version': row['version'], 'status': 'archived'}, 'Meeting is not closed.')
    retained = load(package.read('meeting/originals.json'))
    require(retained['owner_id'] == owner and 1 <= len(retained['originals']) <= 160, 'Original coverage differs.')
    originals = {}
    versions = {owner: row['version']}
    sources = [{'domain': 'admin', 'kind': 'meeting', 'id': owner, 'version': row['version'], 'relationship': 'primary'}]
    for item in retained['originals']:
        meta = item['metadata']; ref = identifier(meta['id']); original_id = identifier(item['id'])
        require(ref == original_id and ref not in originals and item['kind'] == 'meeting_original'
                and meta['owner_id'] == owner and 0 < meta['size'] <= 8 * 1024 * 1024
                and type(meta['size']) is int, 'Invalid original identity, owner or size.')
        filename = text(meta['filename']); text(meta['mime']); text(meta['actor']); text(meta['reason']); timestamp(meta['at'])
        require(len(filename) <= 160 and not any(part in filename for part in ('/', '\\', '\x00')), 'Unsafe original name.')
        extension = PurePosixPath(filename).suffix.lower()
        if extension not in {'.txt', '.csv', '.pdf', '.docx', '.png', '.jpg', '.jpeg', '.webp'}:
            extension = '.bin'
        path = 'meeting/originals/' + ref + extension
        index = manifest['files'][path]
        require(index['role'] == 'meeting-original' and index['kind'] == 'meeting_original'
                and all(index[key] == meta[key] for key in ('id', 'owner_id', 'filename', 'mime', 'size', 'sha256')),
                'Retained original differs from metadata.')
        used.add(path); originals[ref] = meta; versions[ref] = positive(item['version'])
        sources.append({'domain': 'admin', 'kind': item['kind'], 'id': ref,
                        'version': item['version'], 'relationship': 'meeting-original'})
    require(data['originals'] == list(originals), 'Missing, reordered or borrowed meeting original.')

    def proof(snapshot):
        require(snapshot['source_authenticity_verified'] is False and snapshot['professional_approval_verified'] is False
                and 1 <= len(snapshot['originals']) <= 16, 'Unsupported evidence claim or coverage.')
        ids = [ref['id'] for ref in snapshot['originals']]
        require(len(set(ids)) == len(ids) and all(ref in originals for ref in ids), 'Missing or repeated evidence.')
        require(all(ref == originals[ref['id']] for ref in snapshot['originals'])
                and snapshot['fingerprint'] == digest(snapshot['originals']), 'Pinned evidence differs from retained original.')
        return {ref['sha256'] for ref in snapshot['originals']}

    history = data['history']
    require(isinstance(history, list) and bool(history), 'Missing meeting history.')
    for event in history:
        text(event['actor']); timestamp(event['at']); text(event['action'])
    require(all(timestamp(a['at']) <= timestamp(b['at']) for a, b in zip(history, history[1:])), 'Reordered meeting history.')
    minutes = data['minutes_history']
    require(isinstance(minutes, list) and 1 <= len(minutes) <= 40 and data['minutes'] == minutes[-1], 'Minutes history differs.')
    minute_hashes = set()
    for revision, record in enumerate(minutes, 1):
        require(type(record['revision']) is int and record['revision'] == revision, 'Nonconsecutive minutes revision.')
        text(record['text']); text(record['note']); text(record['confirmed_by']); timestamp(record['confirmed_at'])
        hashes = proof(record['evidence'])
        events = [item for item in history if item['action'] in {'minutes-confirmed', 'minutes-revised'}
                  and item.get('minutes_revision') == revision]
        require(len(events) == 1, 'Missing or duplicated minutes confirmation.')
        event = events[0]
        require(event['action'] == ('minutes-confirmed' if revision == 1 else 'minutes-revised')
                and event['actor'] == record['confirmed_by'] and event['at'] == record['confirmed_at']
                and event['note'] == record['note'] and event['minutes_fingerprint'] == digest(record)
                and event['source_fingerprint'] == record['evidence']['fingerprint'], 'Minutes confirmation differs.')
        if revision > 1:
            previous = minutes[revision - 2]
            require(event['previous_revision'] == revision - 1 and record['text'] != previous['text']
                    and any(ref['sha256'] not in minute_hashes and timestamp(ref['at']) >= timestamp(previous['confirmed_at'])
                            for ref in record['evidence']['originals']), 'Amendment lacks a new actual source or text.')
        minute_hashes.update(hashes)

    decisions = data['decisions']
    decision_ids = validate_decisions(data, proof, require_closed=True)
    # Legacy closed meetings may omit an attendee roster. If a roster is
    # present, the exported package must prove that every registered attendee
    # replied to the current minutes revision, matching the live archive gate.
    acknowledgements = validate_acknowledgements(
        data, proof, require_closed=data.get('meeting_acknowledgement_schema') == 1)
    archives = [item for item in history if item['action'] == 'archived']
    require(archives and data['archive'] == archives[-1] and history[-1] == data['archive'], 'Current archive receipt differs.')
    text(data['archive']['note'])
    require(all(timestamp(decision['accepted']['at']) <= timestamp(data['archive']['at']) for decision in decisions),
            'Archive predates actual acceptance.')
    reminders = load(package.read('meeting/reminders.json'))
    require(reminders['scope'] == 'cached-in-app-reminders-no-external-delivery' and reminders['may_need_refresh'] is True,
            'Unsupported reminder delivery claim.')
    steps = {'minutes', 'split', 'archive', *('decision_' + ref for ref in decision_ids)}
    reminder_ids = set()
    for item in reminders['records']:
        ref = identifier(item['id']); content = item['data']
        require(ref not in reminder_ids and item['kind'] == 'meeting_reminder' and content['case_id'] == owner
                and content['source_type'] == 'meeting' and content['step'] in steps, 'Unrelated or repeated reminder.')
        reminder_ids.add(ref); versions[ref] = positive(item['version'])
        sources.append({'domain': 'admin', 'kind': item['kind'], 'id': ref,
                        'version': item['version'], 'relationship': 'cached-meeting-reminder'})
    audit = load(package.read('meeting/audit.json'))
    require(audit['domain'] == 'admin' and audit['scope'] == AUDIT_SCOPE and set(audit['objects']) == set(versions)
            and len(audit['objects']) == len(versions), 'Audit object coverage differs.')
    final_versions = {}; seq = 0
    for event in audit['events']:
        ref = identifier(event['object_id']); timestamp(event['at']); text(event['action'])
        require(type(event['seq']) is int and event['seq'] > seq and ref in versions
                and type(event['version']) is int and event['version'] == final_versions.get(ref, 0) + 1,
                'Audit event order or object version differs.')
        require(event['version'] != 1 or event['action'] == 'created', 'Missing audit creation.')
        require(isinstance(event['previous'], str) and len(event['previous']) == 64
                and all(char in '0123456789abcdef' for char in event['previous']), 'Invalid prior global digest.')
        require(event['digest'] == digest(['admin', ref, event['action'], event['version'], event['at'], event['previous']]),
                'Selected audit event digest differs.')
        final_versions[ref] = event['version']; seq = event['seq']
    require(final_versions == versions, 'Selected audit lacks final object version.')
    require(Counter(canonical(item) for item in manifest['sources']) == Counter(canonical(item) for item in sources),
            'Source relationships differ.')
    require(used == set(manifest['files']), 'Omitted or unrelated archive material.')
    return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'meeting_id': owner,
            'files': len(manifest['files']), 'originals': len(originals), 'minutes_revisions': len(minutes),
            'decisions': len(decisions), 'attendees': acknowledgements['total'],
            'attendees_acknowledged': acknowledgements['acknowledged'],
            'professional_approval_verified': False, 'source_authenticity_verified': False,
            'warning': 'Integrity only; not attendee consent, authority, authenticity, complete global audit or off-system outcomes.'}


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
            manifest = load(package.read('manifest.json'))
            require(set(manifest['files']) == set(names) - {'manifest.json'}, 'Missing or unexpected archive files.')
            for name, meta in manifest['files'].items():
                require(type(meta['size']) is int and meta['size'] == package.getinfo(name).file_size, 'Size differs.')
                fingerprint = sha256()
                with package.open(name) as stream:
                    while chunk := stream.read(1024 * 1024):
                        fingerprint.update(chunk)
                require(fingerprint.hexdigest() == meta['sha256'], 'File digest differs.')
            return inspect(package, manifest)
    except (BadZipFile, KeyError, TypeError, UnicodeError, RuntimeError, ArithmeticError, AttributeError, RecursionError) as error:
        raise ValueError('Archive is incomplete or unreadable.') from error


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Read-only meeting material verification; no extraction or network.')
    parser.add_argument('archive', type=Path)
    try:
        print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=True))
    except (ValueError, OSError) as error:
        print(json.dumps({'result': 'FAIL', 'reason': str(error)}, ensure_ascii=True))
        raise SystemExit(1)
