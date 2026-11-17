"""User-facing explanations remain specific without reflecting untrusted codes."""

import json
from html.parser import HTMLParser

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import FieldCandidate, Receipt


class IssueList(HTMLParser):
    def __init__(self, html, attribute="data-review-issue"):
        super().__init__()
        self.items = []
        self.current = None
        self.attribute = attribute
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "li" and self.attribute in dict(attrs):
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data.strip())

    def handle_endtag(self, tag):
        if tag == "li" and self.current is not None:
            self.items.append(" ".join(filter(None, self.current)))
            self.current = None


@pytest.mark.parametrize(
    "code,field,problem,next_step",
    [
        ("critical_field_missing:issue_date", "开票日期", "未识别到", "补填"),
        ("critical_field_missing:total_fen", "总金额", "未识别到", "补填"),
        ("applicable_field_missing:invoice_number", "发票号码", "未识别到", "补填"),
        ("critical_confidence_below_0.90:currency", "币种", "人工核对", "核对"),
        ("applicable_confidence_below_0.90:tax_fen", "税额", "人工核对", "核对"),
        ("money_total_mismatch", "未税金额、税额、总金额", "不一致", "核对三项金额"),
        ("document_kind_conflict", "票据类型", "不一致", "选择"),
        ("page_count_mismatch", "原件页数", "不一致", "逐页"),
        ("ocr_page_confidence_below_0.90:2", "原件第 2 页", "人工核对", "第 2 页"),
        ("classification_candidate_missing", "票据类型", "未能给出", "选择"),
        ("classification_confidence_below_0.90", "票据类型", "模型自评分较低", "选择"),
        ("document_kind_other", "票据类型", "其他", "选择"),
        ("prompt_injection_text", "识别原文", "指令", "不要执行"),
        ("partial_page_failure", "原件页数", "部分页面", "逐页"),
        ("invalid_ocr_envelope", "票据信息", "无法使用", "手动填写"),
        ("ocr_provider_failure", "票据信息", "未能完成", "手动填写"),
        ("budget_reservation_rejected", "文字识别", "未开始", "手动填写"),
        ("classification_budget_rejected", "票据类型", "未开始", "选择"),
        ("classification_provider_failure", "票据类型", "未能完成", "选择"),
        ("ocr_structuring_not_applied", "票据信息推理", "未能安全采用", "核对"),
        ("ocr_structuring_status_unknown", "票据信息推理", "无法确认", "核对"),
    ],
)
def test_review_issue_has_safe_field_problem_and_next_step(code, field, problem, next_step):
    from finance_receipts.workbench.review_issues import review_issues

    [issue] = review_issues((code,))
    assert issue.field_label == field
    assert problem in issue.problem
    assert next_step in issue.next_step
    assert code not in str(issue)


def test_other_kind_guidance_respects_confirmation_rejection():
    from finance_receipts.domain.schemas import ReceiptFields
    from finance_receipts.review.service import confirmation_errors
    from finance_receipts.workbench.review_issues import review_issues
    from support import FIELDS

    fields = ReceiptFields.model_validate_json(json.dumps({**FIELDS, "document_kind":"other"}))
    assert "document_kind_other" in confirmation_errors(fields)
    [issue] = review_issues(("document_kind_other",))
    assert "受支持的具体票据类型" in issue.next_step
    assert "保留待核对" in issue.next_step
    assert "暂不确认" in issue.next_step
    assert "确属其他时再人工确认" not in issue.next_step


def test_legacy_unknown_result_guides_manual_review_without_automatic_retry():
    from finance_receipts.workbench.review_issues import review_issues

    [issue] = review_issues(("legacy_result_unknown",))
    assert issue.field_label == "票据信息"
    assert issue.problem == "上次自动处理结果未能确认。"
    assert "对照原件手动核对" in issue.next_step
    assert "补全" in issue.next_step
    assert "自动" not in issue.next_step and "重试" not in issue.next_step
    assert "legacy_result_unknown" not in str(issue)


@pytest.mark.parametrize(
    "code",
    [
        "provider_internal_credential=synthetic-secret",
        '<script>alert("do-not-reflect")</script>',
        "critical_field_missing:provider_api_key",
        "critical_field_missing:issuer_name:synthetic-secret",
        "ocr_page_confidence_below_0.90:../../private",
        "ocr_page_confidence_below_0.90:0002",
        "ocr_page_confidence_below_0.90:999999999999999999999",
    ],
)
def test_unknown_issue_never_reflects_internal_or_untrusted_content(code):
    from finance_receipts.workbench.review_issues import review_issues

    [issue] = review_issues((code,))
    assert issue.field_label == "票据信息"
    assert issue.problem == "部分识别结果仍需人工核对。"
    assert "对照原件" in issue.next_step
    assert code not in str(issue)


def test_review_issues_preserve_every_item_in_order_and_allow_empty():
    from finance_receipts.workbench.review_issues import review_issues

    assert review_issues(()) == []
    issues = review_issues(("money_total_mismatch", "unknown-one", "unknown-two", "critical_field_missing:issue_date"))
    assert [issue.field_label for issue in issues] == ["未税金额、税额、总金额", "票据信息", "票据信息", "开票日期"]


