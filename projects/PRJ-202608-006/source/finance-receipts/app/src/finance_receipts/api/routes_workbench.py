"""Task-oriented authenticated workbench routes."""
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select, literal_column
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from finance_receipts.api.routes_auth import require_authenticated_session, require_csrf, current_browser_session
from finance_receipts.persistence.models import Receipt, ReceiptSource, FieldCandidate, ReviewVersion, OcrAttempt, LedgerEntry
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.review.service import start_manual_review, ReviewNotFound, ReviewDataError, VersionConflict
from finance_receipts.review.validation import ReviewMetadata
from finance_receipts.workbench.service import WorkbenchService, KINDS, CATEGORIES, STATES, FILTERS, safe_name, draft, yuan
from finance_receipts.workbench.evidence import EvidenceReader, saved_ocr_text
from finance_receipts.workbench.review_issues import review_issues
from finance_receipts.workbench.uploads import bounded_form, persist_upload
from finance_receipts.providers.amount_evidence import amount_conflicts, LABELS, MONEY_FIELDS
from finance_receipts.review.adjustments import list_receipt_adjustments

router=APIRouter()
BLOCKERS={"UNCONFIRMED":"尚未确认，请核对票据。","MISSING_EVIDENCE":"原件不可用，请检查原始票据。","HASH_MISMATCH":"原件校验未通过，请检查原始票据。","NO_CURRENT_LEDGER_REVISION":"尚未归入本月，请重新核对并选择月份。"}

