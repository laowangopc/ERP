"""Pure monthly projections over the already filtered attribution snapshot."""
from calendar import monthrange
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

ViewMode = Literal['attribution', 'month_attribution']
KINDS = ('reimbursement', 'purchase')
DIMENSION_LABELS = {'organization': '组织', 'supplier': '供应商', 'project': '项目', 'cost_center': '成本中心'}
MAX_MONTHS = 60
MAX_CELLS = 10000
MONTHLY_NOTE = ('报销和采购分别按业务日期归月，按同一归属对比。所选期间内无符合条件记录的月份补零，仅代表本次已登记资料；'
    '日期未定的原单单列。环比只比较所选范围内连续的完整月份；相应业务有未计入或日期待核对原单时不计算环比。'
    '上月金额为零时列出金额变动，不计算百分比。')


class MonthlyComparisonError(ValueError):
    pass


def money(value):
    return format(value if value else Decimal(0), '.2f')


def empty_totals():
    return {kind: {'count': 0, 'amount': Decimal(0)} for kind in KINDS}


def new_row(group, month, period=None):
    return {**group, 'month': month, 'period': period, **empty_totals(),
            'excluded_by_kind': {kind: 0 for kind in KINDS}, 'excluded_count': 0, 'source_refs': []}


def periods_for(items, bounds):
    observed = sorted({item['source']['business_month'] for item in items if item['source']['business_month']})
    first = bounds['from'][:7] if bounds['from'] else observed[0] if observed else bounds['to'][:7] if bounds['to'] else None
    last = bounds['to'][:7] if bounds['to'] else observed[-1] if observed else first
    if not first or not last:
        return []
    year, month = map(int, first.split('-'))
    last_year, last_month = map(int, last.split('-'))
    length = (last_year - year) * 12 + last_month - month + 1
    if length < 1 or length > MAX_MONTHS:
        raise MonthlyComparisonError('一次最多对比 60 个月，请缩小日期或月份范围后重新查询。')
    periods = []
    for offset in range(length):
        y, m = divmod(year * 12 + month - 1 + offset, 12)
        m += 1
        value = f'{y:04d}-{m:02d}'
        start, end = value + '-01', f'{value}-{monthrange(y, m)[1]:02d}'
        low = max(start, bounds['from']) if bounds['from'] else start
        high = min(end, bounds['to']) if bounds['to'] else end
        periods.append({'month': value, 'from': low, 'to': high, 'whole_month': low == start and high == end})
    return periods


