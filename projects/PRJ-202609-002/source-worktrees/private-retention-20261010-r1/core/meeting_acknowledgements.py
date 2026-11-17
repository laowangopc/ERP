"""Owner-recorded attendee responses: pinned minutes and retained actual evidence.

This is not multi-user authentication, electronic signing or a delivery service.
"""
from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4
import unicodedata

from fastapi import Depends
from pydantic import Field

from core.contracts import Command
from core.store import Conflict
from core.meeting_archive_verify import validate_acknowledgements

AttendeeName = Annotated[str, Field(min_length=2, max_length=80)]


def attendee_names(names):
    if not isinstance(names, list) or not 1 <= len(names) <= 60:
        raise ValueError('请登记本次实际参会人，最多 60 位。')
    result = []
    for name in names:
        if not isinstance(name, str):
            raise ValueError('请填写参会人姓名。')
        value = ' '.join(unicodedata.normalize('NFKC', name).split())
        if not 2 <= len(value) <= 80 or any(unicodedata.category(c).startswith('C') for c in value):
            raise ValueError('参会人姓名须为 2 至 80 个字符，不能包含控制字符。')
        result.append(value)
    if len({name.casefold() for name in result}) != len(result):
        raise ValueError('参会人重复；同名人员请补充岗位或其他可区分说明。')
    return result


def register_data(data, names, actor, note):
    roster = [{'id': str(uuid4()), 'name': name} for name in attendee_names(names)]
    stamp = {'action': 'attendee-roster-recorded', 'actor': actor,
             'at': datetime.now(timezone.utc).isoformat(), 'note': note, 'attendees': roster}
    return {**data, 'meeting_acknowledgement_schema': 1, 'attendees': roster,
            'attendee_responses': [], 'attendee_registration': stamp,
            'history': [*data['history'], stamp]}


class AttendeeRegistration(Command):
    attendees: list[AttendeeName] = Field(min_length=1, max_length=60)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class AttendeeResponse(Command):
    minutes_revision: int = Field(ge=1, le=40)
    outcome: Literal['acknowledged', 'correction_requested']
    received_on: date
    reference: str = Field(min_length=2, max_length=1000)
    note: str = Field(min_length=2, max_length=2000)
    originals: list[UUID] = Field(min_length=1, max_length=16)
    confirmed: Literal[True]


class MeetingAcknowledgements:
    def __init__(self, meetings, auth):
        self.meetings = meetings
        r = meetings.router

        @r.post('/api/admin/meetings/{object_id}/attendees', dependencies=[Depends(auth.write)])
        def register(object_id: str, body: AttendeeRegistration, identity=Depends(auth.write)):
            names = attendee_names(body.attendees)
            def change(row, db):
                data = meetings._require_evidence_schema(row)
                if data['status'] == 'archived' or data.get('meeting_acknowledgement_schema') is not None:
                    raise Conflict('参会清单已经固定或会议已归档；请保留原记录，不覆盖参会身份。')
                if data.get('minutes'):
                    meetings._check_evidence(row, db)
                return register_data(data, names, identity['username'], body.note)
            return meetings._change(object_id, body, 'attendee-roster-recorded', change)

        @r.get('/api/admin/meetings/{object_id}/acknowledgements')
        def get_summary(object_id: str):
            with meetings.lock, meetings.store.connect() as db:
                row = meetings.store.get(object_id, db)
                data = meetings._require_evidence_schema(row)
                if data.get('minutes'):
                    meetings._check_minutes(object_id, data, db)
                return self.check(row, db)

        @r.post('/api/admin/meetings/{object_id}/attendees/{attendee_id}/responses', dependencies=[Depends(auth.write)])
        def respond(object_id: str, attendee_id: UUID, body: AttendeeResponse, identity=Depends(auth.write)):
            def change(row, db):
                data = meetings._require_evidence_schema(row)
                if data['status'] != 'confirmed' or data.get('meeting_acknowledgement_schema') != 1:
                    raise Conflict('请先固定参会清单并确认纪要；已归档会议不能追加签收。')
                meetings._check_evidence(row, db)
                minutes = data['minutes']
                if body.minutes_revision != minutes['revision']:
                    raise Conflict('纪要已更正，请重新打开会议并核对本版纪要。')
                person = next((p for p in data['attendees'] if p['id'] == str(attendee_id)), None)
                if not person:
                    raise Conflict('参会人不属于本次会议，请从清单重新选择。')
                if not date.fromisoformat(data['held_on']) <= body.received_on <= meetings.today():
                    raise Conflict('收到回复的日期须在会议日期至今天之间，请核对实际日期。')
                if len(data['attendee_responses']) >= 2000:
                    raise Conflict('签收历史达到上限，请保留记录并核对后续归档方案。')
                evidence = meetings._snapshot(object_id, body.originals, db)
                excluded = {p['sha256'] for m in data['minutes_history'] for p in m['evidence']['originals']}
                excluded.update(p['sha256'] for d in data['decisions'] for event in d['history']
                                if event['action'] == 'decision-accepted' for p in event['evidence']['originals'])
                if any(p['sha256'] in excluded for p in evidence['originals']):
                    raise Conflict('请选择参会人的实际回复凭据，纪要或决议结果不能代替签收。')
                previous = [e for e in data['attendee_responses'] if e['attendee_id'] == str(attendee_id)]
                if previous:
                    last = previous[-1]
                    if last['minutes_revision'] == minutes['revision'] and last['outcome'] == body.outcome:
                        raise Conflict('本版已登记相同处理结果；请保留原回复，不重复制造签收。')
                    old_hashes = {p['sha256'] for e in previous for p in e['evidence']['originals']}
                    if not any(p['sha256'] not in old_hashes and p['at'] >= last['at']
                               for p in evidence['originals']):
                        raise Conflict('请保存此次实际新回复，不能将旧签收用于更正后的纪要或新意见。')
                if any(p['at'] < minutes['confirmed_at'] for p in evidence['originals']):
                    raise Conflict('请保存本版纪要确认后的回复凭据，不能沿用之前的资料。')
                stamp = {'action': 'attendee-response-recorded', 'id': str(uuid4()),
                         'attendee_id': str(attendee_id), 'attendee_name': person['name'],
                         'actor': identity['username'], 'at': datetime.now(timezone.utc).isoformat(),
                         'minutes_revision': minutes['revision'], 'minutes_fingerprint': meetings._fingerprint(minutes),
                         'received_on': body.received_on.isoformat(), 'outcome': body.outcome,
                         'reference': body.reference, 'note': body.note, 'evidence': evidence,
                         'external_identity_verified': False, 'external_delivery_verified': False}
                return {**data, 'attendee_responses': [*data['attendee_responses'], stamp],
                        'history': [*data['history'], stamp]}
            return meetings._change(object_id, body, 'attendee-response-recorded', change)

    def check(self, row, db, *, require_closed=False):
        def proof(snapshot):
            self.meetings._check_snapshot(row['id'], snapshot, db)
            return {p['sha256'] for p in snapshot['originals']}
        try:
            return validate_acknowledgements(row['data'], proof, require_closed=require_closed)
        except (KeyError, TypeError, ValueError, StopIteration):
            raise Conflict('参会清单、纪要版次或签收依据无法对应；请保留原回复并逐项核对。') from None
