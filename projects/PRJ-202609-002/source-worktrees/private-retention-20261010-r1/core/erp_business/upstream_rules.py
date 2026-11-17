"""Python ports of ruoyi-vue-pro MIT business validation/calculation routines.

Copyright (c) 2021 ruoyi-vue-pro
Modified for this product: Java/BigDecimal -> Python/Decimal; no framework imports.
Source commit 4e0818dcd0db060a14427b96b939404a7f259451.
See provenance/erp-business/ for the original routines, MIT license and mapping.
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from collections import defaultdict
from core.store import Conflict

CENT = Decimal("0.01")
UNIT = Decimal("0.000001")
ZERO = Decimal(0)
MAX_VALUE = Decimal("999999999999.99")


def decimal(value, *, scale=CENT, positive=False, signed=False):
    # Unlike Java BigDecimal inputs, browser numbers may be binary floats.
    if isinstance(value, (bool, float)) or value is None:
        raise Conflict("金额和数量请填写完整的十进制数字。")
    try:
        result = Decimal(str(value))
        if not result.is_finite() or abs(result) > MAX_VALUE or result != result.quantize(scale):
            raise ValueError()
        if not signed and result < 0 or positive and result <= 0:
            raise ValueError()
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise Conflict("金额或数量超出范围，请核对小数位和正负号。") from None


def money(value):
    result=value.quantize(CENT,rounding=ROUND_HALF_UP)
    return '0.00' if result==0 else format(result,'.2f')


def profit_transfer_amounts(balances):
    """Port FmsClosingVoucherServiceImpl.buildProfitLossEntries (reverseBalance=true).

    The caller supplies checked untransferred balances and retained auxiliary
    scopes. This port fixes one result account and preserves target scopes;
    scheme selection, deletion/regeneration and framework adapters are replaced.
    """
    sources=[];targets=defaultdict(lambda:ZERO)
    for line in balances:
        value=decimal(line['balance'],signed=True);scope=tuple(line['scope'])
        if not value:continue
        sources.append({'account':line['account'],'scope':scope,
            'debit':money(-value) if value<0 else '0.00','credit':money(value) if value>0 else '0.00'})
        targets[scope]+=value
    target_lines=[]
    for scope,value in targets.items():
        value=decimal(money(value),signed=True)
        if value:target_lines.append({'scope':scope,'debit':money(value) if value>0 else '0.00','credit':money(-value) if value<0 else '0.00'})
    return {'sources':sources,'targets':target_lines}


def quantity(value):
    result=value.quantize(UNIT)
    return '0.000000' if result==0 else format(result,'f')


def purchase_totals(lines, discount_percent="0", other_amount="0"):
    """Port: ErpPurchaseInServiceImpl.calculateTotalPrice, with exact decimals."""
    product = sum((decimal(x["net"]) for x in lines), ZERO)
    tax = sum((decimal(x.get("tax", "0")) for x in lines), ZERO)
    rate = decimal(discount_percent, scale=UNIT)
    if rate > 100:
        raise Conflict("优惠比例不能超过百分之百。")
    gross = product + tax
    discount = (gross * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
    other = decimal(other_amount)
    decimal(money(gross-discount+other))
    return {"net": money(product), "tax": money(tax), "discount": money(discount),
            "other": money(other), "total": money(gross - discount + other)}


def check_received_quantity(ordered, occupied):
    """Port: updatePurchaseOrderInCount checks ALL occupied receipt quantities."""
    for line_id, count in occupied.items():
        if line_id not in ordered or decimal(count, scale=UNIT) > decimal(ordered[line_id], scale=UNIT):
            raise Conflict("本次收货加上已有收货数量已超过订单，请核对后保存。")


def stock_after(before, delta):
    """Port: createStockRecord + increment; append the resulting balance to the movement.

    This product additionally rejects negative stock, instead of relying on configuration.
    """
    balance = decimal(before, scale=UNIT) + decimal(delta, scale=UNIT, signed=True)
    if balance < 0:
        raise Conflict("可用库存不足，请减少数量或先处理原入库记录。")
    decimal(quantity(balance),scale=UNIT)
    return quantity(balance)


def balanced_entries(lines):
    """Port: FmsVoucherServiceImpl.validateImportGroup / validateAndBuildEntries balance rules.

    Additional product constraints: explicit summary on every row, non-negative
    one-sided entries, positive total, bounded line count and cent-exact amounts.
    """
    if not 2 <= len(lines) <= 1000:
        raise Conflict("凭证需要两条至一千条分录，请分批办理。")
    debit = credit = ZERO
    for line in lines:
        if not str(line.get("summary", "")).strip():
            raise Conflict("请填写每条分录的摘要。")
        d, c = decimal(line.get("debit", "0")), decimal(line.get("credit", "0"))
        if (d > 0) == (c > 0):
            raise Conflict("每条分录只能填写借方或贷方的一个正数。")
        debit += d
        credit += c
    if debit != credit or debit <= 0:
        raise Conflict("凭证借贷金额不平衡，请核对分录。")
    return money(debit)


def check_payment(total, settled):
    """Port: ErpPurchaseInServiceImpl.updatePurchaseInPaymentPrice upper bound."""
    if decimal(settled) > decimal(total):
        raise Conflict("累计付款不能超过应付金额，请核对未付款余额。")


def sale_totals(lines):
    """Port: ErpSaleOutServiceImpl.calculateTotalPrice; no discount/other charge."""
    product=sum((decimal(x['net']) for x in lines),ZERO)
    tax=sum((decimal(x['tax']) for x in lines),ZERO)
    total=product+tax;decimal(money(total))
    return {'net':money(product),'tax':money(tax),'total':money(total)}


def check_sale_quantities(ordered,occupied):
    """Port: ErpSaleOrderServiceImpl.updateSaleOrderOutCount upper bound."""
    for line_id,count in occupied.items():
        if line_id not in ordered or decimal(count,scale=UNIT)>decimal(ordered[line_id],scale=UNIT):
            raise Conflict('累计交付不能超过订单数量，请核对原单、退回和待审批记录。')


def collection_totals(allocations):
    """Port: ErpFinanceReceiptServiceImpl.calculateTotalPrice, discount zero."""
    total=sum((decimal(x['amount'],positive=True) for x in allocations),ZERO)
    decimal(money(total),positive=True)
    return money(total)

