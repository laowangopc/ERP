"""Account-scoped classification/monthly summaries over existing ERP sidecars.

No new amount ledger, account directory, business approval or report store.
"""
import base64
from hashlib import sha256
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ValidationError

from core.erp_attribution import DIMENSIONS, Dimension, Kind, SaveAttribution
from core.erp_attribution_dates import DateFilters
from core.erp_attribution_monthly import ViewMode
from core.erp_attribution_reports import CreateReport, FileFormat, MIMES, REPORT_KIND, ReportQuery
from core.erp_office_policy import owner
from core.store import Conflict, Missing, encoded
from core.write_authority import protected_write

PREFIX = '/api/erp/office/attribution'
ROLES = {'ADMIN', 'OPERATOR', 'REVIEWER', 'BUSINESS_USER'}


def report_query(kind: Literal['all', 'reimbursement', 'purchase'] = 'all', group_by: Dimension = 'organization',
                 view_mode: ViewMode = 'attribution', q: str = Query(default='', max_length=160),
                 include_cancelled: bool = False, organization: UUID | None = None, supplier: UUID | None = None,
                 project: UUID | None = None, cost_center: UUID | None = None,
                 date_from: str | None = Query(default=None, max_length=10), date_to: str | None = Query(default=None, max_length=10),
                 month_from: str | None = Query(default=None, max_length=7), month_to: str | None = Query(default=None, max_length=7)):
    try:
        return ReportQuery(kind=kind, group_by=group_by, view_mode=view_mode, q=q, include_cancelled=include_cancelled,
            organization=organization, supplier=supplier, project=project, cost_center=cost_center,
            date_from=date_from, date_to=date_to, month_from=month_from, month_to=month_to)
    except ValidationError:
        raise HTTPException(422, '日期或月份条件不正确，请核对格式、起止顺序和范围交集。') from None


def source_refs(snapshot):
    result = []
    for category in ('items', 'hidden_exclusions', 'date_exclusions'):
        values = snapshot[category]
        if not isinstance(values, list):
            raise ValueError('invalid snapshot sources')
        for item in values:
            source = item['source']
            if source['kind'] not in {'reimbursement', 'purchase'}:
                raise ValueError('invalid snapshot kind')
            UUID(source['id'])
            result.append({'kind': source['kind'], 'id': source['id']})
    if len(result) > 5000 or len({(r['kind'], r['id']) for r in result}) != len(result):
        raise ValueError('invalid snapshot scope')
    return result


