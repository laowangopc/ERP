"""Attendee responses are tied to one minutes revision and retained evidence."""
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from core.meeting_archive_verify import verify
from core.store import encoded
from tests.test_meetings import meeting, command
from tests.test_meeting_evidence import post, put_file, confirmed, progressed


def roster(client, row, names=('参会人甲', '参会人乙')):
    return post(client, '/api/admin/meetings/' + row['id'] + '/attendees',
                command(row, attendees=list(names), note='仅虚构测试，主持人已核对参会清单', confirmed=True))


def response(client, row, attendee, ref, *, outcome='acknowledged', minutes_revision=1, expected=200):
    return post(client, '/api/admin/meetings/' + row['id'] + '/attendees/' + attendee['id'] + '/responses',
                command(row, minutes_revision=minutes_revision, outcome=outcome, received_on='2026-09-14',
                        reference='实际回复记录-' + attendee['name'], note='本人对照本版纪要后登记',
                        originals=[ref], confirmed=True), expected=expected)


def test_attendee_roster_requires_each_current_minutes_response_before_archive(setup, client):
    row = roster(client, confirmed(client))
    summary = client.get('/api/admin/meetings/' + row['id'] + '/acknowledgements')
    assert summary.status_code == 200
    assert summary.json()['total'] == 2 and summary.json()['closed'] is False
    attendees = row['data']['attendees']
    row = put_file(client, row, b'fictional attendee reply A-' + uuid4().hex.encode())
    row = response(client, row, attendees[0], row['data']['originals'][-1])
    assert client.get('/api/admin/meetings/' + row['id'] + '/acknowledgements').json()['pending'] == [attendees[1]['id']]
    row, decision_id = progressed(client, row)
    row = put_file(client, row, b'fictional decision result-' + uuid4().hex.encode())
    row = post(client, '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id + '/accept',
               command(row, result='结果已核对', evidence_reference='实际结果原件',
                       originals=[row['data']['originals'][-1]], confirmed=True))
    post(client, '/api/admin/meetings/' + row['id'] + '/archive',
         command(row, note='参会人未全部回复，不得归档', confirmed=True), expected=409)

    row = put_file(client, row, b'fictional attendee reply B-' + uuid4().hex.encode())
    row = response(client, row, attendees[1], row['data']['originals'][-1])
    summary = client.get('/api/admin/meetings/' + row['id'] + '/acknowledgements').json()
    assert summary['closed'] is True and summary['acknowledged'] == 2
    row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
               command(row, note='参会人均已对照本版纪要回复', confirmed=True))
    assert row['data']['status'] == 'archived'
    package = client.get('/api/admin/meetings/' + row['id'] + '/archive.zip')
    assert package.status_code == 200 and package.content.startswith(b'PK')


def test_correction_response_blocks_archive_and_duplicate_same_response_is_rejected(setup, client):
    row = roster(client, confirmed(client), names=('参会人甲',))
    attendee = row['data']['attendees'][0]
    row = put_file(client, row, b'fictional correction request-' + uuid4().hex.encode())
    row = response(client, row, attendee, row['data']['originals'][-1], outcome='correction_requested')
    assert client.get('/api/admin/meetings/' + row['id'] + '/acknowledgements').json()['correction_requested'] == 1
    row = put_file(client, row, b'fictional same correction request-' + uuid4().hex.encode())
    response(client, row, attendee, row['data']['originals'][-1], outcome='correction_requested', expected=409)
    post(client, '/api/admin/meetings/' + row['id'] + '/archive',
         command(row, note='存在参会人更正意见，不得归档', confirmed=True), expected=409)


def test_minutes_revision_requires_new_response_for_each_attendee(setup, client):
    row = roster(client, confirmed(client), names=('参会人甲',))
    attendee = row['data']['attendees'][0]
    row = put_file(client, row, b'fictional acknowledgement v1-' + uuid4().hex.encode())
    row = response(client, row, attendee, row['data']['originals'][-1])
    row = put_file(client, row, b'fictional amended minutes v2-' + uuid4().hex.encode())
    row = post(client, '/api/admin/meetings/' + row['id'] + '/minutes/revise', command(
        row, minutes='测试纪要：更正后须重新回复', note='保留第一版并明确更正',
        originals=[row['data']['originals'][-1]], confirmed=True))
    summary = client.get('/api/admin/meetings/' + row['id'] + '/acknowledgements').json()
    assert summary['current_minutes_revision'] == 2 and summary['pending'] == [attendee['id']]
    row = put_file(client, row, b'fictional acknowledgement v2-' + uuid4().hex.encode())
    row = response(client, row, attendee, row['data']['originals'][-1], minutes_revision=2)
    assert client.get('/api/admin/meetings/' + row['id'] + '/acknowledgements').json()['closed'] is True


def test_archive_verifier_requires_registered_attendees_to_be_closed(setup, client):
    row = roster(client, confirmed(client), names=('参会人甲', '参会人乙'))
    attendees = row['data']['attendees']
    for attendee, marker in zip(attendees, (b'ack-a', b'ack-b')):
        row = put_file(client, row, b'fictional attendee reply ' + marker + uuid4().hex.encode())
        row = response(client, row, attendee, row['data']['originals'][-1])
    row, decision_id = progressed(client, row)
    row = put_file(client, row, b'fictional decision result-' + uuid4().hex.encode())
    row = post(client, '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id + '/accept',
               command(row, result='结果已核对', evidence_reference='实际结果原件',
                       originals=[row['data']['originals'][-1]], confirmed=True))
    row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
               command(row, note='参会人均已对照本版纪要回复', confirmed=True))
    raw = client.get('/api/admin/meetings/' + row['id'] + '/archive.zip').content
    assert verify(BytesIO(raw))['attendees_acknowledged'] == 2

    with ZipFile(BytesIO(raw)) as package:
        files = {name: package.read(name) for name in package.namelist() if name != 'manifest.json'}
        manifest = json.loads(package.read('manifest.json'))
    record = json.loads(files['meeting/record.json'])
    record['data']['attendee_responses'].pop()
    files['meeting/record.json'] = encoded(record).encode('utf-8')
    manifest['files']['meeting/record.json'].update(
        size=len(files['meeting/record.json']),
        sha256=sha256(files['meeting/record.json']).hexdigest())
    tampered = BytesIO()
    with ZipFile(tampered, 'w', compression=ZIP_DEFLATED) as package:
        for name, content in files.items():
            package.writestr(name, content)
        package.writestr('manifest.json', encoded(manifest))
    try:
        verify(BytesIO(tampered.getvalue()))
    except ValueError as exc:
        assert 'attendee' in str(exc).lower() or 'acknowledge' in str(exc).lower()
    else:
        raise AssertionError('A package with pending registered attendee responses passed verification.')
