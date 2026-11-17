"""Local ERP master data and work-item references. No domain approval authority."""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from hashlib import sha256
import json
from threading import RLock
from html import escape
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, model_validator

from core.contracts import Input, Command
from core.erp_attribution_documents import workbook
from core.store import Conflict, Missing, Store, encoded
from core.erp_authority import ErpAuthority

Domain = Literal['finance', 'legal', 'people', 'admin']
ObjectType = Literal['organization', 'supplier', 'project', 'cost_center']
OBJECT_TYPES = {
    'organization': {'label': '组织', 'parent_type': 'organization', 'parent_label': '上级组织'},
    'supplier': {'label': '供应商', 'parent_type': None, 'parent_label': ''},
    'project': {'label': '项目', 'parent_type': 'cost_center', 'parent_label': '归属成本中心'},
    'cost_center': {'label': '成本中心', 'parent_type': 'cost_center', 'parent_label': '上级成本中心'},
}
MODULES = [
    {'id': k, 'name': v['label'], 'kind': 'shared', 'status': 'development'}
    for k, v in OBJECT_TYPES.items()
] + [
    {'id': k, 'name': v, 'kind': 'domain', 'status': 'existing'}
    for k, v in [('finance', '财务'), ('legal', '合同法务'), ('people', '人事'), ('admin', '行政')]
]
MODULES.append({'id': 'project_tasks', 'name': '项目任务与工时', 'kind': 'shared', 'status': 'development'})
SHARED_OBJECTS = [{'id': k, 'label': v['label'], 'owner': 'shared', 'status': 'development'}
                  for k, v in OBJECT_TYPES.items()]
REFERENCE_OBJECTS = [
    {'id': kind, 'label': label, 'owner': domain, 'status': 'reference-only', 'storage': 'existing-domain-or-platform',
     'boundary': '目录不创建第二份事实或账号记录；按当前来源权限读取'}
    for kind, label, domain in [('person', '人员', 'people'), ('role', '角色', 'platform'),
        ('customer', '客户/合同对方', 'legal'), ('document', '文档与附件', 'domain'),
        ('approval', '审批记录', 'domain'), ('task', '任务与工作项', 'erp')]]


class WorkflowRef(Input):
    domain: Domain
    case_id: UUID


class WorkItemCreate(Input):
    title: str = Field(min_length=2, max_length=120)
    domain: Literal['shared', 'finance', 'legal', 'people', 'admin']
    priority: Literal['low', 'normal', 'high'] = 'normal'
    due_date: date | None = None
    source: str = Field(default='业务工作台', max_length=200)
    synthetic: bool = Field(strict=True)
    key: str = Field(min_length=8, max_length=128)


class WorkItemStatus(Command):
    status: Literal['pending', 'in_progress', 'waiting_approval', 'completed', 'blocked', 'cancelled']
    note: str = Field(default='', max_length=300)


class BusinessSourceRef(Input):
    # Native reimbursement/purchase links remain supported.  The additional
    # ERP kinds are read-only work-item references; their source rows, version
    # and fingerprint are pinned by ErpBusinessLinks before a link is saved.
    kind: Literal[
        'reimbursement', 'purchase',
        'expense_accrual', 'sale_order', 'sale_delivery',
        'asset_acquisition', 'asset_repair_accrual',
        'payroll_accrual', 'service_accrual',
    ]
    id: UUID
    version: int = Field(ge=1, strict=True)
    source_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')


class WorkItemLinks(Command):
    workflow: WorkflowRef | None = None
    business_source: BusinessSourceRef | None = None
    reason: str = Field(default='', max_length=500)


class SupplierProfile(Input):
    """采购与应付使用的供应商档案快照。

    The profile is optional so existing organization/project/cost-center
    payloads and historical supplier rows remain valid.  New procurement
    references copy this profile into the source snapshot; later master-data
    edits therefore never rewrite an order, receipt, bill or payment.
    """
    tax_id: str = Field(default='', max_length=64)
    address: str = Field(default='', max_length=240)
    payment_terms: str = Field(default='', max_length=120)
    payment_term_days: int = Field(default=0, ge=0, le=365, strict=True)
    bank_account: str = Field(default='', max_length=80)
    bank_name: str = Field(default='', max_length=120)


class MasterFields(Input):
    code: str = Field(min_length=1, max_length=60, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default='', max_length=500)
    parent_id: UUID | None = None
    contact: str = Field(default='', max_length=120)
    owner: str = Field(default='', max_length=120)
    start_date: date | None = None
    end_date: date | None = None
    status: Literal['active', 'inactive'] = 'active'
    supplier_profile: SupplierProfile | None = None
    synthetic: bool = Field(strict=True)
    key: str = Field(min_length=8, max_length=128)

    @model_validator(mode='after')
    def dates(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError('结束日期不能早于开始日期。')
        return self


class MasterChange(MasterFields):
    version: int = Field(ge=1, strict=True)


class MasterDelete(Command):
    synthetic: bool = Field(strict=True)
    reason: str = Field(min_length=2, max_length=300)


class ProjectTaskCreate(Input):
    project_id: UUID
    project_version: int = Field(ge=1, strict=True)
    title: str = Field(min_length=2, max_length=160)
    description: str = Field(default='', max_length=1000)
    owner: str = Field(default='', max_length=120)
    start_date: date | None = None
    due_date: date | None = None
    planned_hours: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=10, decimal_places=2)
    synthetic: bool = Field(strict=True)
    key: str = Field(min_length=8, max_length=128)


