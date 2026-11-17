"""Owner text, bounded windows and conflicts; imports happen per case for a meaningful old-source RED."""
from datetime import date
import importlib
import pytest

TODAY=date(2026,9,14)

@pytest.mark.parametrize('question,start,count,end',[
    ('资金够不够','2026-09',6,'2027-02'),
    ('未来三个月资金够不够','2026-09',3,'2026-11'),
    ('未来2个月资金预测','2026-09',2,'2026-10'),
    ('接下来十二个月的资金缺口','2026-09',12,'2027-08'),
    ('2026-10起未来三个月资金预测','2026-10',3,'2026-12'),
    ('2026年09月至2026年11月资金缺口','2026-09',3,'2026-11'),
    ('2026/09到2026/12资金预测','2026-09',4,'2026-12'),
    ('2026.09至2026.11未来三个月资金预测','2026-09',3,'2026-11'),
    ('9月到11月资金预测','2026-09',3,'2026-11'),
    ('11月到1月资金够不够','2026-11',3,'2027-01'),
    ('从10月起未来两个月资金预测','2026-10',2,'2026-11'),
    ('到年底资金够不够','2026-09',4,'2026-12'),
    ('2027-01到年底资金缺口','2027-01',12,'2027-12'),
    ('2099-12未来1个月资金预测','2099-12',1,'2099-12'),
    ('未来 3 个月 资金预测','2026-09',3,'2026-11'),
])
def test_explicit_windows_are_disclosed_and_never_taken_from_a_provider(question,start,count,end):
    parse=importlib.import_module('core.finance_forecast_question').forecast_window
    result=parse(question,TODAY)
    assert (result['start_period'],result['months'],result['end_period'])==(start,count,end)
    assert start in result['scope_note'] and end in result['scope_note']
    assert result['months']<=12

@pytest.mark.parametrize('question',[
    '未来0个月资金缺口','未来13个月资金缺口','未来十三个月资金缺口','未来1.5个月资金缺口',
    '2026-00资金缺口','2026-13资金缺口','1999-12资金缺口','2100-01资金缺口',
    '2099-12未来2个月资金预测','2026-09到2026-08资金预测','2026-09到2027-10资金预测',
    '2026-09至2026-11未来六个月资金预测','2026-09和2026-10资金缺口',
    '2026-09至2026-10再到2026-11资金预测','未来三个月和未来六个月资金缺口',
    '未来三个月到年底资金缺口','未来两年资金预测',
])
def test_invalid_or_conflicting_window_requires_owner_correction(question):
    parse=importlib.import_module('core.finance_forecast_question').forecast_window
    with pytest.raises(ValueError):parse(question,TODAY)


def test_company_today_is_the_only_default_not_a_model_selected_date():
    parse=importlib.import_module('core.finance_forecast_question').forecast_window
    assert parse('资金预测',date(2026,12,31))['start_period']=='2026-12'
    assert parse('资金预测',date(2027,1,1))['start_period']=='2027-01'
