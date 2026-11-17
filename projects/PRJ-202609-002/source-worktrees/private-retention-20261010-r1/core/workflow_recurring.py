"""Owner-enabled calendar rules generate periods, never approved business facts.

Rules, periods, human decisions and native case links share the existing domain
workflow transaction and export. No original, binding, amount or prior approval
is automatically copied to the next period.
"""
from calendar import monthrange
from copy import deepcopy
from datetime import date, timedelta
from hashlib import sha256
from heapq import heapify, heappop, heappush
from typing import Literal

from pydantic import Field, field_validator, model_validator
from core.contracts import Input, Command
from core.store import Conflict, Missing, encoded
from core.workflow_models import CaseCreate
from core.workflows import timestamp


def occurrence_date(anchor, cadence, interval, index):
    """Compute each occurrence from the original anchor, not its predecessor."""
    if type(interval) is not int or not 1 <= interval <= 365 or type(index) is not int or index < 0:
        raise ValueError('周期间隔或期次不符合要求。')
    offset = interval * index
    if cadence in {'daily', 'weekly'}:
        return anchor + timedelta(days=offset * (7 if cadence == 'weekly' else 1))
    if cadence == 'monthly':
        absolute = anchor.year * 12 + anchor.month - 1 + offset
        year, month = absolute // 12, absolute % 12 + 1
    elif cadence == 'yearly':
        year, month = anchor.year + offset, anchor.month
    else:
        raise ValueError('请选择按日、周、月或年重复。')
    return date(year, month, min(anchor.day, monthrange(year, month)[1]))


class ScheduleSettings(Input):
    template_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=2, max_length=160)
    responsible: str = Field(min_length=2, max_length=120)
    cadence: Literal['daily', 'weekly', 'monthly', 'yearly']
    interval: int = Field(default=1, strict=True, ge=1, le=365)
    start_on: date
    end_on: date | None = None
    max_runs: int | None = Field(default=None, strict=True, ge=1, le=10000)
    synthetic: bool = Field(strict=True)

    @field_validator('start_on', 'end_on', mode='before')
    @classmethod
    def canonical_date(cls, value):
        if value is None or type(value) is date:
            return value
        if not isinstance(value, str):
            raise ValueError('日期请按年-月-日填写。')
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError()
        except ValueError:
            raise ValueError('日期请按年-月-日填写。') from None
        return value

    @model_validator(mode='after')
    def date_order(self):
        if self.end_on and self.end_on < self.start_on:
            raise ValueError('结束日期不能早于起始日期。')
        return self


class ScheduleCreate(ScheduleSettings):
    key: str = Field(min_length=8, max_length=128)


class ScheduleEdit(ScheduleSettings, Command):
    version: int = Field(strict=True, ge=1)


class HumanCommand(Command):
    version: int = Field(strict=True, ge=1)
    confirmed: bool = Field(strict=True)
    note: str = Field(min_length=2, max_length=1000)

    @model_validator(mode='after')
    def explicit_confirmation(self):
        if self.confirmed is not True:
            raise ValueError('请本人核对本次操作后确认。')
        return self


class ScheduleAction(HumanCommand):
    action: Literal['activate', 'pause', 'resume', 'retire', 'retarget']
    template_id: str | None = Field(default=None, min_length=1, max_length=80)

    @model_validator(mode='after')
    def target_only_when_retargeting(self):
        if (self.action == 'retarget') != (self.template_id is not None):
            raise ValueError('仅在重新核对流程版本时选择模板。')
        return self


class PeriodStart(HumanCommand):
    title: str = Field(min_length=2, max_length=160)
    materials: dict[str, str] = Field(default_factory=dict, max_length=40)
    synthetic: bool = Field(strict=True)
    subject_id: str | None = Field(default=None, min_length=1, max_length=80)


class PeriodSkip(HumanCommand):
    pass


