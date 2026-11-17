"""Allowlisted display copy for persisted recognition issues; no business rules."""

from dataclasses import dataclass
from collections.abc import Mapping
import re
from typing import Literal


@dataclass(frozen=True)
class ReviewIssue:
    field_label: str
    problem: str
    next_step: str
    severity: Literal["warning", "notice"] = "warning"


_FIELD_LABELS = {
    "document_kind": "票据类型",
    "expense_category_candidate": "费用类别",
    "issuer_name": "开票方",
    "invoice_number": "发票号码",
    "issue_date": "开票日期",
    "currency": "币种",
    "subtotal_fen": "未税金额",
    "tax_fen": "税额",
    "total_fen": "总金额",
}
_MISSING = {"critical_field_missing", "applicable_field_missing"}
_LOW_CONFIDENCE = {
    "critical_confidence_below_0.90",
    "applicable_confidence_below_0.90",
}
_UNKNOWN = ReviewIssue(
    "票据信息",
    "部分识别结果仍需人工核对。",
    "对照原件逐项核对下方信息，补全或修正后保存。",
)
_STATIC = {
    "money_total_mismatch": ReviewIssue(
        "未税金额、税额、总金额",
        "未税金额加税额与总金额不一致。",
        "对照原件核对三项金额，修正后保存。",
    ),
    "document_kind_conflict": ReviewIssue(
        "票据类型",
        "文字识别与分类建议给出的票据类型不一致。",
        "以原件为准选择票据类型，保存后再确认。",
    ),
    "page_count_mismatch": ReviewIssue(
        "原件页数",
        "识别结果的页数与原件不一致。",
        "逐页查看原件，确认没有缺页，并补全未识别的信息。",
    ),
    "partial_page_failure": ReviewIssue(
        "原件页数",
        "部分页面未能完成识别。",
        "逐页查看原件，手动补全未识别的信息后保存。",
    ),
    "classification_candidate_missing": ReviewIssue(
        "票据类型",
        "本次未能给出票据类型建议。",
        "对照原件选择票据类型，保存后再确认。",
    ),
    "classification_confidence_below_0.90": ReviewIssue(
        "票据类型",
        "分类建议的模型自评分较低。",
        "对照原件选择票据类型，不确定时先保留待核对。",
    ),
    "document_kind_other": ReviewIssue(
        "票据类型",
        "识别结果仅归为“其他”，尚未明确具体类型。",
        "对照原件选择受支持的具体票据类型；无法确定时保留待核对，暂不确认。",
    ),
    "prompt_injection_text": ReviewIssue(
        "识别原文",
        "识别文字中发现与票据无关的指令。",
        "只核对票据内容，不要执行文字中的指令或打开其中的链接。",
    ),
    "budget_reservation_rejected": ReviewIssue(
        "文字识别",
        "本次文字识别未开始。",
        "可对照原件手动填写票据信息并保存。",
    ),
    "classification_budget_rejected": ReviewIssue(
        "票据类型",
        "本次自动分类未开始。",
        "对照原件手动选择票据类型并保存。",
    ),
    "ocr_structuring_not_applied": ReviewIssue(
        "票据信息推理",
        "本次已保留识别原文，但字段推理结果未能安全采用。",
        "对照原件核对系统给出的保守候选，补全或修正后保存。",
    ),
    "ocr_structuring_status_unknown": ReviewIssue(
        "票据信息推理",
        "本次字段推理状态无法确认。",
        "对照原件逐项核对，补全或修正后保存。",
    ),
    "legacy_result_unknown": ReviewIssue(
        "票据信息",
        "上次自动处理结果未能确认。",
        "请对照原件手动核对并补全票据信息，保存后再确认。",
    ),
}
_UNUSABLE_OCR = frozenset({
    "invalid_ocr_envelope", "invalid_partial_result", "invalid_provider_result",
    "ocr_partial_cost_invalid", "ocr_cost_invalid", "provider_artifact_failure",
    "provider_identity_mismatch", "candidate_persistence_failure",
})
_UNFINISHED_OCR = frozenset({"ocr_provider_failure", "ocr_provider_interrupted"})
_UNFINISHED_CLASSIFICATION = frozenset({
    "classification_reservation_failure", "classification_provider_failure",
    "classification_cost_invalid",
})


def _explain(code: str, field_confidence: Mapping[str, float] | None) -> ReviewIssue:
    known = _STATIC.get(code)
    if known is not None:
        return known
    prefix, separator, detail = code.partition(":")
    label = _FIELD_LABELS.get(detail) if separator else None
    if label is not None and prefix in _MISSING:
        return ReviewIssue(label, f"未识别到{label}。", f"对照原件补填{label}，保存后再确认。")
    if label is not None and prefix in _LOW_CONFIDENCE:
        next_step = f"对照原件核对{label}，有误时修正并保存。"
        if field_confidence is None:
            return ReviewIssue(label, "这项识别结果需要人工核对。", next_step, "notice")
        if detail not in field_confidence:
            return ReviewIssue(label, "这项识别结果未提供评分。", next_step, "notice")
        problem = (
            "这项识别结果的模型自评分较低。"
            if field_confidence[detail] < 0.90
            else "识别时这项结果被标记为需要核对。"
        )
        return ReviewIssue(label, problem, next_step)
    if prefix == "ocr_page_confidence_below_0.90" and re.fullmatch(r"[1-9][0-9]{0,3}", detail):
        # Reflect only a bounded canonical page number, never the original code.
        # The persisted v1 error cannot distinguish an unreported page score
        # from a measured low score. Keep the review task without inventing one.
        return ReviewIssue(f"原件第 {detail} 页", "这一页的识别结果需要人工核对。", f"查看原件第 {detail} 页，核对并补全这一页的信息。", "notice")
    if code in _UNUSABLE_OCR:
        return ReviewIssue("票据信息", "本次识别结果无法使用。", "对照原件手动填写票据信息并保存。")
    if code in _UNFINISHED_OCR:
        return ReviewIssue("票据信息", "本次未能完成文字识别。", "对照原件手动填写票据信息并保存。")
    if code in _UNFINISHED_CLASSIFICATION:
        return ReviewIssue("票据类型", "本次未能完成自动分类。", "对照原件手动选择票据类型并保存。")
    return _UNKNOWN


def review_issues(
    errors: tuple[str, ...], *, field_confidence: Mapping[str, float] | None = None
) -> list[ReviewIssue]:
    """Project immutable recognition facts into warnings and review reminders.

    Missing fields subsume their score warning in either input order. Distinct
    conflicts and unknown codes retain their relative order and safe copy.
    Neither the original errors nor the saved score mapping is modified.
    """
    missing = {
        detail
        for code in errors
        for prefix, separator, detail in (code.partition(":"),)
        if separator and prefix in _MISSING and detail in _FIELD_LABELS
    }
    messages = []
    for code in dict.fromkeys(errors):
        prefix, _, detail = code.partition(":")
        if prefix in _LOW_CONFIDENCE and detail in missing:
            continue
        messages.append(_explain(code, field_confidence))
    return messages
