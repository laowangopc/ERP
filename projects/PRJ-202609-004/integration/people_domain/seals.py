"""Human-controlled seal register. A record is evidence of offline work, not a stamp."""
import base64
from copy import deepcopy
from datetime import date, datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import Field, model_validator

from core.archive_bundle import ArchiveBundle, suffix, without_bytes
from core.contracts import Command, Input
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def event(action, actor, **values):
    return {'event_id': str(uuid4()), 'action': action, 'actor': actor,
            'at': datetime.now(timezone.utc).isoformat(), **values}


class SealApplication(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r'^TEST-[A-Za-z0-9-]{1,30}$')
    title: str = Field(min_length=2, max_length=120)
    due: date
    seal_name: str = Field(min_length=2, max_length=100)
    purpose: str = Field(min_length=2, max_length=500)
    copies: int = Field(ge=1, le=100)
    document_version: str = Field(min_length=1, max_length=100)
    contract_id: UUID | None = None
    exceptional: bool = False
    exception_reason: str | None = Field(default=None, min_length=2, max_length=1000)
    synthetic: Literal[True]

    @model_validator(mode='after')
    def exception_detail(self):
        if self.exceptional != (self.exception_reason is not None):
            raise ValueError('例外用印请填写原因；普通用印不需要例外原因。')
        return self


class RealSealApplication(SealApplication):
    code: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    synthetic: Literal[False]


class SealDecision(Command):
    action: Literal['approve', 'reject']
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]
    document_original_id: UUID | None = None
    authorization_evidence: list[UUID] = Field(default_factory=list, max_length=20)
    authorization_reference: str | None = Field(default=None, min_length=2, max_length=300)
    escalation_reference: str | None = Field(default=None, min_length=2, max_length=300)


class SealResult(Command):
    used_on: date
    used_copies: int = Field(ge=1, le=100)
    result_evidence: list[UUID] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class SealArchive(Command):
    number: str = Field(min_length=2, max_length=80, pattern=r'^[^\r\n/\\]+$')
    location: str = Field(min_length=2, max_length=200)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class SealBorrow(Command):
    borrower: str = Field(min_length=2, max_length=100)
    due: date
    evidence: list[UUID] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class SealReturn(Command):
    returned_on: date
    evidence: list[UUID] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class SealCancel(Command):
    note: str = Field(min_length=2, max_length=1000)
    evidence: list[UUID] = Field(default_factory=list, max_length=20)
    confirmed: Literal[True]


