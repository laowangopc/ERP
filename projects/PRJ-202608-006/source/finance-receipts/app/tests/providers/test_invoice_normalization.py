"""INV-001..006: explicit synthetic OCR invoice labels; no model calls."""
import json

import pytest

from finance_receipts.providers.base import OcrPage
from finance_receipts.providers.normalization import normalized_draft_body


def normalize(*texts):
    return json.loads(normalized_draft_body(tuple(OcrPage(page_number=i,text=t,confidence=0)
                                                  for i,t in enumerate(texts,1))))


def test_inv001_unambiguous_invoice_minimal_key_fields():
    result=normalize("销售方名称：测试供应商有限公司\n发票号码：00001234567890123456\n开票日期2026年8月25日\n币种人民币\n价税合计（小写）：¥1,234.56")
    fields=result["fields"]
    assert fields["issuer_name"]=="测试供应商有限公司"
    assert fields["invoice_number"]=="00001234567890123456"
    assert fields["issue_date"]=="2026-08-25"
    assert fields["currency"]=="CNY" and fields["total_fen"]==123456
    assert fields["document_kind"] is None and fields["tax_fen"] is None
    assert result["confidence"]=={} and result["page_numbers"]==[1]


@pytest.mark.parametrize("line,field,expected",[
    ("销售方名称：甲有限公司","issuer_name","甲有限公司"),
    ("销售方名称 甲有限公司","issuer_name","甲有限公司"),
    ("发票号码 0000123","invoice_number","0000123"),
    ("开票日期：2026年9月1日","issue_date","2026-09-01"),
    ("开票日期 2026年09月01日","issue_date","2026-09-01"),
    ("开票日期2024年2月29日","issue_date","2024-02-29"),
    ("币种人民币","currency","CNY"),
    ("币种：人民币","currency","CNY"),
    ("币种：CNY","currency","CNY"),
])
def test_inv002_explicit_label_formats(line,field,expected):
    assert normalize(line)["fields"][field]==expected


@pytest.mark.parametrize("value,expected",[("¥1,234.56",123456),("￥1,234.56",123456),("1,234.56",123456),("1234.56",123456),("￥0.00",0),("¥0",0),("1,000",100000),("99,999,999,999.99",9999999999999),("123.4元",12340)])
@pytest.mark.parametrize("label",["价税合计（小写）","价税合计(小写)","总金额（元）"])
def test_inv003_invoice_yuan_formats(value,expected,label):
    assert normalize(f"币种：人民币\n{label}：{value}")["fields"]["total_fen"]==expected


@pytest.mark.parametrize("value",["-1.00","+1.00","1,23.45","01,234.56","1,2345.00","1.234","1e2","NaN","Infinity","100,000,000,000.00","1,000 USD","JPY ¥1,234.56","$1,234.56","１２３.４５","123.45 税额 1.00",""])
def test_inv005_ambiguous_or_invalid_invoice_amounts_remain_null(value):
    assert normalize(f"币种人民币\n价税合计（小写）：{value}")["fields"]["total_fen"] is None


@pytest.mark.parametrize("value",["2025年2月29日","2026年13月1日","2026年0月1日","2026年8月32日","26年8月1日","2026/8/1","2026年8月1日 付款日期2026年8月2日"])
def test_inv003_invalid_or_ambiguous_dates_stay_null(value):
    assert normalize(f"开票日期：{value}")["fields"]["issue_date"] is None


@pytest.mark.parametrize("currency",["", "币种：USD", "币种：JPY", "币种：CNY\n币种：USD", "币种：人民币\n币种：未知"])
def test_inv004_bare_vat_total_does_not_infer_currency_from_yen_symbol(currency):
    fields=normalize(f"{currency}\n价税合计（小写）：¥1,234.56")["fields"]
    assert fields["total_fen"] is None and fields["currency"] is None
    assert fields["issue_date"] is None


