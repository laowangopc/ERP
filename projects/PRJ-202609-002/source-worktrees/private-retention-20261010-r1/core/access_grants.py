"""Configurable roles: resource x actions x data scope x field modes (from the HR workbench).

Layering (all must pass):
1. Platform roles (Keycloak) are ceilings: reads need an office role, REVIEW needs
   REVIEWER, every other write action needs OPERATOR (ADMIN passes all).
2. Grants come from enabled roles whose members include the account or the
   employee bound to it, plus the existing function assignments, which read as
   grants with scope ALL and every field (so current behaviour is unchanged).
3. Object rules stay in the modules (own records, separation of duties, step-up
   for private materials).

A grant is complete on its own: an action on an employee is allowed only when ONE
grant holds the action AND its scope covers the employee (scopes are never
combined across grants). Fields not granted are hidden.
"""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from core.attached_store import AttachedStore
from core.store import Conflict, Store, encoded

ROLE = 'erp_access_role'
DATA = Path(__file__).resolve().parent / 'data'

ACTION_LABELS = {'MENU': '菜单', 'READ': '查看', 'CREATE': '新增', 'UPDATE': '修改', 'DELETE': '删除', 'IMPORT': '导入',
                 'EXPORT': '导出', 'DOWNLOAD': '下载', 'UPLOAD': '上传', 'PREVIEW': '预览', 'SUBMIT': '提交', 'REVIEW': '审核',
                 'WITHDRAW': '撤回', 'MANAGE': '管理'}
READ_ACTIONS = {'MENU', 'READ', 'EXPORT', 'DOWNLOAD', 'PREVIEW'}
SCOPES = {'ALL': '全部', 'DEPARTMENT': '指定部门', 'EMPLOYEE': '指定员工', 'PROJECT': '指定项目', 'SELF': '本人'}
FIELD_MODES = ('HIDDEN', 'MASKED', 'READ', 'WRITE')
MODE_RANK = {mode: rank for rank, mode in enumerate(FIELD_MODES)}
OFFICE_ROLES = {'ADMIN', 'OPERATOR', 'REVIEWER', 'BUSINESS_USER', 'READER'}

# Existing function domains (function_access.DOMAINS) and their operator/reviewer levels.
LEGACY_DOMAINS = {'people': '人事', 'people_private': '人事私密资料', 'performance': '绩效', 'payroll': '薪资',
                  'employee_finance': '员工资金', 'legal': '法务', 'admin': '行政'}
LEVEL_ACTIONS = {'operator': {'MENU', 'READ', 'CREATE', 'UPDATE', 'SUBMIT', 'UPLOAD', 'IMPORT', 'EXPORT', 'DOWNLOAD', 'PREVIEW', 'WITHDRAW'},
                 'reviewer': {'MENU', 'READ', 'REVIEW', 'EXPORT', 'DOWNLOAD', 'PREVIEW'}}
# HR resources whose account management/audit already live in Keycloak and the workbench audit trail.
NOT_PORTED = {'ACCOUNTS', 'AUTHORIZATION', 'AUDIT', 'KNOWLEDGE'}
# Archive fields kept encrypted at rest and, for the existing 人事 posts, visible only with
# the 人事私密资料 post (same rule as private materials today).
SENSITIVE_ARCHIVE_FIELDS = {
    'idNumber', 'gender', 'birthDate', 'notes', 'phone', 'householdRegistrationLocation', 'householdRegistrationPlace',
    'education.first.diplomaNo', 'education.second.diplomaNo', 'salaryOrganization', 'salaryStatus', 'regularSalary',
    'probationSalary', 'currentSalary', 'probationRegularRatio', 'contactPhone'}


def _now():
    return datetime.now(timezone.utc).isoformat()


