"""Pure, standard-library order terms and receipt-era prices.

The original demand, order and delivered batches are never rewritten. This
module is also embedded verbatim in the trusted offline procurement checker.
"""
from copy import deepcopy
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
import re
from uuid import UUID

MAX_CHANGES, MAX_CHANGE_BYTES = 50, 8 * 1024 * 1024
PROGRESS_FIELDS = ('receipts', 'returns', 'receipt_corrections', 'waivers', 'stock_postings')


class OrderTermsError(ValueError):
    pass


def terms_encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def terms_digest(value):
    return sha256(terms_encoded(value).encode('utf-8')).hexdigest()


def terms_number(value, *, quantity=False):
    result = Decimal(value)
    limit = Decimal('10000') if quantity else Decimal('999999999999.99')
    scale = Decimal('.001') if quantity else Decimal('.01')
    if not result.is_finite() or not 0 <= result <= limit or result != result.quantize(scale):
        raise OrderTermsError('数量或金额不符合订单记录，请核对原台账。')
    return result


def terms_money(value):
    result = Decimal(value).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if not result.is_finite() or abs(result) > Decimal('999999999999.99'):
        raise OrderTermsError('金额超过单笔采购上限，请分开核对。')
    return format(result, '.2f')


def terms_quantity(value):
    return format(Decimal(value).normalize(), 'f')


def applied_changes(p):
    changes = p.get('order_changes', [])
    if (not isinstance(changes, list) or len(changes) > MAX_CHANGES
            or len(terms_encoded(changes).encode('utf-8')) > MAX_CHANGE_BYTES):
        raise OrderTermsError('订单变更历史过多或材料过大，请核对原记录。')
    seen = set()
    for change in changes:
        identifier = change['id']
        if str(UUID(identifier)) != identifier or identifier in seen:
            raise OrderTermsError('订单变更链重复或编号不一致，请核对历史。')
        seen.add(identifier)
        if change['status'] not in {'proposed', 'approved', 'recorded', 'withdrawn'}:
            raise OrderTermsError('订单变更状态不一致，请核对历史。')
        if ((change['status'] != 'recorded' and change.get('result'))
                or (change['status'] == 'proposed' and change.get('approval'))
                or (change['status'] == 'approved' and not change.get('approval'))
                or (change['status'] == 'withdrawn' and not change.get('withdrawal'))):
            raise OrderTermsError('订单变更办理结果与状态不一致，不能撤回已生效事实。')
    return [change for change in changes if change['status'] == 'recorded']


def change_fingerprint(change):
    return terms_digest({key: change[key] for key in ('id', 'reference', 'price_scope',
        'before_terms', 'before_progress', 'base_fingerprint', 'proposed_terms',
        'anticipated_net_value', 'proposal')})


def delivery_progress(p):
    return {name: deepcopy(p.get(name, [])) for name in PROGRESS_FIELDS}


