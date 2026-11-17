"""Immutable scoped SOP reports using the existing ERP artifact store/renderers."""
import base64
from hashlib import sha256
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field

from core.contracts import Command
from core.erp_attribution import Kind
from core.erp_attribution_documents import workbook, html_report, markdown_report, Link
from core.erp_attribution_reports import FileFormat, MIMES
from core.erp_foundation import now
from core.erp_office_policy import actor_snapshot
from core.erp_office_workflows import PREFIX
from core.store import Conflict, Missing, encoded
from core.write_authority import protected_write

REPORT_KIND = 'erp_office_workflow_report'
STATES = {'active': '核对中', 'paused': '已暂停', 'cancelled': '已取消', 'completed': '核对已结束',
          'pending': '待核对', 'done': '已记录核对', 'skipped': '已跳过'}
ACTIONS = {'complete_step': '登记步骤核对', 'skip_step': '跳过选办步骤', 'reopen_step': '退回步骤重核',
           'pause': '暂停流程', 'resume': '恢复流程', 'cancel': '取消流程', 'close': '核对结案',
           'reopen': '重新核对', 'binding.updated': '重新核对原单版本'}


class SaveWorkflowReport(Command):
    expected_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    reason: str = Field(min_length=2, max_length=500)
    synthetic: bool = Field(strict=True)


def report_tables(snapshot, meta):
    source = snapshot['source']
    info = [['项目', '内容'], ['报告编号', meta['number']], ['生成时间（UTC）', meta['created_at']],
        ['生成人', meta['actor']['display_name']], ['生成说明', meta['reason']], ['流程', snapshot['title']],
        ['流程版本', snapshot['version']], ['流程状态', STATES.get(snapshot['status'], '待核对')], ['原单编号', source['code']],
        ['原单名称', source['title']], ['原单版本', source['version']], ['原单金额（元，精确文本）', source['amount']],
        ['原单口径', source['amount_basis']], ['原单入口', Link('打开原单与历史报告',
            meta['origin']+'/?office_kind='+source['kind']+'&office_id='+source['id'])],
        ['口径', '只记录原台账的观察与核对，流程确认不是审批、下单、付款或专业签收。原单金额仅作来源参考，不另记一笔费用。'],
        ['当前原件', '请从原单入口核对。本报告不复制全局业务快照，不证明每次历史确认的原件均已留存。']]
    steps = [['步骤', '状态', '截止日期', '处理人', '处理时间', '结果说明', '当前待核对事项', '原生结果引用', '原生结果版本']]
    previous = [['步骤', '旧状态', '原处理人', '原处理时间', '原结果说明', '退回原因', '原结果摘要']]
    for definition in snapshot['definition']['steps']:
        key = definition['key']; state = snapshot['steps'][key]; result = state.get('result') or {}
        business = result.get('business') or {}
        steps.append([definition['title'], STATES.get(state['status'], '待核对'), state['due'],
            (result.get('actor_identity') or {}).get('display_name', result.get('actor', '')),
            result.get('at', ''), result.get('note', ''), '；'.join(snapshot['step_checks'].get(key, [])),
            business.get('id', ''), business.get('version', '')])
        for old in state['history']:
            result = old.get('result') or {}; business = result.get('business') or {}
            previous.append([definition['title'], STATES.get(old['status'], '待核对'),
                (result.get('actor_identity') or {}).get('display_name', result.get('actor', '')),
                result.get('at', ''), result.get('note', ''), old.get('reason', ''), business.get('fingerprint', '')])
    events = [['事项', '步骤', '处理人', '时间', '说明或原因']]
    step_names = {step['key']: step['title'] for step in snapshot['definition']['steps']}
    for event in snapshot['history']:
        events.append([ACTIONS.get(event['action'], '办理记录'), step_names.get(event.get('step'), ''),
            (event.get('actor_identity') or {}).get('display_name', event.get('actor', '')),
            event.get('at', ''), event.get('note') or event.get('reason', '')])
    return [('流程与原单依据', info), ('当前核对步骤', steps), ('旧确认与退回记录', previous), ('处理轨迹', events)]


