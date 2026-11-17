"""Human-approved employment facts and originals; no legal decision or payroll action."""
import base64
from copy import deepcopy
from datetime import datetime, date, timezone, timedelta
from hashlib import sha256
from typing import Literal
from uuid import uuid4, UUID
from urllib.parse import unquote, quote

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, model_validator, ValidationError
from starlette.concurrency import run_in_threadpool
from core.contracts import Command
from core import people_authority as office_access
from core.store import Conflict, Missing, encoded
from core.workflow_files import validate_file, MAX_FILE_BYTES, MAX_CASE_BYTES


def now():
    return datetime.now(timezone.utc).isoformat()


class EvidenceDecision(Command):
    effective_on: date
    note: str = Field(min_length=2, max_length=1000)
    approval_reference: str = Field(min_length=2, max_length=300)
    evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    confirmed: Literal[True]


class ProbationDecision(EvidenceDecision):
    decision: Literal['confirm', 'extend']
    evaluation: str = Field(min_length=2, max_length=2000)
    new_end: date | None = None
    compliance_reference: str = Field(default='', max_length=300)

    @model_validator(mode='after')
    def extension(self):
        if self.decision == 'extend' and (self.new_end is None or len(self.compliance_reference) < 2):
            raise ValueError('请登记已核准的新日期和专业复核依据。')
        if self.decision == 'confirm' and self.new_end is not None:
            raise ValueError('转正记录不需要填写新的试用期日期。')
        return self


class AssignmentDecision(EvidenceDecision):
    role: str = Field(min_length=2, max_length=60)
    department: str = Field(default='', max_length=60)
    location: str = Field(default='', max_length=120)
    material_context_id: UUID | None = None


class AssignmentCorrection(AssignmentDecision):
    expected_event_id: UUID
    scope: Literal['current', 'historical']


class CancelDecision(Command):
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class OriginalUpload(Command):
    filename: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=2, max_length=1000)