def current_terms(p):
    """Derive effective terms only from independently recorded result rounds."""
    order = p.get('order')
    if not order:
        raise OrderTermsError('请先登记实际下单结果。')
    value = {'due': order['due'], 'lines': {line['line_id']: {
        'ordered_quantity': terms_quantity(line['quantity']),
        'future_unit_price': order['prices'][line['line_id']]}
        for line in p['lines']}, 'change_id': None}
    if not value['lines'] or len(value['lines']) != len(p['lines']):
        raise OrderTermsError('订单明细缺失或重复，请核对原记录。')
    date.fromisoformat(value['due'])
    for change in applied_changes(p):
        if change['before_terms'] != value:
            raise OrderTermsError('订单变更链与原订单不一致，请核对历史。')
        if not change.get('approval') or not change.get('result'):
            raise OrderTermsError('订单变更缺本人核准或供应商实际结果。')
        approval, result = change['approval'], change['result']
        if (change['price_scope'] != 'future_receipts'
                or approval.get('proposal_fingerprint') != change_fingerprint(change)
                or result.get('approved_fingerprint') != terms_digest(approval)
                or not approval.get('reference') or not approval.get('actor')
                or not result.get('reference') or not result.get('actor')
                or result.get('supplier_confirmed') is not True):
            raise OrderTermsError('已核准变更与实际结果不一致，请核对历史。')
        previous = change['before_progress']
        if (set(previous) != set(PROGRESS_FIELDS)
                or any(not isinstance(previous[name], list)
                    or previous[name] != p.get(name, [])[:len(previous[name])]
                    for name in PROGRESS_FIELDS)):
            raise OrderTermsError('订单变更前的验收、退货或库存历史被改写。')
        snapshot = {'revision': p['revision'], 'plan': deepcopy(p['plans'][-1]),
                    'selection': deepcopy(p['selection']), 'approval': deepcopy(p['approval']),
                    'order': deepcopy(order), 'terms': value, 'progress': previous}
        if change['base_fingerprint'] != terms_digest(snapshot):
            raise OrderTermsError('订单变更所依据的历史快照不一致。')
        proposed = change['proposed_terms']
        if set(proposed) != {'due', 'lines'} or set(proposed['lines']) != set(value['lines']):
            raise OrderTermsError('本批仅办理既有明细的数量、后续单价和交期；新增或换品须另行核对。')
        for key, line in proposed['lines'].items():
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,32}', key) or set(line) != {'ordered_quantity', 'future_unit_price'}:
                raise OrderTermsError('订单变更明细不一致，请核对历史。')
            quantity = terms_number(line['ordered_quantity'], quantity=True)
            price = terms_number(line['future_unit_price'])
            original = next(item for item in p['lines'] if item['line_id'] == key)
            if (line != {'ordered_quantity': terms_quantity(quantity), 'future_unit_price': terms_money(price)}
                    or (original['category'] == 'asset' and quantity != int(quantity))):
                raise OrderTermsError('订单变更数量或价格格式与已核对明细不一致。')
        dates = [date.fromisoformat(fact['occurred_on']) for fact in
                 (change['proposal'], approval, result)] + [date.fromisoformat(proposed['due'])]
        if dates != sorted(dates):
            raise OrderTermsError('变更提出、核准、结果和交期的先后关系不一致。')
        value = {**deepcopy(proposed), 'change_id': change['id']}
    return value


def order_snapshot(p):
    return {'revision': p['revision'], 'plan': deepcopy(p['plans'][-1]),
            'selection': deepcopy(p['selection']), 'approval': deepcopy(p['approval']),
            'order': deepcopy(p['order']), 'terms': current_terms(p), 'progress': delivery_progress(p)}


def receipt_unit_price(p, receipt, line):
    source = line.get('order_change_id')
    if source is None:
        expected = p['order']['prices'][line['line_id']]
    else:
        change = next((value for value in applied_changes(p) if value['id'] == source), None)
        if not change or receipt['occurred_on'] < change['result']['occurred_on']:
            raise OrderTermsError('验收引用的订单变更不存在或尚未实际生效。')
        expected = change['proposed_terms']['lines'][line['line_id']]['future_unit_price']
    if 'unit_price' in line and line['unit_price'] != expected:
        raise OrderTermsError('验收单价与该批次实际订单依据不一致。')
    price, accepted = terms_number(expected), terms_number(line['accepted'], quantity=True)
    if line['accepted_value'] != terms_money(accepted * price):
        raise OrderTermsError('原验收金额与当时单价不一致，不能用新单价掩盖旧记录。')
    return price


