"""异动管理: movements that change archive fields, plus one timeline with the employment flow.

Types (from the HR workbench, minus what 员工与人事 already handles with approvals and evidence):
  PROMOTION            晋升：人员级别（岗位变化仍走“任职决定”）
  ORG_ADJUST           二级部门调整
  LOCATION_CHANGE      地点变更：社保地 / 入职地 / 常驻地（原社保地自动记为变更前的现社保地）
  LOCATION_CORRECTION  地点修改：当前常驻地，附不核发区域与调整明细
  RECORD_CORRECT       档案任职字段更正（立即生效）

A movement keeps before/after values. Effective date today or earlier -> applied at once; later ->
待生效, applied by the background scan on that date. When the archive no longer holds the recorded
"before" values the movement is blocked (待核对) instead of overwriting newer facts. Pending or
blocked movements can be withdrawn with a reason; nothing is deleted.

Entries from 员工与人事 (入职、转正、任职变更、任职更正、离职) are listed read-only.
"""
from __future__ import annotations

import io
import json
from datetime import date, datetime, timezone
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request

from core import hr_archive
from core.erp_business.api import BusinessCommand
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

KIND = 'erp_hr_movement'
TYPES = {
    'PROMOTION': {'label': '晋升', 'fields': ['personnelLevel'], 'immediate': False},
    'ORG_ADJUST': {'label': '二级部门调整', 'fields': ['secondLevelDepartment'], 'immediate': False},
    'LOCATION_CHANGE': {'label': '地点变更', 'fields': ['currentSocialInsuranceCity', 'onboardingCity', 'residentCity'], 'immediate': False},
    'LOCATION_CORRECTION': {'label': '地点修改', 'fields': ['residentCity'], 'immediate': False},
    'RECORD_CORRECT': {'label': '档案任职字段更正', 'fields': sorted(hr_archive.MOVEMENT_ONLY), 'immediate': True},
}
DETAILS = {'LOCATION_CHANGE': ('changeType', 'changeReason', 'otherDescription'),
           'LOCATION_CORRECTION': ('nonPaymentArea', 'adjustmentDetails', 'otherDescription')}
STATUS = {'PENDING': '待生效', 'EFFECTIVE': '已生效', 'BLOCKED': '待核对', 'CANCELLED': '已撤销'}
FIELD_LABELS = {f['key']: f['label'] for f in hr_archive.SECTIONS['BASE']['fields']}
FIELD_LABELS.update({'role': '岗位', 'department': '部门', 'location': '工作地点', 'status': '人员状态',
                     'probation_end': '试用期结束', 'probation_status': '试用状态', 'confirmed_on': '转正日期',
                     'changeType': '变更类型', 'changeReason': '变更原因', 'otherDescription': '其他说明',
                     'nonPaymentArea': '不核发区域', 'adjustmentDetails': '调整明细'})
EMPLOYMENT_KINDS = {'probation.confirm': '转正', 'probation.extend': '延长试用期', 'probation.terminate': '试用期解除',
                    'assignment': '任职变更', 'assignment.correction': '任职更正'}
EMPLOYMENT_STATUS = {'applied': '已生效', 'scheduled': '待生效', 'blocked': '待核对', 'cancelled': '已撤销'}
OFFICE_ACTIONS = {'activate': '入职', 'depart': '发起离职交接', 'finish': '离职'}
SYSTEM = {'username': 'system', 'display_name': '系统（到期生效）'}


def _now():
    return datetime.now(timezone.utc).isoformat()