class ProjectTaskChange(ProjectTaskCreate):
    version: int = Field(ge=1, strict=True)
    status: Literal['planned', 'in_progress', 'completed', 'cancelled']
    reason: str = Field(min_length=2, max_length=500)


class ProjectTimeCreate(Input):
    task_version: int = Field(ge=1, strict=True)
    work_date: date
    hours: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    description: str = Field(min_length=2, max_length=500)
    synthetic: bool = Field(strict=True)
    key: str = Field(min_length=8, max_length=128)


class ProjectTaskReportCreate(Input):
    project_id: UUID | None = None
    date_from: date | None = None
    date_to: date | None = None
    include_cancelled: bool = False
    reason: str = Field(min_length=2, max_length=500)
    synthetic: bool = Field(strict=True)
    key: str = Field(min_length=8, max_length=128)

    @model_validator(mode='after')
    def dates(self):
        if self.date_from and self.date_to and self.date_to < self.date_from:
            raise ValueError('报告结束日期不能早于开始日期。')
        return self


def now():
    return datetime.now(timezone.utc).isoformat()


class ErpFoundation:
    def __init__(self, root, auth, *, mode='synthetic-only'):
        self.mode = mode
        self.authority = ErpAuthority(auth)
        self.lock = RLock()
        self.store = Store(root, 'erp', mode=mode)
        self.workflows = {}
        self.reminders = None
        self.business_links = None
        self.router = APIRouter(prefix='/api/erp', dependencies=[Depends(auth.read)])
        self._seed()

        @self.router.get('/catalog')
        def catalog(request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            result = {'modules': MODULES, 'shared_objects': SHARED_OBJECTS, 'object_types': OBJECT_TYPES,
                      'reference_objects': REFERENCE_OBJECTS}
            check()
            return result

        @self.router.get('/overview')
        def overview(request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            rows = self.store.list('erp_work_item')
            result = {'phase': 'phase-1-foundation-mvp', 'status': 'development', 'modules': MODULES,
                    'shared_objects': SHARED_OBJECTS, 'metrics': {
                        'work_items': len(rows),
                        'open_work_items': sum(r['data']['status'] not in {'completed', 'cancelled'} for r in rows),
                        'waiting_approval': sum(r['data']['status'] == 'waiting_approval' for r in rows),
                        'blocked': sum(r['data']['status'] == 'blocked' for r in rows)}}
            check()
            return result

        @self.router.get('/work-items')
        def work_items(request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            result = [self._present(r) for r in self.store.list('erp_work_item')]
            check()
            return result

        @self.router.post('/work-items')
        def create_work_item(body: WorkItemCreate, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            data = body.model_dump(mode='json', exclude={'key', 'synthetic'})
            data.update(status='pending', note='', links={}, created_by=identity['username'])
            def execute(guard):
                def create(db):
                    identifier = str(uuid4())
                    db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',
                               (identifier, 'erp_work_item', 1, encoded(data)))
                    self.store.event(db, identifier, 'created', 1)
                    return self.store.get(identifier, db)
                return self.store.command(body.key, ['create', 'erp_work_item', data, None], create, guard=guard)
            return self._respond(self.authority.write(self.lock, request, identity, execute), request, identity)

        @self.router.get('/work-items/{item_id}/links')
        def links(item_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            result = self._links(self._typed(str(item_id), 'erp_work_item'))
            check()
            return result

        @self.router.post('/work-items/{item_id}/links')
        def update_links(item_id: UUID, body: WorkItemLinks, request: Request, identity=Depends(auth.write)):
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.change_links(str(item_id), body, identity['username'], guard=guard))
            result = self._respond(saved, request, identity) | {
                'superseded': self.store.get(str(item_id))['version'] != saved['version']}
            self.authority.reader(request, identity)()
            return result

        @self.router.post('/work-items/{item_id}/status')
        def update_status(item_id: UUID, body: WorkItemStatus, request: Request, identity=Depends(auth.write)):
            def change(current, db):
                self._kind(current, 'erp_work_item')
                data = self._history(current, '工作项状态调整', identity['username'])
                data.update(status=body.status, note=body.note)
                return data
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.store.change(str(item_id), body.version, 'status_changed', body.key,
                                  body.model_dump(mode='json'), change, guard=guard))
            return self._respond(saved, request, identity)

        @self.router.get('/project-tasks')
        def project_tasks(request: Request, project_id: UUID | None = None,
                          include_cancelled: bool = Query(default=False), identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            entries = self.store.list('erp_project_time_entry')
            wanted = str(project_id) if project_id else None
            result = [self._present_project_task(row, entries) for row in self.store.list('erp_project_task')
                      if (wanted is None or row['data'].get('project_id') == wanted)
                      and (include_cancelled or row['data'].get('status') != 'cancelled')]
            check()
            return result

        @self.router.get('/project-tasks/{task_id}')
        def get_project_task(task_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            row = self._typed(str(task_id), 'erp_project_task')
            result = self._present_project_task(row, self.store.list('erp_project_time_entry'), include_history=True)
            check()
            return result

        @self.router.post('/project-tasks')
        def create_project_task(body: ProjectTaskCreate, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def create(db):
                project = self._project_row(str(body.project_id), db, active=True)
                data = self._project_task_data(body, project, identity['username'])
                data.update(created_by=identity['username'], created_at=now(), history=[])
                self._validate_project_task(data, project)
                identifier = str(uuid4())
                db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (identifier, 'erp_project_task', 1, encoded(data)))
                self.store.event(db, identifier, 'created', 1)
                return self.store.get(identifier, db)
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.store.command(body.key, ['create', 'erp_project_task', body.model_dump(mode='json'), identity['username']], create, guard=guard))
            return self._respond(saved, request, identity)

        @self.router.post('/project-tasks/{task_id}')
        def update_project_task(task_id: UUID, body: ProjectTaskChange, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def change(current, db):
                self._kind(current, 'erp_project_task')
                if current['data'].get('deleted'):
                    raise Conflict('项目任务已移除，请保留历史并新建任务。')
                if current['version'] != body.version:
                    raise Conflict('项目任务已被更新，请刷新后重试。')
                project = self._project_row(str(body.project_id), db, active=True)
                if current['data'].get('project_id') != str(body.project_id):
                    raise Conflict('项目任务不能直接改挂其他项目，请保留原任务并新建任务。')
                if current['data'].get('project_version') != body.project_version:
                    raise Conflict('项目来源版本已变化，请重新读取项目后再保存。')
                data = self._project_task_data(body, project, identity['username'])
                self._validate_project_task(data, project)
                changed = self._history(current, '项目任务修改：' + body.reason, identity['username'])
                changed.update(data)
                return changed
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.store.change(str(task_id), body.version, 'updated', body.key,
                                  body.model_dump(mode='json'), change, guard=guard))
            return self._respond(saved, request, identity)

        @self.router.post('/project-tasks/{task_id}/delete')
        def delete_project_task(task_id: UUID, body: MasterDelete, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def change(current, db):
                self._kind(current, 'erp_project_task')
                if current['data'].get('deleted'):
                    raise Conflict('项目任务已经移除，请刷新列表。')
                changed = self._history(current, '移除项目任务：' + body.reason, identity['username'])
                changed.update(status='cancelled', deleted=True)
                return changed
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.store.change(str(task_id), body.version, 'deleted', body.key,
                                  body.model_dump(mode='json'), change, guard=guard))
            return self._respond(saved, request, identity)

        @self.router.get('/project-tasks/{task_id}/time')
        def project_task_time(task_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            task = self._typed(str(task_id), 'erp_project_task')
            result = [row for row in self.store.list('erp_project_time_entry')
                      if row['data'].get('task_id') == task['id']]
            check()
            return {'task': self._present_project_task(task, result), 'entries': result}

        @self.router.post('/project-tasks/{task_id}/time')
        def create_project_time(task_id: UUID, body: ProjectTimeCreate, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def create(db):
                task = self._typed_db(str(task_id), db, 'erp_project_task')
                if task['version'] != body.task_version:
                    raise Conflict('项目任务已被更新，请刷新后重试。')
                if task['data'].get('status') in {'completed', 'cancelled'}:
                    raise Conflict('已完成或已取消的项目任务不能继续登记工时。')
                project = self._project_row(task['data'].get('project_id'), db, active=True)
                if project['version'] != task['data'].get('project_version'):
                    raise Conflict('项目主数据已更新，请先重新核对任务来源。')
                self._validate_project_time(task, project, body.work_date)
                hours = self._hours(body.hours)
                data = {'task_id': task['id'], 'task_version': task['version'],
                        'task_code': task['data'].get('code'), 'task_title': task['data'].get('title'),
                        'project_id': project['id'], 'project_version': project['version'],
                        'project_code': project['data'].get('code'), 'project_name': project['data'].get('name'),
                        'work_date': body.work_date.isoformat(), 'hours': hours,
                        'description': body.description, 'status': 'posted',
                        'created_by': identity['username'], 'created_at': now(), 'history': []}
                identifier = str(uuid4())
                db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (identifier, 'erp_project_time_entry', 1, encoded(data)))
                self.store.event(db, identifier, 'created', 1)
                return self.store.get(identifier, db)
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.store.command(body.key, ['create', 'erp_project_time_entry', body.model_dump(mode='json'), identity['username']], create, guard=guard))
            self.authority.reader(request, identity)()
            return saved

        @self.router.get('/project-task-reports')
        def project_task_reports(request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            result = [{'id': row['id'], 'version': row['version'],
                       'created_at': row['data'].get('created_at'),
                       'created_by': row['data'].get('created_by'),
                       'reason': row['data'].get('reason'),
                       'filters': row['data'].get('filters', {}),
                       'totals': row['data'].get('snapshot', {}).get('totals', {}),
                       'content_sha256': row['data'].get('content_sha256')}
                      for row in self.store.list('erp_project_task_report')]
            check()
            return {'items': result, 'basis': '每次报告都是独立快照，原任务、工时、修改历史和旧报告继续保留。'}

        @self.router.get('/project-task-reports/{report_id}')
        def get_project_task_report(report_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            result = self._typed(str(report_id), 'erp_project_task_report')
            check()
            return result

        @self.router.post('/project-task-reports')
        def create_project_task_report(body: ProjectTaskReportCreate, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def create(db):
                snapshot = self._project_task_snapshot(db, body.project_id, body.date_from, body.date_to,
                                                       body.include_cancelled)
                data = {'report_type': 'project_task_time',
                        'filters': {'project_id': str(body.project_id) if body.project_id else None,
                                    'date_from': body.date_from.isoformat() if body.date_from else None,
                                    'date_to': body.date_to.isoformat() if body.date_to else None,
                                    'include_cancelled': body.include_cancelled},
                        'reason': body.reason, 'snapshot': snapshot,
                        'content_sha256': sha256(encoded(snapshot).encode()).hexdigest(),
                        'created_by': identity['username'], 'created_at': now(), 'history': []}
                identifier = str(uuid4())
                db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',
                           (identifier, 'erp_project_task_report', 1, encoded(data)))
                self.store.event(db, identifier, 'created', 1)
                return self.store.get(identifier, db)
            saved = self.authority.write(self.lock, request, identity, lambda guard:
                self.store.command(body.key, ['create', 'erp_project_task_report', body.model_dump(mode='json'),
                                               identity['username']], create, guard=guard))
            return self._respond(saved, request, identity)

        @self.router.get('/project-task-reports/{report_id}/files/{format}')
        def download_project_task_report(report_id: UUID, format: Literal['xlsx', 'json', 'html'],
                                          request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            row = self._typed(str(report_id), 'erp_project_task_report')
            if format == 'xlsx':
                content = self._project_task_report_xlsx(row)
                media_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                suffix = 'xlsx'
            elif format == 'json':
                content = json.dumps(row['data'], ensure_ascii=False, indent=2)
                media_type = 'application/json; charset=utf-8'
                suffix = 'json'
            else:
                content = self._project_task_report_html(row)
                media_type = 'text/html; charset=utf-8'
                suffix = 'html'
            check()
            return Response(content=content, media_type=media_type,
                            headers={'Content-Disposition': f'attachment; filename="project-task-report-{report_id}.{suffix}"'})

        @self.router.get('/objects/{object_type}')
        def objects(object_type: ObjectType, request: Request, include_deleted: bool = Query(default=False), identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            result = [r for r in self.store.list('erp_object') if r['data']['object_type'] == object_type
                    and (include_deleted or not r['data'].get('deleted'))]
            check()
            return result

        @self.router.get('/objects/{object_type}/{object_id}')
        def get_object(object_type: ObjectType, object_id: UUID, request: Request, identity=Depends(auth.read)):
            check = self.authority.reader(request, identity)
            result = self._typed(str(object_id), 'erp_object', object_type=object_type)
            check()
            return result

        @self.router.post('/objects/{object_type}')
        def create_object(object_type: ObjectType, body: MasterFields, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def create(db):
                data = self._master_data(object_type, body)
                self._validate_master(data, db)
                data.update(created_by=identity['username'], created_at=now(), history=[])
                identifier = str(uuid4())
                db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (identifier, 'erp_object', 1, encoded(data)))
                self.store.event(db, identifier, 'created', 1)
                return self.store.get(identifier, db)
            return self.authority.write(self.lock, request, identity, lambda guard:
                self.store.command(body.key, ['erp.create', object_type, body.model_dump(mode='json'), identity['username']], create, guard=guard))

        @self.router.post('/objects/{object_type}/{object_id}')
        def update_object(object_type: ObjectType, object_id: UUID, body: MasterChange, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def change(current, db):
                self._kind(current, 'erp_object', object_type)
                if current['data'].get('deleted'):
                    raise Conflict('此记录已移除，请保留历史并重新建立记录。')
                new = self._master_data(object_type, body)
                self._validate_master(new, db, str(object_id))
                if new['status'] == 'inactive':
                    self._check_dependents(str(object_id), db, removing=False)
                data = self._history(current, '主数据修改', identity['username'])
                data.update(new)
                return data
            return self.authority.write(self.lock, request, identity, lambda guard:
                self.store.change(str(object_id), body.version, 'updated', body.key,
                                  [object_type, body.model_dump(mode='json'), identity['username']], change, guard=guard))

        @self.router.post('/objects/{object_type}/{object_id}/delete')
        def delete_object(object_type: ObjectType, object_id: UUID, body: MasterDelete, request: Request, identity=Depends(auth.write)):
            self._check_mode(body.synthetic)
            def change(current, db):
                self._kind(current, 'erp_object', object_type)
                if current['data'].get('deleted'):
                    raise Conflict('此记录已经移除，请刷新列表。')
                self._check_dependents(str(object_id), db, removing=True)
                data = self._history(current, '移除记录：' + body.reason, identity['username'])
                data.update(status='inactive', deleted=True)
                return data
            return self.authority.write(self.lock, request, identity, lambda guard:
                self.store.change(str(object_id), body.version, 'deleted', body.key,
                                  [object_type, body.model_dump(mode='json'), identity['username']], change, guard=guard))

    @staticmethod
    def _hours(value):
        try:
            amount = Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except (InvalidOperation, TypeError, ValueError):
            raise Conflict('工时必须是有效的正数。') from None
        if amount <= 0:
            raise Conflict('工时必须大于零。')
        return format(amount, 'f')

    @staticmethod
    def _optional_hours(value):
        try:
            amount = Decimal(str(value or '0')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except (InvalidOperation, TypeError, ValueError):
            raise Conflict('计划工时必须是有效的非负数。') from None
        if amount < 0:
            raise Conflict('计划工时不能为负数。')
        return format(amount, 'f')

    def _typed_db(self, identifier, db, kind, object_type=None):
        row = self.store.get(identifier, db)
        self._kind(row, kind, object_type)
        return row

    def _project_row(self, project_id, db, *, active):
        row = self._typed_db(project_id, db, 'erp_object', 'project')
        if row['data'].get('deleted') or active and row['data'].get('status') != 'active':
            raise Conflict('项目不存在、已移除或已停用，请重新选择。')
        return row

    def _project_task_data(self, body, project, actor):
        if project['version'] != body.project_version:
            raise Conflict('项目来源版本已变化，请重新读取项目后再保存。')
        start = body.start_date.isoformat() if body.start_date else None
        due = body.due_date.isoformat() if body.due_date else None
        return {'project_id': project['id'], 'project_version': project['version'],
                'project_code': project['data'].get('code'), 'project_name': project['data'].get('name'),
                'title': body.title, 'description': body.description, 'owner': body.owner,
                'start_date': start, 'due_date': due,
                'planned_hours': self._optional_hours(body.planned_hours),
                'status': getattr(body, 'status', 'planned'), 'deleted': False,
                }

    def _validate_project_task(self, data, project):
        if data.get('start_date') and project['data'].get('start_date') and data['start_date'] < project['data']['start_date']:
            raise Conflict('任务开始日期不能早于项目开始日期。')
        if data.get('due_date') and data.get('start_date') and data['due_date'] < data['start_date']:
            raise Conflict('任务截止日期不能早于开始日期。')
        if data.get('due_date') and project['data'].get('end_date') and data['due_date'] > project['data']['end_date']:
            raise Conflict('任务截止日期不能晚于项目结束日期。')

    def _validate_project_time(self, task, project, work_date):
        day = work_date.isoformat()
        start = task['data'].get('start_date') or project['data'].get('start_date')
        end = task['data'].get('due_date') or project['data'].get('end_date')
        if start and day < start:
            raise Conflict('工时日期不能早于任务或项目开始日期。')
        if end and day > end:
            raise Conflict('工时日期不能晚于任务或项目结束日期。')

    def _present_project_task(self, row, entries, *, include_history=False):
        self._kind(row, 'erp_project_task')
        related = [entry for entry in entries if entry['data'].get('task_id') == row['id']]
        actual = sum((Decimal(str(entry['data'].get('hours', '0'))) for entry in related
                      if entry['data'].get('status') == 'posted'), Decimal('0.00'))
        result = {**row, 'actual_hours': format(actual.quantize(Decimal('0.01')), 'f'),
                  'time_entries': related}
        if not include_history:
            result.pop('data', None)
            result['data'] = deepcopy(row['data'])
        return result

    def _project_task_snapshot(self, db, project_id=None, date_from=None, date_to=None, include_cancelled=False):
        wanted = str(project_id) if project_id else None
        start = date_from.isoformat() if date_from else None
        end = date_to.isoformat() if date_to else None
        task_rows = [self.store.row(raw) for raw in db.execute(
            "SELECT * FROM records WHERE kind='erp_project_task' ORDER BY rowid DESC")]
        entry_rows = [self.store.row(raw) for raw in db.execute(
            "SELECT * FROM records WHERE kind='erp_project_time_entry' ORDER BY rowid DESC")]
        if len(task_rows) > 5000 or len(entry_rows) > 50000:
            raise Conflict('项目任务或工时记录超过单次报告容量，请缩小项目或日期范围后重试。')
        selected = []
        selected_ids = set()
        for task in task_rows:
            data = task['data']
            if wanted and data.get('project_id') != wanted:
                continue
            if not include_cancelled and data.get('status') == 'cancelled':
                continue
            selected_ids.add(task['id'])
            related = [entry for entry in entry_rows
                       if entry['data'].get('task_id') == task['id']
                       and (start is None or entry['data'].get('work_date', '') >= start)
                       and (end is None or entry['data'].get('work_date', '') <= end)]
            presented = self._present_project_task(task, related, include_history=True)
            planned = Decimal(str(data.get('planned_hours', '0.00')))
            actual = Decimal(str(presented.get('actual_hours', '0.00')))
            presented['remaining_hours'] = format((planned - actual).quantize(Decimal('0.01')), 'f')
            selected.append(presented)
        entries = [entry for entry in entry_rows if entry['data'].get('task_id') in selected_ids
                   and (start is None or entry['data'].get('work_date', '') >= start)
                   and (end is None or entry['data'].get('work_date', '') <= end)]
        planned_total = sum((Decimal(str(row['data'].get('planned_hours', '0.00'))) for row in selected), Decimal('0.00'))
        actual_total = sum((Decimal(str(row.get('actual_hours', '0.00'))) for row in selected), Decimal('0.00'))
        return {'generated_at': now(), 'filters': {'project_id': wanted, 'date_from': start, 'date_to': end,
                                                   'include_cancelled': include_cancelled},
                'tasks': selected, 'time_entries': entries,
                'totals': {'task_count': len(selected), 'time_entry_count': len(entries),
                           'planned_hours': format(planned_total.quantize(Decimal('0.01')), 'f'),
                           'actual_hours': format(actual_total.quantize(Decimal('0.01')), 'f'),
                           'remaining_hours': format((planned_total - actual_total).quantize(Decimal('0.01')), 'f')},
                'basis': '按报告生成时的项目任务、任务版本、项目来源版本和日期范围读取；工时只追加，任务修改历史随快照保留。'}

    @staticmethod
    def _project_task_report_html(row):
        data = row['data']; snapshot = data['snapshot']; esc = lambda value: escape(str(value or ''))
        task_rows = ''.join('<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>'.format(
            esc(task['data'].get('project_code') or task['data'].get('project_id')), esc(task['data'].get('title')),
            esc(task['data'].get('owner') or '未指定负责人'), esc(task['data'].get('status')),
            esc(task['data'].get('planned_hours', '0.00')), esc(task.get('actual_hours', '0.00')),
            esc(task.get('remaining_hours', '0.00'))) for task in snapshot['tasks']) or '<tr><td colspan="7">暂无项目任务</td></tr>'
        time_rows = ''.join('<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>'.format(
            esc(entry['data'].get('task_code') or entry['data'].get('task_id')), esc(entry['data'].get('task_title')),
            esc(entry['data'].get('work_date')), esc(entry['data'].get('hours')), esc(entry['data'].get('description'))) for entry in snapshot['time_entries']) or '<tr><td colspan="5">暂无工时记录</td></tr>'
        return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>项目任务与工时报告</title><style>body{font-family:Arial,"Microsoft YaHei",sans-serif;margin:32px;color:#222}table{border-collapse:collapse;width:100%;margin:12px 0 24px}th,td{border:1px solid #ccc;padding:6px;text-align:left}th{background:#f3f4f6}small{color:#666}</style></head><body>' + \
            '<h1>项目任务与工时报告</h1><p>生成时间：{}；生成原因：{}</p><p>{}</p>'.format(esc(data.get('created_at')), esc(data.get('reason')), esc(snapshot.get('basis'))) + \
            '<h2>汇总</h2><p>任务 {} 项；工时 {} 条；计划 {} 小时；已登记 {} 小时；剩余 {} 小时。</p>'.format(
                esc(snapshot['totals']['task_count']), esc(snapshot['totals']['time_entry_count']), esc(snapshot['totals']['planned_hours']),
                esc(snapshot['totals']['actual_hours']), esc(snapshot['totals']['remaining_hours'])) + \
            '<h2>任务</h2><table><thead><tr><th>项目</th><th>任务</th><th>负责人</th><th>状态</th><th>计划工时</th><th>已登记</th><th>剩余</th></tr></thead><tbody>' + task_rows + '</tbody></table>' + \
            '<h2>工时明细</h2><table><thead><tr><th>任务编号</th><th>任务</th><th>工作日期</th><th>工时</th><th>说明</th></tr></thead><tbody>' + time_rows + '</tbody></table>' + \
            '<p><small>原任务、项目来源版本、修改历史和旧报告继续保留；本报告为生成时快照。</small></p></body></html>'

    @staticmethod
    def _project_task_report_xlsx(row):
        snapshot = row['data']['snapshot']
        summary = [['项目', '内容'], ['报告类型', '项目任务与工时'], ['生成时间（UTC）', row['data'].get('created_at')],
                   ['生成原因', row['data'].get('reason')], ['统计依据', snapshot.get('basis')],
                   ['任务数', snapshot['totals']['task_count']], ['工时记录数', snapshot['totals']['time_entry_count']],
                   ['计划工时', Decimal(snapshot['totals']['planned_hours'])],
                   ['已登记工时', Decimal(snapshot['totals']['actual_hours'])],
                   ['剩余工时', Decimal(snapshot['totals']['remaining_hours'])]]
        tasks = [['项目', '项目来源版本', '任务', '负责人', '状态', '开始日期', '截止日期', '计划工时', '已登记工时', '剩余工时', '任务版本']]
        for task in snapshot['tasks']:
            data = task['data']
            tasks.append([data.get('project_code') or data.get('project_id'), data.get('project_version'), data.get('title'),
                          data.get('owner') or '未指定负责人', data.get('status'), data.get('start_date') or '', data.get('due_date') or '',
                          Decimal(data.get('planned_hours', '0.00')), Decimal(task.get('actual_hours', '0.00')),
                          Decimal(task.get('remaining_hours', '0.00')), task.get('version')])
        entries = [['任务编号', '任务版本', '任务', '项目', '项目来源版本', '工作日期', '工时', '说明', '登记人']]
        for entry in snapshot['time_entries']:
            data = entry['data']
            entries.append([data.get('task_code') or data.get('task_id'), data.get('task_version'), data.get('task_title'),
                            data.get('project_code') or data.get('project_id'), data.get('project_version'), data.get('work_date'),
                            Decimal(data.get('hours', '0.00')), data.get('description'), data.get('created_by')])
        history = [['任务', '历史版本', '修改时间', '修改人', '动作', '修改前摘要']]
        for task in snapshot['tasks']:
            for item in task['data'].get('history', []):
                before = item.get('before', {})
                history.append([task['data'].get('title'), item.get('version'), item.get('at'), item.get('actor'), item.get('action'),
                                '；'.join(str(before.get(key, '')) for key in ('title', 'status', 'planned_hours', 'start_date', 'due_date'))])
        return workbook([('项目任务汇总', summary), ('任务明细', tasks), ('工时明细', entries), ('任务修改历史', history)])

    def change_links(self, item_id, body, actor, *, guard, source_check=None, workflow_check=None, data_check=None):
        """One native work-item update; account BFFs supply source/flow policy."""
        def change(current, db):
            self._kind(current, 'erp_work_item')
            links = deepcopy(current['data'].get('links', {}))
            if not ({'workflow', 'business_source'} & body.model_fields_set):
                raise Conflict('请明确选择要调整的流程或原单关联。')
            if 'workflow' in body.model_fields_set:
                if body.workflow:
                    links['workflow'] = body.workflow.model_dump(mode='json')
                else:
                    links.pop('workflow', None)
            if 'business_source' in body.model_fields_set:
                if len(body.reason.strip()) < 2:
                    raise Conflict('请填写关联、解除或重新核对原单的原因。')
                if body.business_source:
                    if self.business_links is None:
                        raise Conflict('原单关联暂不可用，请稍后重新打开。')
                    links['business_source'] = self.business_links.pin(body.business_source, current['data']['domain'], source_check=source_check)
                else:
                    links.pop('business_source', None)
            reference = links.get('workflow')
            if reference:
                if current['data']['domain'] not in {'shared', reference['domain']}:
                    raise Conflict('请选择工作项所属职能的流程。')
                case = (workflow_check(reference, links.get('business_source')) if workflow_check is not None
                        else self._case(reference))
                if links.get('business_source'):
                    if self.business_links is None:
                        raise Conflict('原单关联暂不可用，请重新打开后核对。')
                    self.business_links.validate_pair(links['business_source'], case)
            data = self._history(current, '关联业务原单调整' if 'business_source' in body.model_fields_set else '关联流程调整', actor)
            data['links'] = links
            data['link_reason'] = body.reason
            data['link_changed_by'], data['link_changed_at'] = actor, now()
            if data_check is not None:
                data_check(data)
            return data
        return self.store.change(item_id, body.version, 'links_changed', body.key,
                                 body.model_dump(mode='json'), change, guard=guard)

    def bind_integrations(self, *, workflows, reminders):
        self.workflows, self.reminders = workflows, reminders

    def _respond(self, row, request, identity):
        check = self.authority.reader(request, identity)
        if row['kind'] == 'erp_project_task':
            result = self._present_project_task(row, self.store.list('erp_project_time_entry'), include_history=True)
        elif row['kind'] == 'erp_project_task_report':
            result = row
        else:
            result = self._present(row)
        check()
        return result

    @staticmethod
    def _kind(row, kind, object_type=None):
        if row['kind'] != kind or (object_type and row['data'].get('object_type') != object_type):
            raise Missing('没有找到这条记录，请刷新列表。')

    def _typed(self, identifier, kind, object_type=None):
        row = self.store.get(identifier)
        self._kind(row, kind, object_type)
        return row

    @staticmethod
    def _history(current, action, actor):
        data = deepcopy(current['data'])
        before = {k: deepcopy(v) for k, v in data.items() if k != 'history'}
        data.setdefault('history', []).append({'version': current['version'], 'at': now(),
                                                'actor': actor, 'action': action, 'before': before})
        return data

    def _check_mode(self, synthetic):
        if synthetic != (self.mode == 'synthetic-only'):
            raise HTTPException(422, '请确认当前工作区使用的是测试资料还是正式资料。')

    @staticmethod
    def _master_data(object_type, body):
        data = body.model_dump(mode='json', exclude={'synthetic', 'key', 'version'})
        profile = data.pop('supplier_profile', None)
        if object_type == 'supplier':
            data['supplier_profile'] = SupplierProfile.model_validate(profile or {}).model_dump(mode='json')
        data.update(object_type=object_type, deleted=False)
        return data

    def _validate_master(self, data, db, identifier=None):
        rows = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='erp_object'")]
        if any(r['id'] != identifier and r['data']['object_type'] == data['object_type']
               and r['data']['code'].casefold() == data['code'].casefold() for r in rows):
            raise Conflict('此编码已经使用，请换一个编码；移除记录的编码也会保留。')
        if data['object_type'] == 'supplier':
            tax_id = (data.get('supplier_profile') or {}).get('tax_id', '').casefold()
            if tax_id and any(r['id'] != identifier and r['data'].get('object_type') == 'supplier'
                              and not r['data'].get('deleted')
                              and (r['data'].get('supplier_profile') or {}).get('tax_id', '').casefold() == tax_id
                              for r in rows):
                raise Conflict('供应商税号已经登记，请核对原供应商或补充正确税号。')
        parent_id = data.get('parent_id')
        if not parent_id:
            return
        parent_type = OBJECT_TYPES[data['object_type']]['parent_type']
        parents = {r['id']: r for r in rows}
        parent = parents.get(parent_id)
        if not parent_type or not parent or parent['data']['object_type'] != parent_type or parent['data'].get('deleted'):
            raise Conflict('关联对象不存在或类型不符，请重新选择。')
        if parent['data']['status'] != 'active' and data['status'] == 'active':
            raise Conflict('关联对象已停用，请选择启用中的对象。')
        seen = {identifier} if identifier else set()
        while parent_id:
            if parent_id in seen:
                raise Conflict('上下级关系不能形成循环，请重新选择。')
            seen.add(parent_id)
            parent_id = parents.get(parent_id, {}).get('data', {}).get('parent_id')

    def _check_dependents(self, identifier, db, *, removing):
        if removing:
            used=db.execute("SELECT 1 FROM records r, json_tree(r.data) j WHERE r.kind GLOB 'erp_business_*' AND j.key='id' AND j.type='text' AND j.atom=? LIMIT 1",(identifier,)).fetchone()
            if used:
                raise Conflict('采购或账务历史仍引用此资料，请改为停用并保留原记录。')
            for raw in db.execute("SELECT * FROM records WHERE kind='erp_business_attribution'"):
                references = self.store.row(raw)['data'].get('references', {})
                if any(ref and ref.get('id') == identifier for ref in references.values()):
                    raise Conflict('报销或采购仍关联此资料，请先调整归属；也可停用资料并保留原关联。')
        for record in db.execute("SELECT * FROM records WHERE kind='erp_object'"):
            child = self.store.row(record)['data']
            if child.get('parent_id') == identifier and not child.get('deleted') and (removing or child.get('status') == 'active'):
                raise Conflict('仍有对象关联此记录，请先调整关联或停用下级对象。')

    def _case(self, reference):
        engine = self.workflows.get(reference['domain'])
        if not engine:
            raise Conflict('该职能的流程暂不可用，请稍后重试。')
        return engine.case(reference['case_id'])

    def _links(self, row):
        saved_source = row['data'].get('links', {}).get('business_source')
        business = self.business_links.present(saved_source) if self.business_links is not None else {
            'available': False, 'saved': bool(saved_source), 'message': '原单关联尚未接入。'}
        reference = row['data'].get('links', {}).get('workflow')
        if not reference:
            return {'available': False, 'message': '关联一条办理流程后，可查看提醒、继续对话并下载本事项资料。', 'business': business}
        try:
            reference = WorkflowRef.model_validate(reference).model_dump(mode='json')
            case = self._case(reference)
        except (Missing, Conflict, ValueError):
            return {'available': False, 'message': '原流程暂不可用，请核对或重新关联。', 'business': business}
        domain, case_id = reference['domain'], reference['case_id']
        case_url = f'/api/workflows/{domain}/cases/{case_id}'
        return {'available': True, 'business': business,
                'business_matches_workflow': bool(business.get('available') and not business.get('needs_recheck') and
                    self.business_links.matches(saved_source, case)) if saved_source and self.business_links else None,
                'workflow': {**reference, 'version': case['version'], 'title': case['data']['title'], 'detail_url': case_url},
                'reminder': {**reference, 'list_url': f'/api/reminders/{domain}'},
                'agent': {**reference, 'conversations_url': f'/api/agents/{domain}/conversations?case_id={case_id}'},
                'report': {**reference, 'kind': 'workflow_case_export', 'export_url': case_url + '/export'}}

    def _present(self, row):
        self._kind(row, 'erp_work_item')
        return {**row, 'links': self._links(row)}

    def _seed(self):
        if self.mode != 'synthetic-only' or self.store.list('erp_work_item'):
            return
        for key, title, domain, priority, due in [
            ('erp-seed-001', '整理本月报销与票据核对批次', 'finance', 'high', '2026-11-05'),
            ('erp-seed-002', '核对办公服务合同续期', 'legal', 'normal', '2026-11-12'),
            ('erp-seed-003', '准备新员工入职材料清单', 'people', 'normal', '2026-11-08')]:
            self.store.create('erp_work_item', {'title': title, 'domain': domain, 'priority': priority,
                'due_date': due, 'source': '虚构演示资料', 'status': 'pending', 'note': '', 'links': {}}, key)
