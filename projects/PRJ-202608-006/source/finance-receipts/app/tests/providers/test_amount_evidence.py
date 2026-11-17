"""Amounts must be supported by labeled OCR evidence, not model self-scores."""
import asyncio
import json

import httpx
import respx
import pytest

from finance_receipts.providers import siliconflow_ocr as sf
from finance_receipts.providers.base import RenderedDocument, RenderedPage


OCR = '电子发票（普通发票）\n项目名称 金额 税率 税额\n网络服务\n240.59 1% 2.41\n合计 ￥240.59 ￥2.41\n价税合计（大写）贰佰肆拾叁圆整 （小写）￥243.00'
WRONG = {'subtotal_fen': 237780, 'tax_fen': 2410, 'total_fen': 240190}
RIGHT = {'subtotal_fen': 24059, 'tax_fen': 241, 'total_fen': 24300}


def recognize(text=OCR, amounts=WRONG):
    fields = dict(schema_version='receipt-fields/v1', document_kind='ordinary_invoice',
                  expense_category_candidate=None, issuer_name='Synthetic seller',
                  invoice_number='SYNTHETIC-001', issue_date='2026-09-14', currency='CNY', **amounts)
    envelope = dict(schema_version='receipt-ocr/v1', fields=fields, page_numbers=[1],
                    confidence={k: .99 for k, v in fields.items() if k != 'schema_version' and v is not None})
    def dispatch(request):
        payload = json.loads(request.content)
        content = json.dumps(envelope) if 'response_format' in payload else text
        return httpx.Response(200, json={'id':'fixture','object':'chat.completion','model':sf.DEFAULT_MODEL,
            'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':content}}],
            'usage':{'prompt_tokens':100,'completion_tokens':50,'total_tokens':150}})
    class Credentials:
        def get_secret(self, _): return 'synthetic-not-a-real-key'
    document = RenderedDocument(sample_id='amount-fixture',pages=(RenderedPage(page_number=1,media_type='image/png',content=b'fixture'),))
    with respx.mock(assert_all_mocked=True, assert_all_called=True) as router:
        route = router.post(sf.SILICONFLOW_ENDPOINT).mock(side_effect=dispatch)
        result = asyncio.run(sf.SiliconFlowOcrProvider(Credentials()).recognize(document,'00000000-0000-0000-0000-000000000042'))
        assert route.call_count == 2  # no extra paid retries
    return result, json.loads(result.normalized_body)


def test_correct_transcription_cannot_be_replaced_by_self_consistent_wrong_amounts():
    result, normalized = recognize()
    assert {key: normalized['fields'][key] for key in RIGHT} == RIGHT
    assert all(normalized['confidence'].get(key, 0) < .9 for key in RIGHT)
    assert result.pages[0].text == OCR
    assert b'240190' not in result.normalized_body


def test_conflicting_labeled_totals_are_not_silently_selected():
    _, normalized = recognize(OCR + '\n价税合计（小写）：￥999.00')
    assert all(normalized['fields'][key] is None for key in RIGHT)


def test_unsupported_output_does_not_get_invented_from_line_items():
    _, normalized = recognize('电子发票（普通发票）\n商品数量 2401.90\n价税合计（小写）：金额模糊')
    assert all(normalized['fields'][key] is None for key in RIGHT)


@pytest.mark.parametrize('text,expected', [
    (OCR, RIGHT),
    (OCR.replace('￥', '¥'), RIGHT),
    (OCR.replace('243.00', '243'), RIGHT),
    (OCR + '\n商品明细\n未税金额（元）\n测试设备\n240.59\n税额', RIGHT),
    (OCR.replace('（小写）', '\n（小写）'), RIGHT),
    ('未税金额（元）：1,200.01\n税额：12.00\n总金额：1,212.01', dict(subtotal_fen=120001,tax_fen=1200,total_fen=121201)),
    ('未税金额：0\n税额：0.00\n总金额：0', dict(subtotal_fen=0,tax_fen=0,total_fen=0)),
    ('发票\n合计 0.23 0.01\n价税合计（大写）零元贰角肆分（小写）￥0.24', dict(subtotal_fen=23,tax_fen=1,total_fen=24)),
    ('发票\n价税合计（大写）壹万零叁元整（小写）￥10,003.00', {'total_fen':1000300}),
])
def test_labeled_exact_money(text, expected):
    from finance_receipts.providers.amount_evidence import invoice_amounts
    evidence = invoice_amounts(text, 'CNY')
    assert evidence.values == expected
    assert not evidence.ambiguous


@pytest.mark.parametrize('text', [
    OCR.replace('叁圆', '肆圆'),
    OCR.replace('243.00', '243.000'),
    OCR.replace('243.00', '-243.00'),
    OCR.replace('243.00', '1e4'),
    OCR.replace('243.00', '2,43.00'),
    OCR.replace('240.59 ￥2.41', '240.59 ￥3.41'),
    OCR + '\n未税金额：999.00',
    OCR + '\n价税合计（小写）：￥999.00',
    OCR + '\n总金额：无法识别',
    '发票\n价税合计（大写）壹零元整（小写）0.00',
    '发票\n价税合计（大写）壹佰零零叁元整（小写）103.00',
    OCR + '\n\n发票\n价税合计（小写）：￥999.00',
])
def test_ambiguous_or_invalid_labeled_money_stays_unknown(text):
    from finance_receipts.providers.amount_evidence import invoice_amounts
    evidence = invoice_amounts(text, 'CNY')
    assert evidence.ambiguous
    assert evidence.values == {}


@pytest.mark.parametrize('currency', [None, 'JPY', 'USD'])
def test_yen_symbol_does_not_establish_cny(currency):
    from finance_receipts.providers.amount_evidence import invoice_amounts
    assert not invoice_amounts(OCR, currency).detected


def test_a_table_of_item_amounts_is_not_summed_into_a_total():
    from finance_receipts.providers.amount_evidence import invoice_amounts
    evidence = invoice_amounts('发票\n金额 税率/征收率 税额\n100.00 1% 1.00\n200.00 1% 2.00\n价税合计（小写）：303.00', 'CNY')
    assert evidence.values == {'total_fen':30300}