class OfficeHrMovements:
    def __init__(self, archive):
        self.archive = archive
        self.access, self.people = archive.access, archive.people
        self.auth, self.lock, self.store = archive.auth, archive.lock, archive.store
        self.today = archive.today
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr/movements', dependencies=[Depends(auth.read)])

        @router.get('')
        def listing(request: Request, q: str = Query(default='', max_length=160), type: str = Query(default='', max_length=40),
                    status: str = Query(default='', max_length=20), identity=Depends(auth.read)):
            self.people.basic(identity)
            result = self.list(identity, q, type, status)
            self.people.read_guard(request, identity)
            return result

        @router.get('/export.xlsx')
        def export(request: Request, q: str = Query(default='', max_length=160), type: str = Query(default='', max_length=40),
                   status: str = Query(default='', max_length=20), identity=Depends(auth.read)):
            self.people.basic(identity)
            effective = self.archive.effective(identity)
            if not effective.any('MOVEMENT', 'EXPORT'):
                raise Conflict('当前账号没有“异动管理”的导出权限。')
            items = [x for x in self.list(identity, q, type, status, action='EXPORT')['items']]
            content = self.workbook(items)
            self.people.read_guard(request, identity)
            return self.archive.xlsx(content, '异动记录.xlsx')

        @router.post('')
        def create(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.create(identity, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.post('/{movement_id}/{action}')
        def act(movement_id: UUID, action: str, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            if action not in {'effect', 'cancel'}:
                raise Missing('没有这项办理。')
            return protected_write(auth, self.lock, request, identity,
                                   lambda guard: self.act(identity, str(movement_id), action, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

    # ---------------------------------------------------------------- read
    def list(self, identity, q='', type_filter='', status_filter='', action='READ'):
        effective = self.archive.effective(identity)
        if not effective.any('MOVEMENT', 'READ'):
            raise Conflict('当前账号没有“异动管理”的查看权限，请联系管理员授权。')
        employees = {r['id']: r for r in self.archive.tenant_employees(identity, q)}
        visible = {k: v for k, v in employees.items() if effective.can('MOVEMENT', 'READ', self.archive.ref(v))
                   and (action == 'READ' or effective.can('MOVEMENT', action, self.archive.ref(v)))}
        items = []
        with self.store.readonly() as db:
            for raw in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 5001",
                                  (KIND, identity['tenant_id'])):
                row = Store.row(raw)
                d = row['data']
                person = visible.get(d['employee_id'])
                if not person:
                    continue
                can_write = effective.can('MOVEMENT', 'UPDATE', self.archive.ref(person))
                items.append({'id': row['id'], 'version': row['version'], 'source': 'movement', 'code': d['code'],
                              'type': d['type'], 'type_label': TYPES[d['type']]['label'], 'employee': self.person(person),
                              'effective_on': d['effective_on'], 'status': d['status'], 'status_label': STATUS[d['status']],
                              'changes': self.changes(d['before'], d['after']), 'details': d.get('details', {}),
                              'reason': d.get('reason', ''), 'note': d.get('blocked_reason') or d.get('cancel_reason') or '',
                              'actor': d['created_by']['display_name'], 'at': d['created_at'],
                              'can_effect': can_write and d['status'] in {'PENDING', 'BLOCKED'} and d['effective_on'] <= self.today().isoformat(),
                              'can_cancel': can_write and d['status'] in {'PENDING', 'BLOCKED'}})
        for person in visible.values():
            items.extend(self.employment_items(person))
        if type_filter:
            items = [x for x in items if x['type'] == type_filter]
        if status_filter:
            items = [x for x in items if x['status_label'] == STATUS.get(status_filter, status_filter)]
        items.sort(key=lambda x: (x['effective_on'] or '', x.get('at') or ''), reverse=True)
        return {'items': items[:1000], 'truncated': len(items) > 1000, 'types': {k: v['label'] for k, v in TYPES.items()},
                'statuses': STATUS, 'can_create': effective.any('MOVEMENT', 'CREATE'), 'can_export': effective.any('MOVEMENT', 'EXPORT')}

    def person(self, row):
        d = row['data']
        return {'id': row['id'], 'code': d.get('code', ''), 'name': d.get('name', ''), 'department': d.get('department') or ''}

    @staticmethod
    def changes(before, after):
        return [{'field': k, 'label': FIELD_LABELS.get(k, k), 'before': before.get(k, ''), 'after': v} for k, v in after.items()]

    def employment_items(self, row):
        """员工与人事 events, read-only (approvals and evidence stay in that flow)."""
        d = row['data']
        result = []
        for event in d.get('employment_history', []):
            label = EMPLOYMENT_KINDS.get(event.get('kind'))
            if not label:
                continue
            before, after = event.get('before') or {}, event.get('after') or {}
            status = EMPLOYMENT_STATUS.get(event.get('status'), event.get('status', ''))
            result.append({'id': 'employment:' + event.get('id', ''), 'source': 'employment', 'code': '', 'type': event['kind'],
                           'type_label': label, 'employee': self.person(row), 'effective_on': event.get('effective_on', ''),
                           'status': event.get('status', ''), 'status_label': status,
                           'changes': [c for c in self.changes(before, after) if c['before'] != c['after']],
                           'details': {}, 'reason': event.get('note', ''), 'note': event.get('blocked_reason', ''),
                           'actor': (event.get('actor') or {}).get('display_name', '') if isinstance(event.get('actor'), dict) else str(event.get('actor') or ''),
                           'at': event.get('at', ''), 'can_effect': False, 'can_cancel': False})
        for event in d.get('office_employment_history', []):
            label = OFFICE_ACTIONS.get(event.get('action'))
            if not label:
                continue
            changes = [{'field': k, 'label': FIELD_LABELS.get(k, k), 'before': (v or {}).get('before', ''), 'after': (v or {}).get('after', '')}
                       for k, v in (event.get('changes') or {}).items()]
            result.append({'id': 'employment:' + event.get('id', ''), 'source': 'employment', 'code': '', 'type': 'office.' + event['action'],
                           'type_label': label, 'employee': self.person(row), 'effective_on': str(event.get('at', ''))[:10],
                           'status': 'applied', 'status_label': '已办理', 'changes': changes, 'details': {}, 'reason': '', 'note': '',
                           'actor': (event.get('actor') or {}).get('display_name', '') if isinstance(event.get('actor'), dict) else '',
                           'at': event.get('at', ''), 'can_effect': False, 'can_cancel': False})
        return result

    # ---------------------------------------------------------------- write
    def archive_values(self, identity, employee_id, db):
        prior = self.archive.find(db, identity, employee_id, 'BASE', 'main')
        return prior, (self.archive.stored_values(prior) if prior else {})

    def create(self, identity, body, *, guard):
        f = body.fields
        kind = f.get('type')
        if kind not in TYPES:
            raise Conflict('请选择异动类型。')
        allowed = {'type', 'employee_id', 'effective_on', 'values', 'details'}
        if set(f) - allowed or not isinstance(f.get('values'), dict) or not isinstance(f.get('details', {}), dict):
            raise Conflict('请核对异动内容。')
        try:
            employee_id = str(UUID(str(f.get('employee_id'))))
            effective_on = date.fromisoformat(str(f.get('effective_on')))
        except ValueError:
            raise Conflict('请选择员工并填写生效日期。') from None
        spec = TYPES[kind]
        if spec['immediate']:
            effective_on = self.today()
        values = {}
        for key, value in f['values'].items():
            if key not in spec['fields'] or not isinstance(value, str) or len(value) > 200:
                raise Conflict('“' + spec['label'] + '”不包含“' + FIELD_LABELS.get(key, key) + '”，请重新填写。')
            if value.strip():
                values[key] = value.strip()
        details = {}
        for key, value in f.get('details', {}).items():
            if key not in DETAILS.get(kind, ()) or not isinstance(value, str) or len(value) > 1000:
                raise Conflict('异动说明格式不正确。')
            if value.strip():
                details[key] = value.strip()
        if kind == 'LOCATION_CHANGE' and not details.get('changeType'):
            raise Conflict('请填写变更类型（如：派驻、调动、个人申请）。')
        if kind == 'LOCATION_CORRECTION' and not values.get('residentCity'):
            raise Conflict('请填写当前常驻地。')
        effective = self.archive.effective(identity)
        dictionary = self.archive.dictionary(identity)
        if values.get('personnelLevel') and dictionary.get('PERSONNEL_LEVEL') and values['personnelLevel'] not in dictionary['PERSONNEL_LEVEL']:
            raise Conflict('人员级别“' + values['personnelLevel'] + '”不在字典选项中。')
        actor = {k: identity[k] for k in ('username', 'display_name')}

        def operation(db):
            row = self.archive.employee(identity, employee_id, db)
            ref = self.archive.ref(row)
            if not effective.can('MOVEMENT', 'CREATE', ref):
                raise Conflict('当前账号无权为这位员工登记异动。')
            if row['data'].get('status') == 'departed' and kind != 'RECORD_CORRECT':
                raise Conflict('该员工已离职，只能办理档案任职字段更正。')
            _, current = self.archive_values(identity, employee_id, db)
            after = dict(values)
            if kind == 'LOCATION_CHANGE' and 'currentSocialInsuranceCity' in after and current.get('currentSocialInsuranceCity'):
                after['previousSocialInsuranceCity'] = current['currentSocialInsuranceCity']
            after = {k: v for k, v in after.items() if v != current.get(k, '')}
            if not after:
                raise Conflict('没有需要变更的内容，请填写新的值。')
            pending = [Store.row(x) for x in db.execute(
                "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.employee_id')=? AND json_extract(data,'$.status') IN ('PENDING','BLOCKED')",
                (KIND, employee_id))]
            overlap = [p for p in pending if set(p['data']['after']) & set(after)]
            if overlap:
                raise Conflict('这位员工已有待生效的异动（' + overlap[0]['data']['code'] + '）涉及相同字段，请先处理或撤销。')
            before = {k: current.get(k, '') for k in after}
            object_id = str(uuid4())
            data = {'tenant_id': identity['tenant_id'], 'employee_id': employee_id, 'type': kind,
                    'code': 'YD-' + effective_on.strftime('%Y%m%d') + '-' + object_id[:6].upper(),
                    'before': before, 'after': after, 'details': details, 'reason': body.reason,
                    'effective_on': effective_on.isoformat(), 'status': 'PENDING', 'created_by': actor, 'created_at': _now(),
                    'history': [{'at': _now(), 'actor': actor, 'action': 'create', 'reason': body.reason}]}
            if effective_on <= self.today():
                self.apply(identity, data, db, actor)
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, KIND, 1, encoded(data), None))
            self.store.event(db, object_id, 'created', 1)
            return {'id': object_id, 'status': data['status'], 'code': data['code']}

        key = 'hr-movement:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, ['hr.movement.create', body.model_dump(mode='json')], operation, guard=guard)

    def apply(self, identity, data, db, actor):
        """Write after-values to the archive if it still holds the before-values; else block."""
        prior, current = self.archive_values(identity, data['employee_id'], db)
        stale = [k for k, v in data['before'].items() if current.get(k, '') != v]
        if stale:
            data.update(status='BLOCKED', blocked_reason='档案中' + '、'.join(FIELD_LABELS.get(k, k) for k in stale) + '已变化，请核对后撤销或重新登记。')
            data['history'].append({'at': _now(), 'actor': actor, 'action': 'block', 'reason': data['blocked_reason']})
            return False
        self.archive.write_record({**identity, **actor}, data['employee_id'], 'BASE', 'main', prior, {**current, **data['after']},
                                  'movement', TYPES[data['type']]['label'] + ' ' + data['code'], data['after'].keys(), db)
        data.update(status='EFFECTIVE', applied_at=_now())
        data.pop('blocked_reason', None)
        data['history'].append({'at': _now(), 'actor': actor, 'action': 'effect', 'reason': ''})
        return True

    def act(self, identity, movement_id, action, body, *, guard):
        if set(body.fields) - {'confirm'}:
            raise Conflict('请确认办理内容。')
        effective = self.archive.effective(identity)
        actor = {k: identity[k] for k in ('username', 'display_name')}

        def operation(db):
            raw = db.execute('SELECT * FROM records WHERE id=? AND kind=?', (movement_id, KIND)).fetchone()
            if not raw:
                raise Missing('未找到该异动记录。')
            row = Store.row(raw)
            data = json.loads(json.dumps(row['data']))
            if data['tenant_id'] != identity['tenant_id'] or row['version'] != body.version:
                raise Conflict('异动记录已有变化，请刷新后核对。')
            person = self.archive.employee(identity, data['employee_id'], db)
            if not effective.can('MOVEMENT', 'UPDATE', self.archive.ref(person)):
                raise Conflict('当前账号无权办理这位员工的异动。')
            if data['status'] not in {'PENDING', 'BLOCKED'}:
                raise Conflict('只有待生效或待核对的异动可以办理。')
            if action == 'cancel':
                data.update(status='CANCELLED', cancel_reason=body.reason)
                data['history'].append({'at': _now(), 'actor': actor, 'action': 'cancel', 'reason': body.reason})
            else:
                if data['effective_on'] > self.today().isoformat():
                    raise Conflict('未到生效日期，不能提前生效。')
                if not self.apply(identity, data, db, actor):
                    raise Conflict(data['blocked_reason'])
            if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                          (row['version'] + 1, encoded(data), row['id'], row['version'])).rowcount != 1:
                raise Conflict('异动记录已有变化，请刷新后核对。')
            self.store.event(db, row['id'], 'hr.movement.' + action, row['version'] + 1)
            return {'id': row['id'], 'status': data['status']}

        key = 'hr-movement-act:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, ['hr.movement.' + action, movement_id, body.model_dump(mode='json')], operation, guard=guard)

    def advance(self):
        """Background scan: apply pending movements whose date has come (or block them)."""
        today = self.today().isoformat()
        with self.lock, self.store.connect() as db:
            rows = [Store.row(x) for x in db.execute(
                "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.status')='PENDING' AND json_extract(data,'$.effective_on')<=?",
                (KIND, today))]
            for row in rows:
                data = json.loads(json.dumps(row['data']))
                identity = {'tenant_id': data['tenant_id'], **SYSTEM}
                self.apply(identity, data, db, dict(SYSTEM))
                db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                           (row['version'] + 1, encoded(data), row['id'], row['version']))
                self.store.event(db, row['id'], 'hr.movement.advance', row['version'] + 1)
        return len(rows)

    @staticmethod
    def workbook(items):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = '异动记录'
        sheet.append(['员工编号', '姓名', '部门', '异动类型', '变更内容', '生效日期', '状态', '原因', '来源', '登记人'])
        for x in items:
            change = '；'.join(c['label'] + '：' + (c['before'] or '（空）') + ' → ' + (c['after'] or '（空）') for c in x['changes'])
            sheet.append([hr_archive._excel_safe(v) for v in (x['employee']['code'], x['employee']['name'], x['employee']['department'],
                          x['type_label'], change, x['effective_on'], x['status_label'], x['reason'],
                          '人事异动' if x['source'] == 'movement' else '员工与人事', x['actor'])])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()
