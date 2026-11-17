"""Cent-exact monetary allocation with independently retained physical quantity.

A positive quantity may carry zero cents after rounding. The last quantity
takes the entire remaining amount; no artificial one-cent minimum is added.
"""
from decimal import localcontext
from core.store import Conflict
from .upstream_rules import UNIT,decimal,money


def apportion(amount,requested,available):
    amount=decimal(amount)
    requested=decimal(requested,scale=UNIT,positive=True)
    available=decimal(available,scale=UNIT,positive=True)
    if requested>available:
        raise Conflict('本次数量超过剩余数量，请核对原单及已办理记录。')
    if requested==available:return amount
    with localcontext() as precision:
        precision.prec=64
        return decimal(money(amount*requested/available))
