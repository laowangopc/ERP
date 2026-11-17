"""Private, account-owned work items in the existing ERP store.

Links never grant access to a native source. Historical links are projected
against current source authority, while their stored originals stay intact.
"""
from copy import deepcopy
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from core.contracts import Command
from core.erp_attribution import token
from core.erp_business_links import GENERIC_SOURCE_KINDS, SOURCE_DOMAINS, SourceKind
from core.erp_foundation import BusinessSourceRef, WorkItemCreate, WorkItemLinks, WorkItemStatus, now
from core.erp_office_policy import actor_snapshot, owner
from core.erp_business.repository import PREFIX
from core.store import Conflict, Missing, encoded
from core.write_authority import protected_write

PREFIX = '/api/erp/office/work-items'
MAX_RECORD_BYTES = 1024*1024


class OfficeWorkItemCreate(WorkItemCreate):
    business_source: BusinessSourceRef | None = None
    link_reason: str = Field(default='', max_length=500)


class WorkItemEdit(Command):
    title: str = Field(min_length=2, max_length=120)
    priority: Literal['low', 'normal', 'high'] = 'normal'
    due_date: str | None = Field(default=None, max_length=10)
    source: str = Field(default='业务工作台', max_length=200)
    reason: str = Field(min_length=2, max_length=500)
    synthetic: bool = Field(strict=True)