@router.get("/packages/{package_id}/download")
def download(request:Request,package_id:str):
    from finance_receipts.workbench.downloads import delivery_zip
    require_authenticated_session(request)
    try:
        body,name=delivery_zip(request.app.state.package_service,package_id)
    except LookupError as exc:
        raise HTTPException(404,"没有找到交付包，请返回月度交付。") from exc
    except (ValueError,RuntimeError,OSError,KeyError,TypeError) as exc:
        raise HTTPException(409,"交付包暂时不可下载，请核对票据后重新生成。") from exc
    return Response(body,media_type="application/zip",headers={"Content-Disposition":f'attachment; filename="{name}"',"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})

def service(request):
    return WorkbenchService(request.app.state.engine,request.app.state.data_root)

def render(request,name,**context):
    context.update(kinds=KINDS,categories=CATEGORIES,states=STATES,filters=FILTERS,yuan=yuan)
    context.update(cloud_receipts_enabled=getattr(request.app.state,'cloud_receipts_enabled',False) is True,
                   processing_profile=getattr(request.app.state,'processing_profile','offline-registered-replay'))
    return request.app.state.templates.TemplateResponse(request=request,name=name,context=context)

@router.get("/",response_class=HTMLResponse)
def inbox(request:Request,status:str="all",page:int=1,page_size:int=25):
    user=current_browser_session(request)
    if user is None or not user.authenticated:
        return RedirectResponse("/login",303)
    try:
        listing=service(request).list_receipts(status,page,page_size)
    except ValueError as exc:
        raise HTTPException(422,"筛选条件无效，请返回收件箱重新选择。") from exc
    return render(request,"inbox.html",listing=listing,csrf_token=user.csrf_token,nav="inbox")

@router.get("/receipts")
def receipts(request:Request):
    require_authenticated_session(request)
    return RedirectResponse("/",303)

@router.get("/search",response_class=HTMLResponse)
def search(request:Request):
    from finance_receipts.workbench.search import parse_search_parameters, search_view
    require_authenticated_session(request)
    try:
        parameters=parse_search_parameters(request.query_params)
    except ValueError as exc:
        raise HTTPException(422,"请检查搜索条件后重试。使用完整开票方名称、开票日期或归档月份。") from exc
    results=search_view(request.app.state.engine,request.app.state.data_root,parameters)
    return render(request,"search.html",search=results,nav="search")

@router.get("/activity",response_class=HTMLResponse)
def activity(request:Request,page:int=1):
    require_authenticated_session(request)
    try:
        data=service(request).activity(page)
    except ValueError as exc:
        raise HTTPException(422,"页码无效，请返回操作记录重新选择。") from exc
    return render(request,"activity.html",activity=data,nav="activity")

@router.post("/receipts/upload")
async def upload(request:Request):
    user=require_authenticated_session(request)
    form=await bounded_form(request)
    try:
        require_csrf(request,user,form.get("csrf_token") if isinstance(form.get("csrf_token"),str) else "")
        if getattr(request.app.state,'cloud_receipts_enabled',False) is True and form.getlist('cloud_consent') != ['yes']:
            raise HTTPException(422,"请先勾选同意将这张票据发送到云端识别。")
        result=await persist_upload(request,form)
        if (getattr(request.app.state,'cloud_receipts_enabled',False) is True
                and result.receipt is not None and result.source.state!='DUPLICATE_HELD'):
            from finance_receipts.runtime.receipt_registry import authorize_receipt_cloud
            with Session(request.app.state.engine) as session:
                begin_immediate(session)
                authorize_receipt_cloud(session,result.receipt.id,actor_type='human',actor_id=user.actor)
                session.commit()
    except (OSError,RuntimeError,ValueError) as exc:
        raise HTTPException(409,"文件未能接收，请检查文件后重新上传。") from exc
    finally:
        await form.close()
    if result.source.state=="DUPLICATE_HELD":
        return RedirectResponse("/?status=duplicate",303)
    if result.receipt is None:
        return RedirectResponse("/?status=rejected",303)
    return RedirectResponse(f"/receipts/{result.receipt.id}",303)

@router.post("/receipts/{receipt_id}/recognize")
async def recognize(request:Request,receipt_id:str):
    from finance_receipts.review.recognition import request_cloud_recognition
    user=require_authenticated_session(request)
    if getattr(request.app.state,'cloud_receipts_enabled',False) is not True:
        raise HTTPException(409,"尚未开启普通票据云端识别，请联系管理员配置服务。")
    form=await bounded_form(request)
    try:
        entries=list(form.multi_items())
        allowed={'csrf_token','row_version','cloud_consent'}
        if len(entries)!=3 or {key for key,_ in entries}!=allowed or any(not isinstance(value,str) for _,value in entries):
            raise HTTPException(422,"页面信息无效，请刷新后重试。")
        require_csrf(request,user,form['csrf_token'])
        if form['cloud_consent']!='yes':
            raise HTTPException(422,"请先勾选同意将这张票据发送到云端识别。")
        version=int(form['row_version'])
        if version<1 or str(version)!=form['row_version']:
            raise ValueError('invalid version')
        with Session(request.app.state.engine) as session:
            begin_immediate(session)
            request_cloud_recognition(session,receipt_id,version,user.actor)
            session.commit()
    except ReviewNotFound as exc:
        raise HTTPException(404,"没有找到这张票据，请返回收件箱。") from exc
    except (ReviewDataError,VersionConflict) as exc:
        raise HTTPException(409,"这张票据已经处理或更新，未重复发起识别，请刷新核对。") from exc
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,"页面信息无效，请刷新后重试。") from exc
    finally:
        await form.close()
    return RedirectResponse(f"/receipts/{receipt_id}",303)

@router.post("/receipts/{receipt_id}/manual")
async def manual(request:Request,receipt_id:str):
    user=require_authenticated_session(request)
    form=await request.form()
    require_csrf(request,user,form.get("csrf_token") if isinstance(form.get("csrf_token"),str) else "")
    try:
        value=form.get("row_version")
        version=int(value)
        if version<1 or str(version)!=value:
            raise ValueError()
        with Session(request.app.state.engine) as session:
            begin_immediate(session)
            start_manual_review(session,receipt_id,version,user.actor)
            session.commit()
    except ReviewNotFound as exc:
        raise HTTPException(404,"没有找到这张票据，请返回收件箱。") from exc
    except (ReviewDataError, VersionConflict) as exc:
        raise HTTPException(409,"这张票据正在处理或已更新，请稍后刷新。") from exc
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,"页面信息无效，请刷新后重试。") from exc
    return RedirectResponse(f"/receipts/{receipt_id}",303)

