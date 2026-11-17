"""Read-only bounded workbench projections; core records remain authoritative."""
from collections import Counter
from sqlalchemy import func, literal_column, select, case
from sqlalchemy.orm import Session
from finance_receipts.domain.schemas import ReceiptDraftFields
from finance_receipts.persistence.models import Receipt, ReceiptSource, ReviewVersion, FieldCandidate, LedgerEntry, AuditEvent, ExportPackage
from finance_receipts.review.service import confirmation_missing_fields

KINDS = {"ordinary_invoice":"普通发票", "special_invoice_candidate":"专用发票候选", "transport":"交通", "hotel_dining":"住宿餐饮", "retail_office_platform":"零售办公平台", "bank_payment":"银行付款", "other":"其他"}
CATEGORIES = {"travel":"差旅", "lodging":"住宿", "meals":"餐饮", "office":"办公", "retail":"零售", "banking":"银行", "other":"其他"}
STATES = {"EVIDENCE_STORED":"等待处理", "OCR_PENDING":"等待识别", "OCR_RUNNING":"正在识别", "OCR_RETRY_WAIT":"等待重试", "OCR_FAILED_REVIEW":"需要手动填写", "MANUAL_ONLY":"需要手动填写", "CLASSIFY_PENDING":"正在整理", "REVIEW_REQUIRED":"待核对", "CONFIRMED":"已确认", "ARCHIVED":"已归档", "PACKAGE_ELIGIBLE":"可交付", "DUPLICATE_HELD":"重复文件", "REJECTED_INPUT":"无法接收", "HASHED":"等待处理", "CLOSED_DUPLICATE":"重复文件已关闭", "RECEIVED":"已接收"}
FILTERS = {"all":"全部", "pending":"待处理", "review":"待核对", "confirmed":"已确认", "duplicate":"重复文件", "rejected":"无法接收", "unknown_date":"日期待补充"}
ACTIONS = {"RECEIPT_INGESTED":"已接收票据", "INGEST_REJECTED":"文件未能接收", "OCR_REQUESTED":"已安排识别", "CANDIDATE_PERSISTED":"自动识别已完成，等待核对", "OCR_MANUAL_REQUIRED":"自动识别未完成，需要手动填写", "RUNTIME_MANUAL_REQUIRED":"自动处理已转为手动填写", "PROVIDER_UNCERTAIN":"识别状态不确定，需要处理", "review.manual":"已开始手动填写", "review.edit":"已保存修改", "review.confirm":"已确认票据", "source.close_duplicate":"已关闭重复文件", "ledger.assign":"已选择归档月份", "ledger.reclassify":"已更新归档月份", "job.superseded_manual":"已改为手动填写", "package.completed":"已生成交付包", "package.failed":"交付包生成失败，需要处理", "package.intervention":"交付包需要人工处理", "package.collision":"交付包文件冲突，需要处理"}
ACTIVITY_PAGE_SIZE = 25
ACTIVITY_DETAIL_LIMIT = 50

def yuan(value):
    return "" if value is None else f"{value // 100}.{value % 100:02d}"

def safe_name(value):
    # Legacy metadata is untrusted; paths and control bytes never reach ordinary UI.
    if not isinstance(value, str) or any(c in value for c in "/\\:") or any(ord(c) < 32 for c in value):
        return "票据文件"
    return value[:260]

def pagination(page, page_size):
    if type(page) is not int or type(page_size) is not int or not 1 <= page <= 100000 or not 1 <= page_size <= 100:
        raise ValueError("invalid pagination")

def draft(raw):
    try:
        return ReceiptDraftFields.model_validate_json(raw, strict=True) if isinstance(raw, str) else ReceiptDraftFields.model_validate(raw, strict=True)
    except (ValueError, TypeError):
        return ReceiptDraftFields()