class Employment:
    reminder_source_type = 'employee'
    reminder_kind = 'employee_reminder'

    def __init__(self, service, auth):
        self.service, self.store, self.domain = service, service.people, 'people'
        self.today = service.today
        router = self.router = APIRouter(prefix='/api/people/employment', dependencies=[Depends(auth.read)])

        @router.get('/{employee_id}')
        def detail(employee_id: str):
            return self.detail(employee_id)

        @router.post('/{employee_id}/probation')
        def probation(employee_id: str, body: ProbationDecision, identity=Depends(auth.write)):
            return self.probation(employee_id, body, identity['username'])

        @router.post('/{employee_id}/assignment')
        def assignment(employee_id: str, body: AssignmentDecision, identity=Depends(auth.write)):
            return self.assignment(employee_id, body, identity['username'])

        @router.post('/{employee_id}/assignments/{event_id}/cancel')
        def cancel(employee_id: str, event_id: str, body: CancelDecision, identity=Depends(auth.write)):
            return self.cancel(employee_id, event_id, body, identity['username'])

        @router.post('/{employee_id}/assignments/{event_id}/correct')
        def correct(employee_id: str, event_id: str, body: AssignmentCorrection, identity=Depends(auth.write)):
            return self.correct(employee_id, event_id, body, identity['username'])

        @router.post('/{employee_id}/originals')
        async def upload(employee_id: str, request: Request, x_command_key: str = Header(),
                         x_record_version: int = Header(), x_file_name: str = Header(),
                         x_change_reason: str = Header(), identity=Depends(auth.write)):
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请选择文件后从原件上传入口提交。')
            try:
                body = OriginalUpload(key=x_command_key, version=x_record_version,
                    filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'))
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对文件名和上传说明。') from None
            return await run_in_threadpool(self.upload, employee_id, body, await request.body(), identity['username'])

        @router.get('/{employee_id}/originals/{original_id}')
        def original(employee_id: str, original_id: str):
            with self.store.connect() as db:
                self.employee(employee_id, db)
                metadata, raw = self.original(employee_id, original_id, db)
            return Response(raw, media_type=metadata['mime'], headers={
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(metadata['filename'], safe=''),
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    def employee(self, employee_id, db=None):
        row = self.store.get(employee_id, db)
        if row['kind'] != 'employee':
            raise Missing('未找到员工，请从人力名册重新打开。')
        return row

    def _insert(self, db, kind, data):
        object_id = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (object_id, kind, 1, encoded(data)))
        self.store.event(db, object_id, 'created', 1)
        return self.store.get(object_id, db)

    def _replace(self, db, row, data, action):
        if action=='employment.effective':data=office_access.approved_plan_effect(row,data,db)
        version = row['version'] + 1
        db.execute('UPDATE records SET version=?,data=? WHERE id=?', (version, encoded(data), row['id']))
        self.store.event(db, row['id'], action, version)

    def original(self, employee_id, original_id, db):
        row = self.store.get(original_id, db)
        if row['kind'] != 'employee_original' or row['data'].get('employee_id') != employee_id:
            raise Missing('原件不属于这位员工，请重新核对。')
        data = row['data']
        try:
            content = data['content_base64']
            if len(content) > 4 * ((MAX_FILE_BYTES + 2) // 3):
                raise ValueError()
            raw = base64.b64decode(content, validate=True)
            if not 0 < len(raw) <= MAX_FILE_BYTES or data['size'] != len(raw) or sha256(raw).hexdigest() != data['sha256']:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict('原件完整性检查未通过，请保留记录并重新上传正确原件。') from None
        return {'id': row['id'], **{k: v for k, v in data.items() if k != 'content_base64'}}, raw

    def upload(self, employee_id, body, raw, actor):
        metadata = validate_file(body.filename, raw)
        def change(row, db):
            self.employee(employee_id, db)
            originals = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='employee_original' AND json_extract(data,'$.employee_id')=?", (employee_id,))]
            if len(originals) >= 160 or sum(r['data']['size'] for r in originals) + len(raw) > MAX_CASE_BYTES:
                raise Conflict('该员工原件已达容量上限，请先核对归档方案。')
            original = self._insert(db, 'employee_original', {**metadata, 'employee_id': employee_id,
                'content_base64': base64.b64encode(raw).decode('ascii'), 'actor': actor, 'at': now(), 'reason': body.reason})
            data = deepcopy(row['data'])
            data.setdefault('originals', []).append(original['id'])
            return data
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'employment.original', body.key,
                [body.model_dump(mode='json'), metadata, actor], change)

    def detail(self, employee_id):
        with self.store.connect() as db:
            row = self.employee(employee_id, db)
            originals = []
            for original_id in row['data'].get('originals', []):
                try:
                    originals.append(self.original(employee_id, original_id, db)[0])
                except (Conflict, Missing) as error:
                    originals.append({'id': original_id, 'error': str(error)})
            return {'employee': row, 'originals': originals,
                    'assignment_corrections': self.correction_contexts(row['data'])}

    @staticmethod
    def _event_hash(event):
        return sha256(encoded(event).encode('utf-8')).hexdigest()

    def _resolved_assignments(self, data):
        """Overlay append-only corrections, never mutate their original decisions."""
        result = {}
        try:
            for event in data.get('employment_history', []):
                if event['kind'] == 'assignment' and event['status'] == 'applied':
                    if event['id'] in result:
                        raise ValueError()
                    result[event['id']] = {'root': event, 'latest': event}
                elif event['kind'] == 'assignment.correction':
                    entry = result[event['target_event_id']]
                    if (event['status'] != 'applied'
                            or event['expected_event_id'] != entry['latest']['id']
                            or event['target_snapshot_sha256'] != self._event_hash(entry['root'])
                            or event['previous_snapshot_sha256'] != self._event_hash(entry['latest'])
                            or event['before'] != entry['latest']['after']
                            or event['previous_effective_on'] != entry['latest']['effective_on']):
                        raise ValueError()
                    entry['latest'] = event
            for entry in result.values():
                date.fromisoformat(entry['latest']['effective_on'])
                if set(entry['latest']['after']) != {'role', 'department', 'location'}:
                    raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict('任职历史核对未通过，请保留原记录并核对办理依据。') from None
        return list(result.values())

    def correction_contexts(self, data):
        resolved = self._resolved_assignments(data)
        return [{'id': entry['root']['id'], 'expected_event_id': entry['latest']['id'],
                 'effective_on': entry['latest']['effective_on'], 'after': entry['latest']['after'],
                 'scope': 'current' if data['status'] == 'active' and i == len(resolved) - 1 else 'historical'}
                for i, entry in enumerate(resolved)]

    def _fact_dates(self, data):
        return [e['effective_on'] for e in data.get('employment_history', [])
                if e['status'] == 'applied' and e['kind'] not in {'assignment', 'assignment.correction'}] + [
                    e['latest']['effective_on'] for e in self._resolved_assignments(data)]

    def _evidence(self, employee_id, body, db):
        if len(set(body.evidence_ids)) != len(body.evidence_ids):
            raise ValueError('同一原件无需重复选择，请核对依据。')
        return [self.original(employee_id, str(ref), db)[0]['id'] for ref in body.evidence_ids]

    def _check_effective(self, data, effective, *, future=False):
        latest = max([data['start'], *self._fact_dates(data)])
        if effective.isoformat() < latest or (not future and effective > self.today()):
            raise ValueError('生效日期不能早于已有任职记录，已发生的决定不能填写未来日期。')
        if effective > self.today() + timedelta(days=365):
            raise ValueError('计划生效日期超过一年，请临近办理时再登记。')

    def probation(self, employee_id, body, actor):
        def change(row, db):
            self.employee(employee_id, db)
            data = deepcopy(row['data'])
            if data['status'] != 'active' or data.get('probation_status') == 'confirmed':
                raise Conflict('请核对在职和试用期状态；已转正人员不能重复登记。')
            self._check_effective(data, body.effective_on)
            self.service.materials.guard(row, 'probation', db)
            evidence = self._evidence(employee_id, body, db)
            previous = {'probation_end': data['probation_end'], 'probation_status': data.get('probation_status', 'pending')}
            if body.decision == 'extend':
                if body.new_end <= max(date.fromisoformat(data['probation_end']), body.effective_on):
                    raise ValueError('新结束日期须晚于原日期和本次生效日期，请重新核对。')
                data.update(probation_end=body.new_end.isoformat(), probation_status='pending')
            else:
                data.update(probation_status='confirmed', confirmed_on=body.effective_on.isoformat())
            data.setdefault('employment_history', []).append({'id': str(uuid4()), 'kind': 'probation.' + body.decision,
                'status': 'applied', 'effective_on': body.effective_on.isoformat(), 'before': previous,
                'after': {key: data[key] for key in previous}, 'actor': actor, 'at': now(),
                'note': body.note, 'evaluation': body.evaluation, 'approval_reference': body.approval_reference,
                'compliance_reference': body.compliance_reference, 'evidence_ids': evidence})
            return data
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'employment.probation', body.key,
                [body.model_dump(mode='json'), actor], change)

    def assignment(self, employee_id, body, actor):
        def change(row, db):
            self.employee(employee_id, db)
            data = deepcopy(row['data'])
            if data['status'] != 'active':
                raise Conflict('仅在职人员可登记任职变更，请先核对人员状态。')
            if any(e['status'] in {'scheduled', 'blocked'} for e in data.get('employment_history', [])):
                raise Conflict('尚有待生效或待核对的变更，请先处理或撤销该记录。')
            self._check_effective(data, body.effective_on, future=True)
            evidence = self._evidence(employee_id, body, db)
            previous = {key: data.get(key, '') for key in ('role', 'department', 'location')}
            after = {key: getattr(body, key) for key in previous}
            if previous == after:
                raise ValueError('任职信息没有变化，请核对新岗位、部门或工作地点。')
            material_review = self.service.materials.assignment_guard(row, body, db)
            event = {'id': str(uuid4()), 'kind': 'assignment', 'status': 'scheduled',
                'effective_on': body.effective_on.isoformat(), 'before': previous, 'after': after,
                'base_revision': data.get('assignment_revision', 0), 'actor': actor, 'at': now(),
                'material_fingerprint': material_review['fingerprint'],
                'note': body.note, 'approval_reference': body.approval_reference, 'evidence_ids': evidence}
            if body.material_context_id:
                event['material_context_id'] = str(body.material_context_id)
                self.service.materials.use_context(data, event)
            if body.effective_on <= self.today():
                self._apply_assignment(data, event)
            data.setdefault('employment_history', []).append(event)
            return data
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'employment.assignment', body.key,
                [body.model_dump(mode='json'), actor], change)

    def _apply_assignment(self, data, event):
        self.service.materials.adopt_context(data, event)
        data.update(event['after'])
        data['assignment_revision'] = data.get('assignment_revision', 0) + 1
        event.update(status='applied', applied_at=now())

    def correct(self, employee_id, event_id, body, actor):
        def change(row, db):
            self.employee(employee_id, db)
            data = deepcopy(row['data'])
            resolved = self._resolved_assignments(data)
            index = next((i for i, entry in enumerate(resolved) if entry['root']['id'] == event_id), None)
            if index is None:
                raise Conflict('请选择这位员工已生效的任职变更；未生效计划请撤销后重新登记。')
            root, prior = resolved[index]['root'], resolved[index]['latest']
            scope = 'current' if data['status'] == 'active' and index == len(resolved) - 1 else 'historical'
            if body.scope != scope or str(body.expected_event_id) != prior['id']:
                raise Conflict('任职资料或更正范围已变化，请重新打开记录并核对。')
            lower = resolved[index - 1]['latest']['effective_on'] if index else data['start']
            upper = resolved[index + 1]['latest']['effective_on'] if index + 1 < len(resolved) else self.today().isoformat()
            if data.get('end'):
                upper = min(upper, data['end'])
            if not lower <= body.effective_on.isoformat() <= min(upper, self.today().isoformat()):
                raise ValueError('更正日期须在入职至今及相邻任职记录之间，请核对批准依据。')
            after = {k: getattr(body, k) for k in ('role', 'department', 'location')}
            if after == prior['after'] and body.effective_on.isoformat() == prior['effective_on']:
                raise ValueError('任职资料和生效日期没有变化，请核对需要更正的内容。')
            if scope == 'current' and any(data.get(k, '') != v for k, v in prior['after'].items()):
                raise Conflict('当前任职资料与历史记录不一致，请先核对已有办理记录。')
            for ref in set(root['evidence_ids'] + prior['evidence_ids']):
                self.original(employee_id, ref, db)
            self.service.materials.assignment_guard(row, body, db, correction_event_id=event_id)
            evidence = self._evidence(employee_id, body, db)
            event = {'id': str(uuid4()), 'kind': 'assignment.correction', 'status': 'applied',
                'target_event_id': event_id, 'expected_event_id': prior['id'], 'scope': scope,
                'target_snapshot_sha256': self._event_hash(root),
                'previous_snapshot_sha256': self._event_hash(prior),
                'effective_on': body.effective_on.isoformat(), 'previous_effective_on': prior['effective_on'],
                'before': deepcopy(prior['after']), 'after': after, 'actor': actor, 'at': now(),
                'note': body.note, 'approval_reference': body.approval_reference, 'evidence_ids': evidence}
            if body.material_context_id:
                event['material_context_id'] = str(body.material_context_id)
                self.service.materials.use_context(data, event)
                self.service.materials.adopt_context(data, event, historical=scope == 'historical')
            if scope == 'current':
                data.update(after)
                data['assignment_revision'] = data.get('assignment_revision', 0) + 1
                for plan in data.get('employment_history', []):
                    if plan['kind'] == 'assignment' and plan['status'] == 'scheduled':
                        plan.update(status='blocked', blocked_at=now(), notify_on=self.today().isoformat(), blocked_reason=
                            '当前任职资料已更正，请撤销原计划并重新登记核准的变更。')
            data.setdefault('employment_history', []).append(event)
            return data
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'employment.correction', body.key,
                [event_id, body.model_dump(mode='json'), actor], change)

    def cancel(self, employee_id, event_id, body, actor):
        def change(row, db):
            self.employee(employee_id, db)
            data = deepcopy(row['data'])
            event = next((e for e in data.get('employment_history', []) if e['id'] == event_id), None)
            if not event or event['status'] not in {'scheduled', 'blocked'}:
                raise Conflict('只能撤销尚未生效的变更；已经发生的任职事实须另记更正依据。')
            self.service.materials.cancel_used_context(data, event, actor, body.note)
            event.update(status='cancelled', cancelled_by=actor, cancelled_at=now(), cancellation_note=body.note)
            return data
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'employment.cancel', body.key,
                [event_id, body.model_dump(), actor], change)

    def advance(self):
        """Apply only previously human-approved future facts, rechecking eligibility and originals."""
        with self.service.lock, self.store.connect() as db:
            for row in [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='employee'")]:
                data = deepcopy(row['data'])
                changed = False
                try:
                    fact_dates = self._fact_dates(data)
                    history_error = False
                except Conflict:
                    fact_dates, history_error = [], True
                for event in data.get('employment_history', []):
                    if event['status'] != 'scheduled' or event['effective_on'] > self.today().isoformat():
                        continue
                    reason = None
                    if history_error:
                        reason = '任职历史核对未通过，请保留计划并人工核对办理依据。'
                    elif data['status'] != 'active':
                        reason = '员工已不在正常在职状态，请人工核对该变更。'
                    elif data.get('assignment_revision', 0) != event['base_revision'] or any(data.get(k, '') != v for k, v in event['before'].items()):
                        reason = '此前任职信息已变化，请撤销并重新核对变更。'
                    elif any(effective > event['effective_on'] for effective in fact_dates):
                        reason = '已有晚于该计划的任职事实，请核对生效顺序。'
                    else:
                        try:
                            material_review = self.service.materials.assignment_guard(row, event, db)
                            if material_review['fingerprint'] != event.get('material_fingerprint'):
                                raise Conflict('材料依据已变化，请重新核对变更计划。')
                            for ref in event['evidence_ids']:
                                self.original(row['id'], ref, db)
                        except (Missing, Conflict):
                            reason = '变更材料或原件依据已变化，请撤销计划并重新核对。'
                    if reason:
                        event.update(status='blocked', blocked_at=now(), notify_on=self.today().isoformat(), blocked_reason=reason)
                    else:
                        try:
                            self._apply_assignment(data, event)
                        except Conflict:
                            event.update(status='blocked', blocked_at=now(), notify_on=self.today().isoformat(),
                                blocked_reason='材料核对记录需要归档或重新核准，请保留计划并人工处理。')
                    changed = True
                if changed:
                    self._replace(db, row, data, 'employment.effective')

    def reminder_sources(self, db):
        result = []
        for row in [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='employee'")]:
            data = row['data']
            history = data.get('employment_history', [])
            probation_pending = data['status'] == 'active' and data.get('probation_status') != 'confirmed'
            definitions = [{'key': 'probation', 'title': '核对试用期结果'}]
            steps = {'probation': {'due': data['probation_end'],
                'notify_on': (date.fromisoformat(data['probation_end']) - timedelta(days=30)).isoformat(),
                'status': 'pending' if probation_pending else 'done',
                'history': [e for e in history if e['kind'].startswith('probation.')]}}
            for event in history:
                if event['kind'] != 'assignment':
                    continue
                key = 'assignment_' + event['id']
                definitions.append({'key': key, 'title': '核对任职变更' if event['status'] == 'blocked' else '任职变更生效'})
                steps[key] = {'due': event['effective_on'], 'notify_on': event.get('notify_on', event['effective_on']), 'status': 'pending' if event['status'] in {'scheduled', 'blocked'} else 'done', 'history': [event['blocked_at']] if event['status'] == 'blocked' else []}
            material_definitions, material_steps = self.service.materials.reminder_steps(row, db)
            definitions.extend(material_definitions)
            steps.update(material_steps)
            settlement = getattr(self.service, 'offboarding_settlement', None)
            if settlement is not None:
                settlement_definitions, settlement_steps = settlement.reminder_steps(row, db)
                definitions.extend(settlement_definitions)
                steps.update(settlement_steps)
            elif data['status'] == 'offboarding':
                # Missing wiring is not evidence of a settled employee. Keep
                # the existing employee source/action routes and an explicit
                # pending item, rather than losing the independent follow-up.
                key = 'offboarding_settlement'
                definitions.append({'key': key, 'title': '核对工资、补偿和借款结算（资料连接待检查）'})
                steps[key] = {'due': data.get('end') or data['start'],
                              'notify_on': self.today().isoformat(), 'status': 'pending',
                              'history': [], 'cycle': ['unavailable', row['version']]}
            result.append({'id': row['id'], 'data': {'title': data['name'] + ' · ' + data['code'],
                'status': 'active', 'steps': steps, 'definition': {'steps': definitions}, 'history': []}})
        return result