def load_catalog():
    """Resource definitions: HR resources (with archive field sections) plus legacy domains."""
    hr = json.loads((DATA / 'hr_permission_catalog.json').read_text(encoding='utf-8'))['resources']
    sections = json.loads((DATA / 'hr_archive_fields.json').read_text(encoding='utf-8'))
    resources = {}
    for item in hr:
        if item['key'] in NOT_PORTED:
            continue
        resources[item['key']] = {'key': item['key'], 'label': item['label'], 'employee_scoped': item['employee_scoped'],
                                  'actions': list(item['actions']), 'fields': {f['key']: f['label'] for f in item['fields']}}
    resources['POLICY'] = {'key': 'POLICY', 'label': '制度库', 'employee_scoped': False,
                           'actions': ['MENU', 'READ', 'CREATE', 'UPDATE', 'UPLOAD', 'DOWNLOAD'], 'fields': {}}
    for section in sections:
        target = resources[section['resource']]
        for field in section['fields']:
            target['fields'].setdefault(field['permission'], section['label'] + ' / ' + field['label'])
    for key, label in LEGACY_DOMAINS.items():
        resources[key] = {'key': key, 'label': label + '（原职能岗位）', 'employee_scoped': False,
                          'actions': sorted(LEVEL_ACTIONS['operator'] | LEVEL_ACTIONS['reviewer']), 'fields': {}}
    return resources


CATALOG = load_catalog()
TRAVEL_SENSITIVE_PERMISSIONS = sorted(
    f['permission'] for s in json.loads((DATA / 'hr_archive_fields.json').read_text(encoding='utf-8'))
    if s['resource'] == 'TRAVEL' for f in s['fields'] if f['key'] in SENSITIVE_ARCHIVE_FIELDS)
ARCHIVE_SENSITIVE_PERMISSIONS = sorted(
    f['permission'] for s in json.loads((DATA / 'hr_archive_fields.json').read_text(encoding='utf-8'))
    if s['resource'] == 'ARCHIVE' for f in s['fields'] if f['key'] in SENSITIVE_ARCHIVE_FIELDS)
# Sensitive fields per resource for grants derived from 人事 posts (need 人事私密资料).
SENSITIVE_BY_RESOURCE = {'TRAVEL': TRAVEL_SENSITIVE_PERMISSIONS, 'FILES': ('certificateNo',)}


def ceiling(roles, action):
    """Platform role ceiling for one action."""
    roles = set(roles)
    if 'ADMIN' in roles:
        return True
    if action in READ_ACTIONS:
        return bool(roles & OFFICE_ROLES)
    if action == 'REVIEW':
        return 'REVIEWER' in roles
    return 'OPERATOR' in roles


# ------------------------------------------------------------------ validation
def _strings(value, limit=500, item_max=200):
    if not isinstance(value, list) or len(value) > limit or any(not isinstance(x, str) or not 1 <= len(x) <= item_max for x in value):
        raise Conflict('授权范围格式不正确，请重新选择。')
    return sorted(set(value))


def clean_grant(grant):
    if not isinstance(grant, dict) or set(grant) - {'resource', 'actions', 'scope', 'fields'}:
        raise Conflict('授权项格式不正确，请重新填写。')
    resource = CATALOG.get(grant.get('resource'))
    if not resource:
        raise Conflict('授权的功能不存在，请重新选择。')
    actions = grant.get('actions')
    if not isinstance(actions, list) or not actions or any(a not in resource['actions'] for a in actions):
        raise Conflict('“' + resource['label'] + '”的动作不正确，请重新选择。')
    scope = grant.get('scope') or {'type': 'ALL', 'values': []}
    if not isinstance(scope, dict) or scope.get('type') not in SCOPES or set(scope) - {'type', 'values'}:
        raise Conflict('数据范围不正确，请重新选择。')
    if not resource['employee_scoped'] and scope['type'] != 'ALL':
        raise Conflict('“' + resource['label'] + '”不按人员划分范围，只能选择全部。')
    values = _strings(scope.get('values', []))
    if scope['type'] in {'DEPARTMENT', 'EMPLOYEE', 'PROJECT'} and not values:
        raise Conflict('请至少选择一个' + SCOPES[scope['type']].replace('指定', '') + '。')
    if scope['type'] in {'ALL', 'SELF'}:
        values = []
    fields = grant.get('fields', {'*': 'READ'})
    if not isinstance(fields, dict) or len(fields) > 500:
        raise Conflict('字段权限格式不正确。')
    for key, mode in fields.items():
        if mode not in FIELD_MODES or (key != '*' and key not in resource['fields']):
            raise Conflict('字段权限不正确，请重新选择。')
    return {'resource': resource['key'], 'actions': sorted(set(actions), key=list(ACTION_LABELS).index),
            'scope': {'type': scope['type'], 'values': values}, 'fields': dict(sorted(fields.items()))}