class OfficeAttribution:
    def __init__(self, office, attribution, reports):
        self.office, self.attribution, self.reports = office, attribution, reports
        self.store, self.auth = office.erp.store, office.auth
        self.router = APIRouter(prefix=PREFIX, dependencies=[Depends(self.auth.read)])
        auth = self.auth

        @self.router.get('/master-options')
        def masters(request: Request, object_type: Literal['organization', 'supplier', 'project', 'cost_center'],
                    q: str = Query(default='', max_length=160), before: UUID | None = None,
                    limit: int = Query(default=50, ge=1, le=100), identity=Depends(auth.read)):
            check = self.reader(request, identity)
            where = "kind='erp_object' AND json_extract(data,'$.object_type')=? AND coalesce(json_extract(data,'$.deleted'),0)=0 AND json_extract(data,'$.status')='active'"
            args = [object_type]
            with self.store.connect() as db:
                cursor = None
                if before:
                    raw = db.execute('SELECT rowid FROM records WHERE id=? AND ' + where,
                                     [str(before), *args]).fetchone()
                    if raw is None:
                        raise Missing('资料位置已变化，请重新查询。')
                    cursor = raw['rowid']
                where += ' AND (? IS NULL OR rowid<?)'; args += [cursor, cursor]
                where += " AND instr(lower(json_extract(data,'$.code')||' '||json_extract(data,'$.name')),lower(?))>0"
                args.append(q.strip())
                # Do not read/send supplier contact details or public-data histories.
                rows = db.execute('SELECT id,version,json_extract(data,\'$.code\') AS code,'
                    'json_extract(data,\'$.name\') AS name FROM records WHERE ' + where +
                    ' ORDER BY rowid DESC LIMIT ?', [*args, limit + 1]).fetchall()
                items = [dict(row) for row in rows[:limit]]
            check()
            return {'items': items, 'next': items[-1]['id'] if len(rows) > limit else None}

        @self.router.get('/summary')
        def summary(request: Request, query: ReportQuery = Depends(report_query), identity=Depends(auth.read)):
            check = self.reader(request, identity)
            result = self.summary(query, identity)
            check()
            return result

        @self.router.get('/{kind}/{record_id}')
        def detail(kind: Kind, record_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.reader(request, identity)
            result = self.detail(kind, str(record_id), identity)
            check()
            return result

        @self.router.post('/{kind}/{record_id}')
        def save(kind: Kind, record_id: UUID, body: SaveAttribution, request: Request, identity=Depends(auth.write)):
            self.current_scope(identity)
            roles = tuple(sorted(identity['roles']))

            def execute(guard):
                source = attribution._source(kind, str(record_id))
                self.edit(source, identity)

                def scoped_guard():
                    guard()
                    self.same_roles(identity, roles)
                    self.edit(source, identity)
                saved = attribution.save_record(kind, str(record_id), body, identity,
                    guard=scoped_guard, source_check=lambda row: self.edit(row, identity))
                result = self.detail(kind, str(record_id), identity, saved=saved)
                scoped_guard()
                return result
            return protected_write(auth, office.lock, request, identity, execute)

        @self.router.post('/reports')
        def create_report(body: CreateReport, request: Request, identity=Depends(auth.write)):
            self.current_scope(identity)
            office.erp._check_mode(body.synthetic)
            roles = tuple(sorted(identity['roles']))
            payload = ['office.attribution.report', body.model_dump(mode='json'), identity['username'], identity['tenant_id']]
            fingerprint = sha256(encoded(payload).encode()).hexdigest()

            def execute(guard):
                def scoped_guard():
                    guard()
                    self.same_roles(identity, roles)
                with self.store.connect() as db:
                    previous = db.execute('SELECT * FROM commands WHERE key=?', (body.key,)).fetchone()
                    if previous and previous['fingerprint'] != fingerprint:
                        raise Conflict('本次报告条件已改变，请重新查询。')
                if previous:
                    def missing(db):
                        raise Conflict('原导出操作已变化，请重新查询。')
                    cached = self.store.command(body.key, payload, missing, guard=scoped_guard)
                    row = self.store.get(cached['id'])
                    result = self.present(row, identity)
                    scoped_guard()
                    return result
                snapshot = self.summary(body.query, identity, history=True)
                if snapshot['fingerprint'] != body.expected_fingerprint:
                    raise Conflict('原单、归属或可查看范围已变化，请重新查询再导出。')
                source_refs(snapshot)
                data = reports.build(snapshot, identity, request, office_scope=self.current_scope(identity))
                identifier = data['meta']['id']

                def persist(db):
                    db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                        (identifier, REPORT_KIND, 1, encoded(data), 'attribution-report:' + identifier))
                    self.store.event(db, identifier, 'created', 1)
                    return reports._metadata({'id': identifier, 'kind': REPORT_KIND, 'version': 1, 'data': data})
                self.store.command(body.key, payload, persist, guard=scoped_guard)
                result = self.present(self.store.get(identifier), identity)
                scoped_guard()
                return result
            return protected_write(auth, office.lock, request, identity, execute)

        @self.router.get('/reports')
        def history(request: Request, before: UUID | None = None,
                    limit: int = Query(default=20, ge=1, le=50), identity=Depends(auth.read)):
            check = self.reader(request, identity)
            where = "kind=? AND json_extract(data,'$.schema')='erp-attribution-report/4-office' AND json_extract(data,'$.meta.office_scope.tenant_id')=?"
            args = [REPORT_KIND, identity['tenant_id']]
            if 'ADMIN' not in identity['roles']:
                where += " AND json_extract(data,'$.meta.office_scope.actor')=?"; args.append(identity['username'])
            with self.store.connect() as db:
                cursor = None
                if before:
                    raw = db.execute('SELECT rowid FROM records WHERE id=? AND ' + where, [str(before), *args]).fetchone()
                    if raw is None:
                        raise Missing('历史报告位置已失效，请重新查询。')
                    cursor = raw['rowid']
                rows = db.execute('SELECT id FROM records WHERE ' + where +
                    ' AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT ?', [*args, cursor, cursor, limit + 1]).fetchall()
            items = []
            # Close ERP transaction before checking native objects. Retain metadata
            # only, not a page of report binaries. No ERP -> native writer inversion.
            for record in rows[:limit]:
                with office.lock:
                    row = self.store.get(record['id'])
                    try:
                        item = self.present(row, identity)
                    except HTTPException as error:
                        if error.status_code != 403:
                            raise
                        item = {'id': row['id'], 'created_at': row['data']['meta']['created_at'],
                            'can_download': False, 'message': '报告含当前无法查看的资料，原文件继续保留。'}
                items.append(item)
            check()
            return {'items': items, 'next': rows[limit-1]['id'] if len(rows) > limit else None}

        @self.router.get('/reports/{report_id}/files/{file_format}')
        def download(report_id: UUID, file_format: FileFormat, request: Request, identity=Depends(auth.read)):
            check = self.reader(request, identity)
            with office.lock:
                row = self.store.get(str(report_id))
                self.require_scope(row, identity)
                try:
                    file = row['data']['files'][file_format]
                    raw = base64.b64decode(file['content'], validate=True)
                    if len(raw) != file['size'] or sha256(raw).hexdigest() != file['sha256']:
                        raise ValueError('report integrity mismatch')
                except (KeyError, TypeError, ValueError):
                    raise HTTPException(503, '历史报告文件校验失败，原记录已保留，请联系维护人员。') from None
            # Never wait on an auth-first native tool while holding the domain lock.
            check()
            return Response(raw, media_type=MIMES[file_format], headers={
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(file['name'], safe=''),
                'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
                'X-Report-SHA256': file['sha256']})

    def current_scope(self, identity):
        self.office.require()
        self.office.policy.principal(identity)
        if not set(identity['roles']) & ROLES:
            raise HTTPException(403, '当前账号无权查看业务汇总，请联系管理员。')
        return {'schema': 'office-attribution-scope/1', 'tenant_id': identity['tenant_id'],
                'actor': identity['username'], 'roles': sorted(identity['roles'])}

    def same_roles(self, identity, roles):
        self.current_scope(identity)
        if tuple(sorted(identity['roles'])) != roles:
            raise HTTPException(403, '账号权限已变化，请重新查询后办理。')

    def reader(self, request, identity):
        self.current_scope(identity)
        roles = tuple(sorted(identity['roles']))
        return lambda: self.office.read_guard(request, identity, roles)

    def edit(self, row, identity):
        self.office.policy.read(row, identity)
        if 'ADMIN' not in identity['roles'] and not (
                'BUSINESS_USER' in identity['roles'] and owner(row) == identity['username']):
            raise HTTPException(403, '请由本申请的经办人或管理员核对归属。')

    def detail(self, kind, identifier, identity, *, saved=None):
        with self.office.lock:
            source = self.attribution._source(kind, identifier)
            self.office.policy.read(source, identity)
            with self.store.connect() as db:
                current = self.attribution._find(db, kind, identifier)
                result = self.attribution._present(source, saved if saved is not None else current, self.attribution._masters(db))
            result['source']['office_access'] = True
            result['superseded'] = bool(saved and current['version'] != saved['version'])
            result['can_edit'] = 'ADMIN' in identity['roles'] or (
                'BUSINESS_USER' in identity['roles'] and owner(source) == identity['username'])
            return result

    def load_sources(self, stores, identity):
        result, count, size = {}, 0, 0
        for kind, store in stores.items():
            where, args = self.office.policy.read_scope(kind, identity)
            with store.connect() as db:
                capacity = db.execute('SELECT count(*),coalesce(sum(length(cast(data as blob))),0) FROM records WHERE ' + where, args).fetchone()
                count += capacity[0]; size += capacity[1]
                if count > 5000 or size > 64*1024*1024:
                    raise Conflict('当前可查看资料超过单次汇总容量，请按业务类型分开查询或联系管理员分包。')
                result[kind] = [store.row(raw) for raw in db.execute('SELECT * FROM records WHERE ' + where + ' ORDER BY rowid DESC', args)]
        return result

    def summary(self, query, identity, *, history=False):
        values = query.model_dump(mode='json')
        scope = self.current_scope(identity)
        return self.attribution.summary(values['kind'], values['group_by'],
            {d: values[d] for d in DIMENSIONS if values[d]}, values['q'], values['include_cancelled'],
            date_filters=DateFilters(**{k: values[k] for k in ('date_from', 'date_to', 'month_from', 'month_to')}),
            view_mode=values['view_mode'], include_history=history, access_scope=scope,
            source_filter=lambda source: self.office.policy.visible(source, identity),
            source_loader=lambda stores: self.load_sources(stores, identity))

    def require_scope(self, row, identity):
        self.current_scope(identity)
        try:
            data = row['data']; meta = data['meta']; scope = meta['office_scope']
            if row['kind'] != REPORT_KIND or data['schema'] != 'erp-attribution-report/4-office':
                raise ValueError('not a scoped report')
            if (scope['schema'] != 'office-attribution-scope/1' or scope['tenant_id'] != identity['tenant_id'] or
                    scope['actor'] != meta['created_by'] or meta['id'] != row['id'] or
                    data['snapshot']['access_scope'] != scope or
                    scope['actor'] != identity['username'] and 'ADMIN' not in identity['roles']):
                raise ValueError('report principal mismatch')
            refs = source_refs(data['snapshot'])
            if refs != meta['office_source_refs']:
                raise ValueError('report source scope mismatch')
            for reference in refs:
                source = self.attribution._source(reference['kind'], reference['id'])
                self.office.policy.read(source, identity)
        except (KeyError, ValueError, TypeError, Missing, HTTPException):
            raise HTTPException(403, '报告含当前无法查看的资料，请生成当前范围报告；原文件继续保留。') from None

    def present(self, row, identity):
        self.require_scope(row, identity)
        result = self.reports._metadata(row)
        for extension, file in result['files'].items():
            file['url'] = PREFIX + '/reports/' + row['id'] + '/files/' + extension
        result['can_download'] = True
        return result
