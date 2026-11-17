"""Administrative document custody; never treats filing as legal approval."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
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


def event(action, actor, **details):
    return {'id': str(uuid4()), 'action': action, 'actor': actor,
            'at': datetime.now(timezone.utc).isoformat(), **details}


class DocumentCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    series: str = Field(pattern=r'^TEST-[A-Za-z0-9-]{1,30}$')
    title: str = Field(min_length=2, max_length=120)
    category: Literal['company', 'policy', 'administrative']
    version_label: str = Field(min_length=1, max_length=60)
    previous_id: UUID | None = None
    due: date
    note: str = Field(min_length=2, max_length=500)
    synthetic: Literal[True]


class RealDocumentCreate(DocumentCreate):
    series: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$')
    synthetic: Literal[False]


class DocumentArchive(Command):
    number: str = Field(min_length=2, max_length=80, pattern=r'^[^\r\n/\\]+$')
    location: str = Field(min_length=2, max_length=200)
    original_id: UUID
    retention_until: date
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class DocumentBorrow(Command):
    borrower: str = Field(min_length=2, max_length=100)
    due: date
    evidence: list[UUID] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class DocumentReturn(Command):
    returned_on: date
    evidence: list[UUID] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class RetentionExtend(Command):
    retention_until: date
    evidence: list[UUID] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class Documents:
    kind = 'document_archive'
    domain = 'admin'
    reminder_source_type = 'document'
    reminder_kind = 'document_reminder'

    def __init__(self, service, auth):
        self.store, self.lock, self.today = service.admin, service.lock, service.today
        self.files = RecordEvidence(self.store, self.kind, self.lock, self.upload_guard)
        Body = RealDocumentCreate if self.store.mode == 'production' else DocumentCreate
        r = self.router = APIRouter(prefix='/api/admin/documents', dependencies=[Depends(auth.read)])
        self.files.routes(r, auth)

        @r.get('')
        def records():
            return self.store.list(self.kind)

        @r.post('')
        def create(body: Body, actor=Depends(auth.write)):
            return self.create(body, actor['username'])

        @r.get('/{object_id}')
        def detail(object_id: str):
            with self.lock, self.store.connect() as db:
                row = self.row(object_id, db)
                return {'record': row, 'originals': self.files.metadata(row, db),
                        'check': self.check(row, db)}

        @r.post('/{object_id}/archive')
        def archive(object_id: str, body: DocumentArchive, actor=Depends(auth.write)):
            return self.archive(object_id, body, actor['username'])

        @r.post('/{object_id}/borrow')
        def borrow(object_id: str, body: DocumentBorrow, actor=Depends(auth.write)):
            return self.borrow(object_id, body, actor['username'])

        @r.post('/{object_id}/return')
        def return_file(object_id: str, body: DocumentReturn, actor=Depends(auth.write)):
            return self.return_file(object_id, body, actor['username'])

        @r.post('/{object_id}/retention')
        def retention(object_id: str, body: RetentionExtend, actor=Depends(auth.write)):
            return self.extend_retention(object_id, body, actor['username'])

        @r.get('/{object_id}/archive-package')
        def package(object_id: str):
            with self.lock, self.store.connect() as db:
                row = self.row(object_id, db)
                data = row['data']
                if data['status'] not in {'archived', 'superseded'} or data['borrow']:
                    raise Conflict('文件尚未归档或仍在借阅，请先核对。')
                check = self.check(row, db)
                if check['problems']:
                    raise Conflict(check['problems'][0])
                bundle = ArchiveBundle()
                prefix = 'document/' + object_id + '/'
                bundle.json(prefix + 'record.json', without_bytes(row), 'document-register')
                for ref in data['originals']:
                    meta, raw = self.files.read(object_id, ref, db)
                    bundle.add(prefix + 'originals/' + ref + suffix(meta['filename']), raw,
                               'document-original', filename=meta['filename'])
                rows = [dict(item) for item in db.execute(
                    'SELECT * FROM events WHERE object_id=? ORDER BY seq', (object_id,))]
                bundle.json(prefix + 'events.json', rows, 'document-audit')
                from core import archive_verify
                bundle.add('verify.py', Path(archive_verify.__file__).read_bytes(), 'offline-verifier')
                bundle.sources.append({'domain': 'admin', 'kind': self.kind, 'id': object_id,
                                       'version': row['version'], 'relationship': 'archived-version'})
                raw = bundle.finish(format='admin-document/1', document_id=object_id,
                                    closed_at_export=True)
            return Response(raw, media_type='application/zip', headers={'Cache-Control': 'no-store',
                'Content-Disposition': f'attachment; filename="document-{object_id}.zip"'})

    def row(self, object_id, db):
        return self.files.owner(object_id, db)

    @staticmethod
    def upload_guard(row, db):
        if row['data'].get('document_schema') != 1:
            raise Conflict('旧文件申请没有专用档案信息，请建立新档案。')

    def create(self, body, actor):
        previous = str(body.previous_id) if body.previous_id else None
        data = body.model_dump(mode='json', exclude={'key', 'synthetic'})
        data.update(document_schema=1, previous_id=previous, status='draft', originals=[],
                    archive=None, borrow=None, superseded_by=None,
                    history=[event('created', actor, previous_id=previous, note=body.note)])
        dedupe = 'DOC:' + body.series.casefold() + ':' + body.version_label.casefold()

        def operation(db):
            existing = db.execute('SELECT * FROM records WHERE dedupe=?', (dedupe,)).fetchone()
            if existing:
                return self.store.row(existing)
            if previous:
                old = self.row(previous, db)
                old_data = old['data']
                if (old_data['status'] != 'archived' or old_data['borrow'] or
                        old_data['series'].casefold() != body.series.casefold() or
                        old_data['category'] != body.category or
                        old_data['version_label'].casefold() == body.version_label.casefold()):
                    raise Conflict('请选择同一分类、未借出的当前归档版本，核对新版本号。')
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (object_id, self.kind, 1, encoded(data), dedupe))
            self.store.event(db, object_id, 'created', 1)
            return self.store.get(object_id, db)

        with self.lock:
            return self.store.command(body.key, ['document.create', body.model_dump(mode='json'), actor], operation)

    def _change(self, object_id, body, action, actor, operation):
        def guarded(row, db):
            self.row(object_id, db)
            if row['data'].get('document_schema') != 1:
                raise Conflict('旧文件申请不是专用档案，请新建文件归档记录。')
            return operation(row, db)
        with self.lock:
            return self.store.change(object_id, body.version, 'document.' + action, body.key,
                                     [body.model_dump(mode='json'), actor], guarded)

    def archive(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] != 'draft':
                raise Conflict('这份文件已经归档，请刷新后核对。')
            if body.retention_until < self.today():
                raise ValueError('保留期限不能早于今天。')
            original = self.files.read(object_id, str(body.original_id), db)[0]
            number = body.number.strip()
            if not number:
                raise ValueError('请填写归档编号。')
            for raw in db.execute("SELECT * FROM records WHERE kind IN ('document_archive','seal')"):
                other = self.store.row(raw)
                if other['id'] != object_id and (other['data'].get('archive') or {}).get('number', '').casefold() == number.casefold():
                    raise Conflict('此归档编号已使用，请核对编号。')
            previous = data['previous_id']
            if previous:
                old = self.row(previous, db)
                old_data = deepcopy(old['data'])
                if (old_data['status'] != 'archived' or old_data['borrow'] or
                        old_data['series'].casefold() != data['series'].casefold() or
                        old_data['category'] != data['category']):
                    raise Conflict('上一版已变化或尚未归还，请核对后重新归档。')
                old_data['status'] = 'superseded'
                old_data['superseded_by'] = object_id
                old_data['history'].append(event('superseded', actor, next_id=object_id))
                db.execute('UPDATE records SET version=?,data=? WHERE id=?',
                           (old['version'] + 1, encoded(old_data), previous))
                self.store.event(db, previous, 'document.superseded', old['version'] + 1)
            entry = event('archived', actor, number=number, location=body.location,
                          original_id=original['id'], retention_until=body.retention_until.isoformat(), note=body.note)
            data.update(status='archived', archive=entry, retention_until=entry['retention_until'])
            data['history'].append(deepcopy(entry))
            return data
        return self._change(object_id, body, 'archived', actor, change)

    def borrow(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] != 'archived' or data['borrow']:
                raise Conflict('只能借阅当前已归档且未借出的文件。')
            if body.due < self.today():
                raise ValueError('归还期限不能早于今天。')
            self.files.read(object_id, data['archive']['original_id'], db)
            refs = self.files.check(object_id, [str(v) for v in body.evidence], db)
            if data['archive']['original_id'] in refs:
                raise ValueError('借阅依据请单独上传，不能使用归档原件。')
            entry = event('borrowed', actor, borrower=body.borrower, due=body.due.isoformat(),
                          borrowed_on=self.today().isoformat(), evidence=refs, note=body.note)
            data['borrow'] = entry
            data['history'].append(deepcopy(entry))
            return data
        return self._change(object_id, body, 'borrowed', actor, change)

    def return_file(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            borrowed = data['borrow']
            if data['status'] != 'archived' or not borrowed:
                raise Conflict('没有待归还的当前版本文件。')
            if not date.fromisoformat(borrowed['borrowed_on']) <= body.returned_on <= self.today():
                raise ValueError('实际归还日期不在借阅期间，请核对。')
            refs = self.files.check(object_id, [str(v) for v in body.evidence], db)
            if data['archive']['original_id'] in refs or set(refs) & set(borrowed['evidence']):
                raise ValueError('归还依据请单独上传，不能复用归档原件或借阅记录。')
            data['history'].append(event('returned', actor, borrowed_event=borrowed['id'],
                                         returned_on=body.returned_on.isoformat(), evidence=refs, note=body.note))
            data['borrow'] = None
            return data
        return self._change(object_id, body, 'returned', actor, change)

    def extend_retention(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] not in {'archived', 'superseded'}:
                raise Conflict('请先归档文件，再调整保留期限。')
            if body.retention_until <= date.fromisoformat(data['retention_until']):
                raise ValueError('新的保留期限必须晚于当前期限。')
            refs = self.files.check(object_id, [str(v) for v in body.evidence], db)
            if data['archive']['original_id'] in refs:
                raise ValueError('期限调整依据请单独上传，不能使用归档原件。')
            before = data['retention_until']
            data['retention_until'] = body.retention_until.isoformat()
            data['history'].append(event('retention_extended', actor, previous_until=before,
                                         retention_until=data['retention_until'], evidence=refs, note=body.note))
            return data
        return self._change(object_id, body, 'retention_extended', actor, change)

    def check(self, row, db):
        data = row['data']
        problems = []
        if data.get('document_schema') != 1:
            problems.append('旧文件事项缺少专用档案信息，请新建归档记录。')
        if data['status'] == 'draft':
            problems.append('尚未核对原件及编号归档。')
        if data.get('archive'):
            try:
                self.files.read(row['id'], data['archive']['original_id'], db)
            except (Missing, Conflict, KeyError):
                problems.append('归档原件缺失或损坏，请检查备份。')
        if any('error' in meta for meta in self.files.metadata(row, db)):
            problems.append('历史原件缺失或损坏，请检查备份。')
        return {'current': data['status'] == 'archived' and not problems,
                'problems': problems, 'borrowed': bool(data.get('borrow'))}

    def checks(self):
        result = []
        with self.lock, self.store.connect() as db:
            for raw in db.execute('SELECT * FROM records WHERE kind=? ORDER BY rowid DESC', (self.kind,)):
                row = self.store.row(raw)
                data = row['data']
                checked = self.check(row, db)
                due = data.get('due')
                if checked['problems']:
                    message = checked['problems'][0]
                elif data['borrow']:
                    due = data['borrow']['due']
                    message = '文件借阅中，请核对归还。'
                elif date.fromisoformat(data['retention_until']) <= self.today() + timedelta(days=30):
                    due = data['retention_until']
                    message = '保留期限将到；请决定是否延长并保留依据，不会自动删除。'
                else:
                    continue
                result.append({'id': row['id'], 'kind': 'due', 'due': due,
                               'message': data['title'] + '：' + message})
        return result

    def _lock(self):
        return self.lock

    def _insert(self, db, kind, data):
        ref = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (ref, kind, 1, encoded(data)))
        self.store.event(db, ref, 'created', 1)
        return self.store.get(ref, db)

    def _replace(self, db, row, data, action):
        db.execute('UPDATE records SET version=?,data=? WHERE id=?',
                   (row['version'] + 1, encoded(data), row['id']))
        self.store.event(db, row['id'], action, row['version'] + 1)
        return self.store.get(row['id'], db)

    def reminder_sources(self, db):
        output = []
        for raw in db.execute('SELECT * FROM records WHERE kind=? ORDER BY rowid DESC', (self.kind,)):
            row = self.store.row(raw)
            data = row['data']
            archive = data.get('archive') or {}
            borrow = data.get('borrow') or {}
            checked = self.check(row, db)
            retention = data.get('retention_until') or data['due']
            definitions = [('archive', '核对文件原件并编号归档'),
                           ('return', '核对借阅文件实际归还'),
                           ('retention', '核对文件保留期限'),
                           ('recheck', '核对档案原件完整性')]
            values = {
                'archive': (data['status'] == 'draft', data['due'], data['history'][0]['id']),
                'return': (bool(borrow), borrow.get('due') or data['due'], borrow.get('id')),
                'retention': (data['status'] in {'archived', 'superseded'}, retention, retention),
                'recheck': (bool(archive and checked['problems']), self.today().isoformat(), checked['problems']),
            }
            steps = {}
            for key, _ in definitions:
                pending, due, cycle = values[key]
                step = {'due': due, 'status': 'pending' if pending else 'done',
                        'history': [], 'cycle': cycle}
                if key == 'retention' and pending:
                    step['notify_on'] = (date.fromisoformat(due) - timedelta(days=30)).isoformat()
                steps[key] = step
            output.append({'id': row['id'], 'data': {'title': data['title'], 'status': 'active',
                'definition': {'steps': [{'key': key, 'title': title} for key, title in definitions]},
                'steps': steps, 'history': []}})
        return output