def change(current, previous, kind, undated_count):
    result = {'previous_month': previous['month'] if previous else None,
              'amount_change': None, 'rate_percent': None, 'note': ''}
    if previous is None:
        result['note'] = '所选范围未包含上月'
    elif not current['period']['whole_month'] or not previous['period']['whole_month']:
        result['note'] = '本月或上月未覆盖整月'
    elif undated_count:
        result['note'] = '有业务日期待核对原单'
    elif current['excluded_by_kind'][kind] or previous['excluded_by_kind'][kind]:
        result['note'] = '本月或上月有未计入原单'
    else:
        amount, prior = current[kind]['amount'], previous[kind]['amount']
        result['amount_change'] = money(amount - prior)
        if prior == 0:
            result['note'] = '上月金额为零，不计算百分比'
        else:
            result['rate_percent'] = money(((amount - prior) * 100 / prior).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
            result['note'] = '按本次计入原单与上月比较'
    return result


def monthly_comparison(items, hidden_exclusions, date_exclusions, *, group_by, masters, bounds, totals, selected_group=None):
    scope = [*items, *hidden_exclusions, *date_exclusions]
    periods = periods_for(scope, bounds)
    groups = {}
    if selected_group:
        data = masters[selected_group]['data']
        groups[selected_group] = {'id': selected_group, 'code': data['code'], 'name': data['name']}
    seen = set()
    for item in scope:
        source = item['source']
        key = (source['kind'], source['id'])
        if key in seen:
            raise MonthlyComparisonError('同一原单出现在多处统计范围，请重新查询后核对。')
        seen.add(key)
        ref = item['references'].get(group_by)
        identifier = ref['id'] if ref else 'unassigned'
        data = masters.get(identifier, {}).get('data', {})
        groups.setdefault(identifier, {'id': identifier,
            'code': data.get('code', ref['code']) if ref else '',
            'name': data.get('name', ref['name']) if ref else '未分配'})
    ordered = sorted(groups.values(), key=lambda group: (group['code'].casefold(), group['name'], group['id']))
    if len(ordered) * max(1, len(periods)) > MAX_CELLS:
        raise MonthlyComparisonError('月份和归属组合超过 10000 项，请缩小期间或归属范围后重新查询。')
    rows = {(group['id'], period['month']): new_row(group, period['month'], period)
            for group in ordered for period in periods}
    undated = {group['id']: new_row(group, None) for group in ordered}
    for item in scope:
        source = item['source']
        ref = item['references'].get(group_by)
        identifier = ref['id'] if ref else 'unassigned'
        month = source['business_month']
        row = rows[(identifier, month)] if month else undated[identifier]
        month_included = bool(month and item['included'])
        month_reason = item['excluded_reason']
        if not month and '业务日期待核对' not in month_reason:
            month_reason = '业务日期待核对，未计入任何月份' + ('；' + month_reason if month_reason else '')
        row['source_refs'].append({'kind': source['kind'], 'id': source['id'], 'included': item['included'],
            'month_included': month_included,
            'inclusion_basis': f"按{source['date_basis']} {source['business_date']} 归入 {month}，对应本次{DIMENSION_LABELS[group_by]}归属；{item['inclusion_basis']}" if month_included else '',
            'excluded_reason': month_reason})
        kind = source['kind']
        if item['included']:
            row[kind]['count'] += 1
            row[kind]['amount'] += Decimal(source['amount'])
        else:
            row['excluded_count'] += 1
            row['excluded_by_kind'][kind] += 1
    dated_totals, undated_totals = empty_totals(), empty_totals()
    month_totals = []
    for period in periods:
        total = new_row({'id': 'all', 'code': '', 'name': '当月合计'}, period['month'], period)
        # Sources stay on individual rows, avoiding repeated pointer lists.
        total.pop('source_refs')
        for group in ordered:
            row = rows[(group['id'], period['month'])]
            for kind in KINDS:
                total[kind]['count'] += row[kind]['count']
                total[kind]['amount'] += row[kind]['amount']
                total['excluded_by_kind'][kind] += row['excluded_by_kind'][kind]
            total['excluded_count'] += row['excluded_count']
        for kind in KINDS:
            dated_totals[kind]['count'] += total[kind]['count']
            dated_totals[kind]['amount'] += total[kind]['amount']
        month_totals.append(total)
    for group in ordered:
        unknown = undated[group['id']]
        for kind in KINDS:
            undated_totals[kind]['count'] += unknown[kind]['count']
            undated_totals[kind]['amount'] += unknown[kind]['amount']
        previous = None
        for period in periods:
            row = rows[(group['id'], period['month'])]
            row['zero_filled'] = not row['source_refs']
            row['comparison'] = {kind: change(row, previous, kind,
                unknown[kind]['count'] + unknown['excluded_by_kind'][kind]) for kind in KINDS}
            previous = row
    # Preserve a transparent reconciliation to the pre-existing query totals,
    # including valid, unfiltered records whose business month is not yet known.
    for kind in KINDS:
        if (dated_totals[kind]['count'] + undated_totals[kind]['count'] != totals[kind]['count']
                or dated_totals[kind]['amount'] + undated_totals[kind]['amount'] != Decimal(totals[kind]['amount'])):
            raise MonthlyComparisonError('月度金额与原单汇总未能对应，请重新查询后核对。')
    all_rows = [*rows.values(), *undated.values(), *month_totals]
    for row in all_rows:
        for kind in KINDS:
            row[kind]['amount'] = money(row[kind]['amount'])
    for values in (dated_totals, undated_totals):
        for kind in KINDS:
            values[kind]['amount'] = money(values[kind]['amount'])
    return {'periods': periods, 'groups': ordered, 'rows': list(rows.values()), 'month_totals': month_totals,
            'dated_totals': dated_totals, 'undated_totals': undated_totals,
            'undated_rows': [row for row in undated.values() if row['source_refs']],
            'scope_note': MONTHLY_NOTE,
            'range_basis': '按已选期间及匹配原单确定首末月份，期间内逐月补齐；未限定的边界由匹配原单推导。'}
