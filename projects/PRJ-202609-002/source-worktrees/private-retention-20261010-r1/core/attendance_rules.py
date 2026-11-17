# Copyright 2026 Suruch Chakrapeesirisuk
# SPDX-License-Identifier: Apache-2.0
# Modified 2026-11-04: Python port of selected daily attendance/late/early/empty
# rules from Cwork attendance-calculator.ts (pinned under provenance/hr-workforce).
# Changes: paired sessions, explicit anomalies, no missing-shift 480-minute
# default, floor total elapsed seconds, explicit break basis and leave windows.
"""Pure daily facts. No writes, clock/device assertions, pay or statutory rates."""
from datetime import datetime,timedelta,time,timezone
from decimal import Decimal

UTC=timezone.utc


def zone(name):
    if name not in {'UTC+08:00','UTC'}:raise ValueError('unsupported attendance timezone')
    return timezone(timedelta(hours=8 if name=='UTC+08:00' else 0))


def instant(value):
    result=datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None or result.utcoffset() is None:raise ValueError('aware instant required')
    return result.astimezone(UTC)


def iso(value):return value.astimezone(UTC).isoformat()


def microseconds(start,end):
    value=end-start
    return max(0,(value.days*86400+value.seconds)*1000000+value.microseconds)


def expected_window(work_date,shift):
    fields=shift['data']['fields']
    tz=zone(fields['timezone'])
    start=datetime.combine(work_date,time.fromisoformat(fields['starts_at']),tz)
    end=datetime.combine(work_date+timedelta(days=int(fields['crosses_midnight'])),time.fromisoformat(fields['ends_at']),tz)
    return start.astimezone(UTC),end.astimezone(UTC)


def derive(work_date,roster,punches,*,break_mode,leave_days='0',leave_windows=(),closed=False):
    ordered=sorted(punches,key=lambda p:(instant(p['occurred_at']),p['id']))
    shift=roster['shift'];f=shift['data']['fields'] if shift else None
    issues=[];notices=[];segments=[];chunks=[];breaks=[];opened=None;part=None;pause=None
    seen_stamps=set();first_in=None;last_out=None;session_break=0
    for punch in ordered:
        at=instant(punch['occurred_at']);kind=punch['type']
        if at in seen_stamps:issues.append('simultaneous_events')
        seen_stamps.add(at)
        if kind=='CLOCK_IN':
            if first_in is None:first_in=at
            if opened is not None:issues.append('duplicate_clock_in');continue
            opened=at;part=at;pause=None;session_break=0
        elif kind=='BREAK_START':
            if opened is None or pause is not None:issues.append('invalid_break_start');continue
            if part is not None and at>part:chunks.append((part,at))
            pause=at;part=None
        elif kind=='BREAK_END':
            if opened is None or pause is None:issues.append('orphan_break_end');continue
            if at<=pause:issues.append('invalid_break_duration')
            session_break+=microseconds(pause,at);breaks.append((pause,at));pause=None;part=at
        elif kind=='CLOCK_OUT':
            last_out=at
            if opened is None:issues.append('orphan_clock_out');continue
            if pause is not None:issues.append('unclosed_break')
            elif part is not None and at>part:chunks.append((part,at))
            if at<=opened:issues.append('invalid_session_duration')
            segments.append({'starts_at':iso(opened),'ends_at':iso(at),
                'gross_microseconds':microseconds(opened,at),'explicit_break_microseconds':session_break})
            opened=None;part=None;pause=None;session_break=0
        else:issues.append('unknown_punch_type')
    if opened is not None:issues.append('missing_clock_out' if closed else 'open_session')
    if pause is not None:issues.append('unclosed_break')
    if ordered and first_in is None:issues.append('missing_clock_in')
    gross=sum(s['gross_microseconds'] for s in segments)
    explicit=sum(s['explicit_break_microseconds'] for s in segments)
    gap=sum(microseconds(instant(a['ends_at']),instant(b['starts_at'])) for a,b in zip(segments,segments[1:]))
    configured=0
    if break_mode=='recorded_or_shift' and len(segments)==1 and not breaks and f:
        configured=f['break_minutes']*60*1000000
        if configured:notices.append('configured_break_deducted')
    elif break_mode not in {'recorded_only','recorded_or_shift'}:issues.append('unknown_break_basis')
    deducted=explicit+configured
    if deducted>gross:issues.append('break_exceeds_sessions')
    worked=max(0,gross-deducted)
    fraction=Decimal(str(leave_days))
    windows=[(instant(x['starts_at']),instant(x['ends_at'])) for x in leave_windows]
    if fraction>=1 and worked>0:issues.append('leave_work_overlap')
    elif any(max(a,c)<min(b,d) for a,b in chunks for c,d in windows):issues.append('leave_work_overlap')
    late=early=0;standard=f['standard_minutes']*60 if f else None
    if f:
        expected_start,expected_end=expected_window(work_date,shift)
        for a,b in sorted(windows):
            if a<=expected_start<b:expected_start=b
        for a,b in sorted(windows,reverse=True):
            if a<expected_end<=b:expected_end=a
        fixed=not f['is_flexible'] and not roster['is_day_off'] and not roster['holiday'] and fraction<1 and expected_start<expected_end
        if fixed and first_in is not None:late=max(0,int((first_in-expected_start).total_seconds()//60)-f['grace_in_minutes'])
        if fixed and last_out is not None:early=max(0,int((expected_end-last_out).total_seconds()//60)-f['grace_out_minutes'])
    if roster['source'] in {'none','outside_employment'} or not f and not roster['is_day_off'] and not roster['holiday']:
        issues.append('unassigned_shift')
    worked_seconds=worked//1000000
    expected_seconds=int(Decimal(standard)*(Decimal(1)-min(fraction,Decimal(1)))) if standard is not None and not roster['is_day_off'] and not roster['holiday'] else 0
    shortage=max(0,expected_seconds-worked_seconds)
    if not ordered:
        if roster['source'] in {'none','outside_employment'}:status='unassigned'
        elif roster['holiday']:status='holiday'
        elif roster['is_day_off']:status='day_off'
        elif fraction>=1:status='on_leave'
        else:status='not_started';issues.append('missing_punches')
    elif issues:status='open' if not closed and set(issues)<={'open_session','unclosed_break'} else 'incomplete'
    elif roster['holiday']:status='holiday_worked'
    elif roster['is_day_off']:status='day_off_worked'
    elif late and early:status='late_and_early'
    elif late:status='late'
    elif early:status='early_leave'
    elif shortage:status='short_hours'
    else:status='present'
    overtime=(worked_seconds if roster['is_day_off'] or roster['holiday'] else max(0,worked_seconds-standard)) if standard is not None or roster['is_day_off'] or roster['holiday'] else None
    return {'status':status,'first_in':iso(first_in) if first_in else None,'last_out':iso(last_out) if last_out else None,
        'gross_seconds':gross//1000000,'worked_seconds':worked_seconds,'worked_minutes':worked_seconds//60,
        'explicit_break_seconds':explicit//1000000,'configured_break_seconds':configured//1000000,'inter_session_gap_seconds':gap//1000000,
        'late_minutes':late,'early_leave_minutes':early,'short_seconds':shortage,
        'candidate_overtime_seconds':overtime,'leave_days':str(fraction),'sessions':segments,
        'issues':sorted(set(issues)),'notices':notices,'minute_basis':'floor_total_seconds','payroll_entitlement_calculated':False}
