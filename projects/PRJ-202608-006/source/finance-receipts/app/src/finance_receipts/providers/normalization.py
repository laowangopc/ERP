"""Conservative local normalization of already-parsed OCR text."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import re

from finance_receipts.providers.base import OcrPage
from finance_receipts.domain.schemas import ReceiptDraftFields


_LABELS = {
    "issuer": ("issuer_name", "text"), "开票方": ("issuer_name", "text"),
    "销售方名称": ("issuer_name", "text"),
    "invoice number": ("invoice_number", "text"), "发票号码": ("invoice_number", "text"),
    "issue date": ("issue_date", "date"), "开票日期": ("issue_date", "date"),
    "currency": ("currency", "currency"), "币种": ("currency", "currency"),
    "document type": ("document_kind", "kind"), "票据类型": ("document_kind", "kind"),
    "价税合计（小写）": ("total_fen", "vat_yuan"),
    "价税合计(小写)": ("total_fen", "vat_yuan"),
    "价税合计": ("total_fen", "vat_yuan"),
    "未税金额": ("subtotal_fen", "vat_yuan"),
    "税额": ("tax_fen", "vat_yuan"),
}
for _field, _english, _chinese in (("total_fen", "total", "总金额"), ("subtotal_fen", "subtotal", "未税金额"), ("tax_fen", "tax", "税额")):
    for _unit, _cn_unit in (("fen", "分"), ("yuan", "元")):
        _LABELS[f"{_english} ({_unit})"] = (_field, _unit)
        _LABELS[f"{_chinese}（{_cn_unit}）"] = (_field, _unit)
_KINDS = {"普通发票": "ordinary_invoice", "专用发票候选": "special_invoice_candidate", "交通": "transport", "住宿餐饮": "hotel_dining", "零售办公平台": "retail_office_platform", "银行付款": "bank_payment", "其他": "other"}
_KINDS.update({value: value for value in _KINDS.values()})

# Payment is a candidate, not an invoice total by definition. Require explicit
# CNY and reject partial/reversed transactions before joining total consistency.
_PAYMENT_LABELS = {"支付金额": "yuan", "支付金额（元）": "yuan", "支付金额（分）": "fen"}
_PAYMENT_AMBIGUITY = re.compile(
    r"部分|分期|分笔|预付|定金|订金|尾款|未付|待付|待支付|欠款|剩余应付|退款|退回|退票|退货|退费|"
    r"冲正|撤销|押金|预授权|本次支付|本次付款|首付|"
    r"\b(?:partial|installments?|refund(?:ed|ing|s)?|deposit|unpaid|remaining|reversal|reversed|cancelled|canceled)\b",
    re.IGNORECASE,
)
_INLINE_LABELS = ("价税合计（小写）", "价税合计(小写)", "开票日期", "币种")
_MULTI_FIELD_TEXT = re.compile(r"[:：\t]|\s{2,}|购买方名称|销售方名称|纳税人识别号|统一社会信用代码|开票日期|发票号码|价税合计")
_FIELD_MARKERS = re.compile(
    "(?P<colon>" + "|".join(re.escape(label) for label in
        sorted(set(_LABELS) | set(_PAYMENT_LABELS) | {"购买方名称"}, key=len, reverse=True)) + r")(?=\s*[:：])"
    + "|(?P<inline>" + "|".join(re.escape(label) for label in _INLINE_LABELS) + ")"
    + r"|(?P<spaced>销售方名称|发票号码)(?=\s+)", re.IGNORECASE,
)


def _invoice_yuan(text: str):
    """Explicit invoice yuan formats; never use this to loosen payment parsing."""
    match = re.fullmatch(
        r"(?:[¥￥]\s*)?((?:0|[1-9][0-9]{0,10}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,2})?)\s*(?:元)?",
        text,
    )
    if match is None:
        return None
    value = match[1].replace(",", "")
    if len(value.split(".")[0]) > 11:
        return None
    return int(Decimal(value) * 100)


def _line_parts(line: str) -> tuple[str, str] | None:
    match = re.fullmatch(r"\s*([^:：]+)\s*[:：]\s*(.*?)\s*", line)
    if match:
        name = match[1].strip().casefold()
        if name in _LABELS or name in _PAYMENT_LABELS:
            return name, match[2]
    line = line.strip()
    # Only these structured, explicit Chinese labels may touch their value.
    # Generic 名称 and table columns never establish buyer/seller ownership.
    for label in _INLINE_LABELS:
        if line.startswith(label):
            return label, line[len(label):].strip()
    match = re.fullmatch(r"(销售方名称|发票号码)\s+(.+)", line)
    return (match[1], match[2]) if match else None


def _value(text: str, kind: str):
    if kind == "text":
        return text if 0 < len(text) <= 256 and not _MULTI_FIELD_TEXT.search(text) else None
    if kind == "date":
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            try:
                return date.fromisoformat(text).isoformat()
            except ValueError:
                pass
        match = re.fullmatch(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日", text)
        if match:
            try:
                return date(*(int(value) for value in match.groups())).isoformat()
            except ValueError:
                pass
        return None
    if kind == "currency":
        return "CNY" if text in {"CNY", "人民币"} else None
    if kind == "kind":
        return _KINDS.get(text)
    if kind == "fen" and re.fullmatch(r"(?:0|[1-9][0-9]{0,12})", text):
        return int(text)
    if kind == "yuan" and re.fullmatch(r"(?:0|[1-9][0-9]{0,10})(?:\.[0-9]{1,2})?", text):
        return int(Decimal(text) * 100)
    return None


def normalized_draft_body(pages: tuple[OcrPage, ...]) -> bytes:
    """Return a bounded candidate with unknowns left null and confidence zero."""
    fields = ReceiptDraftFields().model_dump(mode="json")
    seen: dict[str, list[object]] = {}
    payment_values: list[object] = []
    payment_currencies: list[object] = []
    vat_values: dict[str, list[object]] = {}
    ambiguous_payment = False
    for page in pages:
        ambiguous_payment |= _PAYMENT_AMBIGUITY.search(page.text) is not None
        for line in page.text.splitlines():
            parts = _line_parts(line)
            markers = list(_FIELD_MARKERS.finditer(line))
            if markers and (len(markers) > 1 or markers[0].start() > len(line) - len(line.lstrip())):
                # A label buried after a buyer/unknown field is still evidence
                # of ambiguity. Mark affected fields unknown; never extract
                # values from columns or silently discard a conflicting seller.
                names = {next(value for value in marker.groupdict().values() if value is not None).casefold()
                         for marker in markers}
                if parts is not None:
                    names.add(parts[0])
                for name in names:
                    if name in _LABELS:
                        field, _ = _LABELS[name]
                        seen.setdefault(field, []).append(None)
                        if field == "currency":
                            payment_currencies.append(None)
                    elif name in _PAYMENT_LABELS:
                        payment_values.append(None)
                continue
            if parts is None:
                continue
            name, text = parts
            label = _LABELS.get(name)
            if label is not None:
                field, kind = label
                if kind == "currency":
                    # Preserve the previously approved payment-to-total gate:
                    # only literal CNY observations qualify payment candidates.
                    payment_currencies.append("CNY" if text == "CNY" else None)
                if kind == "vat_yuan":
                    vat_values.setdefault(field, []).append(_invoice_yuan(text))
                else:
                    value = _invoice_yuan(text) if kind == "yuan" else _value(text, kind)
                    seen.setdefault(field, []).append(value)
            elif name in _PAYMENT_LABELS:
                payment_values.append(_value(text, _PAYMENT_LABELS[name]))
    for field, field_values in vat_values.items():
        # The yen symbol alone is ambiguous: a bare small-print VAT total only
        # becomes a fen candidate when a currency label says CNY or 人民币.
        values = field_values if set(seen.get("currency", [])) == {"CNY"} else [None]
        seen.setdefault(field, []).extend(values)
    if payment_values and set(payment_currencies) == {"CNY"} and not ambiguous_payment:
        # Never pick the first payment, sum payments, override an explicit total,
        # or discard an invalid amount. The existing conflict rule applies to all.
        seen.setdefault("total_fen", []).extend(payment_values)
    for field, values in seen.items():
        if None not in values and len(set(values)) == 1:
            fields[field] = values[0]
    body = {
        "schema_version": "receipt-ocr/v1",
        "fields": fields,
        "confidence": {},
        "page_numbers": [page.page_number for page in pages],
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
