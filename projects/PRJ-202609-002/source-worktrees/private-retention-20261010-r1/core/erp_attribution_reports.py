"""Versioned attribution exports: freeze once, download saved bytes thereafter."""
import base64
from hashlib import sha256
from typing import Literal
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field

from core.contracts import Input
from core.erp_attribution import DIMENSIONS, Dimension, References, stamp
from core.erp_attribution_dates import DateFilters
from core.erp_attribution_monthly import ViewMode
from core.erp_attribution_documents import tables, workbook, html_report, markdown_report
from core.store import Conflict, Missing, encoded

REPORT_KIND = 'erp_attribution_report'
MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024
MAX_FILE_BYTES = 32 * 1024 * 1024
FileFormat = Literal['xlsx', 'html', 'md', 'json']
MIMES = {'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
         'html': 'text/html; charset=utf-8', 'md': 'text/markdown; charset=utf-8',
         'json': 'application/json; charset=utf-8'}


class ReportQuery(References, DateFilters):
    kind: Literal['all', 'reimbursement', 'purchase'] = 'all'
    group_by: Dimension = 'organization'
    view_mode: ViewMode = 'attribution'
    q: str = Field(default='', max_length=160)
    include_cancelled: bool = Field(default=False, strict=True)


class CreateReport(Input):
    query: ReportQuery
    expected_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    synthetic: bool = Field(strict=True)
    key: str = Field(min_length=8, max_length=128)


