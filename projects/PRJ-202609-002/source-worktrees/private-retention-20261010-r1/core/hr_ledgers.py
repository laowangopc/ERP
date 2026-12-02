"""Company-wide ledgers over per-employee HR sections (from the HR workbench's SourceLedgerService).

Groups: travel (不核发区域、住宿差旅差补特殊情况、差补特殊审批记录) and assignments (人员项目履历).
Rows live in the archive store (core.hr_archive, encryption included) under each section's own
resource (TRAVEL, ASSIGNMENT): employee scope and field modes come from those grants.

Routes (prefix /api/erp/office/hr/ledgers/{group}):
  GET  ''                                         rows of the group (?section=&q=&voided=)
  GET  /export.xlsx?section=                      one section (EXPORT)
  POST /{section}/{employee_id}/{record_key}      create (version 0, new UUID) or update a row
  POST /{section}/{employee_id}/{record_key}/void void with a reason; the row leaves lists and exports
"""
from __future__ import annotations

import io
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from core import access_grants as grants
from core import hr_archive
from core.erp_business.api import BusinessCommand
from core.store import Conflict, Missing
from core.write_authority import protected_write

GROUPS = {'travel': ('NO_ALLOWANCE', 'SPECIAL_TRAVEL', 'ALLOWANCE_APPROVALS'), 'assignments': ('PROJECT_HISTORY',)}
GROUP_LABELS = {'travel': '差旅差补', 'assignments': '项目派驻'}
MASTER_IN_LEDGER = ('employeeNo', 'name', 'joinDate', 'leaveDate')


