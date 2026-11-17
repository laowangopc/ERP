"""Explicit CNY salary structures, effective assignments and tax-rule versions."""
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import Field,model_validator
from core.contracts import Input

Kind=Literal['structure','tax_rule','assignment','calculation']


class Named(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    name:str=Field(min_length=2,max_length=100)


class GradeFactor(Input):
    grade:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,7}$')
    factor:Decimal=Field(ge=0,le=10,max_digits=8,decimal_places=4)


class Component(Named):
    category:Literal['earning','deduction','employer']
    basis:Literal['fixed','quantity_rate','performance_grade']
    tax_treatment:Literal['taxable_earning','exempt_earning','eligible_deduction','post_tax_deduction','employer_cost']
    unit:str=Field(min_length=1,max_length=32)
    grade_factors:list[GradeFactor]=Field(default_factory=list,max_length=20)

    @model_validator(mode='after')
    def compatible(self):
        valid={'earning':{'taxable_earning','exempt_earning'},'deduction':{'eligible_deduction','post_tax_deduction'},'employer':{'employer_cost'}}
        if self.tax_treatment not in valid[self.category]:raise ValueError('工资项目类别与税务用途不相符。')
        if bool(self.grade_factors)!=(self.basis=='performance_grade') or len({x.grade for x in self.grade_factors})!=len(self.grade_factors):raise ValueError('绩效项目须明确等级系数，其他项目不填系数。')
        return self


class Structure(Named):
    currency:Literal['CNY']
    components:list[Component]=Field(min_length=1,max_length=30)

    @model_validator(mode='after')
    def unique(self):
        if len({x.code for x in self.components})!=len(self.components) or not any(x.category=='earning' for x in self.components):raise ValueError('项目代码不得重复且至少包含一项收入。')
        return self


class TaxBand(Input):
    up_to:Decimal|None=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    rate_percent:Decimal=Field(ge=0,le=100,max_digits=7,decimal_places=4)


class TaxRule(Named):
    jurisdiction:Literal['CN']
    currency:Literal['CNY']
    method:Literal['resident_wage_cumulative','manual_verified']
    starts_on:date
    ends_on:date
    legal_reference:str=Field(min_length=4,max_length=1000)
    applicability:str=Field(min_length=4,max_length=2000)
    bands:list[TaxBand]=Field(max_length=20)

    @model_validator(mode='after')
    def frame(self):
        if not 1900<=self.starts_on.year<=self.ends_on.year<=2199 or self.ends_on<self.starts_on:raise ValueError('请核对税规则有效日期。')
        if self.method=='manual_verified':
            if self.bands:raise ValueError('人工核对口径不填自动税率表。')
            return self
        if not self.bands or self.bands[-1].up_to is not None:raise ValueError('累计税率表最后一档必须无上限。')
        lower=Decimal(0);rate=Decimal(0)
        for i,x in enumerate(self.bands):
            if x.rate_percent<rate or x.up_to is None and i!=len(self.bands)-1 or x.up_to is not None and x.up_to<=lower:raise ValueError('税档须按连续递增上限和非递减税率排列。')
            if x.up_to is not None:lower=x.up_to
            rate=x.rate_percent
        return self


class Value(Input):
    component_code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    unit_amount:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)


class Assignment(Named):
    employee_id:UUID
    structure_id:UUID
    structure_version:int=Field(ge=1,strict=True)
    starts_on:date
    ends_on:date
    values:list[Value]=Field(min_length=1,max_length=30)

    @model_validator(mode='after')
    def frame(self):
        if not 1900<=self.starts_on.year<=self.ends_on.year<=2199 or not 0<=(self.ends_on-self.starts_on).days<=1096:raise ValueError('请核对不超过三年的薪资方案期间。')
        if len({x.component_code for x in self.values})!=len(self.values):raise ValueError('工资项目金额重复。')
        return self


class Calculation(Named):
    employee_id:UUID
    period:str=Field(pattern=r'^(19|20|21)[0-9]{2}-(0[1-9]|1[0-2])$')


class Quantity(Input):
    component_code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    value:Decimal=Field(ge=0,lt=1000000,max_digits=10,decimal_places=4)


class Segment(Input):
    assignment_id:UUID
    approved_version:int=Field(ge=1,strict=True)
    starts_on:date
    ends_on:date
    fixed_factor:Decimal=Field(ge=0,le=1,max_digits=9,decimal_places=6)
    proration_reference:str=Field(min_length=2,max_length=300)
    quantities:list[Quantity]=Field(default_factory=list,max_length=30)
    performance_id:UUID|None=None

    @model_validator(mode='after')
    def period(self):
        if self.ends_on<self.starts_on or len({x.component_code for x in self.quantities})!=len(self.quantities):raise ValueError('分段日期或计量项目重复，请核对。')
        return self


class Certificate(Input):
    prior_income:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    prior_exempt:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    basic_deduction_total:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    special_deduction_total:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    additional_deduction_total:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    other_deduction_total:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    relief_total:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    prior_withheld:Decimal=Field(ge=0,lt=1000000000000,max_digits=14,decimal_places=2)


class IncomeEvent(Input):
    on:date
    sequence:int=Field(ge=1,le=999,strict=True)

    @model_validator(mode='after')
    def year(self):
        if not 1900<=self.on.year<=2199:raise ValueError('请核对预计实际发生日期。')
        return self


class ReceiptBasis(Input):
    opening_id:UUID
    opening_approved_version:int=Field(ge=1,strict=True)
    source_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')


class Inputs(Input):
    segments:list[Segment]=Field(min_length=1,max_length=31)
    tax_rule_id:UUID
    tax_rule_version:int=Field(ge=1,strict=True)
    basis_original_id:UUID
    certificate:Certificate|None=None
    manual_withholding:Decimal|None=Field(default=None,ge=0,lt=1000000000000,max_digits=14,decimal_places=2)
    verification_reference:str=Field(min_length=4,max_length=1000)
    income_event:IncomeEvent
    prior_basis:Literal['manual_certificate','confirmed_receipts']='manual_certificate'
    receipt_basis:ReceiptBasis|None=None

    @model_validator(mode='after')
    def prior(self):
        if self.prior_basis=='confirmed_receipts':
            if not self.income_event or not self.receipt_basis or self.certificate is None or self.manual_withholding is not None:
                raise ValueError('台账累计方式须明确本次实际日期、顺序、原期初及累计扣除核对内容。')
            if not 2000<=self.income_event.on.year<=2099:raise ValueError('本单位累计台账目前按二十一世纪年度核对。')
        elif self.receipt_basis is not None:raise ValueError('人工证书方式不同时提交自动累计台账。')
        return self


MODELS={'structure':Structure,'tax_rule':TaxRule,'assignment':Assignment,'calculation':Calculation}
STATES={'draft':'待完善','pending':'待核准','approved':'已核准','returned':'已退回','inactive':'已停用','deactivation_pending':'停用待核准','cancelled':'已取消'}