class WorkflowSchedules:
    reminder_kind = 'workflow_period_reminder'
    reminder_source_type = 'workflow_period'
    GENERATION_BATCH = 32
    MAX_RULES = 100

    def __init__(self, workflow):
        self.workflow = workflow
        self.store, self.domain, self.mode = workflow.store, workflow.domain, workflow.mode
        self.today = workflow.today

    def _lock(self):
        return self.workflow._lock()

    def _insert(self, *args, **kwargs):
        return self.workflow._insert(*args, **kwargs)

    def _replace(self, *args, **kwargs):
        return self.workflow._replace(*args, **kwargs)

    def _typed(self, object_id, kind, db=None):
        return self.workflow._typed(object_id, kind, db)

    def _mode(self, synthetic):
        if synthetic != (self.mode == 'synthetic-only'):
            raise ValueError('资料类型与当前工作区不一致，请切换到正确的工作区。')

    @staticmethod
    def _history(data, action, actor, **details):
        data['history'].append({'action': action, 'actor': actor, 'at': timestamp(), **details})

    @staticmethod
    def _template_fields(template):
        data = template['data']
        return {'template_id': template['id'], 'template_revision': data['revision'],
                'template_code': data['definition']['code'],
                'template_name': data['definition']['name'],
                'template_hash': sha256(encoded(data['definition']).encode('utf-8')).hexdigest()}

    def _active_template(self, object_id, db):
        template = self._typed(object_id, 'workflow_template', db)
        if template['data']['status'] != 'active':
            raise Conflict('请先核对并启用流程模板，再设置周期办理。')
        self.workflow._validate_actions(template['data']['definition'])
        return template

    def _template_check(self, data, db):
        try:
            current = self._active_template(data['template_id'], db)
        except (Missing, Conflict):
            return {'valid': False, 'reason': '流程版本已停用或无法读取，请重新核对当前版本。'}
        valid = self._template_fields(current) == {key: data[key] for key in self._template_fields(current)}
        return {'valid': valid, 'reason': None if valid else '流程内容已变化，请重新核对当前版本。'}

    @staticmethod
    def _due(data):
        index = data['next_index']
        if data.get('max_runs') is not None and index >= data['max_runs']:
            return None
        try:
            due = occurrence_date(date.fromisoformat(data['start_on']), data['cadence'], data['interval'], index)
        except (OverflowError, ValueError):
            # The supported calendar itself is a finite horizon. Invalid stored
            # cadence/index is rejected by advance before this calculation.
            return None
        if data.get('end_on') and due > date.fromisoformat(data['end_on']):
            return None
        return due

    def _project(self, row, db):
        result = deepcopy(row)
        due = self._due(row['data'])
        result['next_due'] = due.isoformat() if due else None
        result['template_check'] = self._template_check(row['data'], db)
        return result

    def list(self):
        with self.store.connect() as db:
            rows = [self.store.row(row) for row in db.execute("SELECT * FROM records WHERE kind='workflow_schedule' ORDER BY rowid DESC")]
            return [self._project(row, db) for row in rows]

    def get(self, object_id):
        with self.store.connect() as db:
            return self._project(self._typed(object_id, 'workflow_schedule', db), db)

    def _periods(self, object_id, db):
        self._typed(object_id, 'workflow_schedule', db)
        rows = [self.store.row(row) for row in db.execute(
            "SELECT * FROM records WHERE kind='workflow_period' AND dedupe LIKE ? ORDER BY rowid",
            ('workflow-period:' + object_id + ':%',))]
        return sorted(rows, key=lambda row: (row['data']['due'], row['data']['index']))

    def periods(self, object_id):
        with self.store.connect() as db:
            return self._periods(object_id, db)

    def period(self, object_id):
        return self._typed(object_id, 'workflow_period')

    def _unique_name(self, db, name, excluding=None):
        rows = [self.store.row(row) for row in db.execute("SELECT * FROM records WHERE kind='workflow_schedule'")]
        if any(row['id'] != excluding and row['data']['status'] != 'retired'
               and row['data']['name'].casefold() == name.casefold() for row in rows):
            raise Conflict('已有同名周期规则，请核对原记录，不要重复建立。')
        if excluding is None and sum(row['data']['status'] != 'retired' for row in rows) >= self.MAX_RULES:
            raise Conflict('当前职能的周期规则已达上限，请先核对并停用不再需要的规则。')

    def create(self, body, actor):
        self._mode(body.synthetic)

        def operation(db):
            self._unique_name(db, body.name)
            template = self._active_template(body.template_id, db)
            settings = body.model_dump(mode='json', exclude={'key', 'synthetic', 'template_id'})
            return self._insert(db, 'workflow_schedule', {
                **settings, **self._template_fields(template), 'status': 'draft',
                'next_index': 0, 'generated_count': 0, 'created_by': actor, 'created_at': timestamp(),
                'activation': None, 'history': [],
            })
        with self._lock():
            return self.store.command(body.key, ['workflow-schedule', body.model_dump(mode='json'), actor], operation)

    def edit(self, object_id, body, actor):
        self._mode(body.synthetic)

        def change(row, db):
            if row['kind'] != 'workflow_schedule' or row['data']['status'] != 'draft':
                raise Conflict('只有草稿可以改周期。已启用规则请停用后另建，保留旧期次。')
            self._unique_name(db, body.name, object_id)
            template = self._active_template(body.template_id, db)
            data = deepcopy(row['data'])
            self._history(data, 'edit', actor, previous={key: data.get(key) for key in
                          ('name', 'responsible', 'cadence', 'interval', 'start_on', 'end_on', 'max_runs', 'template_id')})
            data.update(body.model_dump(mode='json', exclude={'key', 'version', 'synthetic', 'template_id'}))
            data.update(self._template_fields(template))
            return data
        with self._lock():
            return self.store.change(object_id, body.version, 'schedule.edited', body.key,
                                     [body.model_dump(mode='json'), actor], change)

    def act(self, object_id, body, actor):
        def change(row, db):
            if row['kind'] != 'workflow_schedule':
                raise Missing('这条周期规则不存在，请刷新列表。')
            data = deepcopy(row['data'])
            status = data['status']
            if body.action == 'activate':
                if status != 'draft':
                    raise Conflict('只有待核对的周期规则可以启用。')
                if not self._template_check(data, db)['valid']:
                    raise Conflict('流程版本已变化，请先重新核对模板。')
                data.update(status='active', activation={'actor': actor, 'at': timestamp(), 'note': body.note})
            elif body.action == 'pause':
                if status != 'active':
                    raise Conflict('当前周期规则没有持续生成新期次，无需暂停。')
                data['status'] = 'paused'
            elif body.action == 'resume':
                if status != 'paused':
                    raise Conflict('请只恢复已暂停的周期规则。')
                if not self._template_check(data, db)['valid']:
                    raise Conflict('流程版本已变化，请先重新核对模板。')
                data['status'] = 'active'
            elif body.action == 'retire':
                if status == 'retired':
                    raise Conflict('这条周期规则已停用。')
                data['status'] = 'retired'
            else:
                if status == 'retired':
                    raise Conflict('已停用规则不再换用流程版本，请另建新规则。')
                template = self._active_template(body.template_id, db)
                if template['data']['definition']['code'] != data['template_code']:
                    raise Conflict('请选择同编号的当前流程版本；改办其他流程请另建规则。')
                previous = data['template_id']
                data.update(self._template_fields(template))
                for period in self._periods(object_id, db):
                    if period['data']['status'] != 'waiting':
                        continue
                    changed = deepcopy(period['data'])
                    self._history(changed, 'retarget', actor, note=body.note, previous_template_id=previous)
                    changed.update(self._template_fields(template))
                    self._replace(db, period, changed, 'period.retargeted')
            self._history(data, body.action, actor, note=body.note, template_id=body.template_id)
            return data
        with self._lock():
            return self.store.change(object_id, body.version, 'schedule.' + body.action, body.key,
                                     [body.model_dump(mode='json'), actor], change)

    def advance(self):
        """Persist fair turns; at most 32 due-period visits in one transaction."""
        with self._lock(), self.store.connect() as db:
            rows = [self.store.row(row) for row in db.execute("SELECT * FROM records WHERE kind='workflow_schedule' ORDER BY rowid")]
            sequence = 0
            for row in rows:
                prior_sequence = row['data'].get('last_generation_sequence', 0)
                if type(prior_sequence) is not int or prior_sequence < 0:
                    raise Conflict('周期轮转记录无法核对，请检查恢复记录。')
                sequence = max(sequence, prior_sequence)
            today = self.today()
            working, queue = [], []
            for order, row in enumerate(rows):
                data = deepcopy(row['data'])
                if data['status'] != 'active':
                    continue
                if not isinstance(data.get('activation'), dict) or not data['activation'].get('actor'):
                    raise Conflict('周期规则缺少本人启用记录，请人工核对。')
                if type(data['next_index']) is not int or data['next_index'] < 0:
                    raise Conflict('周期进度无法核对，请检查恢复记录。')
                if type(data['interval']) is not int or not 1 <= data['interval'] <= 365 or data['cadence'] not in {'daily', 'weekly', 'monthly', 'yearly'}:
                    raise Conflict('周期规则无法核对，请检查恢复记录。')
                if not self._template_check(data, db)['valid']:
                    continue
                due = self._due(data)
                if due is None:
                    data['status'] = 'exhausted'
                position = len(working)
                working.append((row, data, data['next_index'], order))
                if due is not None and due <= today:
                    queue.append((data.get('last_generation_sequence', 0), order, position))
            heapify(queue)
            generated, visited = 0, 0
            while queue and visited < self.GENERATION_BATCH:
                _, order, position = heappop(queue)
                row, data, _, _ = working[position]
                due = self._due(data)
                dedupe = 'workflow-period:' + row['id'] + ':' + due.isoformat()
                prior = db.execute('SELECT * FROM records WHERE dedupe=?', (dedupe,)).fetchone()
                if prior:
                    existing = self.store.row(prior)
                    if (existing['kind'] != 'workflow_period' or existing['data']['schedule_id'] != row['id']
                            or existing['data']['index'] != data['next_index']):
                        raise Conflict('本期期次与周期进度不一致，请检查恢复记录。')
                else:
                    self._insert(db, 'workflow_period', {
                        'schedule_id': row['id'], 'due': due.isoformat(), 'index': data['next_index'],
                        **{key: data[key] for key in ('template_id', 'template_revision', 'template_code', 'template_name', 'template_hash')},
                        'status': 'waiting', 'case_id': None, 'generated_at': timestamp(),
                        'generated_by': 'system', 'responsible': data['responsible'], 'history': [],
                    }, dedupe=dedupe)
                    generated += 1
                visited += 1
                sequence += 1
                data['last_generation_sequence'] = sequence
                data['next_index'] += 1
                data['generated_count'] = data['next_index']
                due = self._due(data)
                if due is None:
                    data['status'] = 'exhausted'
                elif due <= today:
                    heappush(queue, (sequence, order, position))
            for row, data, old_index, _ in working:
                if data != row['data']:
                    self._history(data, 'generated', 'system', from_index=old_index, next_index=data['next_index'],
                                  all_periods_generated=data['status'] == 'exhausted')
                    self._replace(db, row, data, 'schedule.generated')
            return generated

    def _read_calendar(self, data):
        """Validate restored rule data without exposing its private values."""
        try:
            settings = ScheduleSettings(**{
                key: data[key] for key in ScheduleSettings.model_fields
                if key != 'synthetic'
            }, synthetic=self.mode == 'synthetic-only')
            if (type(data['next_index']) is not int or data['next_index'] < 0
                    or type(data['generated_count']) is not int
                    or data['generated_count'] != data['next_index']
                    or data['status'] not in {'draft', 'active', 'paused', 'retired', 'exhausted'}):
                raise ValueError()
            if data['status'] in {'active', 'exhausted'} and (
                    not isinstance(data.get('activation'), dict) or not data['activation'].get('actor')):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict('周期规则无法核对，请打开原记录检查恢复资料。') from None
        return settings

    @staticmethod
    def _due_count(settings, next_index, today):
        """Calendar arithmetic, not an unbounded loop through old periods."""
        end = min(today, settings.end_on) if settings.end_on else today
        anchor = settings.start_on
        if end < anchor:
            return 0
        if settings.cadence in {'daily', 'weekly'}:
            index = (end-anchor).days // (settings.interval * (7 if settings.cadence == 'weekly' else 1))
        elif settings.cadence == 'monthly':
            index = ((end.year-anchor.year)*12 + end.month-anchor.month) // settings.interval
        else:
            index = (end.year-anchor.year) // settings.interval
        if occurrence_date(anchor, settings.cadence, settings.interval, index) > end:
            index -= 1
        count = index + 1
        if settings.max_runs is not None:
            count = min(count, settings.max_runs)
        return max(0, count-next_index)

    def summary(self):
        """Identifier-free local facts; reading never generates or starts work."""
        today = self.today()
        rule_counts = {key: 0 for key in ('total', 'draft', 'active', 'paused', 'retired', 'exhausted', 'blocked_active')}
        period_counts = {key: 0 for key in ('total', 'waiting', 'started', 'skipped', 'waiting_actionable',
                                          'waiting_blocked', 'waiting_suspended', 'waiting_retired', 'overdue_waiting')}
        backlog = {key: 0 for key in ('ungenerated_due', 'rules_due', 'blocked_due', 'blocked_rules_due')}
        with self._lock(), self.store.connect() as db:
            rules = [self.store.row(row) for row in db.execute(
                "SELECT * FROM records WHERE kind='workflow_schedule' ORDER BY rowid")]
            by_id, items = {}, []
            for rule in rules:
                data = rule['data']
                calendar = self._read_calendar(data)
                valid = self._template_check(data, db)['valid']
                due = self._due(data)
                count = self._due_count(calendar, data['next_index'], today)
                state = data['status']
                rule_counts['total'] += 1
                rule_counts[state] += 1
                if state == 'active':
                    if not valid:
                        rule_counts['blocked_active'] += 1
                    if count:
                        backlog['ungenerated_due' if valid else 'blocked_due'] += count
                        backlog['rules_due' if valid else 'blocked_rules_due'] += 1
                item = {'rule_status': state, 'cadence': calendar.cadence, 'interval': calendar.interval,
                        'next_due': due.isoformat() if due else None, 'template_valid': valid,
                        'ungenerated_due': count if state == 'active' and valid else 0,
                        'blocked_due': count if state == 'active' and not valid else 0,
                        'periods': {key: 0 for key in ('total', 'waiting', 'started', 'skipped')}}
                items.append(item)
                by_id[rule['id']] = (rule, item)
            # Stream counts rather than returning arbitrary periods, notes or case IDs.
            for raw in db.execute("SELECT * FROM records WHERE kind='workflow_period' ORDER BY rowid"):
                period = self.store.row(raw)
                data = period['data']
                try:
                    rule, item = by_id[data['schedule_id']]
                    state = data['status']
                    due = date.fromisoformat(data['due'])
                    if state not in {'waiting', 'started', 'skipped'} or due.isoformat() != data['due']:
                        raise ValueError()
                except (KeyError, TypeError, ValueError):
                    raise Conflict('周期期次无法核对，请打开原记录检查恢复资料。') from None
                period_counts['total'] += 1
                period_counts[state] += 1
                item['periods']['total'] += 1
                item['periods'][state] += 1
                if state != 'waiting':
                    continue
                rule_state = rule['data']['status']
                waiting = ('waiting_retired' if rule_state == 'retired' else
                           'waiting_suspended' if rule_state in {'draft', 'paused'} else
                           'waiting_blocked' if not self._template_check(data, db)['valid'] else
                           'waiting_actionable')
                period_counts[waiting] += 1
                period_counts['overdue_waiting'] += int(due < today)
            for item in items:
                state = item['rule_status']
                item['next_action'] = ('confirm_rule' if state == 'draft' else
                                       'paused' if state == 'paused' else 'retired' if state == 'retired' else
                                       'recheck_template' if not item['template_valid'] else
                                       'check_current_period' if item['periods']['waiting'] else
                                       'await_generation' if item['ungenerated_due'] else
                                       'no_future_periods' if item['next_due'] is None else 'wait_for_due')
                label = {'daily': '按日', 'weekly': '按周', 'monthly': '按月', 'yearly': '按年'}[item['cadence']]
                item['message'] = (label+'周期：待本人核对 '+str(item['periods']['waiting'])+' 期；'
                                   '已进入办理 '+str(item['periods']['started'])+' 期；'
                                   '下一期日期 '+(item['next_due'] or '无后续期次')+'。')
            items.sort(key=lambda item: (item['next_action'] in {'paused', 'retired', 'wait_for_due', 'no_future_periods'},
                                         item['next_due'] or '9999-12-31', item['cadence']))
            return {'as_of': today.isoformat(),
                    'summary': {'rules': rule_counts, 'periods': period_counts, 'backlog': backlog},
                    'items': items[:20], 'omitted_rules': max(0, len(items)-20)}

    def _waiting(self, object_id, version, db):
        period = self._typed(object_id, 'workflow_period', db)
        if period['version'] != version:
            raise Conflict('本期期次已变化，请刷新后核对。')
        if period['data']['status'] != 'waiting':
            raise Conflict('本期已有办理或略过记录，请打开原记录核对。')
        schedule = self._typed(period['data']['schedule_id'], 'workflow_schedule', db)
        if schedule['data']['status'] not in {'active', 'exhausted'}:
            raise Conflict('周期规则已暂停或停用，请先核对规则。')
        if not self._template_check(period['data'], db)['valid']:
            raise Conflict('本期流程版本已变化，请先重新核对当前模板。')
        return period

    def start(self, object_id, body, actor):
        self._mode(body.synthetic)

        def operation(db):
            period = self._waiting(object_id, body.version, db)
            case_body = CaseCreate(key=body.key, template_id=period['data']['template_id'],
                                   title=body.title, materials=body.materials,
                                   synthetic=body.synthetic, subject_id=body.subject_id)
            case = self.workflow._create_case(db, case_body, actor, recurrence={
                'schedule_id': period['data']['schedule_id'], 'period_id': period['id'],
                'due': period['data']['due'], 'index': period['data']['index'],
            })
            data = deepcopy(period['data'])
            data.update(status='started', case_id=case['id'], started_by=actor, started_at=timestamp())
            self._history(data, 'start', actor, note=body.note, case_id=case['id'])
            self._replace(db, period, data, 'period.started')
            return self.store.get(object_id, db)
        with self._lock():
            return self.store.command(body.key, ['workflow-period-start', object_id, body.model_dump(mode='json'), actor], operation)

    def skip(self, object_id, body, actor):
        def operation(db):
            period = self._waiting(object_id, body.version, db)
            data = deepcopy(period['data'])
            data.update(status='skipped', skipped_by=actor, skipped_at=timestamp())
            self._history(data, 'skip', actor, note=body.note, business_completed=False)
            self._replace(db, period, data, 'period.skipped')
            return self.store.get(object_id, db)
        with self._lock():
            return self.store.command(body.key, ['workflow-period-skip', object_id, body.model_dump(mode='json'), actor], operation)

    def reminder_sources(self, db):
        """Only pending period metadata; started cases use normal SOP reminders."""
        schedules = {row['id']: row for row in
                     (self.store.row(item) for item in db.execute("SELECT * FROM records WHERE kind='workflow_schedule'"))}
        periods = [self.store.row(item) for item in db.execute("SELECT * FROM records WHERE kind='workflow_period'")]
        sources = []
        for period in periods:
            data = period['data']
            schedule = schedules.get(data['schedule_id'])
            if schedule is None:
                continue
            state = schedule['data']['status']
            pending = data['status'] == 'waiting'
            valid = self._template_check(data, db)['valid'] if pending else True
            status = 'cancelled' if state == 'retired' and pending else 'paused' if state in {'paused', 'draft'} and pending else 'active'
            sources.append({'id': period['id'], 'data': {
                'title': schedule['data']['name'] + ' · ' + data['due'], 'status': status,
                'definition': {'steps': [{'key': 'start', 'title': '核对本期并开始办理'}]},
                'steps': {'start': {'status': 'pending' if pending else 'done',
                                    'due': data['due'], 'history': data['history'],
                                    'cycle': [data['template_id'], data['template_hash'], valid]}},
                'history': [], 'template_blocked': not valid,
            }})
        return sources