def clean_role(fields):
    if set(fields) != {'code', 'name', 'enabled', 'grants', 'members'}:
        raise Conflict('请填写角色编码、名称、启用状态、授权项和成员。')
    code, name = fields['code'], fields['name']
    if not isinstance(code, str) or not 2 <= len(code) <= 64 or not all(c.isalnum() or c in '_-.' for c in code):
        raise Conflict('角色编码只能使用字母、数字和 _-.，长度 2–64。')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        raise Conflict('请填写角色名称（100 字以内）。')
    if type(fields['enabled']) is not bool:
        raise Conflict('请确认角色是否启用。')
    grants = fields['grants']
    if not isinstance(grants, list) or len(grants) > 100:
        raise Conflict('授权项格式不正确。')
    members = fields['members']
    if not isinstance(members, dict) or set(members) != {'actors', 'employees'}:
        raise Conflict('请选择角色成员（账号或员工）。')
    return {'code': code, 'name': name.strip(), 'enabled': fields['enabled'], 'grants': [clean_grant(g) for g in grants],
            'members': {'actors': _strings(members['actors'], 2000, 160), 'employees': _strings(members['employees'], 5000, 64)}}


# ------------------------------------------------------------------ effective grants
class Effective:
    """Resolved grants of one identity (for one request)."""

    def __init__(self, identity, grants, bound_employee=None):
        self.roles = set(identity['roles'])
        self.admin = 'ADMIN' in self.roles
        self.grants = grants
        self.bound_employee = bound_employee

    def _applicable(self, resource, action):
        if not ceiling(self.roles, action):
            return []
        return [g for g in self.grants if g['resource'] == resource and action in g['actions']]

    @staticmethod
    def _covers(grant, employee, bound):
        scope = grant['scope']
        kind = scope['type']
        if kind == 'ALL':
            return True
        if employee is None:
            return False
        data = employee.get('data', employee)
        if kind == 'SELF':
            return bound is not None and employee.get('id') == bound
        if kind == 'EMPLOYEE':
            return employee.get('id') in scope['values']
        if kind == 'DEPARTMENT':
            return data.get('department') in scope['values']
        if kind == 'PROJECT':
            return bool(set(data.get('projects') or []) & set(scope['values']))
        return False

    def can(self, resource, action, employee=None):
        """Action on the resource (on one employee when the resource is employee scoped)."""
        if self.admin:
            return True
        return any(self._covers(g, employee, self.bound_employee) if employee is not None else g['scope']['type'] == 'ALL'
                   for g in self._applicable(resource, action))

    def any(self, resource, action):
        """Some grant holds the action, whatever its scope (menus, list entry points)."""
        return self.admin or bool(self._applicable(resource, action))

    def filter(self, resource, action):
        """None = every employee; otherwise the union of scopes, for list queries."""
        if self.admin:
            return None
        spec = {'employees': set(), 'departments': set(), 'projects': set(), 'self': False, 'none': True}
        for grant in self._applicable(resource, action):
            scope = grant['scope']
            spec['none'] = False
            if scope['type'] == 'ALL':
                return None
            if scope['type'] == 'SELF':
                spec['self'] = True
            else:
                spec[{'EMPLOYEE': 'employees', 'DEPARTMENT': 'departments', 'PROJECT': 'projects'}[scope['type']]].update(scope['values'])
        return spec

    def visible(self, resource, action, employee):
        spec = self.filter(resource, action)
        if spec is None:
            return True
        return self.can(resource, action, employee)

    def fields(self, resource, action='READ', employee=None, any_scope=False):
        """Field key -> best mode from the grants that cover this employee; '*' expanded.
        any_scope: union over every grant (column headers, catalogs), not one employee."""
        definition = CATALOG[resource]['fields']
        if self.admin:
            return {key: 'WRITE' for key in definition}
        modes = {}
        for grant in self._applicable(resource, action):
            if not any_scope and employee is not None and not self._covers(grant, employee, self.bound_employee):
                continue
            if not any_scope and employee is None and grant['scope']['type'] != 'ALL':
                continue
            expanded = {key: grant['fields']['*'] for key in definition} if '*' in grant['fields'] else {}
            expanded.update({k: v for k, v in grant['fields'].items() if k != '*'})
            for key, mode in expanded.items():
                if mode == 'WRITE' and not ceiling(self.roles, 'UPDATE'):
                    mode = 'READ'
                if MODE_RANK[mode] > MODE_RANK.get(modes.get(key, 'HIDDEN'), 0):
                    modes[key] = mode
        return {k: v for k, v in modes.items() if v != 'HIDDEN'}

    def summary(self):
        """Resource -> allowed actions (any scope), for menus and page affordances."""
        result = {}
        for key, resource in CATALOG.items():
            actions = [a for a in resource['actions'] if self.any(key, a)]
            if actions:
                scopes = sorted({g['scope']['type'] for g in self.grants if g['resource'] == key}) if not self.admin else ['ALL']
                result[key] = {'actions': actions, 'scopes': scopes}
        return result


