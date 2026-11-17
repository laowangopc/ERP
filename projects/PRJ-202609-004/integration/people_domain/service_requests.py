"""Administrative repairs and service requests with independent human acceptance.

An accepted request is immutable. A recurring issue is a new request linked to
the accepted predecessor; it never overwrites the prior work or acceptance.
"""

from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import Field

from core.archive_bundle import ArchiveBundle, suffix, without_bytes
from core.contracts import Command, Input
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded


def event(actor, action, **details):
    return {'actor': actor, 'action': action, 'at': datetime.now(timezone.utc).isoformat(), **details}


class RequestCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r'^TEST-[A-Za-z0-9-]{1,30}$')
    request_type: Literal['repair', 'service']
    title: str = Field(min_length=2, max_length=120)
    location: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=5, max_length=2000)
    requester: str = Field(min_length=2, max_length=80)
    acceptance_criteria: str = Field(min_length=5, max_length=1000)
    due: date
    recurrence_of: UUID | None = None
    synthetic: Literal[True]


class RealRequestCreate(RequestCreate):
    code: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    synthetic: Literal[False]


class RequestAssign(Command):
    assignee: str = Field(min_length=2, max_length=80)
    provider: str = Field(min_length=2, max_length=120)
    planned_due: date
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class RequestProgress(Command):
    update: str = Field(min_length=2, max_length=2000)
    occurred_on: date
    confirmed: Literal[True]


class RequestResult(Command):
    summary: str = Field(min_length=5, max_length=2000)
    result_reference: str = Field(min_length=2, max_length=300)
    completed_on: date
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=20)
    confirmed: Literal[True]


class RequestReview(Command):
    decision: Literal['accept', 'return']
    outcome: str = Field(min_length=2, max_length=2000)
    evidence_reference: str = Field(min_length=2, max_length=300)
    confirmed: Literal[True]


