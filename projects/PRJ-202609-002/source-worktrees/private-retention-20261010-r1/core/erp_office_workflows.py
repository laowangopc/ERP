"""Scoped native SOP observation, never business approval/payment execution."""
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from agents.conversations import _source_token
from core.contracts import Input, Command
from core.erp_attribution import Kind, token
from core.erp_business_links import SOURCE_DOMAINS
from core.erp_foundation import BusinessSourceRef
from core.erp_office_policy import actor_snapshot, owner
from core.reminders import ReminderAction
from core.store import Conflict, Missing, encoded
from core.workflow_models import CaseCreate, CaseAction, TemplateCreate, TemplateAction, Definition, BindingUpdate
from core.write_authority import protected_write

PREFIX = '/api/erp/office/workflows'
CODES = {'reimbursement': 'B-03-LINKED', 'purchase': 'B-10-LINKED'}


class TemplatePrepare(Input):
    key: str = Field(min_length=8, max_length=128)
    previous_id: UUID | None = None
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class OfficeCaseCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    template_id: UUID
    title: str = Field(min_length=2, max_length=160)
    source: BusinessSourceRef
    synthetic: bool = Field(strict=True)
    confirmed: Literal[True]


class CaseRecheck(Command):
    source_version: int = Field(ge=1, strict=True)
    source_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


def standard(kind):
    if kind == 'purchase':
        from core.purchase_workflow_actions import linked_definition
        definition = linked_definition().model_dump(mode='json')
    else:
        from finance_operations.workflow_actions import linked_templates
        definition = deepcopy(next(row['definition'] for row in linked_templates() if row['subject_kind'] == 'reimbursement'))
    for step in definition['steps']:
        if step['action'] in {'finance.expense_approval', 'admin.purchase_approval'}:
            step['title'] = '核对原单已保存的独立审批结果'
            step['instructions'] = '先由原单的其他审批账号完成审核，再核对审批依据；本流程不作批准。'
    definition['purpose'] = '对照原业务台账记录核对过程；审批、下单和付款由原单相应角色办理。'
    return definition


def safe_definition(definition, kind):
    value = Definition.model_validate(definition).model_dump(mode='json')
    expected = standard(kind)
    if value['code'] != CODES[kind] or value['materials'] or len(value['steps']) != len(expected['steps']):
        raise Conflict('这里只开放报销和采购的完整台账观察流程。')
    for actual, required in zip(value['steps'], expected['steps']):
        if any(actual.get(key) != required.get(key) for key in
               ('key', 'action', 'depends_on', 'materials', 'optional', 'when', 'action_input')):
            raise Conflict('流程的核对步骤和依赖须与原生观察模板一致。')
    return value


def public_result(value):
    if not value:
        return None
    result = {key: deepcopy(value[key]) for key in ('actor', 'actor_identity', 'at', 'note', 'method') if key in value}
    business = value.get('business')
    if business:
        result['business'] = {key: deepcopy(business[key]) for key in
            ('domain', 'id', 'version', 'action', 'status', 'actor', 'at', 'observational', 'fingerprint') if key in business}
    return result


