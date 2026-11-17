"""Private employee principal-only loan/expense-advance applications."""
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import Field,model_validator
from core.contracts import Input


class Application(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    name:str=Field(min_length=2,max_length=120)
    employee_id:UUID
    category:Literal['employee_loan','expense_advance']
    currency:Literal['CNY']
    amount:Decimal=Field(gt=0,lt=1000000000000,max_digits=14,decimal_places=2)
    requested_on:date
    expected_payment_on:date
    return_by:date
    purpose:str=Field(min_length=4,max_length=2000)

    @model_validator(mode='after')
    def dates(self):
        if not self.requested_on<=self.expected_payment_on<=self.return_by:raise ValueError('请依次核对申请日期、预计付款日期和预计归还日期。')
        return self
