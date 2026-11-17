"""Uncertain calendar durations never become invented zero-hour samples."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

from fastapi.testclient import TestClient
import pytest

from core.workflow_metrics import _hours, execution_metrics
from tests.test_workflows import action, case, complete, template

NOW = datetime(2026, 10, 8, 12, tzinfo=timezone.utc)
START = '2026-10-08T08:00:00+00:00'
END = NOW.isoformat()


def record(identifier='case-1', *, status='completed', start=START, end=END,
           revision=1, history=None):
    return {'id': identifier, 'version': 7, 'data': {
        'title': '合成时间核对 ' + identifier, 'status': status,
        'template_id': 'template-' + str(revision), 'template_revision': revision,
        'definition': {'code': 'TIME-01', 'name': '本人流程时间核对'},
        'created_at': start, 'closed_at': end if status == 'completed' else None,
        'history': history if history is not None else (
            [{'action': 'cancel', 'at': end}] if status == 'cancelled' and end else []),
        'steps': {},
    }}


def metrics(*rows, **kwargs):
    return execution_metrics('admin', list(rows), [], [], now=NOW, **kwargs)


@pytest.mark.parametrize('start,end,expected', [
    (END, START, None),
    ('not-a-time', END, None), (START, 'not-a-time', None),
    (None, END, None), ('', END, None), (START, None, None),
    (START, '', None), ('2026-02-30T08:00:00Z', END, None),
    (START, END, 4.0), (END, END, 0.0),
    ('2026-10-08T16:00:00+08:00', END, 4.0),
    ('2026-10-08T07:00:00-01:00', END, 4.0),
    ('2026-10-08T08:00:00', '2026-10-08T12:00:00', 4.0),
    (START, datetime(2026, 10, 8, 12), 4.0),
])
def test_hours_distinguish_unknown_from_genuine_zero(start, end, expected):
    assert _hours(start, end) == expected


@pytest.mark.parametrize('status,start,end,reason', [
    ('completed', END, START, 'end_before_start'),
    ('cancelled', END, START, 'end_before_start'),
    ('active', '2026-10-09T08:00:00Z', END, 'end_before_start'),
    ('paused', '2026-10-09T08:00:00Z', END, 'end_before_start'),
    ('completed', 'not-a-time', END, 'invalid_timestamp'),
    ('completed', START, 'not-a-time', 'invalid_timestamp'),
    ('completed', None, END, 'missing_start'),
    ('completed', '', END, 'missing_start'),
    ('completed', START, None, 'missing_end'),
    ('cancelled', START, None, 'missing_end'),
])
def test_incomplete_or_inconsistent_times_keep_case_and_exclude_duration(status, start, end, reason):
    row = record(status=status, start=start, end=end)
    original = deepcopy(row)
    report = metrics(row)
    assert row == original, 'Review must not repair, sort or rewrite source records'
    assert report['total'] == report[status] == 1
    insight = report['case_insights'][0]
    assert insight['case_id'] == row['id']
    assert insight['created_at'] == start and insight['closed_at'] == row['data']['closed_at']
    assert insight['elapsed_calendar_hours'] is None
    assert insight['duration_available'] is False and insight['duration_issue'] == reason
    assert '办理时间需核对' in insight['exception_flags']
    assert report['duration']['unavailable_cases'] == 1
    assert report['duration']['unavailable_case_ids'] == [row['id']]
    assert report['duration']['average_completed_calendar_hours'] is None
    assert report['duration']['longest_ongoing_calendar_hours'] is None
    assert report['by_template'][0]['case_ids'] == [row['id']]
    assert report['by_template'][0]['unavailable_duration_cases'] == 1


def test_mixed_samples_count_every_case_but_only_average_reliable_times():
    rows = [record('four-hours'), record('real-zero', start=END),
            record('backwards', start=END, end=START),
            record('missing-close', end=None, revision=2)]
    report = metrics(*rows)
    duration = report['duration']
    assert report['completed'] == duration['completed_cases'] == 4
    assert duration['completed_duration_samples'] == 2
    assert duration['unavailable_completed_cases'] == 2
    assert duration['average_completed_calendar_hours'] == 2.0
    assert duration['median_completed_calendar_hours'] == 2.0
    assert duration['unavailable_case_ids'] == ['backwards', 'missing-close']
    first, second = report['by_template']
    assert first['case_count'] == first['completed'] == 3
    assert first['completed_duration_samples'] == 2 and first['unavailable_completed_cases'] == 1
    assert first['average_completed_calendar_hours'] == 2.0
    assert second['case_ids'] == ['missing-close']
    assert second['completed'] == 1 and second['completed_duration_samples'] == 0
    assert second['average_completed_calendar_hours'] is None


def test_all_unknown_samples_do_not_claim_zero_and_empty_snapshot_is_distinct():
    bad = metrics(record('bad-date', start='unavailable'), record('missing-end', end=None))
    assert bad['duration']['completed_cases'] == 2
    assert bad['duration']['completed_duration_samples'] == 0
    assert bad['duration']['unavailable_completed_cases'] == 2
    assert bad['duration']['average_completed_calendar_hours'] is None
    empty = metrics()
    assert empty['total'] == empty['duration']['completed_cases'] == 0
    assert empty['duration']['unavailable_cases'] == 0
    assert empty['duration']['unavailable_case_ids'] == []
    assert empty['duration']['average_completed_calendar_hours'] is None


@pytest.mark.parametrize('status', ['active', 'paused'])
def test_ongoing_max_ignores_unknown_time_but_keeps_pause_count(status):
    report = metrics(record('valid', status=status),
                     record('invalid', status=status, start='2026-10-09T00:00:00Z'))
    assert report[status] == report['duration']['ongoing_cases'] == 2
    assert report['duration']['ongoing_duration_samples'] == 1
    assert report['duration']['unavailable_ongoing_cases'] == 1
    assert report['duration']['longest_ongoing_calendar_hours'] == 4.0
    if status == 'paused':
        assert report['exceptions']['paused_cases'] == 2
        assert '办理已暂停' in report['case_insights'][1]['exception_flags']


@pytest.mark.parametrize('last_time,reason', [
    ('2026-10-08T09:00:00Z', 'history_time_order'),
    ('not-a-time', 'invalid_timestamp'),
    (None, 'invalid_timestamp'),
])
def test_history_time_problem_does_not_get_sorted_away(last_time, reason):
    history = [{'action': 'pause', 'at': '2026-10-08T10:00:00Z'},
               {'action': 'reopen', 'at': last_time}]
    row = record(history=history)
    original = deepcopy(row)
    report = metrics(row)
    assert row == original
    insight = report['case_insights'][0]
    assert insight['elapsed_calendar_hours'] is None and insight['duration_issue'] == reason
    assert insight['history_refs'] == [dict(history_index=i, **entry) for i, entry in enumerate(history)]
    assert report['activity']['pause_events'] == report['activity']['return_events'] == 1


@pytest.mark.parametrize('status', ['active', 'paused', 'completed', 'cancelled'])
def test_history_cannot_extend_beyond_current_or_terminal_time(status):
    history = [{'action':'pause', 'at':'2026-10-08T13:00:00Z'}]
    if status == 'cancelled':
        # Deliberately inconsistent legacy sequence; last cancel is at noon.
        history.insert(0, {'action':'cancel', 'at':END})
    row = record(status=status, history=history)
    original = deepcopy(row)
    report = metrics(row)
    insight = report['case_insights'][0]
    assert insight['elapsed_calendar_hours'] is None
    assert insight['duration_issue'] == 'history_time_order'
    assert report['duration']['unavailable_case_ids'] == [row['id']]
    assert row == original


def test_last_cancel_time_is_used_and_real_zero_history_remains_valid():
    cancelled = record(status='cancelled', history=[
        {'action': 'cancel', 'at': '2026-10-08T09:00:00Z'},
        {'action': 'reopen', 'at': '2026-10-08T10:00:00Z'},
        {'action': 'cancel', 'at': '2026-10-08T11:00:00Z'},
    ])
    report = metrics(cancelled)
    assert report['case_insights'][0]['elapsed_calendar_hours'] == 3.0
    assert report['duration']['completed_cases'] == 0
    zero = metrics(record(start=END, history=[{'action': 'pause', 'at': END}, {'action': 'close', 'at': END}]))
    assert zero['case_insights'][0]['duration_available'] is True
    assert zero['case_insights'][0]['exception_flags'] == []
    assert zero['duration']['completed_duration_samples'] == 1
    assert zero['duration']['average_completed_calendar_hours'] == 0.0


def test_time_issue_keeps_feedback_exception_overdue_and_original_refs():
    row = record(start=END, end=START)
    row['business_check'] = {'stale_steps': ['review']}
    feedback = [{'id':'feedback-1', 'data':{'status':'open', 'template_id':'template-1',
                 'template_revision':1, 'case_id':row['id']}}]
    incidents = [{'id':'incident-1', 'data':{'case_id':row['id'], 'template_id':'template-1',
                 'template_revision':1, 'kind':'blocked', 'status':'retry_pending',
                 'attempts':[{'note':'仅合成核对'}], 'history':[]}}]
    tasks = [{'overdue':True, 'case_id':row['id']}]
    report = execution_metrics('admin', [row], tasks, feedback, incidents, now=NOW)
    insight = report['case_insights'][0]
    assert insight['elapsed_calendar_hours'] is None
    assert set(insight['exception_flags']) == {'关联业务结果待重核', '有逾期步骤', '有未解决异常', '办理时间需核对'}
    assert insight['open_feedback'] == insight['open_incidents'] == insight['overdue_steps'] == 1
    assert insight['incident_refs'][0]['incident_id'] == 'incident-1'
    assert report['feedback'] == feedback
    assert report['exceptions']['workflow_incidents']['external_action_performed'] == 0


def business_snapshot(app):
    result = {}
    for domain, engine in app.state.workflows.items():
        with engine.store.connect() as db:
            result[domain] = list(db.iterdump())
    return result


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
@pytest.mark.parametrize('start,end', [
    (END, START), ('not-a-time', END), (START, None),
])
def test_actual_metrics_api_is_read_only_and_domain_local_when_time_is_bad(client, setup, domain, start, end):
    base = '/api/workflows/' + domain
    spec = {'code':'TIME-API', 'name':'合成时间核对', 'purpose':'只验证时间统计与隔离',
            'materials':[], 'steps':[{'key':'check', 'title':'人工核对', 'instructions':'核对合成依据'}]}
    t = template(client, base, spec=spec)
    valid = action(client, complete(client, case(client, t, base), 'check', base), 'close', base)
    damaged = action(client, complete(client, case(client, t, base), 'check', base), 'close', base)
    store = setup[1].state.workflows[domain].store
    valid_end = valid['data']['closed_at']
    valid_start = (datetime.fromisoformat(valid_end) - timedelta(hours=4)).isoformat()
    for row, created, closed in [(valid, valid_start, valid_end), (damaged, start, end)]:
        # Deliberately damaged legacy timestamps in an isolated synthetic fixture,
        # not a product mutation route or evidence-generation workaround.
        data = deepcopy(row['data'])
        data.update(created_at=created, closed_at=closed)
        with store.connect() as db:
            db.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(data, ensure_ascii=False), row['id']))
    before = business_snapshot(setup[1])
    response = client.get(base + '/metrics')
    assert response.status_code == 200, response.text
    report = response.json()
    assert report['domain'] == domain and report['completed'] == report['total'] == 2
    assert report['duration']['completed_cases'] == 2
    assert report['duration']['completed_duration_samples'] == 1
    assert report['duration']['average_completed_calendar_hours'] == 4.0
    assert report['duration']['unavailable_case_ids'] == [damaged['id']]
    assert set(report['by_template'][0]['case_ids']) == {valid['id'], damaged['id']}
    assert store.get(damaged['id'])['version'] == damaged['version']
    assert store.get(damaged['id'])['data']['created_at'] == start
    assert store.get(damaged['id'])['data']['closed_at'] == end
    for other in {'finance', 'legal', 'people', 'admin'} - {domain}:
        separate = client.get('/api/workflows/' + other + '/metrics')
        assert separate.status_code == 200
        assert separate.json()['total'] == 0 and separate.json()['case_insights'] == []
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    assert outsider.get(base + '/metrics').status_code == 401
    assert business_snapshot(setup[1]) == before