class Seals:
    """Owns only seal records; reads legal contracts through a shared business lock."""
    reminder_source_type = 'seal'
    reminder_kind = 'seal_reminder'
    domain = 'admin'

    def __init__(self, service, auth):
        self.service, self.store, self.lock, self.today = service, service.admin, service.lock, service.today
        self.legal = None  # Wired by the workbench after both domains exist.
        self.files = RecordEvidence(self.store, 'seal', self.lock, self.upload_guard)
        Body = RealSealApplication if self.store.mode == 'production' else SealApplication
        r = self.router = APIRouter(prefix='/api/admin/seals', dependencies=[Depends(auth.read)])
        self.files.routes(r, auth)

        @r.get('')
        def records():
            return self.store.list('seal')

        @r.get('/options')
        def options(contract_id: UUID):
            items = []
            with self.lock, self.store.connect() as db:
                for raw in db.execute("SELECT * FROM records WHERE kind='seal' ORDER BY rowid DESC"):
                    row = self.store.row(raw)
                    binding = row['data'].get('contract_binding')
                    if not binding or binding['contract_id'] != str(contract_id):
                        continue
                    check = self.status(row, db)
                    items.append({'id': row['id'], 'title': row['data']['title'], 'code': row['data']['code'],
                                  'used_on': (row['data'].get('result') or {}).get('used_on'),
                                  'current': check['current'], 'problems': check['problems']})
            return {'items': items}

        @r.post('')
        def create(body: Body, actor=Depends(auth.write)):
            return self.create(body, actor['username'])

        @r.get('/{object_id}')
        def detail(object_id: str):
            with self.lock, self.store.connect() as db:
                row = self.row(object_id, db)
                return {'record': row, 'originals': self.files.metadata(row, db), 'check': self.status(row, db)}

        @r.post('/{object_id}/decision')
        def decide(object_id: str, body: SealDecision, actor=Depends(auth.write)):
            return self.decide(object_id, body, actor['username'])

        @r.post('/{object_id}/result')
        def result(object_id: str, body: SealResult, actor=Depends(auth.write)):
            return self.result(object_id, body, actor['username'])

        @r.post('/{object_id}/archive')
        def archive(object_id: str, body: SealArchive, actor=Depends(auth.write)):
            return self.archive(object_id, body, actor['username'])

        @r.post('/{object_id}/borrow')
        def borrow(object_id: str, body: SealBorrow, actor=Depends(auth.write)):
            return self.borrow(object_id, body, actor['username'])

        @r.post('/{object_id}/return')
        def return_file(object_id: str, body: SealReturn, actor=Depends(auth.write)):
            return self.return_file(object_id, body, actor['username'])

        @r.post('/{object_id}/cancel')
        def cancel(object_id: str, body: SealCancel, actor=Depends(auth.write)):
            return self.cancel(object_id, body, actor['username'])

        @r.get('/{object_id}/archive-package')
        def package(object_id: str):
            with self.lock:
                with self.store.connect() as db:
                    row = self.row(object_id, db)
                    if row['data']['status'] != 'archived' or row['data'].get('borrow'):
                        raise Conflict('文件尚未完成归档或仍在借阅，请先核对。')
                    self.require_current(row, db)
                bundle = ArchiveBundle()
                self.collect(bundle, object_id)
                from core import archive_verify
                from pathlib import Path
                bundle.add('verify.py', Path(archive_verify.__file__).read_bytes(), 'offline-verifier')
                raw = bundle.finish(format='seal-file/1', seal_id=object_id, closed_at_export=True)
            return Response(raw, media_type='application/zip', headers={'Cache-Control': 'no-store',
                'Content-Disposition': f'attachment; filename="seal-{object_id}.zip"'})

    def row(self, object_id, db):
        return self.files.owner(object_id, db)

    def upload_guard(self, row, db):
        if row['data'].get('seal_schema') != 1 or row['data']['status'] in {'rejected', 'cancelled', 'revoked'}:
            raise Conflict('旧用印记录或已结束申请不能补传原件，请新建专用用印申请。')

    def binding(self, contract_id):
        if not self.legal:
            raise Conflict('合同资料暂不可核对，请稍后重试。')
        with self.legal.store.connect() as db:
            row = self.legal.milestones.contract(str(contract_id), db)
            if row['data']['status'] != 'active':
                raise Conflict('请选择当前已确认且未办结的合同版本。')
            self.legal.milestones.source(row)
            return self.binding_snapshot(row)

    @staticmethod
    def binding_snapshot(row):
        data = row['data']
        doc = data.get('source_document')
        value = {'contract_id': row['id'], 'source_sha256': data['source_sha256'],
                 'fields': data['fields'], 'review': data['review'],
                 'document_sha256': doc['sha256'] if doc else None}
        return {**value, 'fingerprint': digest(value)}

    def binding_check(self, binding, contract_row=None):
        if not binding:
            return []
        if not self.legal:
            return ['合同资料暂不可核对，请检查工作台。']
        try:
            if contract_row is None:
                with self.legal.store.connect() as db:
                    row = self.legal.milestones.contract(binding['contract_id'], db)
            else:
                row = contract_row
            if row['id'] != binding['contract_id']:
                return ['用印记录不属于当前合同，请重新核对。']
            self.legal.milestones.source(row)
            if row['data']['status'] not in {'active', 'completed', 'archived'}:
                return ['关联合同已被新版本替代，请重新申请用印。']
            if self.binding_snapshot(row) != binding:
                return ['关联合同的原文或已确认信息发生变化，请重新申请用印。']
        except (Conflict, Missing, ValueError, KeyError, TypeError):
            return ['关联合同资料缺失或损坏，请核对后重新申请。']
        return []

    def create(self, body, actor):
        with self.lock:
            binding = self.binding(body.contract_id) if body.contract_id else None
            data = body.model_dump(mode='json', exclude={'key', 'synthetic', 'contract_id'})
            data.update(status='requested', seal_schema=1, contract_binding=binding,
                        originals=[], approval=None, result=None, archive=None, borrow=None,
                        requested_on=self.today().isoformat(),
                        history=[event('requested', actor, contract_binding=binding)])
            return self.store.create('seal', data, body.key, dedupe=body.code)

    def _change(self, object_id, body, action, actor, operation):
        def guarded(row, db):
            self.row(object_id, db)
            if row['data'].get('seal_schema') != 1:
                raise Conflict('旧用印记录只有通用申请信息，请新建专用用印申请。')
            return operation(row, db)
        with self.lock:
            return self.store.change(object_id, body.version, 'seal.' + action, body.key,
                [body.model_dump(mode='json'), actor], guarded)

    def decide(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] != 'requested':
                raise Conflict('该用印申请已处理，请刷新后核对。')
            if body.action == 'reject':
                entry = event('rejected', actor, note=body.note)
                data.update(status='rejected', history=[*data['history'], entry])
                return data
            if not body.document_original_id or not body.authorization_reference or not body.authorization_evidence:
                raise ValueError('批准前请核对待用印文件、授权记录和授权依据。')
            if data['exceptional'] and not body.escalation_reference:
                raise ValueError('例外用印须登记升级核准的编号或出处。')
            if not data['exceptional'] and body.escalation_reference:
                raise ValueError('普通用印无需填写例外升级核准。')
            if self.binding_check(data['contract_binding']):
                raise Conflict(self.binding_check(data['contract_binding'])[0])
            document = self.files.read(object_id, str(body.document_original_id), db)[0]
            basis = self.files.check(object_id, [str(v) for v in body.authorization_evidence], db)
            if document['id'] in basis:
                raise ValueError('待用印文件与授权依据请分别上传并核对。')
            entry = event('approved', actor, note=body.note, document_original_id=document['id'],
                authorization_evidence=basis, authorization_reference=body.authorization_reference,
                escalation_reference=body.escalation_reference)
            data.update(status='approved', approval=entry, history=[*data['history'], deepcopy(entry)])
            return data
        return self._change(object_id, body, body.action, actor, change)

    def result(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] != 'approved':
                raise Conflict('请先核对并批准申请，再登记线下用印结果。')
            problems = self.binding_check(data['contract_binding'])
            if problems:
                raise Conflict(problems[0])
            if body.used_on > self.today() or body.used_copies > data['copies']:
                raise ValueError('实际日期或份数与申请不符，请核对后保存。')
            if body.used_on < date.fromisoformat(data['requested_on']):
                raise ValueError('实际用印日期不能早于申请日期。')
            self.files.read(object_id, data['approval']['document_original_id'], db)
            self.files.check(object_id, data['approval']['authorization_evidence'], db)
            refs = self.files.check(object_id, [str(v) for v in body.result_evidence], db)
            if data['approval']['document_original_id'] in refs or set(refs) & set(data['approval']['authorization_evidence']):
                raise ValueError('实际用印结果请上传独立原件，不能复用申请或授权附件。')
            entry = event('used', actor, used_on=body.used_on.isoformat(), used_copies=body.used_copies,
                          result_evidence=refs, note=body.note)
            data.update(status='completed', result=entry, history=[*data['history'], deepcopy(entry)])
            candidate = {'id': row['id'], 'data': data}
            data['result']['fingerprint'] = digest(self.snapshot(candidate, db))
            data['history'][-1] = deepcopy(data['result'])
            return data
        return self._change(object_id, body, 'used', actor, change)

    def archive(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] != 'completed':
                raise Conflict('请先登记线下用印结果，再办理文件归档。')
            self.require_current(row, db)
            normalized = body.number.strip().casefold()
            if not normalized:
                raise ValueError('请填写归档编号。')
            for record in db.execute("SELECT id,data FROM records WHERE kind IN ('seal','document_archive')"):
                other = self.store.row({'id': record['id'], 'kind': 'seal', 'version': 1,
                                        'data': record['data']})
                if other['id'] != object_id and (other['data'].get('archive') or {}).get('number', '').casefold() == normalized:
                    raise Conflict('此归档编号已使用，请核对编号。')
            entry = event('archived', actor, number=body.number.strip(), location=body.location,
                          note=body.note)
            data.update(status='archived', archive=entry, history=[*data['history'], deepcopy(entry)])
            return data
        return self._change(object_id, body, 'archived', actor, change)

    def borrow(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] != 'archived' or data['borrow']:
                raise Conflict('文件未归档或正在借阅，请先核对。')
            self.require_current(row, db)
            if body.due < self.today():
                raise ValueError('借阅归还日期不能早于今天。')
            refs = self.files.check(object_id, [str(v) for v in body.evidence], db)
            entry = event('borrowed', actor, borrowed_on=self.today().isoformat(),
                          borrower=body.borrower, due=body.due.isoformat(),
                          evidence=refs, note=body.note)
            data.update(borrow=entry, history=[*data['history'], deepcopy(entry)])
            return data
        return self._change(object_id, body, 'borrowed', actor, change)

    def return_file(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] != 'archived' or not data['borrow']:
                raise Conflict('这份文件没有待归还的借阅记录。')
            if body.returned_on > self.today() or body.returned_on < date.fromisoformat(data['borrow']['borrowed_on']):
                raise ValueError('实际归还日期不在借阅期间，请核对。')
            refs = self.files.check(object_id, [str(v) for v in body.evidence], db)
            entry = event('returned', actor, borrowed_event=data['borrow']['event_id'],
                          returned_on=body.returned_on.isoformat(), evidence=refs, note=body.note)
            data.update(borrow=None, history=[*data['history'], deepcopy(entry)])
            return data
        return self._change(object_id, body, 'returned', actor, change)

    def cancel(self, object_id, body, actor):
        def change(row, db):
            data = deepcopy(row['data'])
            if data['status'] not in {'requested', 'approved', 'completed', 'archived'}:
                raise Conflict('此申请已结束，无需重复撤回。')
            if data.get('borrow'):
                raise Conflict('原件仍在借阅，请先核对并登记归还。')
            refs = self.files.check(object_id, [str(v) for v in body.evidence], db) if body.evidence else []
            next_status = 'revoked' if data['status'] in {'completed', 'archived'} else 'cancelled'
            entry = event(next_status, actor, previous_status=data['status'], note=body.note, evidence=refs)
            data.update(status=next_status, history=[*data['history'], deepcopy(entry)])
            return data
        return self._change(object_id, body, 'cancelled', actor, change)

    def snapshot(self, row, db):
        data = row['data']
        approval, result = data['approval'], data['result']
        refs = [approval['document_original_id'], *approval['authorization_evidence'],
                *result['result_evidence']]
        originals = []
        for ref in refs:
            meta, _ = self.files.read(row['id'], ref, db)
            originals.append({key: meta[key] for key in ('id', 'owner_id', 'sha256', 'size', 'filename')})
        return {'seal_id': row['id'], 'code': data['code'], 'seal_name': data['seal_name'],
                'purpose': data['purpose'], 'copies': data['copies'],
                'document_version': data['document_version'], 'contract_binding': data['contract_binding'],
                'exceptional': data['exceptional'], 'exception_reason': data['exception_reason'],
                'approval': {k: v for k, v in approval.items() if k != 'fingerprint'},
                'result': {k: v for k, v in result.items() if k != 'fingerprint'}, 'originals': originals}

    def status(self, row, db, contract_row=None):
        data = row['data']
        if data.get('seal_schema') != 1:
            return {'current': False, 'fingerprint': None, 'problems': ['旧用印申请缺少专用核对资料，请新建申请。']}
        problems = self.binding_check(data['contract_binding'], contract_row)
        if data['status'] not in {'completed', 'archived'}:
            problems.append({'requested': '请先上传待用印文件和授权依据，再核对批准。', 'approved': '尚未登记线下用印结果。',
                'rejected': '用印申请已驳回。', 'cancelled': '用印申请已取消。',
                'revoked': '用印结果已撤回。'}.get(data['status'], '用印状态需要核对。'))
        fingerprint = None
        if data.get('approval') and data.get('result'):
            try:
                fingerprint = digest(self.snapshot(row, db))
                if fingerprint != data['result']['fingerprint']:
                    problems.append('用印依据或登记结果发生变化，请核对历史并重新办理。')
            except (Conflict, Missing, ValueError, KeyError, TypeError):
                problems.append('用印原件缺失或损坏，请检查备份后重新办理。')
        if any('error' in meta for meta in self.files.metadata(row, db)):
            problems.append('有历史原件缺失或损坏，请检查备份。')
        return {'current': not problems, 'fingerprint': fingerprint if not problems else None,
                'problems': problems, 'result_event': data.get('result', {}).get('event_id') if data.get('result') else None}

    def require_current(self, row, db, contract_row=None):
        result = self.status(row, db, contract_row)
        if not result['current']:
            raise Conflict(result['problems'][0])
        return result

    def require_contract(self, seal_id, contract_id, contract_row=None):
        with self.lock, self.store.connect() as db:
            row = self.row(seal_id, db)
            binding = row['data'].get('contract_binding')
            if not binding or binding['contract_id'] != str(contract_id):
                raise Conflict('这条用印结果不属于当前合同，请重新选择。')
            return self.require_current(row, db, contract_row)

    def checks(self):
        output = []
        with self.lock, self.store.connect() as db:
            for raw in db.execute("SELECT * FROM records WHERE kind='seal' ORDER BY rowid DESC"):
                row = self.store.row(raw)
                data = row['data']
                if data.get('seal_schema') != 1:
                    message = '旧申请资料不完整；如需证明用印，请新建专用申请。'
                elif data['status'] in {'rejected', 'cancelled'}:
                    continue
                elif data['status'] == 'revoked':
                    message = '用印结果已撤回；关联合同如需继续办理，请重新申请并核对签署记录。'
                else:
                    check = self.status(row, db)
                    if data['status'] == 'archived' and check['current'] and not data.get('borrow'):
                        continue
                    if data.get('borrow'):
                        message = '文件借阅中，请按归还日期跟进。'
                    elif check['problems']:
                        message = check['problems'][0]
                    else:
                        message = '线下用印已登记，请编号归档。'
                output.append({'id': row['id'], 'kind': 'review', 'due': data.get('due'),
                               'message': data['title'] + '：' + message})
        return output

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
        sources = []
        for raw in db.execute("SELECT * FROM records WHERE kind='seal' ORDER BY rowid DESC"):
            row = self.store.row(raw)
            d = row['data']
            if d.get('seal_schema') != 1:
                continue
            check = self.status(row, db)
            status = d['status']
            pending = {
                'approval': status == 'requested',
                'use': status == 'approved',
                'archive': status == 'completed' and check['current'],
                'return': status == 'archived' and bool(d.get('borrow')),
                'recheck': status in {'completed', 'archived'} and not check['current'],
            }
            titles = {'approval': '核对用印文件与授权', 'use': '登记线下用印结果',
                      'archive': '编号归档用印原件', 'return': '核对借阅原件归还',
                      'recheck': '重新核对用印结果与关联合同'}
            borrowed = d.get('borrow') or next((h for h in reversed(d['history']) if h['action'] == 'borrowed'), None)
            due = {'approval': d['due'], 'use': d['due'],
                   'archive': (d.get('result') or {}).get('used_on') or d['due'],
                   'return': (borrowed or {}).get('due') or d['due'],
                   'recheck': (d.get('result') or {}).get('used_on') or d['due']}
            cycle = {'approval': d['history'][0]['event_id'],
                     'use': (d.get('approval') or {}).get('event_id'),
                     'archive': (d.get('result') or {}).get('event_id'),
                     'return': (borrowed or {}).get('event_id'),
                     'recheck': check['problems']}
            steps = [{'key': key, 'title': title} for key, title in titles.items()]
            states = {key: {'due': due[key], 'status': 'pending' if pending[key] else 'done',
                            'history': [], 'cycle': cycle[key]} for key in titles}
            sources.append({'id': row['id'], 'data': {'title': d['title'],
                'status': 'cancelled' if status in {'rejected', 'cancelled', 'revoked'} else 'active',
                'definition': {'steps': steps}, 'steps': states, 'history': []}})
        return sources

    def collect(self, bundle, object_id):
        with self.lock, self.store.connect() as db:
            row = self.row(object_id, db)
            check = self.require_current(row, db)
            prefix = 'seal/' + object_id + '/'
            bundle.json(prefix + 'record.json', without_bytes(row), 'seal-register')
            for ref in row['data']['originals']:
                meta, raw = self.files.read(object_id, ref, db)
                bundle.add(prefix + 'originals/' + ref + suffix(meta['filename']), raw,
                           'seal-original', filename=meta['filename'])
            events = [dict(item) for item in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (object_id,))]
            bundle.json(prefix + 'events.json', events, 'seal-audit')
            binding = row['data']['contract_binding']
        if binding:
            with self.legal.store.connect() as db:
                contract = self.legal.milestones.contract(binding['contract_id'], db)
                self.legal.milestones.source(contract)
                bundle.json(prefix + 'contract/record.json', without_bytes(contract), 'linked-contract')
                bundle.add(prefix + 'contract/source.txt', contract['data']['source'].encode('utf-8'), 'linked-contract-text')
                doc = contract['data'].get('source_document')
                if doc:
                    bundle.add(prefix + 'contract/original' + suffix(doc['filename']),
                        base64.b64decode(doc['content_base64'], validate=True), 'linked-contract-original')
        bundle.guard(lambda: self.current_snapshot(object_id), check['fingerprint'])
        bundle.sources.append({'domain': 'admin', 'kind': 'seal', 'id': object_id,
                               'version': row['version'], 'relationship': 'contract-seal' if binding else 'document-seal'})

    def current_snapshot(self, object_id):
        with self.lock, self.store.connect() as db:
            row = self.row(object_id, db)
            return self.require_current(row, db)['fingerprint']
