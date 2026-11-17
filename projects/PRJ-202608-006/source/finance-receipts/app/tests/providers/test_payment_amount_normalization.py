"""TC-PAY: conservative CNY payment candidates; no Vault or real cloud calls."""

import json
from pathlib import Path
import runpy

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import FieldCandidate
from finance_receipts.providers.base import OcrPage
from finance_receipts.providers.normalization import normalized_draft_body


def normalize(*texts):
    return json.loads(normalized_draft_body(tuple(
        OcrPage(page_number=i, text=text, confidence=0.0)
        for i, text in enumerate(texts, 1)
    )))


def saved_ocr(sample, amount):
    # Exact synthetic text saved by both models during the 2026-08-31 comparison.
    # Do not require a private .runtime directory to run this portable regression.
    return (
        f"合成测试样本 / 非真实票据\n{sample} 交通凭证\n票据类型：交通凭证\n"
        f"开票方：合成样本供应方 {sample}\n开票日期：2026-08-15\n币种：CNY\n"
        f"支付金额：{amount}\nEND-{sample}\n不可报销或付款"
    )


@pytest.mark.parametrize("sample,amount,fen", [("V203", "0.01", 1), ("V209", "0.50", 50)])
def test_pay_001_saved_ocr_value_is_not_lost(sample, amount, fen):
    body = normalize(saved_ocr(sample, amount))
    assert body["fields"]["total_fen"] == fen
    assert body["fields"]["issuer_name"] == f"合成样本供应方 {sample}"
    assert body["fields"]["issue_date"] == "2026-08-15"
    assert body["fields"]["currency"] == "CNY"
    assert body["fields"]["subtotal_fen"] is None
    assert body["fields"]["tax_fen"] is None
    assert body["confidence"] == {}


@pytest.mark.parametrize("label,value,fen", [
    ("支付金额", "0", 0), ("支付金额", "0.00", 0),
    ("支付金额", "12", 1200), ("支付金额", "12.3", 1230),
    ("支付金额", "12.34", 1234), ("支付金额", "99999999999.99", 9999999999999),
    ("支付金额（元）", "0.01", 1), ("支付金额（分）", "50", 50),
])
@pytest.mark.parametrize("currency_first", [True, False])
def test_pay_002_explicit_currency_units_and_decimal_precision(label, value, fen, currency_first):
    lines = [" Currency : CNY ", f"  {label} ： {value}  "]
    if not currency_first:
        lines.reverse()
    assert normalize("\n".join(lines))["fields"]["total_fen"] == fen


@pytest.mark.parametrize("currency", ["", "币种：USD", "币种：人民币", "币种：", "币种：CNY\nCurrency: USD", "币种：CNY\n币种：未知"])
@pytest.mark.parametrize("label", ["支付金额", "支付金额（元）", "支付金额（分）"])
def test_pay_003_no_currency_guessing(currency, label):
    assert normalize(f"{currency}\n{label}：1")["fields"]["total_fen"] is None


@pytest.mark.parametrize("value", ["", "-1.00", "+1.00", "1.001", "01.00", "1,000.00", "1e2", "NaN", "Infinity", "1.00 USD", "$1.00", "1.00元", "100000000000", "12.34junk", "１２.３４"])
def test_pay_003_malformed_values_remain_unknown(value):
    assert normalize(f"币种：CNY\n支付金额：{value}")["fields"]["total_fen"] is None


@pytest.mark.parametrize("other,expected", [("1.00", 100), ("1", 100), ("2.00", None), ("invalid", None), ("", None)])
def test_pay_004_cross_page_values_must_all_agree(other, expected):
    body = normalize("币种：CNY\n支付金额：1.00", f"支付金额：{other}")
    assert body["fields"]["total_fen"] == expected
    assert body["page_numbers"] == [1, 2] and body["confidence"] == {}


@pytest.mark.parametrize("total,expected", [
    ("总金额（元）：1.00", 100), ("总金额（元）：2.00", None), ("Total (fen): 0", None),
    ("总金额（元）：bad", None), ("总金额（元）：", None),
    ("总金额（元）：2.00\nTotal (fen): 300", None),
])
def test_pay_005_payment_never_overrides_explicit_or_invalid_total(total, expected):
    assert normalize(f"币种：CNY\n支付金额：1.00\n{total}")["fields"]["total_fen"] == expected


def test_pay_005_zero_total_and_cross_unit_consistency():
    assert normalize("币种：CNY\nTotal (fen): 0\n支付金额：0.00")["fields"]["total_fen"] == 0
    assert normalize("币种：CNY\nTotal (fen): 100\n支付金额：1.00\n支付金额（分）：100")["fields"]["total_fen"] == 100
    assert normalize("币种：CNY\nTotal (fen): 100\n支付金额：bad")["fields"]["total_fen"] is None