def activity_detail(row):
    if row.action == "PROVIDER_PREPARED":
        return "识别服务调用已准备"
    if row.action == "PROVIDER_DISPATCHED":
        return {"OCR":"已提交文字识别", "CLASSIFY":"已提交票据分类"}.get(row.result, "已提交识别处理")
    if row.action == "PROVIDER_RESULT":
        return {"OCR":"文字识别结果已收到", "CLASSIFY":"票据分类结果已收到"}.get(row.result, "识别结果已收到")
    if row.action == "RUNTIME_JOB_FINISHED":
        return {"PAUSED":"自动处理已暂停", "COMPLETED":"自动处理已完成"}.get(row.result, "自动处理状态已更新")
    return ACTIONS.get(row.action, "其他处理记录")

def activity_summary(group, last_known_action):
    if group.has_confirm and group.has_reclassify:
        return "已确认票据并更新归档月份"
    if group.has_confirm and group.has_assign:
        return "已确认票据并选择归档月份"
    if group.has_manual:
        return "自动识别未完成，需要手动填写"
    if group.has_uncertain:
        return "识别状态不确定，需要检查"
    if group.has_candidate:
        return "自动识别已完成，等待核对"
    if group.has_ingested and group.has_ocr_requested:
        return "已接收票据，正在识别"
    return ACTIONS.get(last_known_action, "其他处理记录")