class OfficeWorkItems:
    def __init__(self, office, attribution, business_links):
        self.office, self.attribution, self.business_links = office, attribution, business_links
        self.erp, self.store, self.auth = office.erp, office.erp.store, office.auth
        # Installed only by the guarded workflow BFF, never by a browser.
        self.workflow_service = None
        auth = self.auth
        self.router = APIRouter(prefix=PREFIX, dependencies=[Depends(auth.read)])

        @self.router.get('')
        def listing(request: Request, q: str = Query(default='', max_length=160),
                    before: UUID | None = None, limit: int = Query(default=25, ge=1, le=100),
                    identity=Depends(auth.read)):
            check = self.reader(request, identity)
            where, values = self.item_scope(identity)
            where += " AND instr(lower(json_extract(data,'$.title')),lower(?))>0"; values.append(q.strip())
            with self.store.connect() as db:
                cursor = None
                if before:
                    raw = db.execute('SELECT rowid FROM records WHERE id=? AND ' + where,
                                     [str(before), *values]).fetchone()
                    if raw is None:
                        raise Missing('工作项列表位置已失效，请重新查询。')
                    cursor = raw['rowid']
                raws = db.execute('SELECT * FROM records WHERE ' + where +
                    ' AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT ?',
                    [*values, cursor, cursor, limit + 1]).fetchall()
                rows = [self.record(raw) for raw in raws[:limit]]
            # No ERP transaction held while reading native sources.
            items = [self.present(row, identity, history=False) for row in rows]
            check()
            return {'items': items, 'next': rows[-1]['id'] if len(raws) > limit else None}

        @self.router.post('')
        def create(body: OfficeWorkItemCreate, request: Request, identity=Depends(auth.write)):
            self.current(identity)
            self.erp._check_mode(body.synthetic)
            roles = tuple(sorted(identity['roles']))
            if body.business_source and len(body.link_reason.strip()) < 2:
                raise Conflict('请填写关联原单的原因。')

            def execute(guard):
                def scoped_guard():
                    guard(); self.same_roles(identity, roles)

                def persist(db):
                    data = body.model_dump(mode='json', exclude={'key', 'synthetic', 'business_source'})
                    data.update(status='pending', note='', links={}, history=[],
                        created_by=identity['username'], created_at=now(), office_schema=1,
                        office_owner=actor_snapshot(identity))
                    if body.business_source:
                        data['links']['business_source'] = business_links.pin(body.business_source, body.domain,
                            source_check=lambda row: self.source_read(row, identity))
                        data.update(link_changed_by=identity['username'], link_changed_at=now())
                    self.capacity(data)
                    identifier = str(uuid4())
                    db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',
                        (identifier, 'erp_work_item', 1, encoded(data)))
                    self.store.event(db, identifier, 'created', 1)
                    return self.store.get(identifier, db)
                saved = self.store.command(body.key, ['office.work.create', body.model_dump(mode='json'),
                    identity['username'], identity['tenant_id']], persist, guard=scoped_guard)
                result = self.present(saved, identity)
                scoped_guard()
                return result
            return protected_write(auth, office.lock, request, identity, execute)

        @self.router.get('/{item_id}')
        def detail(item_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.reader(request, identity)
            result = self.present(self.load(str(item_id), identity), identity)
            check()
            return result

        @self.router.post('/{item_id}/edit')
        def edit(item_id: UUID, body: WorkItemEdit, request: Request, identity=Depends(auth.write)):
            self.erp._check_mode(body.synthetic)
            # Canonical dates, with no inference from the source's business date.
            if body.due_date is not None:
                from core.erp_attribution_dates import native_day
                try:
                    native_day(body.due_date)
                except (ValueError, TypeError):
                    raise HTTPException(422, '请填写有效的工作项截止日期。') from None

            def change(current, db):
                self.require_item(current, identity)
                data = self.history(current, '工作项信息调整', identity)
                data.update(body.model_dump(mode='json', exclude={'key', 'version', 'synthetic', 'reason'}))
                data['edit_reason'] = body.reason
                self.capacity(data)
                return data
            return self.change(str(item_id), body, 'office.item.edited', request, identity, change)

        @self.router.post('/{item_id}/status')
        def status(item_id: UUID, body: WorkItemStatus, request: Request, identity=Depends(auth.write)):
            if len(body.note.strip()) < 2:
                raise Conflict('请填写工作项状态调整说明。')

            def change(current, db):
                self.require_item(current, identity)
                data = self.history(current, '工作项状态调整', identity)
                data.update(status=body.status, note=body.note)
                self.capacity(data)
                return data
            return self.change(str(item_id), body, 'status_changed', request, identity, change)

        @self.router.post('/{item_id}/links')
        def links(item_id: UUID, body: WorkItemLinks, request: Request, identity=Depends(auth.write)):
            if len(body.reason.strip()) < 2:
                raise Conflict('请填写本次原单或流程关联调整的原因。')
            self.current(identity)
            roles = tuple(sorted(identity['roles']))

            def execute(guard):
                current = self.load(str(item_id), identity); self.require_item(current, identity)

                def scoped_guard():
                    guard(); self.same_roles(identity, roles); self.require_item(current, identity)

                def checked_data(data):
                    data['history'][-1]['actor_identity'] = actor_snapshot(identity)
                    self.capacity(data)
                saved = self.erp.change_links(str(item_id), body, identity['username'], guard=scoped_guard,
                    source_check=lambda source: self.source_read(source, identity),
                    workflow_check=lambda reference, source: self.read_workflow(reference, source, identity),
                    data_check=checked_data)
                result = self.present(saved, identity)
                result['superseded'] = self.load(str(item_id), identity)['version'] != saved['version']
                scoped_guard()
                return result
            return protected_write(auth, office.lock, request, identity, execute)

        @self.router.get('/{item_id}/source-options')
        def source_options(item_id: UUID, kind: SourceKind, request: Request, q: str = Query(default='', max_length=160),
                           before: UUID | None = None, limit: int = Query(default=25, ge=1, le=100),
                           identity=Depends(auth.read)):
            check = self.reader(request, identity)
            item = self.load(str(item_id), identity); self.require_item(item, identity)
            if item['data']['domain'] not in {'shared', SOURCE_DOMAINS[kind]}:
                raise Conflict('请选择工作项所属职能的原单。')
            if kind in GENERIC_SOURCE_KINDS:
                result = business_links.source_options(kind, q=q, before=before, limit=limit,
                                                       tenant_id=identity['tenant_id'], actor=identity['username'],
                                                       roles=identity.get('roles', ()))
                check()
                return result
            store = attribution.sources[kind]
            where, values = office.policy.read_scope(kind, identity)
            where += " AND instr(lower(coalesce(json_extract(data,'$.facts.code'),'')||' '||coalesce(json_extract(data,'$.facts.title'),'')||' '||coalesce(json_extract(data,'$.code'),'')||' '||coalesce(json_extract(data,'$.title'),'')),lower(?))>0"
            values.append(q.strip())
            with office.lock, store.connect() as db:
                cursor = None
                if before:
                    raw = db.execute('SELECT rowid FROM records WHERE id=? AND ' + where, [str(before), *values]).fetchone()
                    if raw is None:
                        raise Missing('原单列表位置已失效，请重新查询。')
                    cursor = raw['rowid']
                raws = db.execute('SELECT * FROM records WHERE ' + where +
                    ' AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT ?', [*values, cursor, cursor, limit + 1]).fetchall()
                sources = [store.row(raw) for raw in raws[:limit]]
                items = [business_links.option(row) for row in sources if office.policy.visible(row, identity)]
            check()
            return {'items': items, 'next': sources[-1]['id'] if len(raws) > limit else None}

    def source_read(self, row, identity):
        """Authorize a generic ERP source without applying native claim rules."""
        kind = row.get('kind', '').removeprefix(PREFIX)
        if kind not in GENERIC_SOURCE_KINDS:
            return self.office.policy.read(row, identity)
        data = row.get('data') or {}
        if data.get('tenant_id') != identity['tenant_id']:
            raise HTTPException(404, '未找到当前公司可查看的 ERP 原单。')
        roles = set(identity.get('roles', ()))
        if not roles & {'ADMIN', 'OPERATOR', 'REVIEWER'} and data.get('business_owner') != identity.get('username'):
            raise HTTPException(404, '未找到本人可查看的 ERP 原单。')

    def current(self, identity):
        self.office.require(); self.office.policy.principal(identity)
        if not set(identity['roles']) & {'ADMIN', 'OPERATOR', 'REVIEWER', 'BUSINESS_USER'}:
            raise HTTPException(403, '当前账号无权使用业务工作项。')

    def reader(self, request, identity):
        self.current(identity)
        roles = tuple(sorted(identity['roles']))
        return lambda: self.office.read_guard(request, identity, roles)

    def same_roles(self, identity, roles):
        self.current(identity)
        if tuple(sorted(identity['roles'])) != roles:
            raise HTTPException(403, '账号权限已变化，请重新打开工作项。')

    def item_scope(self, identity):
        where = ("kind='erp_work_item' AND json_extract(data,'$.office_schema')=1 AND "
                 "json_extract(data,'$.office_owner.tenant_id')=? AND "
                 "json_extract(data,'$.created_by')=json_extract(data,'$.office_owner.actor') AND "
                 "json_extract(data,'$.office_owner.actor') LIKE 'platform:%'")
        values = [identity['tenant_id']]
        if 'ADMIN' not in identity['roles']:
            where += " AND json_extract(data,'$.office_owner.actor')=?"; values.append(identity['username'])
        return where, values

    def require_item(self, row, identity):
        self.current(identity)
        data = row['data']
        if (row['kind'] != 'erp_work_item' or not owner(row) or data.get('created_by') != owner(row) or
                data['office_owner'].get('tenant_id') != identity['tenant_id'] or
                owner(row) != identity['username'] and 'ADMIN' not in identity['roles']):
            raise Missing('未找到本人可查看的工作项，请返回列表。')

    @staticmethod
    def capacity(data):
        if len(data.get('history', [])) > 200 or len(encoded(data).encode('utf-8')) > MAX_RECORD_BYTES:
            raise Conflict('工作项历史超过单条容量，请保留原记录并新建后续工作项。')

    @staticmethod
    def record(raw):
        if raw is None:
            raise Missing('没有找到这条工作项。')
        if len(raw['data'].encode('utf-8')) > MAX_RECORD_BYTES:
            raise Conflict('工作项资料超过读取容量，原记录已保留，请联系维护人员。')
        from core.store import Store
        return Store.row(raw)

    def load(self, identifier, identity=None):
        where, parameters = 'id=?', [identifier]
        if identity is not None:
            self.current(identity)
            scope, values = self.item_scope(identity)
            where += ' AND ' + scope; parameters.extend(values)
        with self.store.connect() as db:
            return self.record(db.execute('SELECT * FROM records WHERE ' + where, parameters).fetchone())

    def history(self, current, action, identity):
        data = self.erp._history(current, action, identity['username'])
        data['history'][-1]['actor_identity'] = actor_snapshot(identity)
        return data

    def change(self, identifier, body, action, request, identity, mutate):
        self.current(identity)
        roles = tuple(sorted(identity['roles']))

        def execute(guard):
            current = self.load(identifier, identity); self.require_item(current, identity)

            def scoped_guard():
                guard(); self.same_roles(identity, roles); self.require_item(current, identity)
            saved = self.store.change(identifier, body.version, action, body.key,
                [body.model_dump(mode='json'), identity['username']], mutate, guard=scoped_guard)
            result = self.present(saved, identity)
            result['superseded'] = self.load(identifier, identity)['version'] != saved['version']
            scoped_guard()
            return result
        return protected_write(self.auth, self.office.lock, request, identity, execute)

    def read_workflow(self, reference, source, identity):
        if self.workflow_service is None:
            raise Conflict('账号范围内的流程办理尚未接入，请先保留原单关联。')
        return self.workflow_service.read_reference(reference, source, identity)

    def present(self, row, identity, *, history=True):
        self.require_item(row, identity)
        cache = {}

        def links(saved):
            result = {}
            source = saved.get('business_source')
            if source:
                try:
                    selected = BusinessSourceRef.model_validate({key: source.get(key) for key in
                        ('kind', 'id', 'version', 'source_fingerprint')})
                    reference = selected.model_dump(mode='json')
                    result['business_source'] = reference | {'available': False,
                        'message': '原单当前不可查看；原关联继续保留，可填写原因解除或调整。'}
                    pair = (selected.kind, str(selected.id))
                    if pair not in cache:
                        if selected.kind in GENERIC_SOURCE_KINDS:
                            # Generic ERP sources live in the shared ERP store,
                            # not in the reimbursement/purchase attribution
                            # stores.  Keep the work-item projection read-only
                            # and enforce the source tenant before disclosing
                            # even its stable summary.
                            native = self.business_links._source(selected.kind, str(selected.id))
                            if native['data'].get('tenant_id') != identity['tenant_id']:
                                raise Missing('原 ERP 业务原单不属于当前公司。')
                        else:
                            native = self.attribution._source(*pair)
                            self.office.policy.read(native, identity)
                        cache[pair] = native
                    native = cache[pair]
                    current = self.business_links.option(native)
                    snapshot = source.get('source_snapshot')
                    if not isinstance(snapshot, dict) or snapshot.get('id') != str(selected.id) or snapshot.get('kind') != selected.kind:
                        snapshot = None
                    result['business_source'].update(available=True, current=current,
                        source_snapshot=deepcopy({key: value for key, value in snapshot.items() if key in current}) if snapshot else None,
                        disclosed_source={'kind': selected.kind, 'id': str(selected.id)},
                        needs_recheck=native['version'] != selected.version or token(native) != selected.source_fingerprint,
                        message='原单已有修改，请重新核对工作项关联。' if
                            native['version'] != selected.version or token(native) != selected.source_fingerprint else '已关联当前版本原单。')
                except (Missing, Conflict, HTTPException, ValueError, KeyError, TypeError):
                    result.setdefault('business_source', {'available': False, 'message': '原关联需要重新核对，原记录继续保留。'})
            reference = saved.get('workflow')
            if reference:
                result['workflow'] = {'available': False, 'message': '关联流程当前不可查看，原关联继续保留。'}
                if self.workflow_service is not None:
                    try:
                        case = self.read_workflow(reference, source, identity)
                        result['workflow'].update(available=True, domain=reference['domain'], case_id=case['id'],
                            version=case['version'], title=case['data']['title'], status=case['data']['status'],
                            matches_source=bool(source and self.business_links.matches(source, case)))
                    except (Missing, Conflict, HTTPException, ValueError, KeyError, TypeError):
                        pass
            return result

        def project(data, include_history):
            result = deepcopy({key: value for key, value in data.items() if key not in {'links', 'history'}})
            result['links'] = links(data.get('links') or {})
            if include_history:
                result['history'] = [{key: deepcopy(value) for key, value in event.items() if key != 'before'} |
                    {'before': project(event.get('before') or {}, False)} for event in data.get('history', [])]
            return result
        result = {'id': row['id'], 'kind': row['kind'], 'version': row['version'], 'data': project(row['data'], history)}
        result['workflow_available'] = self.workflow_service is not None
        return result