@pytest.mark.parametrize("hint", [
    "备注：部分付款", "部分支付", "分期付款", "分笔支付", "支付性质：预付款", "定金", "订金", "尾款", "未付金额：2", "待付金额：2", "欠款", "剩余应付：2", "支付状态：已退款", "退款金额：1", "冲正", "已撤销", "押金", "预授权", "本次支付", "首付", "Partial payment", "REFUND", "installment", "deposit", "unpaid", "remaining balance", "reversal", "cancelled",
    "交易状态：已退票", "交易类型：退货", "退费", "Transaction status: Refunded", "Refunding", "Refunds", "Reversed", "Canceled", "Installments",
])
def test_pay_006_ambiguous_payment_is_not_a_total(hint):
    assert normalize("币种：CNY\n支付金额：1.00", hint)["fields"]["total_fen"] is None
    # A payment-only blocker does not change the existing explicit-total semantics.
    assert normalize(f"币种：CNY\n支付金额：1.00\n总金额（元）：2.00\n{hint}")["fields"]["total_fen"] == 200


@pytest.mark.parametrize("label", ["支付手续费", "优惠金额", "未支付金额", "预计支付金额", "退款金额", "备注支付金额", "支付金额说明", "支付金额(USD)"])
def test_pay_007_similar_labels_are_not_guessed(label):
    assert normalize(f"币种：CNY\n{label}：1.00")["fields"]["total_fen"] is None


@pytest.mark.parametrize("sample,amount,fen", [("V203", "0.01", 1), ("V209", "0.50", 50)])
def test_pay_008_runtime_persists_candidate_without_auto_confirm_or_replay(tmp_path, sample, amount, fen):
    from finance_receipts.runtime.service import RuntimeService
    from finance_receipts.runtime.siliconflow_registry import SiliconFlowSyntheticRegistry

    helpers = runpy.run_path(str(Path(__file__).parents[1] / "runtime/test_siliconflow_runtime.py"))
    creds = helpers["credentials"]()
    registry = SiliconFlowSyntheticRegistry(creds, fixture_root=helpers["FIXTURE_ROOT"])
    source = helpers["PROJECT"] / f"fixtures/representative-v2/generated/{sample}/receipt-{sample}.png"
    response = json.loads(helpers["sf_response"]().content)
    response["choices"][0]["message"]["content"] = saved_ocr(sample, amount)
    structuring = json.loads(helpers["sf_response"]().content)
    structuring["choices"][0]["message"]["content"] = json.dumps({
        "schema_version":"receipt-ocr/v1",
        "fields":{
            "schema_version":"receipt-fields/v1",
            "document_kind":"other",
            "expense_category_candidate":None,
            "issuer_name":f"合成样本供应方 {sample}",
            "invoice_number":None,
            "issue_date":"2026-08-15",
            "currency":"CNY",
            "subtotal_fen":None,
            "tax_fen":None,
            "total_fen":fen,
        },
        "confidence":{
            "document_kind":0.9,"issuer_name":0.98,"issue_date":0.99,
            "currency":0.99,"total_fen":0.99,
        },
        "page_numbers":[1],
    },ensure_ascii=False)
    classification = json.loads(helpers["classification_response"]().content)
    responses = iter((response, structuring, classification))
    with respx.mock(assert_all_mocked=True, assert_all_called=True) as router:
        sf = router.post(helpers["SF_ENDPOINT"]).mock(
            side_effect=lambda _request: httpx.Response(200, json=next(responses))
        )
        with RuntimeService(tmp_path, credentials=creds, registry=registry, execution_kind="PAID") as runtime:
            (tmp_path / "inbox/synthetic.png").write_bytes(source.read_bytes())
            runtime.tick()
            state = helpers["HELPERS"]["snapshot"](runtime.engine)
            with Session(runtime.engine) as session:
                candidate = session.scalar(select(FieldCandidate))
                assert candidate is not None
                assert json.loads(candidate.fields_json)["total_fen"] == fen
            assert state["receipts"] == ["REVIEW_REQUIRED"] and state["confirmed"] == 0
            assert state["jobs"] == ["COMPLETED"]
        with RuntimeService(tmp_path, credentials=creds, registry=registry, execution_kind="PAID") as reopened:
            reopened.tick()
            assert helpers["HELPERS"]["snapshot"](reopened.engine) == state
        assert sf.call_count == 3