class RequestCancel(Command):
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class ServiceRequests:
    domain = 'admin'
    reminder_source_type = 'service_request'
    reminder_kind = 'service_request_reminder'
    kind = 'service_request'

    def __init__(self, host, auth):
        self.host, self.store, self.lock, self.today = host, host.admin, host.lock, host.today
        self.files = RecordEvidence(self.store, self.kind, self.lock, upload_guard=self._upload_guard)
        self.router = APIRouter(prefix='/api/admin/service-requests', dependencies=[Depends(auth.read)])
        self.files.routes(self.router, auth)
        body_type = RealRequestCreate if self.store.mode == 'production' else RequestCreate
        r = self.router

        @r.get('')
        def list_requests():
            return self.store.list(self.kind)

        @r.post('')
        def create(body: body_type, identity=Depends(auth.write)):
            return self.create(body, identity['username'])

        @r.get('/{object_id}')
        def get(object_id: str):
            return self.request(object_id)

        @r.get('/{object_id}/evidence')
        def evidence(object_id: str):
            with self.lock, self.store.connect() as db:
                row = self.request(object_id, db)
                return self.files.metadata(row, db)

        @r.get('/{object_id}/recurrences')
        def recurrences(object_id: str):
            with self.lock, self.store.connect() as db:
                self.request(object_id, db)
                return [self.store.row(raw) for raw in db.execute(
                    "SELECT * FROM records WHERE kind='service_request' AND json_extract(data,'$.recurrence_of')=? ORDER BY rowid DESC",
                    (object_id,))]

        @r.post('/{object_id}/assign')
        def assign(object_id: str, body: RequestAssign, identity=Depends(auth.write)):
            return self.assign(object_id, body, identity['username'])

        @r.post('/{object_id}/progress')
        def progress(object_id: str, body: RequestProgress, identity=Depends(auth.write)):
            return self.progress(object_id, body, identity['username'])

        @r.post('/{object_id}/result')
        def result(object_id: str, body: RequestResult, identity=Depends(auth.write)):
            return self.result(object_id, body, identity['username'])

        @r.post('/{object_id}/review')
        def review(object_id: str, body: RequestReview, identity=Depends(auth.write)):
            return self.review(object_id, body, identity['username'])

        @r.post('/{object_id}/cancel')
        def cancel(object_id: str, body: RequestCancel, identity=Depends(auth.write)):
            return self.cancel(object_id, body, identity['username'])

        @r.get('/{object_id}/export')
        def export(object_id: str):
            with self.lock, self.store.connect() as db:
                row = self.request(object_id, db)
                payload = {'format': 'admin-service-request/1', 'domain': 'admin', 'record': row,
                           'events': self._events(object_id, db),
                           'originals': self.files.metadata(row, db)}
                return {'payload': payload, 'sha256': sha256(encoded(payload).encode('utf-8')).hexdigest()}

        @r.get('/{object_id}/archive-package')
        def package(object_id: str):
            with self.lock, self.store.connect() as db:
                row = self.request(object_id, db)
                if row['data']['status'] != 'accepted':
                    raise Conflict('请先完成处理和本人验收，再下载办结资料。')
                bundle = ArchiveBundle()
                prefix = 'service-request/' + object_id + '/'
                bundle.json(prefix + 'record.json', without_bytes(row), 'service-request-register')
                bundle.json(prefix + 'events.json', self._events(object_id, db), 'service-request-audit')
                for ref in row['data']['originals']:
                    meta, raw = self.files.read(object_id, ref, db)
                    bundle.add(prefix + 'originals/' + ref + suffix(meta['filename']), raw,
                               'service-request-original', filename=meta['filename'])
                from core import archive_verify
                bundle.add('verify.py', Path(archive_verify.__file__).read_bytes(), 'offline-verifier')
                bundle.sources.append({'domain': 'admin', 'kind': self.kind, 'id': object_id,
                                       'version': row['version'], 'relationship': 'accepted-request'})
                if row['data']['recurrence_of']:
                    bundle.sources.append({'domain': 'admin', 'kind': self.kind,
                                           'id': row['data']['recurrence_of'], 'relationship': 'prior-accepted-request'})
                raw = bundle.finish(format='admin-service-request/1', request_id=object_id,
                                    closed_at_export=True)
            return Response(raw, media_type='application/zip', headers={'Cache-Control': 'no-store',
                'Content-Disposition': f'attachment; filename="service-request-{object_id}.zip"'})

    def request(self, object_id, db=None):
        row = self.store.get(object_id, db)
        if row['kind'] != self.kind or row['data'].get('service_request_schema') != 1:
            raise Missing('未找到这条报修或服务请求，请刷新列表。')
        return row

    @staticmethod
    def _events(object_id, db):
        return [dict(raw) for raw in db.execute(
            'SELECT * FROM events WHERE object_id=? ORDER BY seq', (object_id,))]

    def _insert(self, db, kind, data):
        object_id = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',
                   (object_id, kind, 1, encoded(data)))
        self.store.event(db, object_id, 'created', 1)
        return self.store.get(object_id, db)

    def _replace(self, db, row, data, action):
        db.execute('UPDATE records SET version=?,data=? WHERE id=?',
                   (row['version'] + 1, encoded(data), row['id']))
        self.store.event(db, row['id'], action, row['version'] + 1)
        return self.store.get(row['id'], db)

    @staticmethod
    def _upload_guard(row, db):
        if row['data'].get('service_request_schema') != 1 or row['data']['status'] in {'accepted', 'cancelled'}:
            raise Conflict('这条请求已结束；如问题再次发生，请新建并关联原记录。')

    def create(self, body, actor):
        initial = body.model_dump(mode='json', exclude={'key', 'synthetic'})

        def operation(db):
            for raw in db.execute("SELECT * FROM records WHERE json_extract(data,'$.code') IS NOT NULL"):
                existing = self.store.row(raw)
                if existing['data']['code'].casefold() == body.code.casefold():
                    raise Conflict('这个事项编号已使用，请打开原记录或换一个编号。')
            if body.recurrence_of:
                prior = self.request(str(body.recurrence_of), db)
                if prior['data']['status'] != 'accepted' or prior['data']['request_type'] != body.request_type:
                    raise Conflict('只能关联同类且已验收的旧请求，请重新选择。')
            data = {**initial, 'service_request_schema': 1, 'status': 'reported',
                    'created_on': self.today().isoformat(), 'assigned_to': None,
                    'provider': None, 'planned_due': None, 'progress': [], 'rounds': [],
                    'originals': [], 'history': [event(actor, 'created')]}
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (object_id, self.kind, 1, encoded(data), body.code))
            self.store.event(db, object_id, 'created', 1)
            return self.request(object_id, db)

        with self.lock:
            return self.store.command(body.key, ['service-request.create', initial, actor], operation)

    def _change(self, object_id, body, action, actor, change):
        def typed_change(row, db):
            self.request(object_id, db)
            return change(row['data'], db)
        with self.lock:
            return self.store.change(object_id, body.version, action, body.key,
                                     [body.model_dump(mode='json'), actor], typed_change)

    def assign(self, object_id, body, actor):
        def change(data, _db):
            if data['status'] not in {'reported', 'assigned', 'working'}:
                raise Conflict('这条请求当前不能重新指派，请核对处理状态。')
            history = [*data['history'], event(actor, 'assigned', assignee=body.assignee,
                        provider=body.provider, planned_due=body.planned_due.isoformat(), note=body.note)]
            return {**data, 'status': 'working' if data['progress'] else 'assigned',
                    'assigned_to': body.assignee, 'provider': body.provider,
                    'planned_due': body.planned_due.isoformat(), 'history': history}
        return self._change(object_id, body, 'service-request.assigned', actor, change)

    def progress(self, object_id, body, actor):
        def change(data, _db):
            if data['status'] not in {'assigned', 'working'}:
                raise Conflict('请先指派处理人，才能登记处理进展。')
            if body.occurred_on > self.today():
                raise ValueError('处理日期尚未到，请核对后重试。')
            entry = event(actor, 'progress-recorded', occurred_on=body.occurred_on.isoformat(), text=body.update)
            return {**data, 'status': 'working', 'progress': [*data['progress'], entry],
                    'history': [*data['history'], entry]}
        return self._change(object_id, body, 'service-request.progress', actor, change)

    def result(self, object_id, body, actor):
        def change(data, db):
            if data['status'] not in {'assigned', 'working'}:
                raise Conflict('这条请求当前不能提交处理结果，请核对状态。')
            previous_count = data['rounds'][-1]['progress_count'] if data['rounds'] else 0
            if len(data['progress']) <= previous_count:
                raise Conflict('请先登记本轮实际处理进展，再提交验收。')
            if body.completed_on > self.today():
                raise ValueError('完成日期尚未到，请核对后重试。')
            evidence = self.files.check(object_id, body.evidence_ids, db) if body.evidence_ids else []
            entry = event(actor, 'result-submitted', summary=body.summary,
                          result_reference=body.result_reference,
                          completed_on=body.completed_on.isoformat(), evidence_ids=evidence)
            round_item = {'id': str(uuid4()), 'result': entry, 'progress_count': len(data['progress']),
                          'review': None}
            return {**data, 'status': 'awaiting_acceptance', 'rounds': [*data['rounds'], round_item],
                    'history': [*data['history'], entry]}
        return self._change(object_id, body, 'service-request.result', actor, change)

    def review(self, object_id, body, actor):
        def change(data, _db):
            if data['status'] != 'awaiting_acceptance' or not data['rounds'] or data['rounds'][-1]['review']:
                raise Conflict('请先核对本轮处理结果，再作验收决定。')
            entry = event(actor, 'review-' + body.decision, outcome=body.outcome,
                          evidence_reference=body.evidence_reference)
            rounds = [*data['rounds']]
            rounds[-1] = {**rounds[-1], 'review': {**entry, 'decision': body.decision}}
            return {**data, 'status': 'accepted' if body.decision == 'accept' else 'working',
                    'rounds': rounds, 'history': [*data['history'], entry]}
        return self._change(object_id, body, 'service-request.review.' + body.decision, actor, change)

    def cancel(self, object_id, body, actor):
        def change(data, _db):
            if data['status'] in {'accepted', 'cancelled'}:
                raise Conflict('这条请求已结束，不能再取消；如问题复发请新建。')
            entry = event(actor, 'cancelled', reason=body.reason)
            rounds = [*data['rounds']]
            if data['status'] == 'awaiting_acceptance' and rounds:
                rounds[-1] = {**rounds[-1], 'review': {**entry, 'decision': 'cancelled'}}
            return {**data, 'status': 'cancelled', 'rounds': rounds,
                    'history': [*data['history'], entry]}
        return self._change(object_id, body, 'service-request.cancelled', actor, change)

    def checks(self):
        result = []
        for row in self.store.list(self.kind):
            data = row['data']
            due = data['planned_due'] or data['due']
            if data['status'] == 'reported':
                message = '请指派处理人，并明确完成期限。'
            elif data['status'] in {'assigned', 'working'} and date.fromisoformat(due) <= self.today():
                message = '处理期限已到，请跟进并登记实际结果。'
            elif data['status'] == 'awaiting_acceptance':
                message = '处理结果待验收，请对照标准核对。'
            else:
                continue
            result.append({'id': row['id'], 'kind': 'due', 'due': due,
                           'message': data['title'] + '：' + message})
        return result

    def reminder_sources(self, db):
        sources = []
        for raw in db.execute("SELECT * FROM records WHERE kind='service_request' ORDER BY rowid DESC"):
            row = self.store.row(raw)
            data = row['data']
            latest = data['rounds'][-1] if data['rounds'] else None
            entries = [
                ('assign', '指派报修或服务请求', data['created_on'], data['status'] == 'reported', 1),
                ('work', '跟进处理并登记结果', data['planned_due'] or data['due'],
                 data['status'] in {'assigned', 'working'}, len(data['rounds'])),
                ('accept', '对照标准验收处理结果',
                 latest['result']['completed_on'] if latest else data['due'],
                 data['status'] == 'awaiting_acceptance', latest['id'] if latest else ''),
            ]
            states = {name: {'due': due, 'status': 'pending' if pending else 'done',
                             'history': [], 'cycle': cycle}
                      for name, _title, due, pending, cycle in entries}
            sources.append({'id': row['id'], 'data': {
                'title': data['title'],
                'status': 'completed' if data['status'] in {'accepted', 'cancelled'} else 'active',
                'definition': {'steps': [{'key': name, 'title': title}
                                         for name, title, *_ in entries]},
                'steps': states,
                'history': [{'action': 'reopen'} for item in data['history']
                            if item['action'] == 'review-return'],
            }})
        return sources