@router.post("/sources/{source_id}/close-duplicate")
async def close_duplicate(request: Request, source_id: str):
    user = require_authenticated_session(request)
    form = await bounded_form(request)
    try:
        entries = list(form.multi_items())
        if len(entries) > 1 or any(
            key != "csrf_token" or not isinstance(value, str)
            for key, value in entries
        ):
            raise HTTPException(422, "页面信息无效，请返回收件箱刷新后重试。")
        require_csrf(request, user, form.get("csrf_token", ""))
        from finance_receipts.ingest.service import (
            DuplicateSourceConflict,
            DuplicateSourceNotFound,
            IngestService,
        )
        root = request.app.state.data_root

        def close_source():
            return IngestService(
                inbox=root / "inbox", data_root=root, engine=request.app.state.engine
            ).close_duplicate(source_id, actor=user.actor)

        try:
            await run_in_threadpool(close_source)
        except DuplicateSourceNotFound as exc:
            raise HTTPException(404, "没有找到这条来源记录，请返回收件箱。") from exc
        except DuplicateSourceConflict as exc:
            raise HTTPException(409, "这条记录不是待处理的重复文件，请刷新后核对。") from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "页面信息无效，请返回收件箱刷新后重试。") from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(409, "重复文件暂时无法关闭，请稍后刷新重试。") from exc
    finally:
        await form.close()
    return RedirectResponse("/?status=duplicate", 303)

@router.get("/receipts/{receipt_id}/pages/{page_number}")
def page_image(request:Request,receipt_id:str,page_number:int):
    require_authenticated_session(request)
    if page_number<1:
        raise HTTPException(422,"请选择有效页码。")
    try:
        body,_=EvidenceReader(request.app.state.engine,request.app.state.data_root).page(receipt_id,page_number)
    except LookupError as exc:
        raise HTTPException(404,"没有找到这一页，请返回票据重新选择。") from exc
    except (ValueError,RuntimeError,OSError) as exc:
        raise HTTPException(409,"原件暂时无法预览，请检查原始票据后重试。") from exc
    return Response(body,media_type="image/png",headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})

