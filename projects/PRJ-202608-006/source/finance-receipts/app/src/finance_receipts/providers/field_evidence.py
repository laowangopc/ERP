"""Conservative evidence for non-amount invoice fields.

OCR is untrusted input.  Only explicit, uniquely labelled observations may
correct a structured provider candidate; conflicting observations deliberately
become unknown and remain for human review.  Expense categories are excluded
because they are business judgements rather than invoice text facts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re


_FIELDS = ("issuer_name", "invoice_number", "issue_date", "currency", "document_kind")
_DATE = re.compile(
    r"(?P<year>[0-9]{4})(?:年|[-/.])(?P<month>[0-9]{1,2})(?:月|[-/.])(?P<day>[0-9]{1,2})日?"
)
_INVOICE_NUMBER = re.compile(
    r"(?P<value>[0-9A-Za-z][0-9A-Za-z-]{5,31})"
)
_SELLER_LABEL = re.compile(r"^(?:开票方|销方|销售方)(?:信息)?\s*[:：]?\s*(?P<value>.*)$")
_SELLER_NAME_LABEL = re.compile(
    r"^(?:开票方|销方|销售方)\s*(?:名称)?\s*[:：]\s*(?P<value>.+)$"
)
_NAME_LABEL = re.compile(r"^名称\s*[:：]\s*(?P<value>.+)$")
_INVOICE_LABEL = re.compile(r"^发票号码\s*[:：]?\s*(?P<value>.*)$")
_DATE_LABEL = re.compile(r"^(?:开票日期|开票时间)\s*[:：]?\s*(?P<value>.*)$")
_CURRENCY_LABEL = re.compile(r"^币种\s*[:：]?\s*(?P<value>.*)$")
_SECTION = re.compile(r"^(?P<section>购买方|购方|买方|销售方|销方|开票方)(?:信息)?\s*$")
_FOREIGN_CURRENCY = re.compile(r"美元|美金|日元|港币|港元|欧元|英镑|韩元|USD|JPY|HKD|EUR|GBP|KRW", re.IGNORECASE)

_DOCUMENT_MARKERS = (
    ("special_invoice_candidate", ("增值税专用发票", "专用发票")),
    ("ordinary_invoice", ("电子发票（普通发票）", "电子发票(普通发票)", "普通发票")),
    ("transport", ("铁路电子客票", "火车票", "航空运输电子客票", "机票", "出租车")),
    ("hotel_dining", ("住宿发票", "餐饮发票", "酒店发票")),
    ("bank_payment", ("银行回单", "银行付款", "付款回单")),
    ("retail_office_platform", ("零售发票", "办公平台发票")),
)


@dataclass(frozen=True, slots=True)
class FieldEvidence:
    values: dict[str, object]
    ambiguous: frozenset[str]
    sources: dict[str, tuple[str, ...]]


def _add(observations: dict[str, list[object]], sources: dict[str, list[str]], field: str, value: object, line: str) -> None:
    observations[field].append(value)
    sources[field].append(line[:256])


def _canonical_date(value: str) -> str | None:
    value = value.strip()
    match = _DATE.fullmatch(value)
    if match is None:
        return None
    try:
        return date(
            int(match["year"]), int(match["month"]), int(match["day"])
        ).isoformat()
    except ValueError:
        return None


def _issuer(value: str) -> str | None:
    value = value.strip()
    if not value or len(value) > 256 or any(ord(char) < 32 for char in value):
        return None
    if re.search(r"购买方|购方|销售方|开票日期|发票号码|纳税人识别号|统一社会信用代码", value):
        return None
    return value


def _currency(value: str) -> str | None:
    value = value.strip().upper()
    if value in {"CNY", "人民币", "¥", "￥"}:
        return "CNY"
    return None


def extract_field_evidence(text: str | None) -> FieldEvidence:
    """Extract only explicit invoice labels with a single unambiguous value."""

    observations = {field: [] for field in _FIELDS}
    sources = {field: [] for field in _FIELDS}
    if type(text) is not str or not text or len(text) > 200_000:
        return FieldEvidence({}, frozenset(), {})

    section: str | None = None
    for original in text.splitlines():
        line = original.strip().replace("（", "(").replace("）", ")")
        if not line:
            continue
        section_match = _SECTION.fullmatch(line.replace("(", "（").replace(")", "）"))
        if section_match:
            section = "seller" if section_match["section"] in {"销售方", "销方", "开票方"} else "buyer"
            # A heading is evidence of the following generic 名称 line, not a
            # value by itself.
            continue

        seller_name = _SELLER_NAME_LABEL.fullmatch(line)
        seller_heading = _SELLER_LABEL.fullmatch(line)
        if seller_name:
            _add(observations, sources, "issuer_name", _issuer(seller_name["value"]), original)
            section = "seller"
        elif seller_heading:
            value = seller_heading["value"].strip()
            if value:
                _add(observations, sources, "issuer_name", _issuer(value), original)
            section = "seller"
        elif section == "seller":
            generic_name = _NAME_LABEL.fullmatch(line)
            if generic_name:
                _add(observations, sources, "issuer_name", _issuer(generic_name["value"]), original)

        invoice_match = _INVOICE_LABEL.fullmatch(line)
        if invoice_match:
            value = invoice_match["value"].replace(" ", "")
            match = _INVOICE_NUMBER.fullmatch(value)
            _add(observations, sources, "invoice_number", match["value"] if match else None, original)

        date_match = _DATE_LABEL.fullmatch(line)
        if date_match:
            _add(observations, sources, "issue_date", _canonical_date(date_match["value"]), original)

        currency_match = _CURRENCY_LABEL.fullmatch(line)
        if currency_match:
            _add(observations, sources, "currency", _currency(currency_match["value"]), original)

        for kind, markers in _DOCUMENT_MARKERS:
            if any(marker in line for marker in markers):
                _add(observations, sources, "document_kind", kind, original)
                break

    # Chinese e-invoices often omit a literal ``币种`` label.  Only infer CNY
    # when the same OCR text contains Chinese VAT-invoice markers and an
    # explicit yuan symbol; a bare ¥ in an arbitrary document is not enough.
    if (
        not observations["currency"]
        and ("¥" in text or "￥" in text)
        and ("价税合计" in text or "增值税" in text)
        and "税额" in text
        and _FOREIGN_CURRENCY.search(text) is None
    ):
        marker = next((line for line in text.splitlines() if "¥" in line or "￥" in line), "¥")
        _add(observations, sources, "currency", "CNY", marker)

    values: dict[str, object] = {}
    ambiguous: set[str] = set()
    for field, entries in observations.items():
        distinct = {entry for entry in entries}
        if not entries:
            continue
        if None in distinct or len(distinct) != 1:
            ambiguous.add(field)
            continue
        values[field] = next(iter(distinct))
    return FieldEvidence(
        values=values,
        ambiguous=frozenset(ambiguous),
        sources={field: tuple(dict.fromkeys(lines)) for field, lines in sources.items() if lines},
    )


def reconcile_fields(body: bytes, text: str | None) -> bytes:
    """Apply only unambiguous labeled facts and lower corrected confidence."""

    import json

    envelope = json.loads(body)
    fields = envelope["fields"]
    confidence = envelope["confidence"]
    evidence = extract_field_evidence(text)
    for field in _FIELDS:
        if field in evidence.ambiguous:
            fields[field] = None
            confidence.pop(field, None)
            continue
        if field not in evidence.values:
            continue
        value = evidence.values[field]
        if fields.get(field) != value:
            fields[field] = value
            confidence.pop(field, None)
            confidence[field] = 0.0
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
