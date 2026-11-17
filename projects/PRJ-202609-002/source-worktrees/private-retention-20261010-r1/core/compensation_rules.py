# Copyright 2026 Suruch Chakrapeesirisuk
# SPDX-License-Identifier: Apache-2.0
# Modified 2026-11-04: selected Python/Decimal ports of Cwork sumLines,
# gross/deductions/net aggregation and applyBrackets only. No Thai tax tables,
# social-security, annual projection, whole-baht or default salary-rate rules.
# Changes: validated explicit bands and half-up CNY cents; no missing-as-zero;
# cumulative-withholding inputs supplied explicitly from a verified certificate.
"""Pure salary arithmetic. No account, entitlement, filing or payment decisions."""
from decimal import Decimal,ROUND_HALF_UP,localcontext


def amount(value):
    result=Decimal(str(value))
    if not result.is_finite() or result<0:raise ValueError('finite nonnegative salary amount required')
    return result


def money(value):
    with localcontext() as ctx:
        ctx.prec=28
        return amount(value).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)


def progressive(taxable,bands):
    taxable=amount(taxable);lower=Decimal(0);total=Decimal(0);detail=[]
    with localcontext() as ctx:
        ctx.prec=28
        for band in bands:
            if taxable<=lower:break
            upper=amount(band['up_to']) if band['up_to'] is not None else taxable
            width=max(Decimal(0),min(taxable,upper)-lower)
            tax=width*amount(band['rate_percent'])/100;total+=tax
            if width:detail.append({'from':str(lower),'up_to':band['up_to'],'rate_percent':band['rate_percent'],'taxable':str(money(width)),'tax':str(money(tax))})
            if band['up_to'] is None:break
            lower=upper
    return {'tax':str(money(total)),'bands':detail}


def totals(lines):
    def total(category):return money(sum((amount(x['amount']) for x in lines if x['category']==category),Decimal(0)))
    gross,deductions,employer=total('earning'),total('deduction'),total('employer')
    if deductions>gross:raise ValueError('deductions exceed salary earnings')
    return {'gross':str(gross),'deductions':str(deductions),'net':str(money(gross-deductions)),'employer':str(employer)}


def cumulative_withholding(current_gross,current_exempt,current_eligible,certificate,bands):
    c={k:amount(v) for k,v in certificate.items()}
    if c['special_deduction_total']<amount(current_eligible):raise ValueError('verified special deductions omit current eligible deductions')
    with localcontext() as ctx:
        ctx.prec=28
        income=c['prior_income']+amount(current_gross);exempt=c['prior_exempt']+amount(current_exempt)
        if exempt>income:raise ValueError('exempt income exceeds cumulative income')
        taxable=max(Decimal(0),income-exempt-c['basic_deduction_total']-c['special_deduction_total']-c['additional_deduction_total']-c['other_deduction_total'])
        tax=progressive(taxable,bands);balance=amount(tax['tax'])-c['relief_total']-c['prior_withheld']
    return {'cumulative_income':str(money(income)),'cumulative_exempt':str(money(exempt)),'taxable':str(money(taxable)),
        'cumulative_tax':tax['tax'],'current_withholding':str(money(max(Decimal(0),balance))),
        'negative_balance_carried':str(money(max(Decimal(0),-balance))),'bands':tax['bands'],'filing_executed':False}
