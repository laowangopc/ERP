"""差补标准 and the per-employee lookup used by 差旅差补, reimbursement review and payroll.

A standard is an amount per day / month / trip for one type (差补、差旅、住宿), optionally limited to
a region and a personnel level, valid over a date range. For one employee and day, the most specific
enabled standard of each type applies: region+level > region > level > general. Overlapping validity
for the same type/region/level is refused.

Routes (prefix /api/erp/office/hr/travel):
  GET  /standards                 list (TRAVEL READ)
  POST /standards                 create (version 0) / update by id (TRAVEL UPDATE, company-wide)
  GET  /standards/export.xlsx     export (TRAVEL EXPORT)
  GET  /applicable/{employee_id}  ?on=&city= standards that apply + the employee's active
                                  不核发区域 / 特殊情况 records on that day (TRAVEL READ on the employee)
"""
from __future__ import annotations

import io
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request

from core import hr_archive
from core.erp_business.api import BusinessCommand
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

KIND = 'erp_hr_allowance_standard'
TYPES = {'ALLOWANCE': '差补', 'TRAVEL': '差旅', 'LODGING': '住宿'}
UNITS = {'DAY': '天', 'MONTH': '月', 'TIME': '次'}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _day(value):
    """Ledger dates are free text from spreadsheets: accept 2026-09-14, 2026/9/14, 2026.9.14, 2026年9月14日."""
    match = re.match(r'\s*(\d{4})\D(\d{1,2})\D(\d{1,2})', str(value or ''))
    if not match:
        return None
    try:
        return date(*(int(x) for x in match.groups()))
    except ValueError:
        return None


def rank(standard, city, level):
    """-1 when it does not apply; higher is more specific."""
    region, grade = standard['region'], standard['personnel_level']
    if region and region != city or grade and grade != level:
        return -1
    return (2 if region else 0) + (1 if grade else 0)


def choose(standards, city, level, on):
    chosen = {}
    for s in standards:
        if not s['enabled'] or s['effective_from'] > on or (s['effective_to'] and s['effective_to'] < on):
            continue
        score = rank(s, city, level)
        if score < 0:
            continue
        best = chosen.get(s['allowance_type'])
        if best is None or score > rank(best, city, level):
            chosen[s['allowance_type']] = s
    return [chosen[t] for t in TYPES if t in chosen]