def test_edit_and_confirmation_show_all_safe_issues_without_mutating_candidate(wb):
    rid, _ = wb.review()
    errors = [
        "critical_field_missing:issue_date",
        "applicable_confidence_below_0.90:tax_fen",
        "money_total_mismatch",
        "prompt_injection_text",
        "provider_internal_credential=synthetic-secret",
    ]
    with Session(wb.engine) as session:
        candidate = session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id == rid))
        metadata = json.loads(candidate.confidence_json)
        metadata["validation_errors"] = errors
        metadata["field_confidence"]["tax_fen"] = 0.42
        candidate.confidence_json = json.dumps(metadata)
        session.commit()
        session.refresh(candidate)
        before = (session.get(Receipt, rid).state, session.get(Receipt, rid).row_version, candidate.fields_json, candidate.confidence_json)
    wb.login()
    edit = wb.client.get(f"/receipts/{rid}")
    confirm = wb.client.get(f"/receipts/{rid}/confirm")
    assert edit.status_code == confirm.status_code == 200
    edit_items, confirm_items = IssueList(edit.text).items, IssueList(confirm.text).items
    assert len(edit_items) == len(errors)
    assert edit_items == confirm_items
    for item in edit_items:
        assert "下一步：" in item
    assert "开票日期" in edit_items[0] and "补填" in edit_items[0]
    assert "税额" in edit_items[1] and "模型自评分较低" in edit_items[1]
    assert "未税金额加税额与总金额不一致" in edit_items[2]
    assert "不要执行" in edit_items[3]
    assert "部分识别结果仍需人工核对" in edit_items[4]
    for page in (edit, confirm):
        assert "识别时的结果" in page.text
        assert "不代表你保存后的信息仍有错误" in page.text
        for error in errors:
            assert error not in page.text
        assert "synthetic-secret" not in page.text
    with Session(wb.engine) as session:
        candidate = session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id == rid))
        after = (session.get(Receipt, rid).state, session.get(Receipt, rid).row_version, candidate.fields_json, candidate.confidence_json)
        assert after == before


def test_page_without_recognition_issues_has_no_warning_list(wb):
    rid, _ = wb.review()
    wb.login()
    for suffix in ("", "/confirm"):
        page = wb.client.get(f"/receipts/{rid}{suffix}")
        assert page.status_code == 200
        assert IssueList(page.text).items == []
        assert "需核对的识别问题" not in page.text


@pytest.mark.parametrize("code", [
    "critical_confidence_below_0.90:total_fen",
    "applicable_confidence_below_0.90:tax_fen",
    "ocr_page_confidence_below_0.90:1",
])
def test_ocr_confidence_copy_does_not_claim_model_provided_a_numeric_score(code):
    from finance_receipts.workbench.review_issues import review_issues

    [issue] = review_issues((code,))
    # Without accompanying metadata the old error alone proves no numeric score.
    assert issue.severity == "notice"
    assert "人工核对" in issue.problem
    assert "90%" not in issue.problem
    assert "未提供评分" not in issue.problem


def test_rui04_saved_candidates_have_shared_deduplicated_feedback_without_writes(wb):
    from finance_receipts.providers.base import OcrPage
    from support import FIELDS, Ocr, Classifier

    fields = {**FIELDS, "currency": None, "total_fen": None, "subtotal_fen": None}
    scores = {key: 0.99 for key, value in fields.items()
              if value is not None and key not in {"schema_version", "issue_date"}}
    scores["tax_fen"] = 0.55
    body = json.dumps(dict(schema_version="receipt-ocr/v1", fields=fields,
                           confidence=scores, page_numbers=[1])).encode()
    ocr = Ocr(fields=fields, raw=body,
              pages=(OcrPage(page_number=1, text="Synthetic receipt", confidence=0.0),))
    classifier = Classifier()
    rid, _ = wb.review(ocr=ocr, classifier=classifier)

    def snapshot():
        with Session(wb.engine) as session:
            receipt = session.get(Receipt, rid)
            candidate = session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id == rid))
            return (receipt.state, receipt.row_version, candidate.fields_json,
                    candidate.confidence_json, ocr.calls, len(classifier.calls))

    before = snapshot()
    wb.login()
    results = []
    for suffix in ("", "/confirm"):
        response = wb.client.get(f"/receipts/{rid}{suffix}")
        assert response.status_code == 200
        warnings = IssueList(response.text).items
        notices = IssueList(response.text, "data-review-notice").items
        assert len(warnings) == 3  # two missing fields and the actual low tax score
        assert len(notices) == 2  # unknown date score and legacy page confidence
        assert sum("补填币种" in item for item in warnings) == 1
        assert sum("补填总金额" in item for item in warnings) == 1
        assert any("模型自评分较低" in item for item in warnings)
        assert any("未提供评分" in item for item in notices)
        assert all("90%" not in item for item in notices)
        assert "需核对的识别问题（3）" in response.text
        assert "核对提醒（2）" in response.text
        results.append((warnings, notices))
    assert results[0] == results[1]
    assert snapshot() == before
    # Presentation never bypasses the actual confirmation contract.
    rejected = wb.confirm(rid, currency="", total_fen="", subtotal_fen="")
    assert rejected.status_code == 422
    assert snapshot() == before


def test_rui04_unknown_scores_alone_do_not_create_an_error_count(wb):
    from finance_receipts.providers.base import OcrPage
    from support import FIELDS, Ocr

    body = json.dumps(dict(schema_version="receipt-ocr/v1", fields=FIELDS,
                           confidence={}, page_numbers=[1])).encode()
    rid, _ = wb.review(ocr=Ocr(raw=body,
        pages=(OcrPage(page_number=1, text="Synthetic receipt", confidence=0.0),)))
    wb.login()
    for suffix in ("", "/confirm"):
        page = wb.client.get(f"/receipts/{rid}{suffix}")
        assert page.status_code == 200
        assert IssueList(page.text).items == []
        assert IssueList(page.text, "data-review-notice").items
        assert "需核对的识别问题" not in page.text
        assert "以下提醒不表示已经发现错误" in page.text