class OfficeWorkflows:
    def __init__(self, office, work_items):
        self.office, self.items, self.auth = office, work_items, office.auth
        self.engines, self.reminders = {}, None
        self.router = APIRouter(prefix=PREFIX, dependencies=[Depends(self.auth.read)])
        auth = self.auth

        @self.router.get('/{kind}/templates')
        def templates(kind: Kind, request: Request, identity=Depends(auth.read)):
            check = self.items.reader(request, identity); engine = self.engine(kind)
            with engine.store.connect() as db:
                raws = db.execute("SELECT * FROM records WHERE kind='workflow_template' AND json_extract(data,'$.definition.code')=? ORDER BY rowid DESC LIMIT 101", (CODES[kind],)).fetchall()
                if len(raws) > 100:
                    raise Conflict('模板版本超过单页容量，请联系管理员整理版本索引。')
                rows = [engine.store.row(row) for row in raws]
            result = []
            for row in rows:
                safe_definition(row['data']['definition'], kind)
                if row['data']['status'] != 'active' and 'ADMIN' not in identity['roles']:
                    continue
                result.append(self.template_view(row))
            check()
            return {'items': result, 'can_manage': 'ADMIN' in identity['roles']}

        @self.router.post('/{kind}/templates')
        def prepare(kind: Kind, body: TemplatePrepare, request: Request, identity=Depends(auth.write)):
            self.admin(identity); engine = self.engine(kind)
            native = TemplateCreate(key=body.key, previous_id=str(body.previous_id) if body.previous_id else None,
                                    definition=Definition.model_validate(standard(kind)))

            def execute(guard):
                def current():guard(); self.admin(identity)

                def tagged(data):
                    safe_definition(data['definition'], kind)
                    data.update(office_actor=actor_snapshot(identity), office_prepare_reason=body.note)
                saved = engine.create_template(native, identity['username'], guard=current,
                    record_check=tagged, command_context=['office-observer', body.note])
                current()
                return self.template_view(saved)
            return protected_write(auth, office.lock, request, identity, execute)

        @self.router.post('/{kind}/templates/{template_id}/action')
        def template_action(kind: Kind, template_id: UUID, body: TemplateAction, request: Request, identity=Depends(auth.write)):
            self.admin(identity); engine = self.engine(kind)
            with office.lock:
                row = engine.template(str(template_id)); safe_definition(row['data']['definition'], kind)

            def execute(guard):
                def current():guard(); self.admin(identity)

                def checked(data):
                    safe_definition(data['definition'], kind)
                    data['history'][-1]['actor_identity'] = actor_snapshot(identity)
                saved = engine.act_template(str(template_id), body, identity['username'], guard=current, record_check=checked)
                current()
                return self.template_view(saved)
            return protected_write(auth, office.lock, request, identity, execute)

        @self.router.get('/{kind}/sources/{source_id}/cases')
        def cases(kind: Kind, source_id: UUID, request: Request, before: UUID | None = None,
                  limit: int = Query(default=25, ge=1, le=100), identity=Depends(auth.read)):
            check = self.items.reader(request, identity); engine = self.engine(kind)
            source = self.source(kind, str(source_id), identity)
            where = "kind='workflow_case' AND json_extract(data,'$.office_schema')=1 AND json_extract(data,'$.office_source.tenant_id')=? AND json_extract(data,'$.office_source.kind')=? AND json_extract(data,'$.office_source.id')=?"
            args = [identity['tenant_id'], kind, str(source_id)]
            with engine.store.connect() as db:
                cursor = None
                if before:
                    raw = db.execute('SELECT rowid FROM records WHERE id=? AND ' + where, [str(before), *args]).fetchone()
                    if raw is None:raise Missing('流程列表位置已变化，请重新查询。')
                    cursor = raw['rowid']
                rows = [engine.store.row(row) for row in db.execute('SELECT * FROM records WHERE ' + where +
                    ' AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT ?', [*args, cursor, cursor, limit+1])]
            items = []
            for row in rows[:limit]:
                self.require_case(kind, row, identity)
                items.append({'id': row['id'], 'version': row['version'], 'title': row['data']['title'],
                              'status': row['data']['status'], 'created_at': row['data']['created_at']})
            check()
            return {'items': items, 'next': rows[limit-1]['id'] if len(rows)>limit else None,
                    'can_manage': self.can_write(source, identity), 'source': self.items.business_links.option(source)}

        @self.router.post('/{kind}/cases')
        def create(kind: Kind, body: OfficeCaseCreate, request: Request, identity=Depends(auth.write)):
            self.items.current(identity); engine = self.engine(kind)
            if body.source.kind != kind:raise Conflict('流程和原单类型不一致。')
            office.erp._check_mode(body.synthetic)
            roles = tuple(sorted(identity['roles']))

            def execute(guard):
                source = self.source(kind, str(body.source.id), identity); self.write(source, identity)

                def current():
                    guard(); self.items.same_roles(identity, roles); self.write(source, identity)

                def tagged(data):
                    actual = self.source(kind, source['id'], identity)
                    self.write(actual, identity)
                    if actual['version'] != body.source.version or token(actual) != body.source.source_fingerprint:
                        raise Conflict('原单已有修改，请重新选择当前原单。')
                    safe_definition(data['definition'], kind)
                    if data['binding'].get('id') != source['id'] or data['binding'].get('kind') != kind:
                        raise Conflict('原生流程未能对应所选原单。')
                    data.update(office_schema=1, office_owner=actor_snapshot(identity), office_source={
                        'kind': kind, 'id': source['id'], 'domain': SOURCE_DOMAINS[kind],
                        'tenant_id': identity['tenant_id'], 'owner_actor': owner(actual)})
                    self.capacity(data)
                native = CaseCreate(key=body.key, template_id=str(body.template_id), title=body.title,
                    subject_id=source['id'], materials={}, synthetic=body.synthetic)
                saved = engine.store.command(body.key, ['office.workflow.create', body.model_dump(mode='json'),
                    identity['username'], identity['tenant_id']], lambda db: engine._create_case(
                        db, native, identity['username'], record_check=tagged), guard=current)
                result = self.present(kind, saved, identity); current()
                return result
            return protected_write(auth, office.lock, request, identity, execute)

        @self.router.get('/{kind}/cases/{case_id}')
        def detail(kind: Kind, case_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.items.reader(request, identity)
            with office.lock:result = self.present(kind, self.raw(kind, str(case_id)), identity)
            check()
            return result

        @self.router.post('/{kind}/cases/{case_id}/action')
        def action(kind: Kind, case_id: UUID, body: CaseAction, request: Request, identity=Depends(auth.write)):
            return self.mutate(kind, str(case_id), request, identity,
                lambda engine, guard, checked: engine.act_case(str(case_id), body, identity['username'],
                    guard=guard, record_check=checked))

        @self.router.post('/{kind}/cases/{case_id}/recheck')
        def recheck(kind: Kind, case_id: UUID, body: CaseRecheck, request: Request, identity=Depends(auth.write)):
            def change(engine, guard, checked):
                raw = self.raw(kind, str(case_id)); source = self.require_case(kind, raw, identity)
                if source['version'] != body.source_version or token(source) != body.source_fingerprint:
                    raise Conflict('原单已有修改，请重新打开后核对。')
                native = BindingUpdate(version=body.version, key=body.key, subject_id=source['id'],
                                       reason=body.reason, confirmed=True)
                return engine.rebind(str(case_id), native, identity['username'], guard=guard, record_check=checked,
                    command_context=['office-fixed-source', body.source_version, body.source_fingerprint])
            return self.mutate(kind, str(case_id), request, identity, change)

        @self.router.get('/{kind}/cases/{case_id}/reminders')
        def reminders(kind: Kind, case_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.items.reader(request, identity)
            with office.lock:
                raw = self.raw(kind, str(case_id)); source = self.require_case(kind, raw, identity)
                rows = self.reminder_rows(kind, str(case_id))
            check()
            return {'items': rows, 'can_manage': self.can_write(source, identity),
                    'channel': 'in-app', 'scanner': self.reminders.status()}

        @self.router.post('/{kind}/cases/{case_id}/reminders/{reminder_id}')
        def reminder_action(kind: Kind, case_id: UUID, reminder_id: UUID, body: ReminderAction,
                            request: Request, identity=Depends(auth.write)):
            self.items.current(identity); roles = tuple(sorted(identity['roles']))

            def execute(guard):
                raw = self.raw(kind, str(case_id)); source = self.require_case(kind, raw, identity); self.write(source, identity)

                def current():guard(); self.items.same_roles(identity, roles); self.write(source, identity)

                def checked(row):
                    if row['kind'] != 'workflow_reminder' or row['data'].get('case_id') != str(case_id):
                        raise Missing('未找到本流程的提醒。')
                service = self.reminder_service(kind)
                # Validate guessed IDs before the native scanner or cached return.
                checked(service.store.get(str(reminder_id)))
                result = service.act(str(reminder_id), body, identity['username'], guard=current, record_check=checked,
                    actor_identity=actor_snapshot(identity))
                checked(result); current()
                return self.reminder_view(result)
            return protected_write(auth, office.lock, request, identity, execute)

    def bind(self, engines, reminders):
        self.engines, self.reminders = engines, reminders
        self.items.workflow_service = self

    def engine(self, kind):
        engine = self.engines.get(SOURCE_DOMAINS[kind])
        if engine is None:raise HTTPException(503, '业务流程尚未就绪，请稍后重试。')
        return engine

    def admin(self, identity):
        self.items.current(identity)
        if 'ADMIN' not in identity['roles']:raise HTTPException(403, '请由管理员准备或启用业务核对模板。')

    def source(self, kind, identifier, identity):
        # Native procurement observers attach the admin store to their own
        # atomic transaction. Scope checks must remain pure reads rather than
        # opening another BEGIN IMMEDIATE writer on the attached participant.
        store = self.items.attribution.sources[kind]
        with self.office.lock, store.readonly() as db:
            row = store.get(identifier, db)
            if row['kind'] != kind:
                raise Missing('没有找到对应的报销或采购记录。')
        self.office.policy.read(row, identity)
        return row

    @staticmethod
    def can_write(source, identity):
        return 'ADMIN' in identity['roles'] or ('BUSINESS_USER' in identity['roles'] and owner(source) == identity['username'])

    def write(self, source, identity):
        self.items.current(identity); self.office.policy.read(source, identity)
        if not self.can_write(source, identity):raise HTTPException(403, '请由原单经办人或管理员登记流程核对。')

    @staticmethod
    def capacity(data):
        if len(encoded(data).encode()) > 8*1024*1024 or len(data.get('history', [])) > 500:
            raise Conflict('流程历史超过单条容量，请保留原流程并建立后续核对。')

    def raw(self, kind, identifier):
        row = self.engine(kind)._typed(identifier, 'workflow_case')
        self.capacity(row['data'])
        return row

    def require_case(self, kind, row, identity):
        self.items.current(identity); data = row['data']; pinned = data.get('office_source') or {}
        binding = data.get('binding') or {}
        if (row['kind'] != 'workflow_case' or not owner(row) or data.get('created_by') != owner(row) or
                data['office_owner'].get('tenant_id') != identity['tenant_id'] or
                pinned.get('tenant_id') != identity['tenant_id'] or pinned.get('kind') != kind or
                pinned.get('domain') != SOURCE_DOMAINS[kind] or
                any(binding.get(key) != pinned.get(key) for key in ('domain', 'kind', 'id'))):
            raise Missing('未找到当前账号可查看的业务流程，旧流程仍保留。')
        safe_definition(data['definition'], kind)
        source = self.source(kind, pinned['id'], identity)
        if pinned.get('owner_actor') != owner(source):raise Missing('流程的原单归属需要管理员核对。')
        return source

    def read_reference(self, reference, saved_source, identity):
        if not saved_source or reference.get('domain') != SOURCE_DOMAINS.get(saved_source.get('kind')):
            raise Conflict('请先关联对应原单，再关联流程。')
        kind = saved_source['kind']; row = self.raw(kind, reference['case_id'])
        source = self.require_case(kind, row, identity)
        if source['id'] != saved_source['id']:raise Conflict('流程与工作项不是同一张原单。')
        return row

    @staticmethod
    def template_view(row):
        data = row['data']
        return {'id': row['id'], 'version': row['version'], 'revision': data['revision'],
                'status': data['status'], 'definition': deepcopy(data['definition']),
                'governance': deepcopy(data.get('governance')), 'history': deepcopy(data.get('history', []))}

    def mutate(self, kind, identifier, request, identity, operation):
        self.items.current(identity); roles = tuple(sorted(identity['roles'])); engine = self.engine(kind)

        def execute(guard):
            raw = self.raw(kind, identifier); source = self.require_case(kind, raw, identity); self.write(source, identity)

            def current():guard(); self.items.same_roles(identity, roles); self.write(source, identity)

            def checked(data):
                if data.get('office_source') != raw['data']['office_source']:
                    raise Conflict('流程只能重新核对原单版本，不能更换原单身份。')
                self.require_case(kind, {'id': identifier, 'kind': 'workflow_case', 'data': data}, identity)
                data['history'][-1]['actor_identity'] = actor_snapshot(identity)
                event = data['history'][-1]
                if event.get('action') == 'complete_step' and event.get('step') in data['steps']:
                    result = data['steps'][event['step']].get('result')
                    if result and result.get('actor') == identity['username']:
                        result['actor_identity'] = actor_snapshot(identity)
                self.capacity(data)
            result = operation(engine, current, checked)
            result = self.present(kind, result, identity); current()
            return result
        return protected_write(self.auth, self.office.lock, request, identity, execute)

    def present(self, kind, row, identity):
        source = self.require_case(kind, row, identity)
        projected = self.engine(kind).project(row)
        data = projected['data']; result = {'id': row['id'], 'kind': kind, 'version': row['version'],
            'title': data['title'], 'status': data['status'], 'created_at': data['created_at'],
            'definition': {key: deepcopy(data['definition'][key]) for key in ('code', 'name', 'purpose', 'steps')},
            'source': self.items.business_links.option(source), 'can_manage': self.can_write(source, identity),
            'binding_source_version': data['binding']['version'],
            'binding_needs_recheck': data['binding']['version'] != source['version'],
            'fingerprint': _source_token(projected), 'source_fingerprint': (projected.get('business_check') or {}).get('fingerprint'),
            'stale_steps': (projected.get('business_check') or {}).get('stale_steps', []),
            'progress': deepcopy(projected['progress']), 'ready_steps': projected['ready_steps'],
            'step_checks': deepcopy(projected['step_checks']), 'steps': {},
            'history': [{key: deepcopy(event[key]) for key in ('action', 'step', 'actor', 'actor_identity', 'at', 'note', 'reason')
                         if key in event} for event in data['history']]}
        for key, state in data['steps'].items():
            item = {key: deepcopy(state.get(key)) for key in ('status', 'due', 'evidence')}
            item['result'] = public_result(state.get('result'))
            item['history'] = [{**{field: deepcopy(old[field]) for field in ('status', 'evidence', 'invalidated_by', 'at', 'reason')
                if field in old}, 'result': public_result(old.get('result'))} for old in state.get('history', [])]
            result['steps'][key] = item
        return result

    def reminder_service(self, kind):
        if self.reminders is None:raise HTTPException(503, '提醒服务尚未就绪。')
        return self.reminders.domains[SOURCE_DOMAINS[kind]]

    @staticmethod
    def reminder_view(row):
        return {'id': row['id'], 'version': row['version'], 'data': {key: deepcopy(row['data'].get(key)) for key in
            ('case_id', 'step', 'title', 'status', 'due', 'level', 'unread', 'trigger_reason', 'triggered_at',
             'trigger_count', 'next_action', 'snoozed_until', 'history')}}

    def reminder_rows(self, kind, case_id):
        service = self.reminder_service(kind)
        with service.store.connect() as db:
            rows = db.execute("SELECT * FROM records WHERE kind='workflow_reminder' AND json_extract(data,'$.case_id')=? ORDER BY rowid DESC LIMIT 101", (case_id,)).fetchall()
            if len(rows)>100:raise Conflict('本流程提醒超过读取容量，请联系维护人员核对。')
            return [self.reminder_view(service.store.row(row)) for row in rows]
