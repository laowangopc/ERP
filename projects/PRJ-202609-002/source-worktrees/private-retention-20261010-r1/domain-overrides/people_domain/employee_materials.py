"""Human-approved employee material catalog; local originals, no professional rule inference."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator
from core.contracts import Input, Command
from core import people_authority as office_access
from core.store import Conflict, Missing, Store, encoded
from core.employee_confirmation import pinned_employee_original
from people_domain.employment import AssignmentDecision

Stage = Literal['onboarding', 'record', 'probation', 'assignment', 'offboarding']
STAGES = ('onboarding', 'record', 'probation', 'assignment', 'offboarding')


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def seal_entry(entry):
    entry['integrity_sha256'] = digest({k: v for k, v in entry.items() if k != 'integrity_sha256'})
    return entry


class Requirement(Input):
    key: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    label: str = Field(min_length=2, max_length=80)
    stages: list[Stage] = Field(min_length=1, max_length=5)
    required: bool = True
    when: dict[Literal['role', 'department', 'location'], str] = Field(default_factory=dict, max_length=3)

    @model_validator(mode='after')
    def rules(self):
        if len(set(self.stages)) != len(self.stages):
            raise ValueError('同一办理阶段无需重复选择。')
        if any(not 1 <= len(value.strip()) <= 120 or any(ord(c) < 32 for c in value)
               for value in self.when.values()):
            raise ValueError('请填写清晰的岗位、部门或地点条件。')
        self.when = {key: value.strip() for key, value in self.when.items()}
        return self


class Catalog(Command):
    requirements: list[Requirement] = Field(max_length=40)
    approval_reference: str = Field(min_length=2, max_length=300)
    note: str = Field(min_length=2, max_length=1000)
    empty_reason: str = Field(default='', max_length=1000)
    confirmed: Literal[True]

    @model_validator(mode='after')
    def unique(self):
        if len({r.key for r in self.requirements}) != len(self.requirements):
            raise ValueError('材料名称对应的条目重复，请核对清单。')
        if not self.requirements and len(self.empty_reason.strip()) < 10:
            raise ValueError('空清单需要说明为何各办理阶段没有另行补收材料，并登记批准依据。')
        return self


class MaterialDecision(Command):
    context_id: UUID | None = None
    action: Literal['accept', 'waive', 'followup', 'reopen']
    original_id: UUID | None = None
    approval_reference: str = Field(default='', max_length=300)
    note: str = Field(min_length=2, max_length=1000)
    responsible: str = Field(default='', max_length=80)
    due: date | None = None
    confirmed: Literal[True]

    @model_validator(mode='after')
    def fields(self):
        if self.action == 'accept' and self.original_id is None:
            raise ValueError('请先选择这位员工的原件，再确认材料。')
        if self.action != 'accept' and self.original_id is not None:
            raise ValueError('只有核对补交材料时需要选择原件。')
        if self.action == 'waive' and len(self.approval_reference) < 2:
            raise ValueError('不需补收的例外必须填写批准依据和原因。')
        if self.action == 'followup' and (not self.responsible.strip() or self.due is None):
            raise ValueError('请填写补收负责人和约定日期。')
        if self.action != 'followup' and (self.responsible or self.due is not None):
            raise ValueError('负责人和约定日期只用于补收跟进。')
        return self


class AssignmentMaterialPreparation(AssignmentDecision):
    correction_event_id: UUID | None = None
    expected_event_id: UUID | None = None
    scope: Literal['current', 'historical'] | None = None

    @model_validator(mode='after')
    def preparation(self):
        if self.material_context_id is not None:
            raise ValueError('请先登记新的目标材料核对，再选择这次核对记录。')
        if any((self.correction_event_id, self.expected_event_id, self.scope)) and not all(
                (self.correction_event_id, self.expected_event_id, self.scope)):
            raise ValueError('任职更正的目标记录和更正范围需同时核对。')
        return self


class MaterialContextCancel(Command):
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class EmployeeMaterials:
    def __init__(self, service, auth):
        self.service, self.store = service, service.people
        router = self.router = APIRouter(prefix='/api/people/employment', dependencies=[Depends(auth.read)])

        @router.get('/{employee_id}/materials')
        def detail(employee_id: str, stage: Stage | None = None, context_id: UUID | None = None):
            with self.store.connect() as db:
                row = self.service.employment.employee(employee_id, db)
                stage = stage or ('assignment' if context_id else self.current_stage(row['data']))
                return {'employee': row, 'stage': stage,
                        'context': self.context(row['data'], str(context_id)) if context_id else None,
                        'assessment': self.assessment(row, stage, db, context_id=str(context_id) if context_id else None)}

        @router.post('/{employee_id}/materials/catalog')
        def catalog(employee_id: str, body: Catalog, identity=Depends(auth.write)):
            return self.catalog(employee_id, body, identity['username'])

        @router.post('/{employee_id}/materials/assignment-contexts')
        def prepare(employee_id: str, body: AssignmentMaterialPreparation, identity=Depends(auth.write)):
            return self.prepare_context(employee_id, body, identity['username'])

        @router.post('/{employee_id}/materials/assignment-contexts/{context_id}/cancel')
        def cancel(employee_id: str, context_id: UUID, body: MaterialContextCancel, identity=Depends(auth.write)):
            return self.cancel_context(employee_id, str(context_id), body, identity['username'])

        @router.post('/{employee_id}/materials/{material_key}')
        def decision(employee_id: str, material_key: str, body: MaterialDecision, identity=Depends(auth.write)):
            return self.decision(employee_id, material_key, body, identity['username'])

    @staticmethod
    def current_stage(data):
        return data['status'] if data['status'] in {'onboarding', 'offboarding'} else 'record'

    @staticmethod
    def facts(data, requirement):
        return digest({key: data.get(key, '') for key in requirement['when']})

    @staticmethod
    def validate_catalog(data):
        catalog = data.get('material_catalog')
        if catalog is None:
            return None
        try:
            requirements = [Requirement.model_validate(item).model_dump() for item in catalog['requirements']]
            if (catalog['format'] != 1 or type(catalog['revision']) is not int or catalog['revision'] < 1
                    or len(requirements) > 40 or len({r['key'] for r in requirements}) != len(requirements)
                    or set(catalog['entries']) != {r['key'] for r in requirements}
                    or catalog['definition_sha256'] != digest(requirements)
                    or not catalog['actor'] or len(catalog['approval_reference']) < 2
                    or (not requirements and len(catalog['empty_reason']) < 10)):
                raise ValueError()
            for entry in catalog['entries'].values():
                if (not isinstance(entry, dict) or entry.get('decision') not in {'pending', 'accepted', 'waived'}
                        or not isinstance(entry.get('history'), list) or len(entry['history']) > 100
                        or entry.get('integrity_sha256') != digest({k: v for k, v in entry.items() if k != 'integrity_sha256'})
                        or (entry['decision'] == 'waived' and len(entry.get('approval_reference', '')) < 2)):
                    raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict('材料清单核对未通过，请保留记录并核对原清单和办理依据。') from None
        return catalog

    def original(self, row, original_id, db, alias=''):
        if alias not in {'', 'business_people'}:
            raise ValueError('Unsupported employee database participant')
        if original_id not in row['data'].get('originals', []):
            raise Missing('请选择这位员工已上传的原件。')
        prefix = alias + '.' if alias else ''
        original = Store.row(db.execute(f'SELECT * FROM {prefix}records WHERE id=?', (original_id,)).fetchone())
        if original['kind'] != 'employee_original' or original['data'].get('employee_id') != row['id']:
            raise Missing('原件不属于这位员工，请重新选择。')
        try:
            return pinned_employee_original(original, row['id'])[0]
        except (KeyError, TypeError, ValueError):
            raise Conflict('原件核对未通过，请重新上传正确材料，旧记录会保留。') from None

    def assessment(self, row, stage, db, alias='', context_id=None, target=None):
        if stage not in STAGES or row['kind'] != 'employee':
            raise Missing('请从员工名册重新选择办理对象和阶段。')
        try:
            catalog = self.validate_catalog(row['data'])
        except Conflict as error:
            return {'ready': False, 'status': 'invalid', 'items': [], 'message': str(error)}
        if catalog is None:
            return {'ready': False, 'status': 'unconfigured', 'items': [],
                    'message': '请先登记并确认员工材料清单，再完成办理。'}
        facts = row['data'] if target is None else target
        requirements, entries = catalog['requirements'], catalog['entries']
        ctx = None
        if context_id:
            if stage != 'assignment':
                raise Missing('目标岗位材料请从任职变更阶段核对。')
            ctx = self.context(row['data'], context_id)
            if (catalog['revision'] != ctx['catalog_revision'] or catalog['definition_sha256'] != ctx['catalog_definition_sha256']
                    or ctx['requirements'] != [r for r in catalog['requirements'] if 'assignment' in r['stages']]
                    or ctx['status'] == 'cancelled' or (ctx['status'] != 'applied' and not self.context_current(row['data'], ctx))):
                return {'ready': False, 'status': 'context_stale', 'items': [],
                    'message': '员工资料、目标核对或清单已变化，请保留旧记录并重新准备目标材料。'}
            facts, requirements, entries = ctx['after'], ctx['requirements'], ctx['entries']
        items = []
        for requirement in requirements:
            if stage not in requirement['stages']:
                continue
            state = entries[requirement['key']]
            context = self.facts(facts, requirement)
            unknown = any(not facts.get(key) for key in requirement['when'])
            applicable = not unknown and all(facts.get(k) == v for k, v in requirement['when'].items())
            status, ready, original = 'missing', not requirement['required'], None
            if not applicable and not unknown:
                status, ready = 'not_applicable', True
            elif state.get('decision') in {'accepted', 'waived'} and state.get('facts_sha256') != context:
                status, ready = 'facts_changed', False
            elif state.get('decision') == 'waived':
                status, ready = 'waived', True
            elif unknown:
                status, ready = 'applicability_unknown', False
            elif state.get('decision') == 'accepted':
                try:
                    original = self.original(row, state['original_id'], db, alias)
                    if original['sha256'] != state['original_sha256']:
                        raise Conflict('材料已变化。')
                    status, ready = 'accepted', True
                except (Missing, Conflict, KeyError):
                    status, ready = 'original_unavailable', False
            if state.get('followup', {}).get('status') == 'open' and status not in {'accepted', 'waived', 'not_applicable'}:
                ready = False
            items.append({'key': requirement['key'], 'label': requirement['label'], 'status': status,
                          'ready': ready, 'required': requirement['required'], 'original': original,
                          'followup': deepcopy(state.get('followup'))})
        ready = all(item['ready'] for item in items)
        return {'ready': ready, 'status': 'ready' if ready else 'pending', 'revision': catalog['revision'],
                'items': items, 'fingerprint': digest([stage, catalog['revision'], catalog['definition_sha256'], items,
                    self.binding(ctx)]) if ctx else digest([stage, catalog['revision'], catalog['definition_sha256'], items]),
                'message': '本阶段材料已核对。' if ready else '员工材料尚未核对齐全，请查看缺件、适用条件和补收安排。'}

    def guard(self, row, stage, db, alias=''):
        result = self.assessment(row, stage, db, alias)
        if not result['ready']:
            raise Conflict(result['message'])
        return result

    @staticmethod
    def bounded(data):
        if len(encoded({'current': data.get('material_catalog'), 'history': data.get('material_catalog_history', []),
                        'contexts': data.get('assignment_material_contexts', {})}).encode('utf-8')) > 512 * 1024:
            raise Conflict('材料核对记录已达容量上限，请先安排完整归档，不删除历史记录。')
        return data

    @staticmethod
    def binding(ctx):
        return {k: ctx[k] for k in ('id', 'before', 'after', 'base_revision', 'effective_on',
            'approval_reference', 'evidence_ids', 'catalog_revision', 'catalog_definition_sha256',
            'correction_event_id', 'expected_event_id', 'scope')}

    @staticmethod
    def context_current(data, ctx):
        return ((data['status'] == 'active' or ctx['scope'] == 'historical') and data.get('assignment_revision', 0) == ctx['base_revision']
                and ctx['before'] == {k: data.get(k, '') for k in ('role', 'department', 'location')})

    def context(self, data, context_id):
        ctx = data.get('assignment_material_contexts', {}).get(context_id)
        if ctx is None:
            raise Missing('未找到这位员工的目标材料核对，请重新打开员工记录。')
        try:
            if (ctx['id'] != context_id or ctx['status'] not in {'prepared', 'used', 'applied', 'cancelled'}
                    or ctx['integrity_sha256'] != digest({k: v for k, v in ctx.items() if k != 'integrity_sha256'})
                    or set(ctx['after']) != {'role', 'department', 'location'}
                    or set(ctx['before']) != {'role', 'department', 'location'}
                    or not ctx['actor'] or len(ctx['approval_reference']) < 2
                    or set(ctx['entries']) != {r['key'] for r in ctx['requirements']}):
                raise ValueError()
            for entry in ctx['entries'].values():
                if (entry['decision'] not in {'pending', 'accepted', 'waived'} or len(entry['history']) > 100
                        or (entry['decision'] == 'waived' and len(entry.get('approval_reference', '')) < 2)
                        or entry['integrity_sha256'] != digest({k: v for k, v in entry.items() if k != 'integrity_sha256'})):
                    raise ValueError()
            self.binding(ctx)
        except (KeyError, TypeError, ValueError):
            raise Conflict('目标材料核对记录不完整，请保留记录并核对原件和批准依据。') from None
        return ctx

    def prepare_context(self, employee_id, body, actor):
        def change(row, db):
            self.service.employment.employee(employee_id, db)
            data = deepcopy(row['data']); catalog = self.validate_catalog(data)
            if catalog is None:
                raise Conflict('请先核准员工材料清单，再准备目标岗位材料。')
            if data['status'] != 'active' and not body.correction_event_id:
                raise Conflict('请先核对员工在职状态，再准备目标岗位材料。')
            before = {k: data.get(k, '') for k in ('role', 'department', 'location')}
            after = {k: getattr(body, k) for k in before}
            if body.correction_event_id:
                resolved = self.service.employment._resolved_assignments(data)
                index = next((i for i, r in enumerate(resolved) if r['root']['id'] == str(body.correction_event_id)), None)
                if index is None or resolved[index]['latest']['id'] != str(body.expected_event_id):
                    raise Conflict('原任职记录已变化，请重新选择需要更正的决定。')
                scope = 'current' if data['status'] == 'active' and index == len(resolved)-1 else 'historical'
                lower = resolved[index-1]['latest']['effective_on'] if index else data['start']
                upper = resolved[index+1]['latest']['effective_on'] if index+1 < len(resolved) else self.service.today().isoformat()
                if body.scope != scope or not lower <= body.effective_on.isoformat() <= min(upper, data.get('end') or self.service.today().isoformat(), self.service.today().isoformat()):
                    raise Conflict('请重新核对更正范围、生效日期和相邻任职记录。')
            else:
                self.service.employment._check_effective(data, body.effective_on, future=True)
                if before == after:
                    raise ValueError('目标任职信息没有变化，请核对新岗位、部门或地点。')
            evidence = self.service.employment._evidence(employee_id, body, db)
            contexts = data.setdefault('assignment_material_contexts', {})
            if len(contexts) >= 20:
                raise Conflict('目标材料核对记录已达上限，请先安排完整归档，不删除旧记录。')
            requirements = [deepcopy(r) for r in catalog['requirements'] if 'assignment' in r['stages']]
            entries = {}
            for r in requirements:
                current = catalog['entries'][r['key']]
                entries[r['key']] = (deepcopy(current) if current.get('facts_sha256') == self.facts(after, r)
                    else seal_entry({'decision': 'pending', 'history': []}))
            ctx = {'id': str(uuid4()), 'status': 'prepared', 'before': before, 'after': after,
                'base_revision': data.get('assignment_revision', 0), 'effective_on': body.effective_on.isoformat(),
                'approval_reference': body.approval_reference, 'evidence_ids': evidence, 'note': body.note,
                'catalog_revision': catalog['revision'], 'catalog_definition_sha256': catalog['definition_sha256'],
                'requirements': requirements, 'entries': entries, 'actor': actor, 'at': timestamp(),
                'correction_event_id': str(body.correction_event_id) if body.correction_event_id else None,
                'expected_event_id': str(body.expected_event_id) if body.expected_event_id else None, 'scope': body.scope}
            contexts[ctx['id']] = seal_entry(ctx)
            return self.bounded(data)
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'materials.target.prepare', body.key,
                [body.model_dump(mode='json'), actor], change)

    def cancel_context(self, employee_id, context_id, body, actor):
        def change(row, db):
            self.service.employment.employee(employee_id, db)
            data = deepcopy(row['data']); ctx = self.context(data, context_id)
            if ctx['status'] != 'prepared':
                raise Conflict('已使用的目标核对不能撤销；待生效变更请先从任职记录撤销。')
            ctx.update(status='cancelled', cancelled_by=actor, cancelled_at=timestamp(), cancellation_note=body.note)
            seal_entry(ctx)
            return self.bounded(data)
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'materials.target.cancel', body.key,
                [context_id, body.model_dump(mode='json'), actor], change)

    def assignment_guard(self, row, body, db, correction_event_id=None):
        current = self.guard(row, 'assignment', db)
        event = body if isinstance(body, dict) else body.model_dump(mode='json')
        after = event['after'] if 'after' in event else {k: event[k] for k in ('role', 'department', 'location')}
        context_id = event.get('material_context_id')
        if context_id:
            ctx = self.context(row['data'], context_id)
            expected_status = 'used' if 'after' in event else 'prepared'
            if (ctx['status'] != expected_status or not self.context_current(row['data'], ctx)
                    or ctx['after'] != after or ctx['effective_on'] != event['effective_on']
                    or ctx['approval_reference'] != event['approval_reference'] or ctx['evidence_ids'] != event['evidence_ids']
                    or ctx['correction_event_id'] != correction_event_id
                    or ctx['expected_event_id'] != event.get('expected_event_id') or ctx['scope'] != event.get('scope')
                    or ('after' in event and ctx.get('decision_event_id') != event['id'])):
                raise Conflict('目标材料核对与本次决定不一致，请重新核对岗位、日期、原件和批准依据。')
            target = self.assessment(row, 'assignment', db, context_id=context_id)
        else:
            target = self.assessment(row, 'assignment', db, target=after)
        if not target['ready']:
            raise Conflict('目标岗位材料尚未核对齐全，请先准备目标材料、补收并核对后再登记决定。')
        result = deepcopy(target)
        if target['fingerprint'] != current['fingerprint']:
            result['fingerprint'] = digest([current['fingerprint'], target['fingerprint']])
        return result

    def use_context(self, data, event):
        ctx = self.context(data, event['material_context_id'])
        ctx.update(status='used', decision_event_id=event['id'])
        seal_entry(ctx)

    def cancel_used_context(self, data, event, actor, note):
        if not event.get('material_context_id'):
            return
        ctx = self.context(data, event['material_context_id'])
        if ctx['status'] != 'used' or ctx.get('decision_event_id') != event['id']:
            raise Conflict('目标核对与计划归属不一致，请保留记录并人工核对。')
        ctx.update(status='cancelled', cancelled_by=actor, cancelled_at=timestamp(), cancellation_note=note)
        seal_entry(ctx)

    def adopt_context(self, data, event, historical=False):
        if not event.get('material_context_id'):
            return
        # Compute on a detached copy. A capacity conflict must leave the original future plan untouched.
        new = deepcopy(data); ctx = self.context(new, event['material_context_id'])
        if ctx['status'] != 'used' or ctx.get('decision_event_id') != event['id']:
            raise Conflict('目标材料决定归属已变化，请重新核对。')
        catalog = self.validate_catalog(new)
        if not historical:
            for requirement in ctx['requirements']:
                source = ctx['entries'][requirement['key']]
                if source['decision'] not in {'accepted', 'waived'} or source.get('facts_sha256') != self.facts(ctx['after'], requirement):
                    continue
                previous = catalog['entries'][requirement['key']]
                history = deepcopy(previous['history'])
                if len(history) >= 100:
                    raise Conflict('材料核对历史已达上限，请先安排完整归档。')
                history.append({'action': 'assignment_adopt', 'actor': source['actor'], 'at': timestamp(),
                    'note': '经核对的目标岗位材料随任职决定生效；原核对历史仍保留。',
                    'context_id': ctx['id'], 'decision_event_id': event['id'],
                    'previous': {k: deepcopy(v) for k, v in previous.items() if k != 'history'}})
                entry = {k: deepcopy(v) for k, v in source.items() if k not in {'history', 'integrity_sha256'}}
                entry['history'] = history
                catalog['entries'][requirement['key']] = seal_entry(entry)
        ctx.update(status='applied', applied_at=timestamp(), historical=historical)
        seal_entry(ctx); self.bounded(new)
        data.update(material_catalog=new['material_catalog'], assignment_material_contexts=new['assignment_material_contexts'])

    def catalog(self, employee_id, body, actor):
        def change(row, db):
            self.service.employment.employee(employee_id, db)
            data = deepcopy(row['data'])
            old = self.validate_catalog(data)
            history = data.setdefault('material_catalog_history', [])
            if len(history) >= 20:
                raise Conflict('清单修订次数已达上限，请先核对完整归档方案。')
            requirements = [r.model_dump() for r in body.requirements]
            entries = {}
            old_requirements = {r['key']: r for r in old['requirements']} if old else {}
            for requirement in requirements:
                key = requirement['key']
                entries[key] = (deepcopy(old['entries'][key]) if old_requirements.get(key) == requirement else
                                seal_entry({'decision': 'pending', 'history': []}))
            if old:
                history.append(deepcopy(old))
            data['material_catalog'] = {'format': 1, 'revision': old['revision']+1 if old else 1,
                'requirements': requirements, 'definition_sha256': digest(requirements), 'entries': entries,
                'actor': actor, 'at': timestamp(), 'approval_reference': body.approval_reference,
                'note': body.note, 'empty_reason': body.empty_reason}
            return self.bounded(data)
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'materials.catalog', body.key,
                [body.model_dump(mode='json'), actor], change)

    def decision(self, employee_id, material_key, body, actor):
        def change(row, db):
            self.service.employment.employee(employee_id, db)
            data = deepcopy(row['data'])
            catalog = self.validate_catalog(data)
            if catalog is None:
                raise Conflict('请先登记并确认材料清单。')
            requirement = next((r for r in catalog['requirements'] if r['key'] == material_key), None)
            if requirement is None:
                raise Missing('未找到清单中的材料，请重新打开员工档案。')
            ctx = self.context(data, str(body.context_id)) if body.context_id else None
            if ctx:
                if (ctx['status'] not in {'prepared', 'used'} or not self.context_current(data, ctx)
                        or ctx['catalog_revision'] != catalog['revision'] or ctx['catalog_definition_sha256'] != catalog['definition_sha256']):
                    raise Conflict('目标核对已使用、撤销或资料已变化，请重新准备目标材料。')
                if material_key not in ctx['entries']:
                    raise Missing('此材料不属于目标任职阶段，请从对应清单重新选择。')
            state = (ctx['entries'] if ctx else catalog['entries'])[material_key]
            if len(state['history']) >= 100:
                raise Conflict('该材料办理历史已达上限，请先核对完整归档方案。')
            event = {'action': body.action, 'actor': actor, 'at': timestamp(), 'note': body.note,
                     'catalog_revision': catalog['revision'], 'approval_reference': body.approval_reference,
                     'previous': {k: deepcopy(v) for k, v in state.items() if k != 'history'}}
            if body.action == 'followup':
                if not self.service.today()-timedelta(days=365) <= body.due <= self.service.today()+timedelta(days=365):
                    raise ValueError('补收日期请填写在当前前后一年内，其他情况请核对归档安排。')
                if state.get('decision') in {'accepted', 'waived'}:
                    raise Conflict('已核对的材料需要重新补收时，请先重新打开材料并说明原因。')
                state['followup'] = {'status': 'open', 'responsible': body.responsible.strip(),
                    'due': body.due.isoformat(), 'note': body.note, 'actor': actor, 'at': event['at']}
            elif body.action == 'reopen':
                state['decision'] = 'pending'
                state.pop('original_id', None)
                state.pop('original_sha256', None)
                state.pop('facts_sha256', None)
                if state.get('followup'):
                    state['followup'].update(status='open', note=body.note, actor=actor, at=event['at'])
            else:
                if body.action == 'accept':
                    original = self.original(row, str(body.original_id), db)
                    state.update(decision='accepted', original_id=original['id'], original_sha256=original['sha256'])
                    event.update(original_id=original['id'], original_sha256=original['sha256'])
                else:
                    state.update(decision='waived')
                    state.pop('original_id', None)
                    state.pop('original_sha256', None)
                state.update(facts_sha256=self.facts(ctx['after'] if ctx else data, requirement), approval_reference=body.approval_reference,
                             note=body.note, actor=actor, at=event['at'])
                if state.get('followup'):
                    state['followup'].update(status='closed', closed_by=actor, closed_at=event['at'], result=body.action)
            state['history'].append(event)
            seal_entry(state)
            if ctx:
                seal_entry(ctx)
            return self.bounded(data)
        with self.service.lock:
            return office_access.employee_change(self.store, employee_id, body.version, 'materials.'+body.action, body.key,
                [material_key, body.model_dump(mode='json'), actor], change)

    def checks(self, row, db):
        results = [(self.assessment(row, self.current_stage(row['data']), db), None)]
        for context_id, stored in row['data'].get('assignment_material_contexts', {}).items():
            try:
                ctx = self.context(row['data'], context_id)
                if ctx['status'] not in {'prepared', 'used'}:
                    continue
                results.append((self.assessment(row, 'assignment', db, context_id=context_id), ctx))
            except (Missing, Conflict):
                results.append(({'ready': False, 'items': [], 'message': '目标材料记录需核对，请保留原件和批准依据。'},
                    {'id': context_id, 'after': {'role': '任职目标'}}))
        checks = []
        for result, ctx in results:
            if result['ready']:
                continue
            details = []
            names = {'missing': '待补交', 'applicability_unknown': '适用条件待确认',
                     'facts_changed': '人员资料变化，需重新核对', 'original_unavailable': '原件需重新核对'}
            missing = [item for item in result['items'] if not item['ready']]
            for item in missing[:5]:
                text = item['label']+'（'+names.get(item['status'], '待跟进')+'）'
                followup = item.get('followup')
                if followup:
                    text += '，补收负责人 '+followup['responsible']+'，约定 '+followup['due']
                details.append(text)
            if len(missing) > 5:
                details.append('另有 '+str(len(missing)-5)+' 项，请打开清单逐项核对')
            message = row['data']['name']+'：'+result['message']
            if ctx:
                message = row['data']['name']+' · 目标岗位 '+ctx['after']['role']+'：'+result['message']
            if details:
                message += ' '+ '；'.join(details)
            check = {'id': row['id'], 'kind': 'review', 'source': 'employee_materials', 'message': message}
            if ctx:
                check['context_id'] = ctx['id']
            checks.append(check)
        return checks

    def reminder_steps(self, row, db):
        catalog = self.validate_catalog(row['data'])
        definitions, steps = [], {}
        if catalog is None:
            return definitions, steps
        for requirement in catalog['requirements']:
            state = catalog['entries'][requirement['key']]
            followup = state.get('followup')
            if not followup:
                continue
            assessments = [self.assessment(row, stage, db) for stage in requirement['stages']]
            ready = all(next(item['ready'] for item in result['items'] if item['key'] == requirement['key']) for result in assessments)
            key = 'material_'+requirement['key']
            definitions.append({'key': key, 'title': '补收员工材料 · '+requirement['label']})
            steps[key] = {'due': followup['due'], 'notify_on': followup['due'],
                          'status': 'done' if ready else 'pending', 'history': state['history']}
        for context_id in row['data'].get('assignment_material_contexts', {}):
            ctx = self.context(row['data'], context_id)
            result = self.assessment(row, 'assignment', db, context_id=context_id)
            items = {item['key']: item for item in result['items']}
            for requirement in ctx['requirements']:
                state = ctx['entries'][requirement['key']]
                followup = state.get('followup')
                if not followup:
                    continue
                ready = ctx['status'] in {'applied', 'cancelled'} or items.get(requirement['key'], {}).get('ready', False)
                key = 'material_context_'+context_id+'_'+requirement['key']
                definitions.append({'key': key, 'title': '补收目标岗位材料 · '+requirement['label']})
                steps[key] = {'due': followup['due'], 'notify_on': followup['due'],
                    'status': 'done' if ready else 'pending', 'history': state['history']}
        return definitions, steps
