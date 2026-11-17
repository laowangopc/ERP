"""Regression tests for the receipt model/evidence reconciliation order."""

import asyncio
import json
from unittest.mock import patch

from finance_receipts.providers import siliconflow_ocr
from finance_receipts.providers.amount_evidence import reconcile_amounts
from finance_receipts.providers.base import RenderedDocument, RenderedPage
from finance_receipts.providers.field_evidence import reconcile_fields


def _candidate(*, currency=None):
    fields = {
        "schema_version": "receipt-fields/v1",
        "document_kind": "ordinary_invoice",
        "expense_category_candidate": "retail_office_platform",
        "issuer_name": "模型候选开票方",
        "invoice_number": "26342000002926219426",
        "issue_date": "2026-09-14",
        "currency": currency,
        "subtotal_fen": 237780,
        "tax_fen": 2410,
        "total_fen": 240190,
    }
    return {
        "schema_version": "receipt-ocr/v1",
        "fields": fields,
        "confidence": {
            key: 0.99 for key, value in fields.items()
            if key != "schema_version" and value is not None
        },
        "page_numbers": [1],
    }


def test_labeled_currency_is_resolved_before_amount_evidence():
    """A null model currency must not prevent exact labeled totals from winning."""

    text = (
        "电子发票（普通发票）\n"
        "币种：人民币\n"
        "合计 ￥240.59 ￥2.41\n"
        "价税合计（大写）贰佰肆拾叁元整（小写）¥243.00\n"
    )
    body = json.dumps(_candidate(), ensure_ascii=False).encode("utf-8")

    # This is the order used by SiliconFlowOcrProvider after the regression
    # fix: text facts establish CNY before the amount parser is gated on it.
    normalized = reconcile_amounts(reconcile_fields(body, text), text)
    fields = json.loads(normalized)["fields"]

    assert fields["currency"] == "CNY"
    assert fields["subtotal_fen"] == 24059
    assert fields["tax_fen"] == 241
    assert fields["total_fen"] == 24300


def test_amount_evidence_remains_conservative_when_currency_is_not_cny():
    text = "合计 ￥240.59 ￥2.41\n价税合计（小写）¥243.00"
    body = json.dumps(_candidate(currency="USD"), ensure_ascii=False).encode("utf-8")

    normalized = reconcile_amounts(body, text)
    assert json.loads(normalized)["fields"]["total_fen"] == 240190


def test_chinese_invoice_yuan_marker_can_supply_missing_currency_label():
    text = (
        "电子发票（普通发票）\n"
        "金额 税率/征收率 税额\n"
        "240.59 1% 2.41\n"
        "合计 ￥240.59 ￥2.41\n"
        "价税合计（大写）贰佰肆拾叁元整（小写）¥243.00\n"
    )
    body = json.dumps(_candidate(), ensure_ascii=False).encode("utf-8")
    normalized = reconcile_amounts(reconcile_fields(body, text), text)
    fields = json.loads(normalized)["fields"]
    assert fields["currency"] == "CNY"
    assert fields["total_fen"] == 24300


def test_siliconflow_provider_runs_field_reconciliation_before_amounts():
    """Exercise the production provider seam, not only the helper functions."""

    text = (
        "电子发票（普通发票）\n"
        "币种：人民币\n"
        "金额 税率/征收率 税额\n"
        "240.59 1% 2.41\n"
        "合计 ￥240.59 ￥2.41\n"
        "价税合计（大写）贰佰肆拾叁元整（小写）¥243.00\n"
    )
    structured = _candidate()
    structured["fields"]["issuer_name"] = "合肥明数科技有限公司"
    structured["fields"]["invoice_number"] = "26342000002926219426"
    structured["fields"]["issue_date"] = "2026-09-14"

    def response(content):
        return json.dumps(
            {
                "model": siliconflow_ocr.DEFAULT_MODEL,
                "object": "chat.completion",
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
            ensure_ascii=False,
        ).encode("utf-8")

    calls = []

    async def fake_post(payload, *, request_id, secret):
        calls.append(payload)
        return response(text if len(calls) == 1 else json.dumps(structured, ensure_ascii=False))

    class Credentials:
        def get_secret(self, account):
            assert account == "siliconflow-api-key"
            return "test-key"

    document = RenderedDocument(
        sample_id="provider-order",
        pages=(RenderedPage(page_number=1, media_type="image/png", content=b"fixture"),),
    )
    provider = siliconflow_ocr.SiliconFlowOcrProvider(Credentials())
    with patch.object(siliconflow_ocr, "_post", new=fake_post):
        result = asyncio.run(
            provider.recognize(
                document,
                "00000000-0000-0000-0000-000000000001",
            )
        )

    assert len(calls) == 2
    fields = json.loads(result.normalized_body)["fields"]
    assert fields["currency"] == "CNY"
    assert fields["subtotal_fen"] == 24059
    assert fields["tax_fen"] == 241
    assert fields["total_fen"] == 24300