class WorkbenchService:
    def __init__(self, engine, data_root):
        self.engine, self.data_root = engine, data_root

    def list_receipts(self, status="all", page=1, page_size=25):
        pagination(page, page_size)
        if status not in FILTERS:
            raise ValueError("invalid filter")
        latest_review = select(ReviewVersion.id).where(ReviewVersion.receipt_id == Receipt.id).order_by(ReviewVersion.revision.desc()).limit(1).correlate(Receipt).scalar_subquery()
        latest_candidate = select(FieldCandidate.id).where(FieldCandidate.receipt_id == Receipt.id).order_by(literal_column("field_candidates.rowid").desc()).limit(1).correlate(Receipt).scalar_subquery()
        state = case((ReceiptSource.state.in_(["DUPLICATE_HELD","REJECTED_INPUT","CLOSED_DUPLICATE"]), ReceiptSource.state), else_=func.coalesce(Receipt.state, ReceiptSource.state))
        fields = func.coalesce(ReviewVersion.fields_json, FieldCandidate.fields_json)
        query = select(ReceiptSource, Receipt, ReviewVersion, FieldCandidate, LedgerEntry, state.label("display_state")).outerjoin(Receipt, Receipt.id == ReceiptSource.receipt_id).outerjoin(ReviewVersion, ReviewVersion.id == latest_review).outerjoin(FieldCandidate, FieldCandidate.id == latest_candidate).outerjoin(LedgerEntry, LedgerEntry.receipt_id == Receipt.id)
        condition = {"all": True, "pending":state.in_(["EVIDENCE_STORED","OCR_PENDING","OCR_RUNNING","OCR_RETRY_WAIT","OCR_FAILED_REVIEW","MANUAL_ONLY","CLASSIFY_PENDING"]), "review":state == "REVIEW_REQUIRED", "confirmed":state == "CONFIRMED", "duplicate":state == "DUPLICATE_HELD", "rejected":state == "REJECTED_INPUT", "unknown_date":(Receipt.id.is_not(None) & (ReceiptSource.state != "CLOSED_DUPLICATE") & func.json_extract(fields, "$.issue_date").is_(None))}[status]
        with Session(self.engine) as session:
            # One aggregate over the same join, then bounded result materialization.
            grouped = query.with_only_columns(state.label("state")).subquery()
            counts = dict(session.execute(select(grouped.c.state, func.count()).group_by(grouped.c.state)).all())
            visible_counts=Counter()
            for code,count in counts.items():
                visible_counts[STATES.get(code,"待处理")]+=count
            filtered = query.where(condition)
            total = session.scalar(select(func.count()).select_from(filtered.subquery()))
            rows = session.execute(filtered.order_by(ReceiptSource.discovered_at.desc(), ReceiptSource.id.desc()).offset((page-1)*page_size).limit(page_size)).all()
            items = []
            for source, receipt, review, candidate, ledger, shown_state in rows:
                fields = draft(review.fields_json if review else candidate.fields_json if candidate else None)
                items.append(dict(source_id=source.id, receipt_id=receipt.id if receipt else None, name=safe_name(source.source_name), state=shown_state, state_label=STATES.get(shown_state,"待处理"), date=fields.issue_date, issuer=fields.issuer_name, total_fen=fields.total_fen, currency=fields.currency, period=ledger.period if ledger else None, missing=len(confirmation_missing_fields(fields)), can_close_duplicate=shown_state=="DUPLICATE_HELD" and receipt is not None and source.duplicate_of_receipt_id==receipt.id))
            return dict(items=items, total=total, counts=dict(visible_counts), page=page, page_size=page_size, status=status, has_next=page*page_size < total)

    def activity(self, page=1):
        pagination(page,ACTIVITY_PAGE_SIZE)
        with Session(self.engine) as session:
            grouped = select(AuditEvent.correlation_id.label("correlation_id"),func.max(AuditEvent.occurred_at).label("latest_at"),func.max(AuditEvent.id).label("sort_id"),func.count().label("detail_count"),func.max(case((AuditEvent.action=="review.confirm",1),else_=0)).label("has_confirm"),func.max(case((AuditEvent.action=="ledger.reclassify",1),else_=0)).label("has_reclassify"),func.max(case((AuditEvent.action=="ledger.assign",1),else_=0)).label("has_assign"),func.max(case((AuditEvent.action.in_(("OCR_MANUAL_REQUIRED","RUNTIME_MANUAL_REQUIRED")),1),else_=0)).label("has_manual"),func.max(case(((AuditEvent.action=="PROVIDER_UNCERTAIN") | ((AuditEvent.action=="RUNTIME_JOB_FINISHED") & (AuditEvent.result=="PAUSED")),1),else_=0)).label("has_uncertain"),func.max(case((AuditEvent.action=="CANDIDATE_PERSISTED",1),else_=0)).label("has_candidate"),func.max(case((AuditEvent.action=="RECEIPT_INGESTED",1),else_=0)).label("has_ingested"),func.max(case((AuditEvent.action=="OCR_REQUESTED",1),else_=0)).label("has_ocr_requested")).group_by(AuditEvent.correlation_id).subquery()
            groups = session.execute(select(grouped).order_by(grouped.c.latest_at.desc(), grouped.c.sort_id.desc()).offset((page-1)*ACTIVITY_PAGE_SIZE).limit(ACTIVITY_PAGE_SIZE+1)).all()
            visible = groups[:ACTIVITY_PAGE_SIZE]
            correlations = [row.correlation_id for row in visible]
            if not correlations:
                return dict(items=[],page=page,has_next=False)
            known_ranked = select(AuditEvent.correlation_id.label("correlation_id"),AuditEvent.action.label("action"),func.row_number().over(partition_by=AuditEvent.correlation_id,order_by=(AuditEvent.occurred_at.desc(),AuditEvent.id.desc())).label("known_rank")).where(AuditEvent.correlation_id.in_(correlations),AuditEvent.action.in_(tuple(ACTIONS))).subquery()
            last_known_actions = {row.correlation_id:row.action for row in session.execute(select(known_ranked.c.correlation_id,known_ranked.c.action).where(known_ranked.c.known_rank==1))}
            receipt_ranked = select(AuditEvent.correlation_id.label("correlation_id"),AuditEvent.object_id.label("receipt_id"),func.row_number().over(partition_by=AuditEvent.correlation_id,order_by=(AuditEvent.occurred_at.desc(),AuditEvent.id.desc())).label("receipt_rank")).join(Receipt,Receipt.id==AuditEvent.object_id).where(AuditEvent.correlation_id.in_(correlations),AuditEvent.object_type=="receipt").subquery()
            receipt_by_correlation = {row.correlation_id:row.receipt_id for row in session.execute(select(receipt_ranked.c.correlation_id,receipt_ranked.c.receipt_id).where(receipt_ranked.c.receipt_rank==1))}
            unlinked_correlations = [correlation for correlation in correlations if correlation not in receipt_by_correlation]
            if unlinked_correlations:
                # Direct receipt events take priority. Resolve at most one safe
                # closed-source relation per visible group, outside detail limits.
                source_ranked = select(
                    AuditEvent.correlation_id.label("correlation_id"),
                    Receipt.id.label("receipt_id"),
                    func.row_number().over(partition_by=AuditEvent.correlation_id, order_by=(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())).label("source_rank"),
                ).select_from(AuditEvent).join(
                    ReceiptSource, ReceiptSource.id == AuditEvent.object_id,
                ).join(Receipt, Receipt.id == ReceiptSource.receipt_id).where(
                    AuditEvent.correlation_id.in_(unlinked_correlations),
                    AuditEvent.action == "source.close_duplicate",
                    AuditEvent.object_type == "receipt_source",
                    AuditEvent.result == "CLOSED_DUPLICATE",
                    ReceiptSource.state == "CLOSED_DUPLICATE",
                    ReceiptSource.receipt_id == ReceiptSource.duplicate_of_receipt_id,
                ).subquery()
                receipt_by_correlation.update({
                    row.correlation_id: row.receipt_id
                    for row in session.execute(select(source_ranked.c.correlation_id, source_ranked.c.receipt_id).where(source_ranked.c.source_rank == 1))
                })
            ranked = select(AuditEvent.id.label("event_id"),func.row_number().over(partition_by=AuditEvent.correlation_id,order_by=(AuditEvent.occurred_at.desc(),AuditEvent.id.desc())).label("detail_rank")).where(AuditEvent.correlation_id.in_(correlations)).subquery()
            events = session.scalars(select(AuditEvent).join(ranked,ranked.c.event_id==AuditEvent.id).where(ranked.c.detail_rank<=ACTIVITY_DETAIL_LIMIT).order_by(AuditEvent.occurred_at,AuditEvent.id)).all()
            by_correlation = {correlation:[] for correlation in correlations}
            for event in events:
                by_correlation[event.correlation_id].append(event)
            items=[]
            for group in visible:
                detail_rows=by_correlation[group.correlation_id]
                details=[dict(time=row.occurred_at,label=activity_detail(row)) for row in detail_rows]
                items.append(dict(time=group.latest_at,label=activity_summary(group,last_known_actions.get(group.correlation_id)),receipt_id=receipt_by_correlation.get(group.correlation_id),detail_count=group.detail_count,details=details,details_truncated=group.detail_count>len(details)))
            return dict(items=items,page=page,has_next=len(groups)>ACTIVITY_PAGE_SIZE)

    def unresolved(self):
        # No guessed month: unresolved-date and confirmed-unassigned queues are explicit.
        with Session(self.engine) as session:
            rows = session.execute(select(Receipt, LedgerEntry).outerjoin(LedgerEntry, LedgerEntry.receipt_id==Receipt.id).where(LedgerEntry.id.is_(None)).order_by(Receipt.id)).all()
            result = []
            for receipt, _ in rows:
                review = session.scalar(select(ReviewVersion).where(ReviewVersion.receipt_id==receipt.id).order_by(ReviewVersion.revision.desc()).limit(1))
                candidate = session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id==receipt.id).order_by(literal_column("field_candidates.rowid").desc()).limit(1))
                fields = draft(review.fields_json if review else candidate.fields_json if candidate else None)
                if fields.issue_date is None or receipt.state=="CONFIRMED":
                    result.append(dict(receipt_id=receipt.id, label="已确认，尚未选择月份" if receipt.state=="CONFIRMED" else "日期待补充"))
            return result

    def packages(self, period):
        with Session(self.engine) as session:
            return [dict(id=row.id, period=row.period) for row in session.scalars(select(ExportPackage).where(ExportPackage.period==period, ExportPackage.status=="COMPLETED").order_by(ExportPackage.created_at.desc()).limit(25))]

    def confirmed_identities(self, items):
        result={}
        with Session(self.engine) as session:
            for item in items:
                review=session.scalar(select(ReviewVersion).where(ReviewVersion.receipt_id==item.receipt_id,ReviewVersion.revision==item.confirmed_revision))
                source=session.scalar(select(ReceiptSource).where(ReceiptSource.receipt_id==item.receipt_id).order_by(ReceiptSource.discovered_at).limit(1))
                fields=draft(review.fields_json if review else None)
                result[item.receipt_id]=dict(issuer=fields.issuer_name or "票据",date=fields.issue_date,number=fields.invoice_number,name=safe_name(source.source_name) if source else "票据原件")
        return result
