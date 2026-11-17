"""Real domain transactions: old backlogs cannot starve later owner rules."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from app import create_app
from core.workflow_recurring import ScheduleCreate, ScheduleAction
from tests.conftest import PASSWORD
from tests.test_workflow_recurring import recurring, template, key


DOMAINS = ('finance', 'legal', 'people', 'admin')


def enabled(service, tpl, name, **changes):
    settings = dict(key=key(), template_id=tpl['id'], name=name,
                    responsible='合成负责人', cadence='daily', interval=1,
                    start_on='2020-01-01', max_runs=10000, synthetic=True)
    settings.update(changes)
    row = service.create(ScheduleCreate(**settings), 'admin')
    return service.act(row['id'], ScheduleAction(
        key=key(), version=row['version'], action='activate', confirmed=True,
        note='本人核对合成周期规则'), 'admin')


@pytest.mark.parametrize('domain', DOMAINS)
def test_old_daily_backlog_does_not_block_current_monthly_rule(recurring, domain):
    client, app, _, _ = recurring
    service = app.state.workflow_schedules[domain]
    tpl = template(client, domain)
    old = enabled(service, tpl, '多年积压核对')
    current = enabled(service, tpl, '本月独立核对', cadence='monthly',
                      start_on='2026-09-01', max_runs=12)
    assert service.advance() == 32
    current_periods = service.periods(current['id'])
    assert len(current_periods) == 1
    assert current_periods[0]['data']['due'] == '2026-09-01'
    assert len(service.periods(old['id'])) == 31
    assert app.state.workflows[domain].cases() == []
    assert service.advance() == 32
    assert service.periods(current['id']) == current_periods


@pytest.mark.parametrize('domain', DOMAINS)
def test_all_hundred_rules_receive_a_turn_across_persisted_batches(recurring, domain):
    client, app, root, clock = recurring
    service = app.state.workflow_schedules[domain]
    tpl = template(client, domain)
    rules = [enabled(service, tpl, f'合成周期事项-{index:03d}') for index in range(100)]
    assert service.advance() == 32
    restarted = create_app(root, password=PASSWORD, today=lambda: clock[0])
    other = restarted.state.workflow_schedules[domain]
    assert other.advance() == 32
    assert service.advance() == 32
    assert other.advance() == 32
    groups = [other.periods(row['id']) for row in rules]
    assert all(len(rows) >= 1 for rows in groups), 'Every enabled rule must receive a bounded turn'
    assert sum(len(rows) for rows in groups) == 128
    assert max(map(len, groups)) - min(map(len, groups)) <= 1
    assert all([p['data']['index'] for p in rows] == list(range(len(rows))) for rows in groups)
    assert all(len({p['data']['due'] for p in rows}) == len(rows) for rows in groups)
    assert all(p['data']['case_id'] is None and p['data']['status'] == 'waiting'
               and 'materials' not in p['data'] and 'subject_id' not in p['data']
               for rows in groups for p in rows)
    assert restarted.state.workflows[domain].cases() == []


@pytest.mark.parametrize('domain', DOMAINS)
def test_two_engines_share_fairness_and_never_duplicate_periods(recurring, domain):
    client, app, root, clock = recurring
    service = app.state.workflow_schedules[domain]
    tpl = template(client, domain)
    rules = [enabled(service, tpl, f'并发合成规则-{index:03d}') for index in range(40)]
    other = create_app(root, password=PASSWORD, today=lambda: clock[0]).state.workflow_schedules[domain]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda engine: engine.advance(), (service, other)))
    assert results == [32, 32]
    groups = [service.periods(row['id']) for row in rules]
    assert all(rows for rows in groups)
    assert sum(len(rows) for rows in groups) == 64
    assert max(map(len, groups)) - min(map(len, groups)) <= 1
    assert len({p['id'] for rows in groups for p in rows}) == 64
    assert all([p['data']['index'] for p in rows] == list(range(len(rows))) for rows in groups)


@pytest.mark.parametrize('domain', DOMAINS)
def test_failed_batch_rolls_back_fairness_periods_and_events(recurring, domain, monkeypatch):
    client, app, _, _ = recurring
    service = app.state.workflow_schedules[domain]
    tpl = template(client, domain)
    rules = [enabled(service, tpl, f'回滚合成规则-{index}') for index in range(5)]
    before = service.store.export()
    original = service._insert
    calls = []

    def insert(*args, **kwargs):
        calls.append(1)
        if len(calls) == 7:
            raise RuntimeError('synthetic insert failure')
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service, '_insert', insert)
        with pytest.raises(RuntimeError, match='synthetic insert failure'):
            service.advance()
    assert service.store.export() == before
    assert service.advance() == 32
    groups = [service.periods(row['id']) for row in rules]
    assert all(rows for rows in groups)
    assert sum(len(rows) for rows in groups) == 32
    assert max(map(len, groups)) - min(map(len, groups)) <= 1


@pytest.mark.parametrize('domain', DOMAINS)
def test_future_and_paused_rules_do_not_consume_generation_budget(recurring, domain):
    client, app, _, clock = recurring
    service = app.state.workflow_schedules[domain]
    tpl = template(client, domain)
    active = enabled(service, tpl, '实际到期合成规则')
    future = enabled(service, tpl, '未来合成规则', start_on='2026-10-01')
    paused = enabled(service, tpl, '暂停合成规则')
    service.act(paused['id'], ScheduleAction(
        key=key(), version=paused['version'], action='pause', confirmed=True,
        note='本人暂停合成规则'), 'admin')
    assert service.advance() == 32
    assert len(service.periods(active['id'])) == 32
    assert service.periods(future['id']) == service.periods(paused['id']) == []
    clock[0] = date(2026, 10, 2)
    assert service.advance() == 32
    assert len(service.periods(future['id'])) == 2
    assert service.periods(paused['id']) == []