# Money is never partly revealed: the leading digits of an amount are its size.
AMOUNT_FIELDS = frozenset({'regularSalary', 'probationSalary', 'currentSalary', 'allowanceAdjustment', 'travelAdjustment',
                           'dormitoryAdjustment', 'fineAmount', 'amount'})


def mask(value, key=None):
    text = '' if value is None else str(value)
    if len(text) <= 2:
        return '*' * len(text)
    if key in AMOUNT_FIELDS:
        return '****'
    keep = 1 if len(text) <= 6 else 3
    return text[:keep] + '*' * (len(text) - keep * 2) + text[-keep:]


def project(record, modes):
    """Keep only visible fields; mask MASKED ones."""
    return {k: (mask(v, k) if modes[k] == 'MASKED' else deepcopy(v)) for k, v in record.items() if k in modes}


# ------------------------------------------------------------------ storage
class AccessRoles:
    """Role records in the ERP store (one per tenant + code), with full change history."""

    def __init__(self, store, functions=None, bound_employee=None):
        self.store = store
        self.functions = functions
        self.bound_employee = bound_employee or (lambda identity: None)

    @staticmethod
    def dedupe(tenant, code):
        return 'access-role:' + encoded([tenant, code])

    def roles(self, tenant, db=None):
        def read(view, table='records'):
            rows = [Store.row(x) for x in view.execute(
                "SELECT * FROM " + table + " WHERE kind=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 1001", (ROLE, tenant))]
            if len(rows) > 1000:
                raise Conflict('角色较多，请先核对整理。')
            return rows
        if db is not None:
            # Inside another store's transaction: read through the attached ERP store (same as function assignments).
            return read(db, AttachedStore(db, self.store).alias + '.records')
        with self.store.readonly() as view:
            return read(view)

    def role_grants(self, identity, db=None):
        bound = None
        grants = []
        for row in self.roles(identity['tenant_id'], db):
            data = row['data']
            if not data.get('enabled'):
                continue
            members = data.get('members', {})
            member = identity['username'] in members.get('actors', [])
            if not member and members.get('employees'):
                if bound is None:
                    bound = self.bound_employee(identity) or ''
                member = bool(bound) and bound in members['employees']
            if member:
                grants.extend({**g, 'origin': 'role:' + data['code']} for g in data.get('grants', []))
        return grants

    def role_allows(self, identity, domain, level, db=None):
        """For FunctionAccess.allows: a role grant with scope ALL on a function domain."""
        action = 'UPDATE' if level == 'operator' else 'REVIEW'
        return Effective(identity, self.role_grants(identity, db)).can(domain, action)

    def legacy_grants(self, identity, db=None):
        if self.functions is None:
            return []
        grants = []
        for domain in LEGACY_DOMAINS:
            for level, actions in LEVEL_ACTIONS.items():
                row = self.functions.assignment(identity, domain, level, db)
                data = row['data'] if row else None
                if data and data.get('active') is True and data.get('tenant_id') == identity['tenant_id'] and data.get('actor') == identity['username']:
                    grants.append({'resource': domain, 'actions': sorted(actions), 'scope': {'type': 'ALL', 'values': []},
                                   'fields': {'*': 'WRITE' if level == 'operator' else 'READ'}, 'origin': 'function:' + level})
        # Existing 人事 posts also cover the employee archive; sensitive fields need 人事私密资料.
        posts = {g['origin'].split(':')[1] + ':' + g['resource'] for g in grants}
        for level in ('operator', 'reviewer'):
            if level + ':people' not in posts:
                continue
            mode = 'WRITE' if level == 'operator' else 'READ'
            private = ('operator:people_private' in posts and 'WRITE') or ('reviewer:people_private' in posts and 'READ')
            fields = {'*': mode, **{key: private or 'HIDDEN' for key in ARCHIVE_SENSITIVE_PERMISSIONS}}
            actions = sorted(set(LEVEL_ACTIONS[level]) & set(CATALOG['ARCHIVE']['actions']))
            grants.append({'resource': 'ARCHIVE', 'actions': actions, 'scope': {'type': 'ALL', 'values': []},
                           'fields': fields, 'origin': 'function:' + level})
            for resource in ('MOVEMENT', 'TRAVEL', 'ASSIGNMENT', 'REWARD', 'VIOLATION', 'FILES', 'NOTIFICATION', 'TEMPLATES', 'POLICY'):
                grants.append({'resource': resource, 'actions': sorted(set(LEVEL_ACTIONS[level]) & set(CATALOG[resource]['actions'])),
                               'scope': {'type': 'ALL', 'values': []},
                               'fields': {'*': mode, **{key: private or 'HIDDEN' for key in SENSITIVE_BY_RESOURCE.get(resource, ())}},
                               'origin': 'function:' + level})
        return grants

    def effective(self, identity, db=None):
        grants = self.role_grants(identity, db) + self.legacy_grants(identity, db)
        return Effective(identity, grants, self.bound_employee(identity))

    def save(self, identity, body, *, guard):
        if 'ADMIN' not in identity['roles']:
            raise Conflict('请由管理员维护角色与授权。')
        value = clean_role(body.fields)
        tenant = identity['tenant_id']
        dedupe = self.dedupe(tenant, value['code'])
        actor = {k: identity[k] for k in ('username', 'display_name')}

        def operation(db):
            raw = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?', (ROLE, dedupe)).fetchone()
            prior = Store.row(raw) if raw else None
            if prior and body.version == 0:
                raise Conflict('角色编码“' + value['code'] + '”已存在，请换一个编码，或从列表中打开该角色修改。')
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('角色刚被修改，请刷新后重新核对。')
            event = {'at': _now(), 'actor': actor, 'reason': body.reason,
                     'before': {k: prior['data'][k] for k in ('name', 'enabled', 'grants', 'members')} if prior else None}
            data = {'tenant_id': tenant, **value, 'history': [*(prior['data']['history'] if prior else []), event]}
            if len(data['history']) > 2000:
                raise Conflict('角色变更历史较多，请先归档。')
            if prior:
                changed = db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                                     (prior['version'] + 1, encoded(data), prior['id'], prior['version'])).rowcount
                if changed != 1:
                    raise Conflict('角色刚被修改，请刷新后重新核对。')
                self.store.event(db, prior['id'], 'access.role.change', prior['version'] + 1)
                return self.store.get(prior['id'], db)
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, ROLE, 1, encoded(data), dedupe))
            self.store.event(db, object_id, 'created', 1)
            return self.store.get(object_id, db)

        key = 'access-role:' + sha256(encoded([tenant, identity['username'], body.key]).encode()).hexdigest()
        return self.store.command(key, ['access.role', actor, body.model_dump(mode='json')], operation, guard=guard)


def public_catalog():
    return {'resources': [{**{k: v for k, v in r.items() if k != 'fields'},
                           'fields': [{'key': k, 'label': v} for k, v in r['fields'].items()]} for r in CATALOG.values()],
            'actions': ACTION_LABELS, 'scopes': SCOPES, 'field_modes': {'HIDDEN': '隐藏', 'MASKED': '脱敏', 'READ': '只读', 'WRITE': '可编辑'}}

