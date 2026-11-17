# Copyright 2026 Suruch Chakrapeesirisuk
# SPDX-License-Identifier: Apache-2.0
# Modified 2026-11-04: TypeScript roster.ts port to Python date values and pinned
# local shift snapshots. Original source/license/NOTICE: provenance/hr-workforce.
"""Inclusive day ranges and override -> weekly schedule -> unassigned resolution."""
from dataclasses import dataclass
from datetime import date
from copy import deepcopy


@dataclass(frozen=True)
class DateRange:
    starts_on:date
    ends_on:date|None


def ranges_overlap(a,b):
    return (b.ends_on is None or a.starts_on<=b.ends_on) and (a.ends_on is None or b.starts_on<=a.ends_on)


def find_overlap(candidate,existing):
    return next((item for item in existing if ranges_overlap(candidate,item)),None)


def valid_range(value):return value.ends_on is None or value.starts_on<=value.ends_on


def resolve_day(weekday,override=None,schedule=None):
    if override is not None:
        return {'shift':None if override['is_day_off'] else deepcopy(override['shift']),
            'is_day_off':override['is_day_off'],'source':'override','holiday':override.get('holiday',False)}
    if schedule is not None:
        if weekday in schedule['working_days'] and schedule['shift'] is not None:
            return {'shift':deepcopy(schedule['shift']),'is_day_off':False,'source':'schedule','holiday':False}
        if weekday not in schedule['working_days']:
            return {'shift':None,'is_day_off':True,'source':'schedule','holiday':False}
    return {'shift':None,'is_day_off':False,'source':'none','holiday':False}
