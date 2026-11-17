"""Explicit OCR labels may correct model fields; conflicts remain unknown."""

import json

from finance_receipts.providers.field_evidence import extract_field_evidence, reconcile_fields


TEXT = """电子发票（普通发票）
发票号码：26342000002926219426
开票日期：2026年09月14日
购买方信息
名称：台州博业科技有限公司
销售方信息
名称：合肥明数科技有限公司
币种：人民币"""


def body(**fields):
    values = {
        "schema_version": "receipt-fields/v1",
        "document_kind": "other",
        "expense_category_candidate": "office",
        "issuer_name": "错误开票方",
        "invoice_number": "00000000000000000000",
        "issue_date": "2026-01-01",
        "currency": "CNY",
        "subtotal_fen": None,
        "tax_fen": None,
        "total_fen": None,
    }
    values.update(fields)
    return json.dumps({
        "schema_version": "receipt-ocr/v1",
        "fields": values,
        "confidence": {key: 0.99 for key, value in values.items() if key != "schema_version" and value is not None},
        "page_numbers": [1],
    }, ensure_ascii=False).encode("utf-8")


def test_explicit_invoice_labels_override_wrong_model_values_without_category_guessing():
    evidence = extract_field_evidence(TEXT)
    assert evidence.values == {
        "issuer_name": "合肥明数科技有限公司",
        "invoice_number": "26342000002926219426",
        "issue_date": "2026-09-14",
        "currency": "CNY",
        "document_kind": "ordinary_invoice",
    }
    result = json.loads(reconcile_fields(body(), TEXT))
    fields = result["fields"]
    assert fields["issuer_name"] == "合肥明数科技有限公司"
    assert fields["invoice_number"] == "26342000002926219426"
    assert fields["issue_date"] == "2026-09-14"
    assert fields["document_kind"] == "ordinary_invoice"
    assert fields["expense_category_candidate"] == "office"
    assert all(result["confidence"][key] == 0.0 for key in ("issuer_name", "invoice_number", "issue_date", "document_kind"))


def test_conflicting_explicit_labels_are_cleared_for_human_review():
    conflict = TEXT + "\n开票日期：2026年09月15日\n销售方名称：另一家公司"
    evidence = extract_field_evidence(conflict)
    assert evidence.ambiguous == frozenset({"issuer_name", "issue_date"})
    result = json.loads(reconcile_fields(body(), conflict))
    assert result["fields"]["issuer_name"] is None
    assert result["fields"]["issue_date"] is None
    assert "issuer_name" not in result["confidence"]
    assert "issue_date" not in result["confidence"]


def test_unlabelled_company_and_buyer_name_do_not_override_model():
    text = "购买方信息\n名称：购买公司\n项目名称：办公服务"
    evidence = extract_field_evidence(text)
    assert evidence.values == {}
    result = json.loads(reconcile_fields(body(), text))
    assert result["fields"]["issuer_name"] == "错误开票方"
