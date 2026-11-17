"""Authenticated SOP APIs, each business domain owns a separate local store."""
from fastapi import APIRouter, Depends, Request, Header, HTTPException
from fastapi.responses import Response
from urllib.parse import quote, unquote
from pydantic import ValidationError
from core.store import Missing
from core.workflow_catalog import catalog
from core.workflow_models import (DOMAINS, TemplateCreate, TemplateAction, TemplateUpdate,
                                  CaseCreate, CaseAction, MaterialUpdate, StepDeadline, BindingUpdate, AttachmentCommand,
                                  IncidentCreate, IncidentAction, FeedbackCreate, FeedbackAction)
from core.workflows import Workflows
from core.policy_workflow import PolicyWorkflowContext, PolicyLinksUpdate
from core.workflow_recurring import WorkflowSchedules, ScheduleCreate, ScheduleEdit, ScheduleAction, PeriodStart, PeriodSkip


class WorkflowAPI:
    def __init__(self, root, auth, today, *, mode, business=None, admin_business=None, finance_business=None, legal_business=None):
        self.domains = {domain: Workflows(root / domain / 'workflows', domain, mode=mode, today=today,
                        business=business if domain == 'people' else admin_business if domain == 'admin'
                        else finance_business if domain=='finance' else legal_business) for domain in DOMAINS}
        if business and hasattr(business, 'service'):
            self.domains['people'].policy_context = PolicyWorkflowContext(business.service.policies)
        self.schedules = {domain: WorkflowSchedules(engine) for domain, engine in self.domains.items()}
        router = self.router = APIRouter(prefix='/api/workflows', dependencies=[Depends(auth.read)])

        def service(domain: str):
            if domain not in self.domains:
                raise Missing('没有找到该职能，请从工作台重新选择。')
            return self.domains[domain]

        @router.get('/catalog')
        def catalogue():
            return catalog()

        @router.get('/{domain}/schedules')
        def schedules(engine=Depends(service)):
            return self.schedules[engine.domain].list()

        @router.post('/{domain}/schedules')
        def schedule_create(body: ScheduleCreate, engine=Depends(service), identity=Depends(auth.write)):
            return self.schedules[engine.domain].create(body, identity['username'])

        @router.get('/{domain}/schedules/{object_id}')
        def schedule(object_id: str, engine=Depends(service)):
            return self.schedules[engine.domain].get(object_id)

        @router.post('/{domain}/schedules/{object_id}/edit')
        def schedule_edit(object_id: str, body: ScheduleEdit, engine=Depends(service), identity=Depends(auth.write)):
            return self.schedules[engine.domain].edit(object_id, body, identity['username'])

        @router.post('/{domain}/schedules/{object_id}/action')
        def schedule_action(object_id: str, body: ScheduleAction, engine=Depends(service), identity=Depends(auth.write)):
            return self.schedules[engine.domain].act(object_id, body, identity['username'])

        @router.get('/{domain}/schedules/{object_id}/periods')
        def schedule_periods(object_id: str, engine=Depends(service)):
            return self.schedules[engine.domain].periods(object_id)

        @router.get('/{domain}/periods/{object_id}')
        def period(object_id: str, engine=Depends(service)):
            return self.schedules[engine.domain].period(object_id)

        @router.post('/{domain}/periods/{object_id}/start')
        def period_start(object_id: str, body: PeriodStart, engine=Depends(service), identity=Depends(auth.write)):
            return self.schedules[engine.domain].start(object_id, body, identity['username'])

        @router.post('/{domain}/periods/{object_id}/skip')
        def period_skip(object_id: str, body: PeriodSkip, engine=Depends(service), identity=Depends(auth.write)):
            return self.schedules[engine.domain].skip(object_id, body, identity['username'])

        @router.get('/{domain}/templates')
        def templates(engine=Depends(service)):
            return engine.templates()

        @router.get('/{domain}/template-reviews')
        def template_reviews(engine=Depends(service)):
            return engine.template_reviews()

        @router.get('/{domain}/subjects')
        def subjects(engine=Depends(service)):
            return engine.subjects()

        @router.get('/{domain}/eligible-people')
        def eligible_people(engine=Depends(service)):
            if engine.domain != 'admin' or not engine.business:
                raise Missing('请在行政资产领用流程选择领用人。')
            return engine.business.eligible_people()

        @router.get('/{domain}/lifecycle-subjects')
        def lifecycle_subjects(engine=Depends(service)):
            if engine.domain != 'people' or not engine.business or not hasattr(engine.business,'lifecycle_subjects'):
                raise Missing('人力办理对象暂不可读取，请进入人力流程核对。')
            return engine.business.lifecycle_subjects()

        @router.get('/{domain}/linked-templates')
        def linked(domain: str, engine=Depends(service)):
            if domain=='legal':
                from legal_domain.workflow_actions import linked_templates as legal_templates
                return legal_templates()
            if domain=='finance':
                from finance_operations.workflow_actions import linked_templates as finance_templates
                return finance_templates()
            if domain=='admin':
                from core.admin_workflow_actions import linked_templates as admin_templates
                from people_domain.workflow_templates import linked_templates as people_templates
                return people_templates(domain) + admin_templates()
            from people_domain.workflow_templates import linked_templates
            from core.people_lifecycle_workflow import linked_templates as lifecycle_templates
            from core.payroll_workflow import linked_templates as payroll_templates
            return linked_templates(domain) + (lifecycle_templates() + payroll_templates() if domain=='people' else [])

        @router.post('/{domain}/templates')
        def template_create(body: TemplateCreate, engine=Depends(service), identity=Depends(auth.write)):
            return engine.create_template(body, identity['username'])

        @router.get('/{domain}/templates/{object_id}')
        def template(object_id: str, engine=Depends(service)):
            return engine.template(object_id)

        @router.post('/{domain}/templates/{object_id}/edit')
        def template_edit(object_id: str, body: TemplateUpdate, engine=Depends(service), identity=Depends(auth.write)):
            return engine.edit_template(object_id, body.version, body.key, body.definition, identity['username'])

        @router.post('/{domain}/templates/{object_id}/action')
        def template_action(object_id: str, body: TemplateAction, engine=Depends(service), identity=Depends(auth.write)):
            return engine.act_template(object_id, body, identity['username'])

        @router.get('/{domain}/cases')
        def cases(engine=Depends(service)):
            return engine.cases()

        @router.post('/{domain}/cases')
        def case_create(body: CaseCreate, engine=Depends(service), identity=Depends(auth.write)):
            return engine.project(engine.create_case(body, identity['username']))

        @router.get('/{domain}/cases/{object_id}')
        def case(object_id: str, engine=Depends(service)):
            return engine.case(object_id)

        @router.get('/{domain}/cases/{object_id}/closeout')
        def closeout(object_id: str, engine=Depends(service)):
            return engine.closeout_summary(object_id)

        @router.post('/{domain}/cases/{object_id}/materials')
        def materials(object_id: str, body: MaterialUpdate, engine=Depends(service), identity=Depends(auth.write)):
            return engine.project(engine.update_materials(object_id, body, identity['username']))

        @router.post('/{domain}/cases/{object_id}/action')
        def action(object_id: str, body: CaseAction, engine=Depends(service), identity=Depends(auth.write)):
            return engine.project(engine.act_case(object_id, body, identity['username']))

        @router.get('/{domain}/cases/{object_id}/incidents')
        def incidents(object_id: str, engine=Depends(service)):
            return engine.incidents(object_id)

        @router.post('/{domain}/cases/{object_id}/incidents')
        def incident_create(object_id: str, body: IncidentCreate, engine=Depends(service), identity=Depends(auth.write)):
            return engine.create_incident(object_id, body, identity['username'])

        @router.get('/{domain}/cases/{object_id}/incidents/{incident_id}')
        def incident_item(object_id: str, incident_id: str, engine=Depends(service)):
            row = engine.incident(incident_id)
            if row['data'].get('case_id') != object_id:
                raise Missing('该异常不属于本次办理，请从办理记录打开。')
            return row

        @router.post('/{domain}/cases/{object_id}/incidents/{incident_id}/action')
        def incident_action(object_id: str, incident_id: str, body: IncidentAction,
                            engine=Depends(service), identity=Depends(auth.write)):
            row = engine.incident(incident_id)
            if row['data'].get('case_id') != object_id:
                raise Missing('该异常不属于本次办理，请从办理记录打开。')
            return engine.act_incident(incident_id, body, identity['username'])

        @router.post('/{domain}/cases/{object_id}/binding')
        def binding(object_id: str, body: BindingUpdate, engine=Depends(service), identity=Depends(auth.write)):
            return engine.project(engine.rebind(object_id, body, identity['username']))

        @router.post('/{domain}/cases/{object_id}/policies')
        def policies(object_id: str, body: PolicyLinksUpdate, engine=Depends(service), identity=Depends(auth.write)):
            if not engine.policy_context:
                raise Missing('制度关联目前仅适用于人力办理，请从人力流程打开。')
            return engine.project(engine.policy_context.bind(engine, object_id, body, identity['username']))

        @router.post('/{domain}/cases/{object_id}/attachments/{material_key}')
        async def upload(object_id: str, material_key: str, request: Request,
                         x_command_key: str = Header(), x_record_version: int = Header(),
                         x_file_name: str = Header(), x_change_reason: str = Header(),
                         engine=Depends(service), identity=Depends(auth.write)):
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请通过原件上传入口选择文件。')
            try:
                body = AttachmentCommand(key=x_command_key, version=x_record_version,
                    filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'))
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对文件名和上传说明后重试。') from None
            from starlette.concurrency import run_in_threadpool
            raw = await request.body()
            row = await run_in_threadpool(engine.upload_attachment, object_id, material_key, body, raw, identity['username'])
            return await run_in_threadpool(engine.project, row)

        @router.get('/{domain}/cases/{object_id}/attachments/{attachment_id}')
        def download(object_id: str, attachment_id: str, engine=Depends(service)):
            metadata, raw = engine.attachment(object_id, attachment_id)
            return Response(raw, media_type=metadata['mime'], headers={
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(metadata['filename'], safe=''),
                'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store',
                'Content-Security-Policy': "sandbox; default-src 'none'"})

        @router.post('/{domain}/cases/{object_id}/deadline')
        def deadline(object_id: str, body: StepDeadline, engine=Depends(service), identity=Depends(auth.write)):
            return engine.project(engine.deadline(object_id, body, identity['username']))

        @router.get('/{domain}/cases/{object_id}/export')
        def case_export(object_id: str, engine=Depends(service)):
            return engine.export_case(object_id)

        @router.get('/{domain}/cases/{object_id}/confirmed-history')
        def confirmed_history(object_id: str, engine=Depends(service)):
            from core.people_confirmed_history import people_confirmed_history
            return people_confirmed_history(engine, object_id)

        def guarded_lifecycle_read(request, engine, operation):
            principal = auth.read(request)
            sid, actor = request.state.sid, principal['username']
            def check():
                current = auth.read(request)
                if request.state.sid != sid or current['username'] != actor:
                    raise HTTPException(401, '登录状态已改变，请重新登录后再查看或下载。')
            while True:
                check()
                with engine._lock():
                    if auth.lock.acquire(blocking=False):
                        try:
                            check(); result = operation(); check(); return result
                        finally: auth.lock.release()
                with auth.lock: check()

        @router.get('/{domain}/cases/{object_id}/lifecycle-history')
        def lifecycle_history(object_id: str, request: Request, engine=Depends(service)):
            from core.people_lifecycle_history import lifecycle_history as read
            return guarded_lifecycle_read(request, engine, lambda: read(engine, object_id))

        @router.get('/{domain}/cases/{object_id}/lifecycle-history/originals/{original_id}')
        def lifecycle_original(object_id: str, original_id: str, request: Request, engine=Depends(service)):
            from core.people_lifecycle_history import lifecycle_original as read
            def original_response():
                metadata, raw = read(engine, object_id, original_id)
                return Response(raw, media_type=metadata['mime'], headers={
                    'Content-Disposition': "attachment; filename*=UTF-8''" + quote(metadata['filename'], safe=''),
                    'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                    'Content-Security-Policy': "sandbox; default-src 'none'", 'X-Content-SHA256': metadata['sha256']})
            return guarded_lifecycle_read(request, engine, original_response)

        @router.get('/{domain}/cases/{object_id}/lifecycle-history/archive')
        def lifecycle_archive(object_id: str, request: Request, engine=Depends(service)):
            from hashlib import sha256
            from core.people_lifecycle_history import archive_lifecycle_history
            def archive_response():
                raw = archive_lifecycle_history(engine, object_id)
                return Response(raw, media_type='application/zip', headers={
                    'Content-Disposition': 'attachment; filename="people-lifecycle-history-' + object_id + '.zip"',
                    'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'X-Content-SHA256': sha256(raw).hexdigest()})
            return guarded_lifecycle_read(request, engine, archive_response)

        @router.get('/{domain}/cases/{object_id}/confirmed-history/originals/{original_id}')
        def confirmed_original(object_id: str, original_id: str, engine=Depends(service)):
            from core.people_confirmed_history import people_confirmed_original
            metadata, raw = people_confirmed_original(engine, object_id, original_id)
            return Response(raw, media_type=metadata['mime'], headers={
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(metadata['filename'], safe=''),
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': "sandbox; default-src 'none'",
                'X-Content-SHA256': metadata['sha256']})

        @router.get('/{domain}/cases/{object_id}/confirmed-history/archive')
        def confirmed_archive(object_id: str, engine=Depends(service)):
            from hashlib import sha256
            from core.people_confirmed_archive import archive_people_confirmed_history
            raw = archive_people_confirmed_history(engine, object_id)
            return Response(raw, media_type='application/zip', headers={
                'Content-Disposition': 'attachment; filename="people-confirmed-' + object_id + '.zip"',
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                'X-Content-SHA256': sha256(raw).hexdigest()})

        @router.get('/{domain}/cases/{object_id}/confirmed-asset-history')
        def asset_confirmed_history(object_id: str, engine=Depends(service)):
            from core.asset_confirmed_history import asset_confirmed_history
            return asset_confirmed_history(engine, object_id)

        @router.get('/{domain}/cases/{object_id}/confirmed-asset-history/originals/{original_id}')
        def asset_confirmed_original(object_id: str, original_id: str, engine=Depends(service)):
            from core.asset_confirmed_history import asset_confirmed_original
            metadata, raw = asset_confirmed_original(engine, object_id, original_id)
            return Response(raw, media_type=metadata['mime'], headers={
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(metadata['filename'], safe=''),
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': "sandbox; default-src 'none'",
                'X-Content-SHA256': metadata['sha256']})

        @router.get('/{domain}/cases/{object_id}/confirmed-asset-history/archive')
        def asset_confirmed_archive(object_id: str, engine=Depends(service)):
            from hashlib import sha256
            from core.asset_confirmed_archive import archive_asset_confirmed_history
            raw = archive_asset_confirmed_history(engine, object_id)
            return Response(raw, media_type='application/zip', headers={
                'Content-Disposition': 'attachment; filename="asset-confirmed-' + object_id + '.zip"',
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                'X-Content-SHA256': sha256(raw).hexdigest()})

        @router.get('/{domain}/cases/{object_id}/archive')
        def case_archive(object_id: str, request: Request, engine=Depends(service)):
            from hashlib import sha256
            from core.workflow_archive import archive_case
            identity = auth.read(request)
            sid, actor = request.state.sid, identity['username']
            def check():
                current = auth.read(request)
                if request.state.sid != sid or current['username'] != actor:
                    raise HTTPException(401, '登录状态已改变，请重新登录后再下载。')
            while True:
                check()
                with engine._lock():
                    # Never wait on auth while holding a business/domain mutex.
                    if auth.lock.acquire(blocking=False):
                        try:
                            check()
                            raw = archive_case(engine, object_id)
                            check()
                            return Response(raw, media_type='application/zip', headers={
                                'Content-Disposition': 'attachment; filename="' + engine.domain + '-workflow-' + object_id + '.zip"',
                                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                'X-Content-SHA256': sha256(raw).hexdigest()})
                        finally:
                            auth.lock.release()
                with auth.lock:
                    check()

        @router.get('/{domain}/tasks')
        def tasks(engine=Depends(service)):
            return engine.tasks()

        @router.get('/{domain}/metrics')
        def metrics(engine=Depends(service)):
            return engine.metrics()

        @router.get('/{domain}/feedback')
        def feedback(case_id: str | None = None, engine=Depends(service)):
            return engine.feedbacks(case_id)

        @router.post('/{domain}/feedback')
        def feedback_create(body: FeedbackCreate, engine=Depends(service), identity=Depends(auth.write)):
            return engine.create_feedback(body, identity['username'])

        @router.get('/{domain}/feedback/{object_id}')
        def feedback_item(object_id: str, engine=Depends(service)):
            return engine.feedback(object_id)

        @router.post('/{domain}/feedback/{object_id}/action')
        def feedback_action(object_id: str, body: FeedbackAction, engine=Depends(service), identity=Depends(auth.write)):
            return engine.act_feedback(object_id, body, identity['username'])

        @router.get('/{domain}/export')
        def export(engine=Depends(service)):
            return engine.store.export()
