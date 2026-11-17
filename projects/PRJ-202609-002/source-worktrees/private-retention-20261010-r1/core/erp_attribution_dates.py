"""Read native business dates and normalize inclusive date/month intersections.

No migration or inference from due dates, system timestamps, orders or payments.
Procurement uses the same first-plan event as the existing purchase summary.
"""
from calendar import monthrange
from datetime import date
import re

from pydantic import field_validator, model_validator

from core.contracts import Input

DATE_FIELDS = ('date_from', 'date_to', 'month_from', 'month_to')
DATE_SCOPE_NOTE = '报销按原申请的报销日期，采购按首次需求登记日期筛选。起止日期及月份均包含边界；同时填写日期和月份时取交集。'


def native_day(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ValueError('invalid day')
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError('noncanonical day')
    return value


class DateFilters(Input):
    date_from: str | None = None
    date_to: str | None = None
    month_from: str | None = None
    month_to: str | None = None

    @field_validator(*DATE_FIELDS, mode='before')
    @classmethod
    def valid_date(cls, value, info):
        if value is None or value == '':
            return None
        try:
            if not isinstance(value, str):
                raise ValueError('not text')
            value = value.strip()
            if info.field_name.startswith('month_'):
                if not re.fullmatch(r'[0-9]{4}-[0-9]{2}', value):
                    raise ValueError('invalid month')
                native_day(value + '-01')
            else:
                native_day(value)
            return value
        except (ValueError, TypeError):
            raise ValueError('请填写有效日期或月份，例如 2026-11-01 或 2026-11。') from None

    @model_validator(mode='after')
    def valid_range(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError('开始日期不能晚于结束日期，请调整查询范围。')
        if self.month_from and self.month_to and self.month_from > self.month_to:
            raise ValueError('开始月份不能晚于结束月份，请调整查询范围。')
        bounds = self.bounds()
        if bounds['from'] and bounds['to'] and bounds['from'] > bounds['to']:
            raise ValueError('日期和月份条件没有交集，请调整查询范围。')
        return self

    def bounds(self):
        lower = [v for v in [self.date_from, self.month_from + '-01' if self.month_from else None] if v]
        upper = [self.date_to] if self.date_to else []
        if self.month_to:
            year, month = map(int, self.month_to.split('-'))
            upper.append(f'{self.month_to}-{monthrange(year, month)[1]:02d}')
        return {'from': max(lower) if lower else None, 'to': min(upper) if upper else None}


def business_date(row):
    """Missing/invalid native dates stay explicit; never manufacture a date."""
    data = row['data']
    if row['kind'] == 'reimbursement':
        basis, source = '报销申请日期', 'facts.submitted_on'
        raw = (data.get('facts') or {}).get('submitted_on')
        problem = '原单报销申请日期待补齐，请打开原记录核对。'
    else:
        basis, source = '采购日期（首次需求登记日期）', 'procurement.history[0].occurred_on'
        raw = None
        problem = '原单首次采购需求登记日期待补齐，请打开原记录核对。'
        procurement = data.get('procurement') or {}
        if procurement and isinstance(procurement, dict):
            plans, events = procurement.get('plans'), procurement.get('history')
            if (isinstance(plans, list) and plans and isinstance(plans[0], dict)
                    and isinstance(events, list) and events and isinstance(events[0], dict)
                    and plans[0].get('revision') == 1 and events[0].get('action') == 'plan'
                    and isinstance(plans[0].get('actor'), str)
                    and plans[0]['actor'] == events[0].get('actor')
                    and isinstance(plans[0].get('evidence_ids'), list)
                    and plans[0]['evidence_ids'] == events[0].get('evidence_ids')):
                raw = events[0].get('occurred_on')
            else:
                problem = '原单首次采购需求与办理历史未能对应，请打开原记录核对采购日期。'
        elif procurement:
            problem = '原单采购需求资料无法读取，请打开原记录核对采购日期。'
    try:
        day = native_day(raw)
    except (ValueError, TypeError):
        day = None
        if raw is not None and raw != '':
            problem = '原单业务日期格式不正确，请打开原记录核对。'
    return {'business_date': day, 'business_month': day[:7] if day else None,
            'date_basis': basis, 'date_source': source, 'date_problem': '' if day else problem}