@pytest.mark.parametrize("first,second,field",[
    ("销售方名称：甲公司","开票方：乙公司","issuer_name"),
    ("发票号码：000123","发票号码：000124","invoice_number"),
    ("开票日期：2026-08-25","开票日期2026年8月26日","issue_date"),
    ("总金额（元）：1234.56","价税合计（小写）：￥1,234.57","total_fen"),
    ("总金额（元）：1234.56","价税合计（小写）：bad","total_fen"),
])
def test_inv004_cross_page_disagreement_does_not_choose_first(first,second,field):
    assert normalize(f"币种：人民币\n{first}",second)["fields"][field] is None


def test_inv004_same_value_across_formats_is_not_a_conflict():
    fields=normalize("币种：CNY\n开票日期：2026-08-25\n总金额（元）：1234.56",
                     "币种人民币\n开票日期2026年8月25日\n价税合计（小写）：￥1,234.56")["fields"]
    assert fields["currency"]=="CNY" and fields["issue_date"]=="2026-08-25" and fields["total_fen"]==123456


@pytest.mark.parametrize("line",["购买方名称：测试购买方","名称：未知公司","销售方名称：甲公司 购买方名称：乙公司","销售方名称：甲公司\t纳税人识别号：12345","销售方名称：甲公司  乙公司"])
def test_inv005_buyer_or_multi_column_text_is_not_an_issuer(line):
    assert normalize(line)["fields"]["issuer_name"] is None


def test_inv006_payment_contract_and_confidence_are_not_silently_relaxed():
    body=normalize("币种：人民币\n支付金额：1.00")
    assert body["fields"]["currency"]=="CNY"
    assert body["fields"]["total_fen"] is None
    assert body["confidence"]=={}


@pytest.mark.parametrize("valid,mixed,field",[
    ("销售方名称：甲公司","销售方名称 甲公司 购买方名称：乙公司","issuer_name"),
    ("开票日期：2026-08-25","开票日期2026年8月26日 付款备注：记录","issue_date"),
    ("总金额（元）：1234.56","价税合计（小写）¥1,999.00 税额：1.00","total_fen"),
])
def test_inv005_known_label_in_mixed_line_taints_field_instead_of_disappearing(valid,mixed,field):
    assert normalize(f"币种：人民币\n{valid}\n{mixed}")["fields"][field] is None


def test_inv005_buyer_first_line_does_not_hide_a_seller_conflict():
    fields=normalize("销售方名称：甲公司\n购买方名称：乙公司 销售方名称：丙公司")["fields"]
    assert fields["issuer_name"] is None


def test_inv007_saved_synthetic_v201_bare_money_labels():
    # Exact textual labels observed in the authorized synthetic V201 probe;
    # this test never reads that private runtime or calls a provider.
    text="合成测试样本 / 非真实票据 / 不可报销或付款\n普通发票字段测试\nV201 | portrait-dual-column\n票据类型：普通发票\n开票方：合成样本供应方 V201\n开票日期：2026-08-15\n币种：CNY\n发票号码：SYN-V2-V201\n未税金额：100.00\n税额：6.00\n价税合计：106.00\n仅用于软件验证 | V201 第 1/1 页"
    fields=normalize(text)["fields"]
    assert fields["subtotal_fen"]==10000 and fields["tax_fen"]==600 and fields["total_fen"]==10600
    assert fields["issuer_name"]=="合成样本供应方 V201" and fields["invoice_number"]=="SYN-V2-V201"


@pytest.mark.parametrize("label,field",[("未税金额","subtotal_fen"),("税额","tax_fen"),("价税合计","total_fen")])
@pytest.mark.parametrize("currency",["", "币种：USD", "币种：CNY\n币种：JPY"])
def test_inv007_bare_money_labels_require_explicit_consistent_currency(label,field,currency):
    assert normalize(f"{currency}\n{label}：6.00")["fields"][field] is None


def test_inv005_spaced_seller_in_buyer_line_is_still_ambiguous():
    assert normalize("销售方名称：甲公司\n购买方名称：乙公司 销售方名称 丙公司")["fields"]["issuer_name"] is None


def test_inv005_inline_currency_in_buyer_line_blocks_currency_and_bare_totals():
    fields=normalize("币种人民币\n价税合计：1.00\n购买方名称：乙公司 币种JPY")["fields"]
    assert fields["currency"] is None and fields["total_fen"] is None