def weighted_totals(p):
    """Net receipt value uses its batch price, not today's future unit price."""
    current, changes = current_terms(p), applied_changes(p)
    result = {key: {'ordered': terms_number(value['ordered_quantity'], quantity=True),
        'accepted': Decimal(0), 'returned': Decimal(0), 'corrected': Decimal(0),
        'waived': Decimal(0), 'value': Decimal(0)} for key, value in current['lines'].items()}
    receipts = {}
    for index, receipt in enumerate(p['receipts']):
        if receipt['id'] in receipts or len({line['line_id'] for line in receipt['lines']}) != len(receipt['lines']):
            raise OrderTermsError('验收批次或明细重复，请核对原记录。')
        receipts[receipt['id']] = receipt
        applicable = [change for change in changes if len(change['before_progress']['receipts']) <= index]
        expected = applicable[-1]['id'] if applicable else None
        for line in receipt['lines']:
            if line.get('order_change_id') != expected:
                raise OrderTermsError('验收引用了未生效或过时的订单价格依据。')
            accepted = terms_number(line['accepted'], quantity=True)
            result[line['line_id']]['accepted'] += accepted
            result[line['line_id']]['value'] += accepted * receipt_unit_price(p, receipt, line)
    reversed_quantities = {}
    for name, target in [('returns', 'returned'), ('receipt_corrections', 'corrected')]:
        for event in p.get(name, []):
            receipt = receipts.get(event['receipt_id'])
            if not receipt:
                raise OrderTermsError('退货或更正缺原验收批次。')
            for line in event['lines']:
                original = next((value for value in receipt['lines'] if value['line_id'] == line['line_id']), None)
                if not original:
                    raise OrderTermsError('退货或更正不属于原验收明细。')
                amount = terms_number(line['quantity'], quantity=True)
                key = (receipt['id'], line['line_id'])
                reversed_quantities[key] = reversed_quantities.get(key, Decimal(0)) + amount
                if amount <= 0 or reversed_quantities[key] > Decimal(original['accepted']):
                    raise OrderTermsError('退货或更正超过原批次实收量。')
                result[line['line_id']][target] += amount
                result[line['line_id']]['value'] -= amount * receipt_unit_price(p, receipt, original)
    for event in p['waivers']:
        for line in event['lines']:
            result[line['line_id']]['waived'] += terms_number(line['quantity'], quantity=True)
    for line in result.values():
        line['net'] = line['accepted'] - line['returned'] - line['corrected']
        line['remaining'] = line['ordered'] - line['net'] - line['waived']
        if line['net'] < 0 or line['remaining'] < 0:
            raise OrderTermsError('变更数量低于已验收或已取消事实，请先按实际结果办理。')
    return result


def prospective_total(p, proposed):
    current = weighted_totals(p)
    return terms_money(sum(Decimal(terms_money(current[key]['value'] +
        (terms_number(value['ordered_quantity'], quantity=True) - current[key]['net'] - current[key]['waived'])
        * terms_number(value['future_unit_price']))) for key, value in proposed['lines'].items()))


def validate_order_changes(p):
    """Recompute each independently approved amount from its historical prefix."""
    current_terms(p)
    prefix = []
    for change in applied_changes(p):
        before = {**p, **change['before_progress'], 'order_changes': prefix}
        amount = prospective_total(before, change['proposed_terms'])
        if (change['anticipated_net_value'] != amount
                or (Decimal(amount) > terms_number(p['budget'])
                    and len(change['approval'].get('budget_exception', '').strip()) < 2)):
            raise OrderTermsError('变更预计金额或本人追加预算依据与历史事实不一致。')
        prefix.append(change)


def order_totals(p, legacy):
    if not applied_changes(p):
        if any(line.get('order_change_id') for receipt in p.get('receipts', []) for line in receipt['lines']):
            raise OrderTermsError('变更后验收缺实际变更历史，不能按原订单价格回退。')
        return legacy(p)
    validate_order_changes(p)
    result = weighted_totals(p)
    return {'lines': {key: {name: terms_money(value) if name == 'value' else terms_quantity(value)
        for name, value in line.items()} for key, line in result.items()},
        'accepted_value': terms_money(sum(Decimal(terms_money(line['value'])) for line in result.values()))}


def effective_order_value(p):
    """Legacy total is unchanged until a result actually takes effect."""
    changes = applied_changes(p)
    if not changes:
        return p['order']['total']
    validate_order_changes(p)
    return changes[-1]['anticipated_net_value']


def recorded_change_context(p, originals):
    """Stable current results plus directly verified metadata, never file bytes."""
    changes = applied_changes(p)
    if not changes:
        return None
    validate_order_changes(p)
    def fact(value):
        return {'fact': deepcopy(value),
                'originals': [deepcopy(originals[ref]) for ref in value['evidence_ids']]}
    return {'current_order': {**current_terms(p), 'anticipated_net_value': effective_order_value(p)},
            'order_changes': [{'change': deepcopy(change), **{name: fact(change[name])
                for name in ('proposal', 'approval', 'result')}} for change in changes]}
