"""Evidence-bound annual opening, personal income and explicit coverage input."""
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import Field,model_validator
from core.contracts import Input

Kind=Literal['opening','income','coverage']
Money=Decimal


class Totals(Input):
    income:Money=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    exempt:Money=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    withheld:Money=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)

    @model_validator(mode='after')
    def amounts(self):
        if self.exempt>self.income:raise ValueError('免税收入超过收入，请核对原依据。')
        return self


class Named(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    name:str=Field(min_length=2,max_length=100)
    employee_id:UUID
    tax_year:int=Field(ge=2000,le=2099,strict=True)
    currency:Literal['CNY']


class Opening(Named):
    managed_from:date
    opening:Totals
    basis_reference:str=Field(min_length=4,max_length=1000)

    @model_validator(mode='after')
    def year(self):
        if self.managed_from.year!=self.tax_year:raise ValueError('期初接续日期须在所选年度内。')
        if self.managed_from.month==1 and self.managed_from.day==1 and any(x!=0 for x in (self.opening.income,self.opening.exempt,self.opening.withheld)):
            raise ValueError('从本年第一天接续时，本年前期金额须明确核对为零。')
        return self


class Income(Named):
    settlement_mode:Literal['bank','zero_net']='bank'
    opening_id:UUID
    paid_on:date
    sequence:int=Field(ge=1,le=999,strict=True)
    batch_id:UUID
    batch_version:int=Field(ge=1,strict=True)
    payment_id:UUID|None=None
    payment_version:int|None=Field(default=None,ge=1,strict=True)
    zero_accrual_id:UUID|None=None
    zero_accrual_version:int|None=Field(default=None,ge=1,strict=True)
    settlement_original_id:UUID|None=None
    settlement_reference:str|None=Field(default=None,min_length=4,max_length=1000)
    amounts:Totals
    deductions:Money=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    net_paid:Money=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    bank_original_id:UUID|None=None
    withholding_original_id:UUID|None=None
    bank_line_reference:str|None=Field(default=None,min_length=4,max_length=120)
    withholding_reference:str=Field(min_length=4,max_length=1000)

    @model_validator(mode='after')
    def actual(self):
        if self.paid_on.year!=self.tax_year or self.amounts.income-self.deductions!=self.net_paid or self.amounts.withheld>self.deductions:
            raise ValueError('实际日期、收入、扣款、到账净额或已预扣税额不一致。')
        if self.settlement_mode=='bank':
            if not self.payment_id or self.payment_version is None or not self.bank_line_reference or self.net_paid<=0:
                raise ValueError('银行到账须选择原实际付款、个人回单定位和正向净额。')
            if any(x is not None for x in (self.zero_accrual_id,self.zero_accrual_version,self.settlement_original_id,self.settlement_reference)):
                raise ValueError('银行到账不同时采用零净额核对来源。')
        else:
            if self.net_paid!=0 or self.amounts.income<=0 or not self.zero_accrual_id or self.zero_accrual_version is None or not self.settlement_reference:
                raise ValueError('零净额须有明确正向收入、完整扣款、原入账工资费用及核对说明。')
            if any(x is not None for x in (self.payment_id,self.payment_version,self.bank_original_id,self.bank_line_reference)):
                raise ValueError('零净额没有本次银行到账，不填写实际付款或银行回单。')
        return self


class ReceiptPin(Input):
    id:UUID
    approved_version:int=Field(ge=1,strict=True)
    sha256:str=Field(pattern=r'^[a-f0-9]{64}$')


class Coverage(Named):
    opening_id:UUID
    starts_on:date
    ends_on:date
    receipts:list[ReceiptPin]=Field(max_length=500)
    basis_reference:str=Field(min_length=4,max_length=1000)
    zero_reason:str|None=Field(default=None,min_length=4,max_length=1000)

    @model_validator(mode='after')
    def window(self):
        if self.starts_on.year!=self.tax_year or self.ends_on.year!=self.tax_year or self.ends_on<self.starts_on:raise ValueError('核对区间须在本年度内，结束日期不能早于开始日期。')
        if len({x.id for x in self.receipts})!=len(self.receipts) or not self.receipts and not self.zero_reason:raise ValueError('核对清单不能重复；无发生须明确填写原依据和原因。')
        if self.receipts and self.zero_reason:raise ValueError('有发生时不同时填写无发生原因。')
        return self


MODELS={'opening':Opening,'income':Income,'coverage':Coverage}