class OfficeHrTravel:
    def __init__(self, archive):
        self.archive, self.people = archive, archive.people
        self.auth, self.lock, self.store = archive.auth, archive.lock, archive.store
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr/travel', dependencies=[Depends(auth.read)])

        @router.get('/standards')
        def standards(request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            effective = self.archive.effective(identity)
            if not effective.any('TRAVEL', 'READ'):
                raise Conflict('当前账号没有“差旅差补”的查看权限，请联系管理员授权。')
            result = {'items': self.standards(identity), 'types': TYPES, 'units': UNITS, 'can_manage': effective.can('TRAVEL', 'UPDATE'),
                      'can_export': effective.any('TRAVEL', 'EXPORT')}
            self.people.read_guard(request, identity)
            return result

        @router.get('/standards/export.xlsx')
        def export(request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            if not self.archive.effective(identity).any('TRAVEL', 'EXPORT'):
                raise Conflict('当前账号没有“差旅差补”的导出权限。')
            content = self.export(identity)
            self.people.read_guard(request, identity)
            return self.archive.xlsx(content, '差补标准.xlsx')

        @router.post('/standards')
        def save(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            return protected_write(auth, self.lock, request, identity, lambda guard: self.save(identity, body, guard=guard),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.get('/applicable/{employee_id}')
        def applicable(employee_id: UUID, request: Request, on: date | None = None, city: str = Query(default='', max_length=100),
                       identity=Depends(auth.read)):
            self.people.basic(identity)
            result = self.applicable(identity, str(employee_id), on or self.archive.today(), city.strip())
            self.people.read_guard(request, identity)
            return result

    # ---------------------------------------------------------------- standards
    def standards(self, identity, db=None):
        def read(view):
            rows = [Store.row(x) for x in view.execute(
                "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid", (KIND, identity['tenant_id']))]
            return [{'id': r['id'], 'version': r['version'], **{k: v for k, v in r['data'].items() if k not in ('tenant_id', 'history')},
                     'changes': len(r['data'].get('history', []))} for r in rows]
        if db is not None:
            return read(db)
        with self.store.readonly() as view:
            return read(view)

    @staticmethod
    def clean(fields):
        allowed = {'id', 'allowance_type', 'region', 'personnel_level', 'unit', 'amount', 'effective_from', 'effective_to', 'enabled', 'notes'}
        if set(fields) - allowed:
            raise Conflict('请核对差补标准的内容。')
        if fields.get('allowance_type') not in TYPES:
            raise Conflict('请选择差补类型（差补、差旅、住宿）。')
        if fields.get('unit') not in UNITS:
            raise Conflict('请选择计发单位（天、月、次）。')
        try:
            amount = Decimal(str(fields.get('amount', '')))
        except InvalidOperation:
            raise Conflict('请填写标准金额。') from None
        if amount < 0 or amount.as_tuple().exponent < -2 or amount >= Decimal('10000000000'):
            raise Conflict('标准金额须为不小于 0、最多两位小数的金额。')
        try:
            start = date.fromisoformat(str(fields.get('effective_from', '')))
            end = date.fromisoformat(fields['effective_to']) if fields.get('effective_to') else None
        except ValueError:
            raise Conflict('请填写正确的生效日期和截止日期。') from None
        if end and end < start:
            raise Conflict('截止日期不能早于生效日期。')
        text = {k: str(fields.get(k) or '').strip() for k in ('region', 'personnel_level', 'notes')}
        if len(text['region']) > 100 or len(text['personnel_level']) > 50 or len(text['notes']) > 500:
            raise Conflict('地区、人员级别或备注过长。')
        if type(fields.get('enabled', True)) is not bool:
            raise Conflict('请确认是否启用。')
        return {'allowance_type': fields['allowance_type'], 'region': text['region'], 'personnel_level': text['personnel_level'],
                'unit': fields['unit'], 'amount': f'{amount:.2f}', 'effective_from': start.isoformat(),
                'effective_to': end.isoformat() if end else None, 'enabled': fields.get('enabled', True), 'notes': text['notes']}

    def save(self, identity, body, *, guard):
        effective = self.archive.effective(identity)
        if not effective.can('TRAVEL', 'UPDATE'):
            raise Conflict('维护差补标准需要“差旅差补”全公司范围的修改权限。')
        value = self.clean(body.fields)
        target = body.fields.get('id')
        actor = {k: identity[k] for k in ('username', 'display_name')}

        def operation(db):
            prior = None
            if target:
                raw = db.execute('SELECT * FROM records WHERE id=? AND kind=?', (str(target), KIND)).fetchone()
                prior = Store.row(raw) if raw else None
                if not prior or prior['data']['tenant_id'] != identity['tenant_id']:
                    raise Missing('未找到该差补标准。')
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('差补标准刚被修改，请刷新后重新核对。')
            if value['enabled']:
                for other in self.standards(identity, db):
                    if prior and other['id'] == prior['id'] or not other['enabled']:
                        continue
                    same = all(other[k] == value[k] for k in ('allowance_type', 'region', 'personnel_level'))
                    overlap = (other['effective_to'] or '9999-12-31') >= value['effective_from'] and (value['effective_to'] or '9999-12-31') >= other['effective_from']
                    if same and overlap:
                        raise Conflict('同一类型、地区和人员级别已有生效期间重叠的标准，请调整日期或先停用旧标准。')
            event = {'at': _now(), 'actor': actor, 'reason': body.reason,
                     'before': {k: prior['data'][k] for k in value} if prior else None}
            if prior:
                data = {**prior['data'], **value, 'history': [*prior['data']['history'], event][-200:]}
                if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                              (prior['version'] + 1, encoded(data), prior['id'], prior['version'])).rowcount != 1:
                    raise Conflict('差补标准刚被修改，请刷新后重新核对。')
                self.store.event(db, prior['id'], 'hr.allowance.change', prior['version'] + 1)
                return {'id': prior['id'], 'version': prior['version'] + 1}
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (object_id, KIND, 1, encoded({'tenant_id': identity['tenant_id'], **value, 'history': [event]}), None))
            self.store.event(db, object_id, 'created', 1)
            return {'id': object_id, 'version': 1}

        key = 'hr-allowance:' + sha256(encoded([identity['tenant_id'], identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, ['hr.allowance.save', body.model_dump(mode='json')], operation, guard=guard)

    def export(self, identity):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = '差补标准'
        sheet.append(['类型', '地区', '人员级别', '标准金额（元）', '计发单位', '生效日期', '截止日期', '启用', '备注'])
        for s in self.standards(identity):
            sheet.append([TYPES[s['allowance_type']], s['region'] or '全部地区', s['personnel_level'] or '全部级别', s['amount'],
                          '每' + UNITS[s['unit']], s['effective_from'], s['effective_to'] or '长期', '是' if s['enabled'] else '否',
                          hr_archive._excel_safe(s['notes'])])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()

    # ---------------------------------------------------------------- lookup
    def applicable(self, identity, employee_id, on, city=''):
        effective = self.archive.effective(identity)
        with self.store.readonly() as db:
            person = self.archive.employee(identity, employee_id, db)
            ref = self.archive.ref(person)
            if not effective.can('TRAVEL', 'READ', ref):
                raise Conflict('当前账号无权查看这位员工的差旅差补。')
            base = self.archive.find(db, identity, employee_id, 'BASE', 'main')
            values = self.archive.stored_values(base) if base else {}
            records = [r for r in self.archive.records(identity, employee_id, db)
                       if r['data']['section'] in ('NO_ALLOWANCE', 'SPECIAL_TRAVEL') and not r['data'].get('voided')]
            notes = []
            for r in records:
                v = self.archive.stored_values(r)
                start = _day(v.get('effectiveOn'))
                if start and start > on:
                    continue
                notes.append({'section': r['data']['section'], 'label': hr_archive.ALL_SECTIONS[r['data']['section']]['label'],
                              'effective_on': v.get('effectiveOn', ''), 'non_payment_area': v.get('nonPaymentArea', ''),
                              'adjustments': {k: v.get(k, '') for k in ('allowanceAdjustment', 'travelAdjustment', 'dormitoryAdjustment') if v.get(k)},
                              'details': v.get('adjustmentDetails', '')})
            standards = self.standards(identity, db)
        place = city or values.get('residentCity', '')
        level = values.get('personnelLevel', '')
        return {'employee': {'id': employee_id, 'code': person['data'].get('code', ''), 'name': person['data'].get('name', '')},
                'on': on.isoformat(), 'city': place, 'personnel_level': level,
                'standards': choose(standards, place, level, on.isoformat()), 'adjustments': notes,
                'basis': '按常驻地“' + (place or '未登记') + '”、人员级别“' + (level or '未登记') + '”匹配最具体的有效标准；不核发区域与特殊情况另列，由经办核对。'}