class ErpAttributionReports:
    def __init__(self, erp, attribution, auth):
        self.erp, self.attribution, self.store = erp, attribution, erp.store
        self.authority = erp.authority
        self.router = APIRouter(prefix='/api/erp/business/reports', dependencies=[Depends(auth.read)])

        @self.router.post('')
        def create(body: CreateReport, request: Request, identity=Depends(auth.write)):
            self.erp._check_mode(body.synthetic)
            def execute(guard):
                payload = ['erp.attribution.report', body.model_dump(mode='json'), identity['username']]
                fingerprint = sha256(encoded(payload).encode()).hexdigest()
                # Retry must return a committed report even if live sources changed
                # afterwards. Do this before recomputing the current query.
                with self.store.connect() as db:
                    previous = db.execute('SELECT * FROM commands WHERE key=?', (body.key,)).fetchone()
                    if previous and previous['fingerprint'] != fingerprint:
                        raise Conflict('这次导出的内容已改变，请重新查询后生成。')
                if previous:
                    # Return cached bytes/metadata only through the same guarded
                    # command path, after the lookup transaction has closed.
                    def missing(db):
                        raise Conflict('历史导出操作已变化，请重新查询。')
                    return self.store.command(body.key, payload, missing, guard=guard)
                q = body.query.model_dump(mode='json')
                snapshot = self.attribution.summary(q['kind'], q['group_by'],
                    {d: q[d] for d in DIMENSIONS if q[d]}, q['q'], q['include_cancelled'], include_history=True,
                    date_filters=DateFilters(**{k: q[k] for k in ('date_from', 'date_to', 'month_from', 'month_to')}),
                    view_mode=q['view_mode'])
                if snapshot['fingerprint'] != body.expected_fingerprint:
                    raise Conflict('查询后原单、归属或资料已有修改，请重新查询核对后再导出。')
                data = self.build(snapshot, identity, request)
                identifier = data['meta']['id']

                def operation(db):
                    db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                        (identifier, REPORT_KIND, 1, encoded(data), 'attribution-report:' + identifier))
                    self.store.event(db, identifier, 'created', 1)
                    return self._metadata({'id': identifier, 'kind': REPORT_KIND, 'version': 1, 'data': data})
                # No nested ERP transaction during summary/render. Publication of all
                # bytes + snapshot + audit + retry result is one local transaction.
                return self.store.command(body.key, payload, operation, guard=guard)

            return self.authority.write(self.attribution.lock, request, identity, execute)

        @self.router.get('')
        def history(request: Request, limit: int = Query(default=20, ge=1, le=50), before: UUID | None = None, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            with self.store.connect() as db:
                cursor = None
                if before:
                    raw = db.execute('SELECT rowid FROM records WHERE id=? AND kind=?', (str(before), REPORT_KIND)).fetchone()
                    if not raw:
                        raise Missing('历史报告位置不存在，请重新打开报告列表。')
                    cursor = raw[0]
                rows = db.execute('SELECT id FROM records WHERE kind=? AND (? IS NULL OR rowid < ?) ORDER BY rowid DESC LIMIT ?',
                    (REPORT_KIND, cursor, cursor, limit + 1)).fetchall()
                # Decode one report at a time; never retain a page of binary
                # payloads in memory or send them through the history endpoint.
                reports = [self._metadata(self.store.get(raw['id'], db)) for raw in rows[:limit]]
                result = {'items': reports, 'next': reports[-1]['id'] if len(rows) > limit else None}
            check()
            return result

        @self.router.get('/{report_id}/files/{file_format}')
        def download(report_id: UUID, file_format: FileFormat, request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            row = self.store.get(str(report_id))
            if row['kind'] != REPORT_KIND:
                raise Missing('报告不存在，请从历史报告列表重新选择。')
            try:
                saved = row['data']['files'][file_format]
                raw = base64.b64decode(saved['content'], validate=True)
                if len(raw) != saved['size'] or sha256(raw).hexdigest() != saved['sha256']:
                    raise ValueError('report integrity mismatch')
            except (KeyError, TypeError, ValueError):
                raise HTTPException(503, '历史报告文件校验失败，已保留原记录，请联系维护人员。') from None
            check()
            return Response(raw, media_type=MIMES[file_format], headers={
                'Content-Disposition': f"attachment; filename=attribution-{row['id']}.{file_format}; filename*=UTF-8''{quote(saved['name'], safe='')}",
                'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
                'X-Report-SHA256': saved['sha256']})

    def build(self, snapshot, identity, request, *, office_scope=None):
        """Shared pure report rendering; callers enforce scope and commit guards."""
        if len(encoded(snapshot).encode()) > MAX_SNAPSHOT_BYTES:
            raise ValueError('本次查询和修改记录超过报告容量，请缩小查询范围后重新生成。')
        identifier = str(uuid4())
        now = stamp()
        origin = str(request.base_url).rstrip('/')
        parts = urlsplit(origin)
        # Middleware also restricts host. Reports never accept caller-supplied
        # file paths, download targets or arbitrary source URLs.
        if parts.scheme not in {'http', 'https'} or parts.hostname not in {'localhost', '127.0.0.1', '::1'}:
            raise ValueError('请从本机工作台地址生成报告。')
        meta = {'id': identifier, 'number': 'ATTR-' + now[:10].replace('-', '') + '-' + identifier,
            'created_at': now, 'created_by': identity['username'], 'mode': self.erp.mode,
            'query': snapshot['query'], 'filter_labels': snapshot['filter_labels'],
            'observed_at': snapshot['observed_at'], 'fingerprint': snapshot['fingerprint'],
            'totals': snapshot['totals'], 'item_count': len(snapshot['items']),
            'hidden_excluded_count': len(snapshot['hidden_exclusions']),
            'date_excluded_count': len(snapshot['date_exclusions']), 'date_scope': snapshot['date_scope'],
            'date_scope_note': snapshot['date_scope_note']}
        if office_scope is not None:
            if snapshot.get('access_scope') != office_scope:
                raise Conflict('报告资料范围已变化，请重新查询。')
            meta['office_scope'] = office_scope
            meta['created_by_display'] = identity['display_name']
            meta['office_source_refs'] = [{'kind': item['source']['kind'], 'id': item['source']['id']} for item in
                [*snapshot['items'], *snapshot['hidden_exclusions'], *snapshot['date_exclusions']]]
        monthly = snapshot['monthly_comparison']
        meta['monthly_summary'] = {'month_count': len(monthly['periods']), 'group_count': len(monthly['groups']),
            'dated_totals': monthly['dated_totals'], 'undated_totals': monthly['undated_totals'],
            'scope_note': monthly['scope_note']} if monthly else None
        sheets = tables(snapshot, meta, origin)
        content = {'xlsx': workbook(sheets), 'html': html_report(sheets, meta),
            'md': markdown_report(sheets, meta),
            'json': encoded({'report': meta, 'snapshot': snapshot}).encode('utf-8')}
        if sum(len(value) for value in content.values()) > MAX_FILE_BYTES:
            raise ValueError('本次报告文件超过 32 MB，请缩小查询范围后重新生成。')
        files = {fmt: {'name': '归属汇总-' + meta['number'] + '.' + fmt, 'mime': MIMES[fmt],
            'size': len(raw), 'sha256': sha256(raw).hexdigest(),
            'content': base64.b64encode(raw).decode('ascii')} for fmt, raw in content.items()}
        data = {'schema': 'erp-attribution-report/4-office' if office_scope is not None else 'erp-attribution-report/3', 'meta': meta, 'snapshot': snapshot, 'files': files}

        return data

    @staticmethod
    def _metadata(row):
        data = row['data']
        return {'id': row['id'], 'kind': row['kind'], 'version': row['version'], **data['meta'],
            'files': {fmt: {k: v for k, v in value.items() if k != 'content'} | {
                'url': f"/api/erp/business/reports/{row['id']}/files/{fmt}"}
                for fmt, value in data['files'].items()}}
