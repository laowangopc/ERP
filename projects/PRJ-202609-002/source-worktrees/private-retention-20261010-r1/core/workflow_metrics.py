"""Traceable SOP execution aggregates over a single domain snapshot.

These are operational signals, not a claim that a business action happened.
Each aggregate can be followed back to a case or version-pinned feedback row.
"""

from __future__ import annotations

from datetime import datetime, timezone
from statistics import mean, median


STATES = ('active', 'paused', 'completed', 'cancelled')


def _instant(value: str | datetime) -> datetime:
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return result if result.tzinfo else result.replace(tzinfo=timezone.utc)


def _hours(start: str | datetime | None, end: str | datetime | None) -> float | None:
    try:
        seconds = (_instant(end) - _instant(start)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    # Unknown or inconsistent time is not a genuine zero-hour observation.
    return round(seconds / 3600, 2) if seconds >= 0 else None


def _elapsed(data: dict, now: datetime) -> tuple[float | None, str | None]:
    start = data.get('created_at')
    if not start:
        return None, 'missing_start'
    if data['status'] == 'completed':
        end = data.get('closed_at')
    elif data['status'] == 'cancelled':
        end = next((entry.get('at') for entry in reversed(data['history'])
                    if entry['action'] == 'cancel'), None)
    else:
        end = now
    if not end:
        return None, 'missing_end'
    try:
        begin, finish = _instant(start), _instant(end)
        if finish < begin:
            return None, 'end_before_start'
        # Source list order is authoritative. Do not sort away clock changes
        # or invent replacement times; preserve the full record for review.
        previous = begin
        for index, entry in enumerate(data['history']):
            instant = _instant(entry.get('at'))
            if instant < previous:
                return None, 'history_time_order'
            # The close command stores closed_at before writing its final
            # audit entry in the same transaction. That one later audit stamp
            # is not another business event. Other events cannot be after
            # the terminal time (or after now for an ongoing case).
            closing_audit = (data['status'] == 'completed' and entry['action'] == 'close'
                             and index == len(data['history']) - 1)
            if instant > finish and not closing_audit:
                return None, 'history_time_order'
            previous = instant
    except (TypeError, ValueError, OverflowError):
        return None, 'invalid_timestamp'
    return _hours(begin, finish), None


def _correction(history: dict) -> bool:
    action = history['action']
    if action == 'materials.updated':
        return any(value for value in history.get('previous', {}).values())
    if action == 'attachment.uploaded':
        return bool(history.get('previous_id'))
    if action == 'binding.updated':
        return bool(history.get('previous'))
    return action == 'deadline.changed' and history.get('previous') != history.get('due')


def execution_metrics(domain: str, rows: list[dict], tasks: list[dict],
                      feedback: list[dict], incidents: list[dict] | None = None,
                      *, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    incidents = incidents or []
    overdue_by_case = {}
    for task in tasks:
        if task['overdue']:
            overdue_by_case[task['case_id']] = overdue_by_case.get(task['case_id'], 0) + 1
    open_feedback_by_template = {}
    open_feedback_by_case = {}
    for item in feedback:
        if item['data']['status'] != 'open':
            continue
        key = (item['data']['template_id'], item['data']['template_revision'])
        open_feedback_by_template[key] = open_feedback_by_template.get(key, 0) + 1
        case_id = item['data']['case_id']
        open_feedback_by_case[case_id] = open_feedback_by_case.get(case_id, 0) + 1

    # Exception records are deliberately summarized rather than replayed here.
    # The incident endpoint and case export remain the source for full notes and
    # evidence; review metrics only expose bounded counts and audit references.
    incidents_by_case = {}
    incidents_by_template = {}
    incident_status_counts = {status: 0 for status in ('open', 'retry_pending', 'human_takeover', 'resolved')}
    incident_kind_counts = {}
    retry_requests = 0
    takeover_events = 0
    for item in incidents:
        data = item.get('data', item)
        case_id = data.get('case_id')
        if not case_id:
            continue
        incidents_by_case.setdefault(case_id, []).append(item)
        template_key = (data.get('template_id'), data.get('template_revision'))
        incidents_by_template.setdefault(template_key, []).append(item)
        status = data.get('status')
        if status in incident_status_counts:
            incident_status_counts[status] += 1
        kind = data.get('kind')
        if kind:
            incident_kind_counts[kind] = incident_kind_counts.get(kind, 0) + 1
        retry_requests += len(data.get('attempts') or [])
        takeover_events += sum(entry.get('action') == 'takeover'
                               for entry in data.get('history') or [])

    def incident_summary(case_incidents):
        statuses = {status: 0 for status in incident_status_counts}
        retry_count = 0
        takeover_count = 0
        refs = []
        for item in case_incidents:
            data = item.get('data', item)
            status = data.get('status')
            if status in statuses:
                statuses[status] += 1
            retry_count += len(data.get('attempts') or [])
            takeover_count += sum(entry.get('action') == 'takeover'
                                  for entry in data.get('history') or [])
            refs.append({
                'incident_id': item.get('id'), 'kind': data.get('kind'),
                'status': status, 'step': data.get('step'),
                'attempts': len(data.get('attempts') or []),
                'created_at': data.get('created_at'),
                'last_action': data.get('last_action'),
            })
        unresolved = sum(statuses[status] for status in ('open', 'retry_pending', 'human_takeover'))
        return {
            'incident_count': len(case_incidents),
            'open_incidents': unresolved,
            'resolved_incidents': statuses['resolved'],
            'retry_attempts': retry_count,
            'human_takeovers': takeover_count,
            'incident_refs': refs,
        }

    insights = []
    versions = {}
    for row in rows:
        data = row['data']
        history = data['history']
        events = [{'history_index': index, 'action': entry['action'], 'at': entry['at']}
                  for index, entry in enumerate(history)
                  if entry['action'] in {'reopen_step', 'reopen', 'pause', 'cancel'} or _correction(entry)]
        returns = sum(entry['action'] in {'reopen_step', 'reopen'} for entry in history)
        corrections = sum(_correction(entry) for entry in history)
        invalidated = sum(bool(entry.get('invalidated_by')) for step in data['steps'].values()
                          for entry in step['history'])
        stale = bool(row.get('business_check', {}).get('stale_steps'))
        flags = (["办理已暂停"] if data['status'] == 'paused' else [])
        if data['status'] == 'cancelled':
            flags.append('办理已取消')
        if stale:
            flags.append('关联业务结果待重核')
        if overdue_by_case.get(row['id']):
            flags.append('有逾期步骤')
        incident_data = incident_summary(incidents_by_case.get(row['id'], []))
        if incident_data['open_incidents']:
            flags.append('有未解决异常')
        elapsed, duration_issue = _elapsed(data, now)
        if duration_issue:
            flags.append('办理时间需核对')
        insight = {
            'case_id': row['id'], 'title': data['title'], 'status': data['status'],
            'template_id': data['template_id'], 'template_code': data['definition']['code'],
            'template_name': data['definition']['name'], 'template_revision': data['template_revision'],
            'created_at': data['created_at'], 'closed_at': data['closed_at'],
            'elapsed_calendar_hours': elapsed, 'duration_available': duration_issue is None,
            'duration_issue': duration_issue, 'return_events': returns,
            'invalidated_steps': invalidated, 'manual_corrections': corrections,
            'exception_flags': flags, 'overdue_steps': overdue_by_case.get(row['id'], 0),
            'open_feedback': open_feedback_by_case.get(row['id'], 0), 'history_refs': events,
        }
        insight.update(incident_data)
        insights.append(insight)
        key = (data['template_id'], data['template_revision'])
        version = versions.setdefault(key, {
            'template_id': key[0], 'template_code': data['definition']['code'],
            'template_name': data['definition']['name'], 'template_revision': key[1],
            'case_ids': [], 'active': 0, 'paused': 0, 'completed': 0,
            'cancelled': 0, 'return_events': 0, 'manual_corrections': 0,
            'completed_hours': [], 'unavailable_duration_cases': 0,
            'unavailable_completed_cases': 0,
            'open_feedback': open_feedback_by_template.get(key, 0),
            'incident_count': 0, 'open_incidents': 0, 'resolved_incidents': 0,
            'retry_attempts': 0, 'human_takeovers': 0,
        })
        version['case_ids'].append(row['id'])
        version[data['status']] += 1
        version['return_events'] += returns
        version['manual_corrections'] += corrections
        template_incidents = incidents_by_template.get(key, [])
        template_incident_data = incident_summary(template_incidents)
        version['incident_count'] = template_incident_data['incident_count']
        version['open_incidents'] = template_incident_data['open_incidents']
        version['resolved_incidents'] = template_incident_data['resolved_incidents']
        version['retry_attempts'] = template_incident_data['retry_attempts']
        version['human_takeovers'] = template_incident_data['human_takeovers']
        if elapsed is None:
            version['unavailable_duration_cases'] += 1
            if data['status'] == 'completed':
                version['unavailable_completed_cases'] += 1
        elif data['status'] == 'completed':
            version['completed_hours'].append(elapsed)

    by_template = []
    for version in versions.values():
        durations = version.pop('completed_hours')
        version['case_count'] = len(version['case_ids'])
        version['completed_duration_samples'] = len(durations)
        version['average_completed_calendar_hours'] = round(mean(durations), 2) if durations else None
        by_template.append(version)
    by_template.sort(key=lambda item: (item['template_code'], item['template_revision']))
    completed_cases = [item for item in insights if item['status'] == 'completed']
    ongoing_cases = [item for item in insights if item['status'] in {'active', 'paused'}]
    completed = [item['elapsed_calendar_hours'] for item in completed_cases
                 if item['elapsed_calendar_hours'] is not None]
    ongoing = [item['elapsed_calendar_hours'] for item in ongoing_cases
               if item['elapsed_calendar_hours'] is not None]
    unavailable = [item['case_id'] for item in insights if item['elapsed_calendar_hours'] is None]
    result = {state: sum(item['status'] == state for item in insights) for state in STATES}
    result.update({
        'domain': domain, 'generated_at': now.isoformat(), 'total': len(insights),
        'pending_steps': len(tasks), 'overdue_steps': sum(task['overdue'] for task in tasks),
        'reopened_steps': sum(entry['action'] == 'reopen_step' for row in rows
                              for entry in row['data']['history']),
        'duration': {
            'basis': '日历时间；在办含暂停时间，结案截至最后结案时间',
            'completed_cases': len(completed_cases),
            'completed_duration_samples': len(completed),
            'unavailable_completed_cases': len(completed_cases) - len(completed),
            'ongoing_cases': len(ongoing_cases),
            'ongoing_duration_samples': len(ongoing),
            'unavailable_ongoing_cases': len(ongoing_cases) - len(ongoing),
            'unavailable_cases': len(unavailable), 'unavailable_case_ids': unavailable,
            'exclusion_basis': '时间缺失、无效或先后不一致的记录不计入历时；办理次数和历史依据仍保留',
            'average_completed_calendar_hours': round(mean(completed), 2) if completed else None,
            'median_completed_calendar_hours': round(median(completed), 2) if completed else None,
            'longest_ongoing_calendar_hours': max(ongoing) if ongoing else None,
        },
        'activity': {
            'return_events': sum(item['return_events'] for item in insights),
            'invalidated_steps': sum(item['invalidated_steps'] for item in insights),
            'manual_corrections': sum(item['manual_corrections'] for item in insights),
            'pause_events': sum(entry['action'] == 'pause' for row in rows
                                for entry in row['data']['history']),
            'cancel_events': sum(entry['action'] == 'cancel' for row in rows
                                 for entry in row['data']['history']),
        },
        'exceptions': {
            'paused_cases': sum(item['status'] == 'paused' for item in insights),
            'cancelled_cases': sum(item['status'] == 'cancelled' for item in insights),
            'stale_business_cases': sum('关联业务结果待重核' in item['exception_flags'] for item in insights),
            'overdue_cases': len(overdue_by_case),
            'workflow_incidents': {
                'total': len(incidents),
                'unresolved': sum(incident_status_counts[status]
                                  for status in ('open', 'retry_pending', 'human_takeover')),
                'retry_pending': incident_status_counts['retry_pending'],
                'human_takeover': incident_status_counts['human_takeover'],
                'resolved': incident_status_counts['resolved'],
                'retry_requests': retry_requests,
                'takeover_events': takeover_events,
                'by_status': incident_status_counts,
                'by_kind': incident_kind_counts,
                'external_action_performed': 0,
            },
        },
        'feedback_counts': {status: sum(row['data']['status'] == status for row in feedback)
                            for status in ('open', 'resolved', 'dismissed')},
        'by_template': by_template, 'case_insights': insights, 'feedback': feedback,
    })
    return result