class OfficeWorkflowReports:
    def __init__(self, flows):
        self.flows, self.store = flows, flows.office.erp.store
        auth = flows.auth
        self.router = APIRouter(prefix=PREFIX, dependencies=[Depends(auth.read)])

        @self.router.post('/{kind}/cases/{case_id}/reports')
        def create(kind: Kind, case_id: UUID, body: SaveWorkflowReport, request: Request, identity=Depends(auth.write)):
            flows.items.current(identity); flows.office.erp._check_mode(body.synthetic)
            roles = tuple(sorted(identity['roles']))
            payload = ['office.workflow.report', kind, str(case_id), body.model_dump(mode='json'),
                       identity['username'], identity['tenant_id']]

            def execute(guard):
                raw = flows.raw(kind, str(case_id)); flows.require_case(kind, raw, identity)

                def current():
                    guard(); flows.items.same_roles(identity, roles); flows.require_case(kind, raw, identity)
                with self.store.connect() as db:
                    prior = db.execute('SELECT fingerprint,result FROM commands WHERE key=?', (body.key,)).fetchone()
                if prior:
                    if prior['fingerprint'] != sha256(encoded(payload).encode()).hexdigest():
                        raise Conflict('导出条件已改变，请重新生成报告。')

                    def missing(db):raise Conflict('历史导出操作已变化，请重新查询。')
                    saved = self.store.command(body.key, payload, missing, guard=current)
                    result = self.present(self.store.get(saved['id']), identity); current()
                    return result
                snapshot = flows.present(kind, raw, identity)
                if snapshot['version'] != body.version or snapshot['fingerprint'] != body.expected_fingerprint:
                    raise Conflict('流程或原单已变化，请重新打开核对后导出。')
                meta = {'id': str(uuid4()), 'created_at': now(), 'actor': actor_snapshot(identity),
                    'reason': body.reason, 'kind': kind, 'case_id': str(case_id), 'case_version': raw['version'],
                    'source_id': snapshot['source']['id'], 'fingerprint': snapshot['fingerprint'], 'title': '业务流程核对与处理轨迹报告'}
                meta['number'] = 'WF-'+meta['created_at'][:10].replace('-', '')+'-'+meta['id']
                origin = str(request.base_url).rstrip('/'); parts = urlsplit(origin)
                if parts.scheme not in {'http', 'https'} or parts.hostname not in {'127.0.0.1', 'localhost', '::1'}:
                    raise Conflict('请从本机工作台生成报告。')
                meta['origin'] = origin
                tables = report_tables(snapshot, meta)
                raw_files = {'xlsx': workbook(tables), 'html': html_report(tables, meta), 'md': markdown_report(tables, meta),
                    'json': (encoded({'meta': meta, 'snapshot': snapshot})+'\n').encode()}
                if len(encoded(snapshot).encode()) > 16*1024*1024 or sum(map(len, raw_files.values())) > 32*1024*1024:
                    raise Conflict('报告超过单次容量，请保留原记录并联系维护人员分包。')
                data = {'schema': 'office-workflow-report/1', 'meta': meta, 'snapshot': snapshot,
                    'files': {extension: {'name': '流程核对-'+meta['number']+'.'+extension, 'size': len(content),
                        'sha256': sha256(content).hexdigest(), 'content': base64.b64encode(content).decode()}
                        for extension, content in raw_files.items()}}

                def persist(db):
                    db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (meta['id'], REPORT_KIND, 1, encoded(data)))
                    self.store.event(db, meta['id'], 'created', 1)
                    return {'id': meta['id']}
                self.store.command(body.key, payload, persist, guard=current)
                result = self.present(self.store.get(meta['id']), identity); current()
                return result
            return protected_write(auth, flows.office.lock, request, identity, execute)

        @self.router.get('/{kind}/cases/{case_id}/reports')
        def history(kind: Kind, case_id: UUID, request: Request, before: UUID | None = None,
                    limit: int = Query(default=20, ge=1, le=50), identity=Depends(auth.read)):
            check = flows.items.reader(request, identity)
            with flows.office.lock:
                flows.require_case(kind, flows.raw(kind, str(case_id)), identity)
                where = "kind=? AND json_extract(data,'$.meta.kind')=? AND json_extract(data,'$.meta.case_id')=? AND json_extract(data,'$.meta.actor.tenant_id')=?"
                args = [REPORT_KIND, kind, str(case_id), identity['tenant_id']]
                if 'ADMIN' not in identity['roles']:
                    where += " AND json_extract(data,'$.meta.actor.actor')=?"; args.append(identity['username'])
                with self.store.connect() as db:
                    cursor = None
                    if before:
                        found = db.execute('SELECT rowid FROM records WHERE id=? AND '+where, [str(before), *args]).fetchone()
                        if found is None:raise Missing('历史报告位置已失效，请重新查询。')
                        cursor = found['rowid']
                    rows = db.execute('SELECT id FROM records WHERE '+where+
                        ' AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT ?', [*args, cursor, cursor, limit+1]).fetchall()
                items = [self.present(self.store.get(row['id']), identity) for row in rows[:limit]]
            check()
            return {'items': items, 'next': items[-1]['id'] if len(rows)>limit else None}

        @self.router.get('/reports/{report_id}/files/{file_format}')
        def download(report_id: UUID, file_format: FileFormat, request: Request, identity=Depends(auth.read)):
            check = flows.items.reader(request, identity)
            with flows.office.lock:
                row = self.store.get(str(report_id)); self.require_scope(row, identity)
                try:
                    saved = row['data']['files'][file_format]; content = base64.b64decode(saved['content'], validate=True)
                    if len(content) != saved['size'] or sha256(content).hexdigest() != saved['sha256']:
                        raise ValueError('file integrity mismatch')
                except (KeyError, TypeError, ValueError):
                    raise HTTPException(503, '历史报告校验失败，原记录已保留，请联系维护人员。') from None
            check()
            return Response(content, media_type=MIMES[file_format], headers={
                'Content-Disposition': "attachment; filename*=UTF-8''"+quote(saved['name'], safe=''),
                'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff', 'X-Report-SHA256': saved['sha256'],
                'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"})

    def require_scope(self, row, identity):
        try:
            data = row['data']; meta = data['meta']; snapshot = data['snapshot']
            if (row['kind'] != REPORT_KIND or row['version'] != 1 or data['schema'] != 'office-workflow-report/1' or
                    meta['id'] != row['id'] or meta['actor']['tenant_id'] != identity['tenant_id'] or
                    meta['actor']['actor'] != identity['username'] and 'ADMIN' not in identity['roles'] or
                    snapshot['id'] != meta['case_id'] or snapshot['kind'] != meta['kind'] or
                    snapshot['source']['id'] != meta['source_id'] or snapshot['source']['kind'] != meta['kind']):
                raise ValueError('scope mismatch')
            raw = self.flows.raw(meta['kind'], meta['case_id']); source = self.flows.require_case(meta['kind'], raw, identity)
            if source['id'] != meta['source_id']:raise ValueError('fixed source mismatch')
        except (KeyError, TypeError, ValueError, Missing, HTTPException):
            raise HTTPException(403, '报告含当前无法查看的资料；原报告继续保留。') from None

    def present(self, row, identity):
        self.require_scope(row, identity)
        return {'id': row['id'], 'meta': deepcopy_meta(row['data']['meta']),
            'files': {extension: {key: value for key, value in saved.items() if key != 'content'} |
                {'url': PREFIX+'/reports/'+row['id']+'/files/'+extension} for extension, saved in row['data']['files'].items()}}


def deepcopy_meta(meta):
    # JSON roundtrip is unnecessary: public metadata contains scalar fields and
    # the frozen actor snapshot only; callers cannot mutate stored JSON here.
    return {**meta, 'actor': dict(meta['actor'])}
