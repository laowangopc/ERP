"""Roles & grants administration, the shared dictionary and the HR archive field catalog.

Routes:
  GET  /api/erp/office/access/me          effective permissions of the caller (menus, affordances)
  GET  /api/erp/office/access/catalog     resources, actions, scopes, field modes      (ADMIN)
  GET  /api/erp/office/access/roles       configured roles                             (ADMIN)
  POST /api/erp/office/access/roles       create/update one role (version-checked)     (ADMIN)
  GET  /api/erp/office/hr/dictionary      dictionary categories (enabled items for everyone)
  POST /api/erp/office/hr/dictionary/{c}  replace one category's items           (SETTINGS UPDATE)
  GET  /api/erp/office/hr/archive-catalog archive sections/fields the caller may see
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, Depends, Request

from core import access_grants as grants
from core import people_authority as people_access
from core.erp_business.api import BusinessCommand
from core.store import Conflict, Missing, Store, encoded
from core.write_authority import protected_write

DICTIONARY = 'erp_hr_dictionary'
SEED = json.loads((grants.DATA / 'hr_dictionary_seed.json').read_text(encoding='utf-8'))['categories']
CATEGORIES = {c['category']: c['label'] for c in SEED}
DEFAULTS = {c['category']: c['items'] for c in SEED}
SECTIONS = json.loads((grants.DATA / 'hr_archive_fields.json').read_text(encoding='utf-8'))


def _now():
    return datetime.now(timezone.utc).isoformat()


class OfficeHrAccess:
    def __init__(self, people_office):
        office = people_office.office
        self.office, self.auth, self.lock = office, office.auth, office.lock
        self.store = office.erp.store
        self.people = people_office
        self.functions = people_office.functions
        self.roles = grants.AccessRoles(self.store, self.functions, self.bound_employee)
        self.functions.grants = self.roles
        office.access = self
        auth = self.auth
        router = self.router = APIRouter(dependencies=[Depends(auth.read)])

        @router.get('/api/erp/office/access/me')
        def me(request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            effective = self.roles.effective(identity)
            result = {'admin': effective.admin, 'roles': sorted(identity['roles']), 'resources': effective.summary()}
            self.people.read_guard(request, identity)
            return result

        @router.get('/api/erp/office/access/catalog')
        def catalog(request: Request, identity=Depends(auth.read)):
            self.admin(identity)
            result = grants.public_catalog()
            self.people.read_guard(request, identity)
            return result

        @router.get('/api/erp/office/access/roles')
        def roles(request: Request, identity=Depends(auth.read)):
            self.admin(identity)
            result = {'items': [{'id': r['id'], 'version': r['version'],
                                 'data': {k: r['data'][k] for k in ('code', 'name', 'enabled', 'grants', 'members')},
                                 'changes': len(r['data'].get('history', []))} for r in self.roles.roles(identity['tenant_id'])]}
            self.people.read_guard(request, identity)
            return result

        @router.post('/api/erp/office/access/roles')
        def save_role(body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            row = protected_write(auth, self.lock, request, identity, lambda guard: self.roles.save(identity, body, guard=guard),
                                  extra_guard=lambda: self.admin(identity))
            return {'id': row['id'], 'version': row['version'], 'data': {k: row['data'][k] for k in ('code', 'name', 'enabled', 'grants', 'members')}}

        @router.get('/api/erp/office/hr/dictionary')
        def dictionary(request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            manage = self.roles.effective(identity).can('SETTINGS', 'UPDATE')
            result = {'can_manage': manage, 'categories': self.categories(identity['tenant_id'], include_disabled=manage)}
            self.people.read_guard(request, identity)
            return result

        @router.post('/api/erp/office/hr/dictionary/{category}')
        def save_dictionary(category: str, body: BusinessCommand, request: Request, identity=Depends(auth.write)):
            if category not in CATEGORIES:
                raise Missing('字典类别不存在。')
            check = lambda: self.require(identity, 'SETTINGS', 'UPDATE')  # noqa: E731
            check()
            return protected_write(auth, self.lock, request, identity,
                                   lambda guard: self.save_category(identity, category, body, guard=guard), extra_guard=check)

        @router.get('/api/erp/office/hr/archive-catalog')
        def archive_catalog(request: Request, identity=Depends(auth.read)):
            self.people.basic(identity)
            effective = self.roles.effective(identity)
            sections = []
            for section in SECTIONS:
                modes = effective.fields(section['resource'], 'READ', any_scope=True)
                fields = [{'key': f['key'], 'label': f['label'], 'group': f['group'], 'mode': modes[f['permission']]}
                          for f in section['fields'] if f['permission'] in modes]
                if fields:
                    sections.append({'key': section['key'], 'label': section['label'], 'resource': section['resource'],
                                     'multiple': section['multiple'], 'fields': fields})
            result = {'sections': sections}
            self.people.read_guard(request, identity)
            return result

    # ---------------------------------------------------------------- helpers
    def bound_employee(self, identity):
        with self.people.store.readonly() as db:
            linked = people_access.mine(db, identity)
        return linked['data']['employee_id'] if linked else None

    def admin(self, identity):
        self.people.basic(identity)
        if 'ADMIN' not in identity['roles']:
            raise Conflict('请由管理员维护角色与授权。')

    def require(self, identity, resource, action):
        self.people.basic(identity)
        if not self.roles.effective(identity).can(resource, action):
            label = grants.CATALOG[resource]['label']
            raise Conflict('当前账号没有“' + label + '”的' + grants.ACTION_LABELS[action] + '权限，请联系管理员授权。')

    @staticmethod
    def dedupe(tenant, category):
        return 'hr-dictionary:' + encoded([tenant, category])

    def categories(self, tenant, *, include_disabled=False):
        with self.store.readonly() as db:
            stored = {}
            for raw in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?", (DICTIONARY, tenant)):
                row = Store.row(raw)
                stored[row['data']['category']] = row
        result = []
        for category, label in CATEGORIES.items():
            row = stored.get(category)
            items = row['data']['items'] if row else [{'value': v, 'enabled': True} for v in DEFAULTS[category]]
            if not include_disabled:
                items = [x for x in items if x['enabled']]
            result.append({'category': category, 'label': label, 'version': row['version'] if row else 0, 'items': items})
        return result

    def save_category(self, identity, category, body, *, guard):
        items = body.fields.get('items')
        if set(body.fields) != {'items'} or not isinstance(items, list) or len(items) > 500:
            raise Conflict('请核对字典选项。')
        seen = set()
        clean = []
        for item in items:
            if not isinstance(item, dict) or set(item) != {'value', 'enabled'} or not isinstance(item['value'], str) or type(item['enabled']) is not bool:
                raise Conflict('字典选项格式不正确。')
            value = item['value'].strip()
            if not 1 <= len(value) <= 100:
                raise Conflict('字典选项需为 1–100 个字。')
            if value in seen:
                raise Conflict('字典选项“' + value + '”重复。')
            seen.add(value)
            clean.append({'value': value, 'enabled': item['enabled']})
        tenant = identity['tenant_id']
        dedupe = self.dedupe(tenant, category)
        actor = {k: identity[k] for k in ('username', 'display_name')}

        def operation(db):
            raw = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?', (DICTIONARY, dedupe)).fetchone()
            prior = Store.row(raw) if raw else None
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('字典刚被修改，请刷新后重新核对。')
            event = {'at': _now(), 'actor': actor, 'reason': body.reason,
                     'before': prior['data']['items'] if prior else [{'value': v, 'enabled': True} for v in DEFAULTS[category]]}
            data = {'tenant_id': tenant, 'category': category, 'items': clean,
                    'history': [*(prior['data']['history'] if prior else []), event][-500:]}
            if prior:
                if db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',
                              (prior['version'] + 1, encoded(data), prior['id'], prior['version'])).rowcount != 1:
                    raise Conflict('字典刚被修改，请刷新后重新核对。')
                self.store.event(db, prior['id'], 'hr.dictionary.change', prior['version'] + 1)
                return self.store.get(prior['id'], db)
            object_id = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (object_id, DICTIONARY, 1, encoded(data), dedupe))
            self.store.event(db, object_id, 'created', 1)
            return self.store.get(object_id, db)

        key = 'hr-dictionary:' + sha256(encoded([tenant, identity['username'], body.key]).encode()).hexdigest()
        row = self.store.command(key, ['hr.dictionary', category, actor, body.model_dump(mode='json')], operation, guard=guard)
        return {'category': category, 'version': row['version'], 'items': row['data']['items']}