def review_context(request,receipt_id,document,user):
    from finance_receipts.archive.ledger import association_snapshot
    with Session(request.app.state.engine) as session:
        receipt=session.get(Receipt,receipt_id)
        if receipt is None:
            raise HTTPException(404,"没有找到这张票据，请返回收件箱。")
        source=session.scalar(select(ReceiptSource).where(ReceiptSource.receipt_id==receipt_id).order_by(ReceiptSource.discovered_at,ReceiptSource.id).limit(1))
        candidate=session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id==receipt_id).order_by(literal_column("field_candidates.rowid").desc()).limit(1))
        attempt=session.get(OcrAttempt,candidate.source_attempt_id) if candidate and candidate.source_attempt_id else None
        if attempt and attempt.receipt_id!=receipt_id:
            attempt=None
        text=saved_ocr_text(request.app.state.data_root,attempt)
        metadata=None
        try:
            if candidate:
                metadata=ReviewMetadata.model_validate_json(candidate.confidence_json,strict=True)
        except ValueError:
            pass
        history=session.scalars(select(ReviewVersion).where(ReviewVersion.receipt_id==receipt_id).order_by(ReviewVersion.revision.desc()).limit(25)).all()
        association=session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id==receipt_id))
        adjustment_records=list_receipt_adjustments(session, receipt_id)
        fields=document.fields.model_dump(mode="json") if document else draft(None).model_dump(mode="json")
        from finance_receipts.review.recognition import recognition_available
        has_attempt=session.scalar(select(OcrAttempt.id).where(OcrAttempt.receipt_id==receipt_id).limit(1)) is not None
        can_recognize=recognition_available(session,receipt)
        messages = review_issues(
            metadata.validation_errors, field_confidence=metadata.field_confidence
        ) if metadata else []
        context=dict(receipt_id=receipt_id,row_version=receipt.row_version,state=receipt.state,state_label=STATES.get(receipt.state,"待处理"),source_name=safe_name(source.source_name) if source else "票据原件",fields=fields,csrf_token=user.csrf_token,archive_period=association.period if association else None,association_snapshot=association_snapshot(association),ocr_text=text,confidence=metadata.field_confidence if metadata else {},classification=KINDS.get(metadata.classification.document_kind.value,"待核对") if metadata and metadata.classification else "待核对",issues=[item for item in messages if item.severity == "warning"],review_notices=[item for item in messages if item.severity == "notice"],history=[dict(revision=row.revision,decision=STATES.get(row.decision,"已保存"),time=row.reviewed_at,fields=draft(row.fields_json).model_dump(mode="json")) for row in history],adjustments=[record.manifest_dict() for record in adjustment_records],nav="inbox",manual_allowed=receipt.state in {"EVIDENCE_STORED","OCR_PENDING","OCR_FAILED_REVIEW","MANUAL_ONLY"})
    context.update(has_attempt=has_attempt,recognition_available=can_recognize)
    # Re-evaluate the currently displayed fields, including legacy candidates.
    # Do not rewrite stored records or present model self-scores as accuracy.
    context.update(amount_review=amount_review(fields, text), confidence={})
    if document is not None:
        # The displayed fields and optimistic version must be the same snapshot.
        context.update(row_version=document.row_version,state=document.state.value,state_label=STATES.get(document.state.value,"待处理"))
    try:
        requested=int(request.query_params.get("page","1"))
        _,count=EvidenceReader(request.app.state.engine,request.app.state.data_root).page(receipt_id,requested)
        context.update(page_number=requested,page_count=count,preview_available=True)
    except (ValueError,LookupError,RuntimeError,OSError):
        context.update(page_number=1,page_count=0,preview_available=False)
    return context


def amount_review(fields, text):
    evidence, conflicts = amount_conflicts(fields, text)
    return dict(conflict=bool(conflicts), ambiguous=evidence.ambiguous,
                complete=all(key in evidence.values for key in MONEY_FIELDS),
                values=evidence.values,
                items=[dict(label=LABELS[key], amount=evidence.values[key]) for key in MONEY_FIELDS if key in evidence.values])


def current_amount_review(session, root, receipt_id, fields):
    candidate = session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id == receipt_id)
                               .order_by(literal_column('field_candidates.rowid').desc()).limit(1))
    attempt = session.get(OcrAttempt, candidate.source_attempt_id) if candidate and candidate.source_attempt_id else None
    if attempt is not None and attempt.receipt_id != receipt_id:
        attempt = None
    return amount_review(fields, saved_ocr_text(root, attempt))

@router.get("/monthly",response_class=HTMLResponse)
def monthly(request:Request,period:str=""):
    user=require_authenticated_session(request)
    if not period:
        return render(request,"monthly.html",period="",preview=None,nav="monthly",csrf_token=user.csrf_token)
    try:
        preview=request.app.state.package_service.preview(period)
    except ValueError as exc:
        raise HTTPException(422,"请选择有效月份后查看交付。") from exc
    workbench=service(request)
    return render(request,"monthly.html",identities=workbench.confirmed_identities(preview.items),period=period,preview=preview,total_fen=sum(item.total_fen for item in preview.items),blockers=[dict(receipt_id=item.receipt_id,label=BLOCKERS.get(item.code,"请核对票据。")) for item in preview.blockers],unresolved=workbench.unresolved(),packages=[package for package in workbench.packages(period) if request.app.state.package_service.is_consumable(package["id"])],nav="monthly",csrf_token=user.csrf_token)
