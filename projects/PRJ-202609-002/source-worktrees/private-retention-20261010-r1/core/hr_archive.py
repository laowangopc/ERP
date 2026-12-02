"""Employee archive (员工档案): HR's BASE and CONTACTS sections on top of the workbench employees.

* Master fields (员工编号、姓名、部门、岗位、状态、入职/离职) come from the employee record and are
  read-only here; they change through onboarding/movements.
* Movement-only fields (社保地、入职地、常驻地、二级部门、人员级别、转正日期、离职原因、去向) take a
  first value here; later changes go through 异动管理.
* Sensitive fields are encrypted at rest (core.archive_cipher) and only shown per field grant.
* Every read/write applies the ARCHIVE grants of core.access_grants (scope per employee, field modes).

Routes (prefix /api/erp/office/hr/archives):
  GET  ''                                  visible employees (search)
  GET  /export.xlsx                        list export (EXPORT)
  GET  /template.xlsx                      import template (IMPORT)
  POST /import?mode=check|apply            Excel import of BASE values for existing employees (IMPORT + UPDATE)
  GET  /{employee_id}                      archive sections with field modes
  GET  /{employee_id}/export.xlsx          one employee (EXPORT)
  POST /{employee_id}/{section}/{record}   save values (UPDATE), version-checked
  POST /{employee_id}/CONTACTS/{record}/void   void one contact row (UPDATE)
"""
from __future__ import annotations

import io
import json
import re
from datetime import date, datetime, timezone
from hashlib import sha256
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from core import access_grants as grants
from core import people_authority as people_access
from core.archive_cipher import ArchiveCipher
from core.erp_business.api import BusinessCommand
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

KIND = 'erp_hr_archive'
# Every per-employee section of the HR catalog (violations are kept with their own records).
ALL_SECTIONS = {s['key']: s for s in json.loads((grants.DATA / 'hr_archive_fields.json').read_text(encoding='utf-8'))
                if s['key'] != 'VIOLATION'}
# The archive page itself; other sections belong to their modules' ledgers (差旅差补、项目派驻 ...).
SECTIONS = {k: v for k, v in ALL_SECTIONS.items() if k in ('BASE', 'CONTACTS')}
UUID_KEY = r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}'
MASTER = {'employeeNo': 'code', 'name': 'name', 'department': 'department', 'status': 'status', 'position': 'role',
          'joinDate': 'start', 'leaveDate': 'end', 'email': None}
STATUS_LABELS = {'onboarding': '入职办理中', 'active': '在职', 'probation': '试用期', 'offboarding': '离职交接中', 'departed': '已离职'}
MOVEMENT_ONLY = {'previousSocialInsuranceCity', 'currentSocialInsuranceCity', 'onboardingCity', 'residentCity',
                 'secondLevelDepartment', 'personnelLevel', 'regularizationDate', 'leaveReason', 'destination'}
COMPUTED = {'rowNumber', 'calculationAsOfDate', 'age', 'companyServiceYears'}
DICTIONARY_FIELDS = {'ethnicity': 'ETHNICITY', 'resourceType': 'RESOURCE_TYPE', 'personnelLevel': 'PERSONNEL_LEVEL',
                     'education.first.level': 'EDUCATION', 'education.second.level': 'EDUCATION', 'highestEducation': 'EDUCATION'}
MAX_VALUE = 2000
MAX_ROWS = 200
MAX_IMPORT_ROWS = 2000
MAX_IMPORT_BYTES = 5 * 1024 * 1024
SAFE_SHEET_PREFIX = ('=', '+', '-', '@')


def _now():
    return datetime.now(timezone.utc).isoformat()


def _excel_safe(value):
    """Spreadsheet formula injection guard for exported text."""
    text = '' if value is None else str(value)
    return "'" + text if text.startswith(SAFE_SHEET_PREFIX) else text


def _years(start, today):
    try:
        begin = date.fromisoformat(str(start)[:10])
    except ValueError:
        return ''
    return f'{max((today - begin).days, 0) / 365.25:.1f}'


def _age(values, today):
    raw = values.get('birthDate') or ''
    if not raw and re.fullmatch(r'\d{17}[\dXx]', values.get('idNumber') or ''):
        number = values['idNumber']
        raw = f'{number[6:10]}-{number[10:12]}-{number[12:14]}'
    try:
        born = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return ''
    return str(today.year - born.year - ((today.month, today.day) < (born.month, born.day)))