class OfficeHrLedgers:
    def __init__(self, archive):
        self.archive, self.people = archive, archive.people
        self.auth, self.lock, self.store = archive.auth, archive.lock, archive.store
        auth = self.auth
        router = self.router = APIRouter(prefix='/api/erp/office/hr/ledgers', dependencies=[Depends(auth.read)])

        @router.get('/{group}')
        def rows(group: str, request: Request, section: str = Query(default='', max_length=40), q: str = Query(default='', max_length=160),
                 voided: bool = False, identity=Depends(auth.read)):
            self.people.basic(identity)
            result = self.list(identity, group, section, q, voided)
            self.people.read_guard(request, identity)
            return result

        @router.get('/{group}/export.xlsx')
        def export(group: str, request: Request, section: str = Query(max_length=40), q: str = Query(default='', max_length=160),
                   identity=Depends(auth.read)):
            self.people.basic(identity)
            content = self.export(identity, group, section, q)
            self.people.read_guard(request, identity)
            return self.archive.xlsx(content, hr_archive.ALL_SECTIONS[section]['label'] + '.xlsx')

        @router.post('/{group}/{section}/{employee_id}/{record_key}')
        def save(group: str, section: str, employee_id: UUID, record_key: str, body: BusinessCommand, request: Request,
                 identity=Depends(auth.write)):
            sections = self.sections(group)
            return protected_write(auth, self.lock, request, identity,
                                   lambda guard: self.archive.save(identity, str(employee_id), section, record_key, body, guard=guard, sections=sections),
                                   extra_guard=lambda: self.people.basic(identity))

        @router.post('/{group}/{section}/{employee_id}/{record_key}/void')
        def void(group: str, section: str, employee_id: UUID, record_key: str, body: BusinessCommand, request: Request,
                 identity=Depends(auth.write)):
            sections = self.sections(group)
            return protected_write(auth, self.lock, request, identity,
                                   lambda guard: self.archive.void(identity, str(employee_id), record_key, body, guard=guard,
                                                                   section=section, sections=sections),
                                   extra_guard=lambda: self.people.basic(identity))

    @staticmethod
    def sections(group):
        if group not in GROUPS:
            raise Missing('没有这类台账。')
        return {k: hr_archive.ALL_SECTIONS[k] for k in GROUPS[group]}

    def definitions(self, effective, group):
        result = []
        for key, section in self.sections(group).items():
            modes = effective.fields(section['resource'], 'READ', any_scope=True)
            write = effective.fields(section['resource'], 'UPDATE', any_scope=True)
            fields = [{'key': f['key'], 'label': f['label'], 'mode': modes[f['permission']],
                       'writable': write.get(f['permission']) == 'WRITE' and f['key'] not in hr_archive.MASTER and f['key'] not in hr_archive.COMPUTED
                       and modes[f['permission']] != 'MASKED',
                       'sensitive': f['key'] in grants.SENSITIVE_ARCHIVE_FIELDS}
                      for f in section['fields'] if modes.get(f['permission'], 'HIDDEN') != 'HIDDEN']
            result.append({'key': key, 'label': section['label'], 'resource': section['resource'], 'fields': fields})
        return result

    def list(self, identity, group, section_filter='', q='', include_voided=False):
        sections = self.sections(group)
        if section_filter and section_filter not in sections:
            raise Missing('没有这类台账。')
        effective = self.archive.effective(identity)
        resource = next(iter(sections.values()))['resource']
        if not effective.any(resource, 'READ'):
            raise Conflict('当前账号没有“' + GROUP_LABELS[group] + '”的查看权限，请联系管理员授权。')
        employees = {r['id']: r for r in self.archive.tenant_employees(identity, q)}
        wanted = [section_filter] if section_filter else list(sections)
        items = []
        with self.store.readonly() as db:
            rows = [hr_archive.Store.row(x) for x in db.execute(
                "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 20001",
                (hr_archive.KIND, identity['tenant_id']))]
        if len(rows) > 20000:
            raise Conflict('台账记录较多，请按员工缩小查询。')
        modes_cache = {}
        for row in rows:
            d = row['data']
            if d['section'] not in wanted or (d.get('voided') and not include_voided):
                continue
            person = employees.get(d['employee_id'])
            if not person:
                continue
            ref = self.archive.ref(person)
            if not effective.can(resource, 'READ', ref):
                continue
            key = (person['id'], d['section'])
            if key not in modes_cache:
                read = effective.fields(resource, 'READ', ref)
                modes_cache[key] = (read, effective.can(resource, 'UPDATE', ref))
            read, writable = modes_cache[key]
            values = {**self.archive.stored_values(row), **{k: v for k, v in self.archive.master_values(person).items() if k in MASTER_IN_LEDGER}}
            shown = {}
            for f in sections[d['section']]['fields']:
                mode = read.get(f['permission'], 'HIDDEN')
                if mode == 'HIDDEN':
                    continue
                value = values.get(f['key'], '')
                shown[f['key']] = grants.mask(value, f['key']) if mode == 'MASKED' and value else value
            items.append({'section': d['section'], 'employee': {'id': person['id'], 'code': person['data'].get('code', ''),
                          'name': person['data'].get('name', ''), 'department': person['data'].get('department') or ''},
                          'record_key': d['record_key'], 'version': row['version'], 'values': shown, 'writable': writable and not d.get('voided'),
                          'voided': d.get('voided')})
        return {'group': group, 'label': GROUP_LABELS[group], 'sections': self.definitions(effective, group),
                'items': items[:2000], 'truncated': len(items) > 2000,
                'can_create': effective.any(resource, 'UPDATE'), 'can_export': effective.any(resource, 'EXPORT')}

    def export(self, identity, group, section, q):
        sections = self.sections(group)
        if section not in sections:
            raise Missing('没有这类台账。')
        effective = self.archive.effective(identity)
        if not effective.any(sections[section]['resource'], 'EXPORT'):
            raise Conflict('当前账号没有“' + GROUP_LABELS[group] + '”的导出权限。')
        listing = self.list(identity, group, section, q)
        employees = {r['id']: r for r in self.archive.tenant_employees(identity, q)}
        columns = next(s for s in listing['sections'] if s['key'] == section)['fields']
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = sections[section]['label'][:30]
        sheet.append([c['label'] for c in columns])
        for item in listing['items']:
            person = employees.get(item['employee']['id'])
            if not person or not effective.can(sections[section]['resource'], 'EXPORT', self.archive.ref(person)):
                continue
            sheet.append([hr_archive._excel_safe(item['values'].get(c['key'], '')) for c in columns])
        stream = io.BytesIO()
        book.save(stream)
        return stream.getvalue()