class OfficeHrArchive:
    def __init__(self, hr_access, key_path, today=date.today):
        self.access = hr_access
        self.people = hr_access.people
        self.office, self.auth, self.lock = hr_access.office, hr_access.auth, hr_access.lock
        self.store = self.people.store
        self.cipher = ArchiveCipher(key_path)
        self.today = today
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr/archives', dependencies=[Depends(auth.read)])

        @router.get('')
        def employees(request: Request, q: str = Query(default='', max_length=160), identity=Depends(auth.read)):
            self.people.basic(identity)
            effective = self.effective(identity)
            if not effective.any('ARCHIVE', 'READ'):
                raise Conflict('当前账号没有“员工档案”的查看权限，请联系管理员授权。')
            items = []
            for row in self.tenant_employees(identity, q):
                ref = self.ref(row)
                if not effective.can('ARCHIVE', 'READ', ref):
                    continue
                modes = self.modes(effective, 'READ', ref)
                master = self.master_values(row)
                items.append({'id': row['id'], 'values': {k: v for k, v in master.items() if self.field_mode(modes, 'BASE', k) != 'HIDDEN'}})
            result = {'items': items[:500], 'truncated': len(items) > 500,
                      'can_import': effective.any('ARCHIVE', 'IMPORT'), 'can_export': effective.any('ARCHIVE', 'EXPORT')}
            self.people.read_guard(request, identity)
            return result

        @router.get('/template.xlsx')
        def template(request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            effective = self.effective(identity)
            if not effective.any('ARCHIVE', 'IMPORT'):
                raise Conflict('当前账号没有“员工档案”的导入权限。')
            content = self.template_bytes(effective)
            self.people.read_guard(request, identity)
            return self.xlsx(content, '员工档案导入模板.xlsx')

        @router.get('/export.xlsx')
        def export_all(request: Request, q: str = Query(default='', max_length=160), identity=Depends(auth.read)):
            self.people.basic(identity)
            effective = self.effective(identity)
            if not effective.any('ARCHIVE', 'EXPORT'):
                raise Conflict('当前账号没有“员工档案”的导出权限。')
            content = self.export_list(identity, effective, q)
            self.people.read_guard(request, identity)
            return self.xlsx(content, '员工档案.xlsx')

        @router.post('/import')
        async def import_archive(request: Request, mode: str = Query(pattern='^(check|apply)$'), x_command_key: str = Header(),
                                 x_change_reason: str = Header(), identity=Depends(auth.write)):
            raw = await request.body()
            if len(raw) > MAX_IMPORT_BYTES:
                raise Conflict('导入文件超过 5 MB，请分批导入。')
            reason = unquote(x_change_reason).strip()
            if not 2 <= len(reason) <= 1000:
                raise Conflict('请填写导入说明（2–1000 字）。')

            def run():
                self.people.basic(identity)
                effective = self.effective(identity)
                if not effective.any('ARCHIVE', 'IMPORT'):
                    raise Conflict('当前账号没有“员工档案”的导入权限。')
                plan = self.import_plan(identity, effective, raw)
                if mode == 'check':
                    return plan['report']
                if plan['report']['errors']:
                    raise Conflict('导入文件中有 ' + str(plan['report']['errors']) + ' 行需要修正，请先检查后再导入。')
                return protected_write(auth, self.lock, request, identity,
                                       lambda guard: self.apply_import(identity, plan, x_command_key, reason, raw, guard=guard),
                                       extra_guard=lambda: self.people.basic(identity))
            return await run_in_threadpool(run)

        @router.get('/{employee_id}')
        def archive(employee_id: UUID, request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            result = self.view(identity, str(employee_id))
            self.people.read_guard(request, identity)
            return result

        @router.get('/{employee_id}/export.xlsx')
        def export_one(employee_id: UUID, request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            view = self.view(identity, str(employee_id), action='EXPORT')
            content = self.export_one(view)
            self.people.read_guard(request, identity)
            return self.xlsx(content, '员工档案-' + (view['employee'].get('employeeNo') or view['employee']['id'][:8]) + '.xlsx')

        @router.post('/{employee_id}/{section}/{record_key}')
        def save(employee_id: UUID, section: str, record_key: str, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity,
                                   lambda guard: self.save(identity, str(employee_id), section, record_key, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.post('/{employee_id}/CONTACTS/{record_key}/void')
        def void(employee_id: UUID, record_key: str, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity,
                                   lambda guard: self.void(identity, str(employee_id), record_key, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

    # ---------------------------------------------------------------- access helpers
    def effective(self, identity):
        return self.access.roles.effective(identity)

    @staticmethod
    def ref(row):
        return {'id': row['id'], 'data': {'department': row['data'].get('department'), 'projects': row['data'].get('projects') or []}}

    @staticmethod
    def modes(effective, action, ref):
        return effective.fields('ARCHIVE', action, ref)

    @staticmethod
    def field_mode(modes, section, key):
        field = next((f for f in SECTIONS[section]['fields'] if f['key'] == key), None)
        return modes.get(field['permission'], 'HIDDEN') if field else 'HIDDEN'

    def tenant_employees(self, identity, q=''):
        needle = q.strip().lower()
        with self.store.readonly() as db:
            rows = []
            for raw in db.execute("SELECT * FROM records WHERE kind='employee' ORDER BY rowid DESC LIMIT 5001"):
                row = Store.row(raw)
                if people_access.scope(row, db) != identity['tenant_id']:
                    continue
                d = row['data']
                if needle and needle not in (str(d.get('code', '')) + ' ' + str(d.get('name', ''))).lower():
                    continue
                rows.append(row)
            self.attach_projects(identity, rows, db)
        if len(rows) > 5000:
            raise Conflict('员工较多，请按工号或姓名缩小查询。')
        return sorted(rows, key=lambda r: str(r['data'].get('code', '')))

    @staticmethod
    def attach_projects(identity, rows, db):
        """Projects an employee belongs to (项目派驻 rows, not voided), for 指定项目 grants."""
        if not rows:
            return
        projects = {}
        for raw in db.execute("SELECT data FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.section')='PROJECT_HISTORY'",
                              (KIND, identity['tenant_id'])):
            data = raw[0] if isinstance(raw[0], dict) else json.loads(raw[0])
            name = (data.get('values') or {}).get('projectName')
            if name and not data.get('voided'):
                projects.setdefault(data['employee_id'], set()).add(name)
        for row in rows:
            row['data'] = {**row['data'], 'projects': sorted(projects.get(row['id'], ()))}

    def employee(self, identity, employee_id, db=None):
        def read(view):
            row = people_access.employee(self.store, employee_id, identity['tenant_id'], view)
            self.attach_projects(identity, [row], view)
            return row
        if db is not None:
            return read(db)
        with self.store.readonly() as view:
            return read(view)

    def master_values(self, row):
        d = row['data']
        values = {}
        for key, source in MASTER.items():
            value = d.get(source) if source else ''
            if key == 'status':
                value = STATUS_LABELS.get(value, value or '')
            values[key] = '' if value is None else str(value)
        return values

    # ---------------------------------------------------------------- storage
    @staticmethod
    def dedupe(tenant, employee_id, section, record_key):
        return 'hr-archive:' + encoded([tenant, employee_id, section, record_key])

    def records(self, identity, employee_id, db):
        rows = [Store.row(x) for x in db.execute(
            "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? ORDER BY rowid",
            (KIND, identity['tenant_id'], employee_id))]
        return rows

    def stored_values(self, row):
        d = row['data']
        return {**d.get('values', {}), **self.cipher.open(d.get('sealed', ''), row['id'] + ':' + d['employee_id'])}

    # ---------------------------------------------------------------- read
    def view(self, identity, employee_id, action='READ'):
        effective = self.effective(identity)
        with self.store.readonly() as db:
            row = self.employee(identity, employee_id, db)
            ref = self.ref(row)
            if not effective.can('ARCHIVE', 'READ', ref) or (action != 'READ' and not effective.can('ARCHIVE', action, ref)):
                raise Conflict('当前账号无权' + ('查看' if action == 'READ' else '导出') + '这位员工的档案。')
            stored = self.records(identity, employee_id, db)
        read_modes = self.modes(effective, 'READ', ref)
        write_modes = self.modes(effective, 'UPDATE', ref) if effective.can('ARCHIVE', 'UPDATE', ref) else {}
        master = self.master_values(row)
        today = self.today()
        sections = []
        for key, section in SECTIONS.items():
            fields = []
            for f in section['fields']:
                mode = read_modes.get(f['permission'], 'HIDDEN')
                if mode == 'HIDDEN':
                    continue
                locked = ('master' if f['key'] in MASTER else 'computed' if f['key'] in COMPUTED else None)
                writable = write_modes.get(f['permission']) == 'WRITE' and locked is None and mode != 'MASKED'
                fields.append({'key': f['key'], 'label': f['label'], 'group': f['group'], 'mode': mode, 'writable': writable,
                               'locked': locked, 'movement_only': f['key'] in MOVEMENT_ONLY,
                               'dictionary': DICTIONARY_FIELDS.get(f['key']), 'sensitive': f['key'] in grants.SENSITIVE_ARCHIVE_FIELDS})
            entries = []
            rows = [r for r in stored if r['data']['section'] == key]
            if key == 'BASE' and not rows:
                rows = [None]
            for record in rows:
                values = self.stored_values(record) if record else {}
                values.update(master if key == 'BASE' else {k: master[k] for k in ('employeeNo', 'name', 'joinDate', 'leaveDate')})
                if key == 'BASE':
                    values.update({'rowNumber': '1', 'calculationAsOfDate': today.isoformat(), 'age': _age(values, today),
                                   'companyServiceYears': _years(row['data'].get('service_start') or row['data'].get('start'), today)})
                shown = {}
                for field in fields:
                    value = values.get(field['key'], '')
                    shown[field['key']] = grants.mask(value, field['key']) if field['mode'] == 'MASKED' and value else value
                entries.append({'record_key': record['data']['record_key'] if record else 'main', 'version': record['version'] if record else 0,
                                'voided': record['data'].get('voided') if record else None, 'values': shown,
                                'changes': len(record['data'].get('history', [])) if record else 0})
            sections.append({'key': key, 'label': section['label'], 'multiple': section['multiple'], 'fields': fields,
                             'writable': any(f['writable'] for f in fields), 'entries': entries})
        visible_master = {k: v for k, v in master.items() if read_modes.get(self.permission('BASE', k), 'HIDDEN') != 'HIDDEN'}
        return {'employee': {'id': employee_id, **visible_master}, 'sections': sections,
                'can_export': effective.can('ARCHIVE', 'EXPORT', ref)}

    @staticmethod
    def permission(section, key):
        return next(f['permission'] for f in SECTIONS[section]['fields'] if f['key'] == key)

    # ---------------------------------------------------------------- write
    def dictionary(self, identity):
        return {c['category']: {x['value'] for x in c['items']} for c in self.access.categories(identity['tenant_id'], include_disabled=True)}

    def check_values(self, identity, section, ref, current, incoming, effective, dictionary):
        """Validated changes {key: value}; raises Conflict with the first problem."""
        resource = ALL_SECTIONS[section]['resource']
        write_modes = effective.fields(resource, 'UPDATE', ref) if effective.can(resource, 'UPDATE', ref) else {}
        defined = {f['key']: f for f in ALL_SECTIONS[section]['fields']}
        changes = {}
        for key, value in incoming.items():
            field = defined.get(key)
            if field is None:
                raise Conflict('资料字段不在员工档案范围内。')
            if not isinstance(value, str) or len(value) > MAX_VALUE or '\x00' in value:
                raise Conflict(field['label'] + '的内容不正确（最多 ' + str(MAX_VALUE) + ' 字）。')
            value = value.strip()
            before = current.get(key, '')
            if value == before:
                continue
            if key in MASTER:
                raise Conflict(field['label'] + '在员工任职信息中维护，请通过入职或异动办理。')
            if key in COMPUTED:
                raise Conflict(field['label'] + '由系统计算，不能直接修改。')
            if write_modes.get(field['permission']) != 'WRITE':
                raise Conflict('当前账号无权修改“' + field['label'] + '”。')
            if section == 'BASE' and key in MOVEMENT_ONLY and before:
                raise Conflict(field['label'] + '已登记，后续变化请在“人事业务 / 异动管理”中办理。')
            category = DICTIONARY_FIELDS.get(key)
            if value and category and dictionary.get(category) and value not in dictionary[category]:
                raise Conflict(field['label'] + '“' + value + '”不在字典选项中，请从下拉中选择或先在字典管理中添加。')
            changes[key] = value
        return changes

    def write_record(self, identity, employee_id, section, record_key, prior, values, action, reason, changed, db):
        tenant = identity['tenant_id']
        actor = {k: identity[k] for k in ('username', 'display_name')}
        plain = {k: v for k, v in values.items() if k not in grants.SENSITIVE_ARCHIVE_FIELDS and k not in MASTER and k not in COMPUTED}
        secret = {k: v for k, v in values.items() if k in grants.SENSITIVE_ARCHIVE_FIELDS and v}
        event = {'at': _now(), 'actor': actor, 'reason': reason, 'action': action, 'fields': sorted(changed)}
        if prior:
            data = {**prior['data'], 'values': plain, 'sealed': self.cipher.seal(secret, prior['id'] + ':' + employee_id),
                    'history': [*prior['data'].get('history', []), event][-500:]}
            if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                          (prior['version'] + 1, encoded(data), prior['id'], prior['version'])).rowcount != 1:
                raise Conflict('档案刚被修改，请刷新后重新核对。')
            self.store.event(db, prior['id'], 'hr.archive.' + action, prior['version'] + 1)
            return prior['id'], prior['version'] + 1
        object_id = str(uuid4())
        data = {'tenant_id': tenant, 'employee_id': employee_id, 'section': section, 'record_key': record_key,
                'values': plain, 'sealed': self.cipher.seal(secret, object_id + ':' + employee_id), 'voided': None, 'history': [event]}
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, KIND, 1, encoded(data), self.dedupe(tenant, employee_id, section, record_key)))
        self.store.event(db, object_id, 'created', 1)
        return object_id, 1

    def find(self, db, identity, employee_id, section, record_key):
        raw = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                         (KIND, self.dedupe(identity['tenant_id'], employee_id, section, record_key))).fetchone()
        return Store.row(raw) if raw else None

    def save(self, identity, employee_id, section, record_key, body, *, guard, sections=SECTIONS):
        """Save one record; `sections` limits which catalog sections the calling page may write."""
        if section not in sections:
            raise Missing('档案类别不存在。')
        resource = ALL_SECTIONS[section]['resource']
        multiple = ALL_SECTIONS[section]['multiple']
        if not multiple and record_key != 'main' or multiple and not re.fullmatch(UUID_KEY, record_key):
            raise Conflict('明细标识不正确，请刷新后重试。')
        incoming = body.fields.get('values')
        if set(body.fields) != {'values'} or not isinstance(incoming, dict) or len(incoming) > 200:
            raise Conflict('请核对档案内容。')
        effective = self.effective(identity)
        dictionary = self.dictionary(identity)

        def operation(db):
            row = self.employee(identity, employee_id, db)
            ref = self.ref(row)
            if not effective.can(resource, 'UPDATE', ref):
                raise Conflict('当前账号无权修改这位员工的' + ALL_SECTIONS[section]['label'] + '。')
            prior = self.find(db, identity, employee_id, section, record_key)
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('档案刚被修改，请刷新后重新核对。')
            if prior and prior['data'].get('voided'):
                raise Conflict('该记录已作废，不能修改。')
            if multiple and not prior and sum(1 for r in self.records(identity, employee_id, db) if r['data']['section'] == section) >= MAX_ROWS:
                raise Conflict(ALL_SECTIONS[section]['label'] + '每人最多 ' + str(MAX_ROWS) + ' 条。')
            current = self.stored_values(prior) if prior else {}
            # Hidden/masked values the caller cannot see are never touched: keep stored ones.
            changes = self.check_values(identity, section, ref, current, incoming, effective, dictionary)
            if not changes:
                raise Conflict('没有需要保存的修改。')
            object_id, version = self.write_record(identity, employee_id, section, record_key, prior, {**current, **changes},
                                                   'create' if not prior else 'update', body.reason, changes.keys(), db)
            return {'id': object_id, 'version': version}

        key = 'hr-archive:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        saved = self.store.command(key, ['hr.archive.save', employee_id, section, record_key, body.model_dump(mode='json')], operation, guard=guard)
        return self.view(identity, employee_id) if sections is SECTIONS else saved

    def void(self, identity, employee_id, record_key, body, *, guard, section='CONTACTS', sections=SECTIONS):
        if section not in sections or not ALL_SECTIONS[section]['multiple']:
            raise Missing('该类资料不能作废。')
        resource = ALL_SECTIONS[section]['resource']
        if set(body.fields) - {'confirm'}:
            raise Conflict('请确认作废。')
        effective = self.effective(identity)

        def operation(db):
            row = self.employee(identity, employee_id, db)
            if not effective.can(resource, 'UPDATE', self.ref(row)):
                raise Conflict('当前账号无权修改这位员工的' + ALL_SECTIONS[section]['label'] + '。')
            prior = self.find(db, identity, employee_id, section, record_key)
            if not prior or prior['version'] != body.version:
                raise Conflict('记录刚被修改，请刷新后重新核对。')
            if prior['data'].get('voided'):
                raise Conflict('该记录已作废。')
            actor = {k: identity[k] for k in ('username', 'display_name')}
            data = {**prior['data'], 'voided': {'at': _now(), 'actor': actor, 'reason': body.reason},
                    'history': [*prior['data'].get('history', []), {'at': _now(), 'actor': actor, 'reason': body.reason, 'action': 'void', 'fields': []}]}
            if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                          (prior['version'] + 1, encoded(data), prior['id'], prior['version'])).rowcount != 1:
                raise Conflict('记录刚被修改，请刷新后重新核对。')
            self.store.event(db, prior['id'], 'hr.archive.void', prior['version'] + 1)
            return {'id': prior['id']}

        key = 'hr-archive-void:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        voided = self.store.command(key, ['hr.archive.void', employee_id, section, record_key, body.model_dump(mode='json')], operation, guard=guard)
        return self.view(identity, employee_id) if sections is SECTIONS else voided

    # ---------------------------------------------------------------- Excel
    @staticmethod
    def xlsx(content, filename):
        return Response(content, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                        headers={'Content-Disposition': 'attachment; filename="employee-archive.xlsx"; filename*=UTF-8\'\'' + quote(filename),
                                 'Cache-Control': 'no-store'})

    @staticmethod
    def import_fields(effective):
        modes = effective.fields('ARCHIVE', 'UPDATE', any_scope=True)
        return [f for f in SECTIONS['BASE']['fields']
                if f['key'] not in MASTER and f['key'] not in COMPUTED and modes.get(f['permission']) == 'WRITE']

    def template_bytes(self, effective):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = '员工档案'
        fields = self.import_fields(effective)
        sheet.append(['员工编号'] + [f['header'] for f in fields])
        sheet.freeze_panes = 'B2'
        notes = book.create_sheet('填写说明')
        for line in ('按“员工编号”匹配已有员工；本表不新建员工（新员工请走入职办理）。',
                     '留空表示不修改；字典字段请填写字典管理中的选项。',
                     '社保地、入职地、常驻地、二级部门、人员级别、转正日期、离职原因、去向：只能首次填写，之后通过异动办理。',
                     '先“检查”，没有问题再“导入”；导入在一个事务中完成，任何一行失败都不会写入。'):
            notes.append([line])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()

    def import_plan(self, identity, effective, raw):
        from openpyxl import load_workbook
        try:
            book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise Conflict('无法读取 Excel 文件，请使用导入模板（.xlsx）。') from None
        sheet = book.worksheets[0]
        rows = sheet.iter_rows(values_only=True)
        header = [str(x).strip() if x is not None else '' for x in next(rows, [])]
        if not header or header[0] != '员工编号':
            raise Conflict('第一列必须是“员工编号”，请使用导入模板。')
        by_header = {}
        for f in SECTIONS['BASE']['fields']:
            by_header.setdefault(f['header'], f)
            by_header.setdefault(f['label'], f)
        columns = []
        for index, name in enumerate(header[1:], start=1):
            if not name:
                continue
            field = by_header.get(name)
            if not field:
                raise Conflict('无法识别的列“' + name + '”，请使用导入模板。')
            columns.append((index, field))
        employees = {str(r['data'].get('code', '')): r for r in self.tenant_employees(identity)}
        dictionary = self.dictionary(identity)
        report_rows, changes_by_employee, seen = [], {}, set()
        with self.store.readonly() as db:
            for number, values in enumerate(rows, start=2):
                if number - 1 > MAX_IMPORT_ROWS:
                    raise Conflict('单次最多导入 ' + str(MAX_IMPORT_ROWS) + ' 行。')
                if values is None or all(v in (None, '') for v in values):
                    continue
                code = str(values[0]).strip() if values[0] is not None else ''
                entry = {'row': number, 'employee_no': code, 'name': '', 'fields': 0, 'error': ''}
                try:
                    if not code:
                        raise Conflict('缺少员工编号。')
                    if code in seen:
                        raise Conflict('员工编号重复出现。')
                    seen.add(code)
                    row = employees.get(code)
                    if not row:
                        raise Conflict('找不到该员工编号（本表不新建员工）。')
                    entry['name'] = row['data'].get('name', '')
                    ref = self.ref(row)
                    if not effective.can('ARCHIVE', 'IMPORT', ref) or not effective.can('ARCHIVE', 'UPDATE', ref):
                        raise Conflict('无权导入这位员工的档案。')
                    prior = self.find(db, identity, row['id'], 'BASE', 'main')
                    current = self.stored_values(prior) if prior else {}
                    incoming = {}
                    for index, field in columns:
                        cell = values[index] if index < len(values) else None
                        if cell is None or cell == '':
                            continue
                        incoming[field['key']] = cell.isoformat()[:10] if isinstance(cell, (date, datetime)) else str(cell).strip()
                    changes = self.check_values(identity, 'BASE', ref, current, incoming, effective, dictionary)
                    entry['fields'] = len(changes)
                    if changes:
                        changes_by_employee[row['id']] = (prior['version'] if prior else 0, changes)
                except Conflict as problem:
                    entry['error'] = str(problem)
                report_rows.append(entry)
        errors = sum(1 for r in report_rows if r['error'])
        report = {'rows': report_rows[:500], 'total': len(report_rows), 'errors': errors,
                  'employees': len(changes_by_employee), 'fields': sum(len(c) for _, c in changes_by_employee.values())}
        return {'report': report, 'changes': changes_by_employee}

    def apply_import(self, identity, plan, command_key, reason, raw, *, guard):
        digest = sha256(raw).hexdigest()

        def operation(db):
            for employee_id, (version, changes) in plan['changes'].items():
                prior = self.find(db, identity, employee_id, 'BASE', 'main')
                if (prior['version'] if prior else 0) != version:
                    raise Conflict('检查后有档案被修改，请重新检查后再导入。')
                current = self.stored_values(prior) if prior else {}
                self.write_record(identity, employee_id, 'BASE', 'main', prior, {**current, **changes},
                                  'import', reason + '（导入文件 ' + digest[:12] + '）', changes.keys(), db)
            return {'employees': len(plan['changes'])}

        key = 'hr-archive-import:' + sha256(encoded([identity['tenant_id'], identity['username'], command_key]).encode()).hexdigest()
        self.store.command(key, ['hr.archive.import', digest, reason], operation, guard=guard)
        return {**plan['report'], 'applied': True}

    def export_list(self, identity, effective, q):
        from openpyxl import Workbook
        header_modes = effective.fields('ARCHIVE', 'READ', any_scope=True)
        fields = [f for f in SECTIONS['BASE']['fields'] if header_modes.get(f['permission'], 'HIDDEN') != 'HIDDEN']
        book = Workbook()
        sheet = book.active
        sheet.title = '员工档案'
        sheet.append([f['label'] for f in fields])
        for row in self.tenant_employees(identity, q):
            ref = self.ref(row)
            if not effective.can('ARCHIVE', 'EXPORT', ref) or not effective.can('ARCHIVE', 'READ', ref):
                continue
            view = self.view(identity, row['id'], action='EXPORT')
            base = next(s for s in view['sections'] if s['key'] == 'BASE')
            values = base['entries'][0]['values']
            sheet.append([_excel_safe(values.get(f['key'], '')) for f in fields])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()

    @staticmethod
    def export_one(view):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = '人员基础信息'
        sheet.append(['分组', '字段', '内容'])
        base = next((s for s in view['sections'] if s['key'] == 'BASE'), None)
        if base:
            for field in base['fields']:
                sheet.append([field['group'], field['label'], _excel_safe(base['entries'][0]['values'].get(field['key'], ''))])
        contacts = next((s for s in view['sections'] if s['key'] == 'CONTACTS'), None)
        if contacts:
            other = book.create_sheet('紧急联系人')
            other.append([f['label'] for f in contacts['fields']] + ['状态'])
            for entry in contacts['entries']:
                other.append([_excel_safe(entry['values'].get(f['key'], '')) for f in contacts['fields']] + ['已作废' if entry['voided'] else '有效'])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()
