"""Durable, domain-local workflow follow-up. In-app delivery is not external delivery.

The scanner reads source cases and updates reminders in one SQLite transaction.
Reading the inbox never creates notifications. Closing a reminder is derived from
the business step, never from marking it read or recording a follow-up note.
"""
import asyncio
from copy import deepcopy
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field, model_validator
from core.contracts import Command
from core.store import Conflict, Missing


CHINA = timezone(timedelta(hours=8))


def business_today():
    return datetime.now(CHINA).date()


class ReminderAction(Command):
    action: Literal['read', 'followup', 'snooze', 'resume']
    note: str = Field(default='', max_length=1000)
    until: date | None = None

    @model_validator(mode='after')
    def details(self):
        if self.action != 'read' and len(self.note) < 2:
            raise ValueError('请填写本次跟进或调整的原因。')
        if (self.action == 'snooze') != (self.until is not None):
            raise ValueError('请仅在稍后提醒时填写新的提醒日期。')
        return self


class Reminders:
    def __init__(self, workflow):
        self.workflow, self.store = workflow, workflow.store
        self.today = workflow.today
        self.kind = getattr(workflow, 'reminder_kind', 'workflow_reminder')
        self.source_type = getattr(workflow, 'reminder_source_type', 'workflow')

    def _lock(self):
        return self.workflow._lock() if hasattr(self.workflow,'_lock') else getattr(self.workflow,'lock',nullcontext())

    @staticmethod
    def history(data, action, actor='system', **details):
        data['history'].append({'action': action, 'actor': actor,
            'at': datetime.now(timezone.utc).isoformat(), **details})

    @staticmethod
    def _next_action(reason):
        return {
            'created': '打开办理记录并核对当前步骤。',
            'source_changed': '打开办理记录，重新核对发生变化的步骤。',
            'due': '打开办理记录，核对今天到期的步骤。',
            'overdue': '打开办理记录，核对逾期步骤和后续安排。',
            'escalated': '打开办理记录，优先处理已逾期一周的步骤。',
            'snooze_elapsed': '打开办理记录，继续处理原来的待办。',
            'source_missing': '核对原办理记录是否已恢复，不要把提醒当作办结。',
        }.get(reason, '打开办理记录并核对当前步骤。')

    @staticmethod
    def _delivery_reason(*, is_new, source_changed, snooze_elapsed, old_status,
                         old_level, level, age):
        """Return a stable, user-actionable reason for a new in-app delivery.

        This is deliberately rule-based.  It records why the local scanner
        surfaced an item; it does not infer a business decision or call a
        model.  ``rechecked`` is intentionally not exposed as a trigger:
        unchanged scans must remain idempotent.
        """
        if is_new:
            return 'created'
        if source_changed:
            return 'source_changed'
        if snooze_elapsed:
            return 'snooze_elapsed'
        if old_status != 'open':
            return 'overdue' if age > 0 else 'due' if age == 0 else 'created'
        if old_level != level:
            return 'escalated' if level == 'escalated' else level
        return 'due' if level == 'due' else 'overdue' if level == 'overdue' else 'created'

    def _scan(self, db):
        day = self.today()
        cases = (self.workflow.reminder_sources(db) if hasattr(self.workflow, 'reminder_sources') else
                 [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_case'")])
        existing = [self.store.row(r) for r in db.execute('SELECT * FROM records WHERE kind=?', (self.kind,))]
        by_source = {(r['data']['case_id'], r['data']['step']): r for r in existing}
        seen, changed = set(), 0
        for case in cases:
            source = case['data']
            for definition in source['definition']['steps']:
                key = (case['id'], definition['key'])
                seen.add(key)
                step = source['steps'][definition['key']]
                row = by_source.get(key)
                if row is None and (step['status'] != 'pending' or source['status'] in {'completed', 'cancelled'}):
                    continue
                # Some legacy source projections predate a top-level history
                # list.  The step history still provides the source epoch; a
                # missing case history must not make an otherwise read-only
                # reminder refresh fail with KeyError.
                epoch = [step['due'], len(step.get('history', [])),
                         sum(h.get('action') == 'reopen' for h in source.get('history', []))]
                if 'cycle' in step:
                    epoch.append(step['cycle'])
                is_new = row is None
                data = deepcopy(row['data']) if row else {
                    'case_id': case['id'], 'step': definition['key'], 'source_epoch': epoch,
                    'status': 'scheduled', 'snoozed_until': None, 'generation': 1,
                    'notification_count': 0, 'delivered_key': None, 'unread': False,
                    'last_notified_at': None, 'history': [], 'closed_reason': None, 'level': 'upcoming',
                    # Trigger metadata is durable so a restart does not lose
                    # the reason an item was surfaced or notify it again.
                    'trigger_reason': None, 'triggered_at': None, 'trigger_count': 0,
                    'trigger_key': None, 'next_action': None,
                }
                # Rows created before trigger metadata existed are upgraded
                # lazily without rewriting their history or emitting a new
                # notification.
                data.setdefault('trigger_reason', None)
                data.setdefault('triggered_at', None)
                data.setdefault('trigger_count', 0)
                data.setdefault('trigger_key', None)
                data.setdefault('next_action', None)
                old_status = data['status']
                old_level = data.get('level', 'upcoming')
                data.update(title=definition['title'], case_title=source['title'], due=step['due'], source_type=self.source_type)
                source_changed = data['source_epoch'] != epoch
                if data['source_epoch'] != epoch:
                    self.history(data, 'source_changed', previous=data['source_epoch'], current=epoch)
                    data.update(source_epoch=epoch, snoozed_until=None, delivered_key=None,
                                generation=data['generation'] + 1, unread=False)
                data['closed_reason'] = None
                # Keep only the bounded source links needed by the UI to open
                # a specific record.  Do not copy arbitrary source internals
                # into the durable reminder row.
                for link in ('source_contract_id', 'source_resolution_id'):
                    if link in source:
                        data[link] = source[link]
                    else:
                        data.pop(link, None)
                snooze_elapsed = False
                if step['status'] != 'pending' or source['status'] in {'completed', 'cancelled'}:
                    data.update(status='closed', unread=False, snoozed_until=None,
                        closed_reason=step['status'] if step['status'] != 'pending' else source['status'])
                elif source['status'] == 'paused':
                    data.update(status='suspended', unread=False)
                else:
                    if old_status in {'suspended', 'source_missing'}:
                        data['delivered_key'] = None
                    due = date.fromisoformat(step['due'])
                    age = (day - due).days
                    data['level'] = 'escalated' if age >= 7 else 'overdue' if age > 0 else 'due' if age == 0 else 'upcoming'
                    until = date.fromisoformat(data['snoozed_until']) if data['snoozed_until'] else None
                    if until and until > day:
                        data.update(status='snoozed', unread=False)
                    elif date.fromisoformat(step.get('notify_on', step['due'])) > day:
                        data.update(status='scheduled', unread=False)
                    else:
                        if until:
                            self.history(data, 'snooze_elapsed', until=until.isoformat())
                            data.update(snoozed_until=None, delivered_key=None)
                            snooze_elapsed = True
                        data['status'] = 'open'
                        delivery = [data['generation'], data['level']]
                        if data['delivered_key'] != delivery:
                            at = datetime.now(timezone.utc).isoformat()
                            reason = self._delivery_reason(
                                is_new=is_new, source_changed=source_changed,
                                snooze_elapsed=snooze_elapsed, old_status=old_status,
                                old_level=old_level, level=data['level'], age=age)
                            data.update(delivered_key=delivery, unread=True, last_notified_at=at,
                                        notification_count=data['notification_count'] + 1)
                            data.update(trigger_reason=reason, triggered_at=at,
                                        trigger_count=data['trigger_count'] + 1,
                                        trigger_key=[data['generation'], data['level'], reason],
                                        next_action=self._next_action(reason))
                            self.history(data, 'notified', channel='in-app', level=data['level'], day=day.isoformat())
                            self.history(data, 'triggered', reason=reason, next_action=data['next_action'])
                if old_status != data['status']:
                    self.history(data, 'status_changed', previous=old_status, current=data['status'], reason=data['closed_reason'])
                if data['status'] == 'source_missing' and old_status != 'source_missing':
                    at = datetime.now(timezone.utc).isoformat()
                    data.update(trigger_reason='source_missing', triggered_at=at,
                                trigger_count=data['trigger_count'] + 1,
                                trigger_key=[data['generation'], 'source_missing'],
                                next_action=self._next_action('source_missing'))
                    self.history(data, 'triggered', reason='source_missing', next_action=data['next_action'])
                if row is None:
                    if self.source_type == 'workflow_period' and data['status'] == 'open':
                        data['next_action'] = ('先核对周期规则并重新选择当前流程版本。' if source.get('template_blocked')
                                               else '打开本期期次，核对对象和本期材料后开始办理。')
                    self.workflow._insert(db, self.kind, data)
                    changed += 1
                else:
                    if self.source_type == 'workflow_period' and data['status'] == 'open':
                        data['next_action'] = ('先核对周期规则并重新选择当前流程版本。' if source.get('template_blocked')
                                               else '打开本期期次，核对对象和本期材料后开始办理。')
                    if row['data'] != data:
                        self.workflow._replace(db, row, data, 'reminder.reconciled')
                        changed += 1
        for row in existing:
            if (row['data']['case_id'], row['data']['step']) not in seen and row['data']['status'] != 'source_missing':
                data = deepcopy(row['data'])
                data.setdefault('trigger_reason', None)
                data.setdefault('triggered_at', None)
                data.setdefault('trigger_count', 0)
                data.setdefault('trigger_key', None)
                at = datetime.now(timezone.utc).isoformat()
                data.update(status='source_missing', closed_reason=None, unread=True, snoozed_until=None,
                            trigger_reason='source_missing', triggered_at=at,
                            trigger_count=data['trigger_count'] + 1,
                            trigger_key=[data['generation'], 'source_missing'],
                            next_action=self._next_action('source_missing'))
                self.history(data, 'source_missing')
                self.history(data, 'triggered', reason='source_missing', next_action=data['next_action'])
                self.workflow._replace(db, row, data, 'reminder.source_missing')
                changed += 1
        return changed

    def scan(self):
        with self._lock(),self.store.connect() as db:
            return self._scan(db)

    def list(self):
        return sorted(self.store.list(self.kind), key=lambda r: (
            r['data']['status'] != 'open', not r['data']['unread'], r['data']['due'], r['id']))

    def attention(self, limit=100):
        """Return a bounded proactive queue without source internals.

        The queue is a read-only projection over durable reminders.  It is
        suitable for the UI or a local agent read tool, but contains no source
        epochs, original materials, write arguments or automatic action.
        """
        if not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError('提醒队列大小须在 1 到 200 之间。')
        rows = []
        for row in self.list():
            data = row['data']
            if data.get('status') not in {'open', 'source_missing'}:
                continue
            rows.append({
                'reminder_id': row['id'],
                'title': data.get('title', ''),
                'case_title': data.get('case_title', ''),
                'status': data.get('status'),
                'level': data.get('level', 'upcoming'),
                'due': data.get('due'),
                'unread': bool(data.get('unread')),
                'trigger_reason': data.get('trigger_reason'),
                'triggered_at': data.get('triggered_at'),
                'trigger_count': data.get('trigger_count', 0),
                'next_action': data.get('next_action'),
                'requires_human_confirmation': True,
            })
            if self.source_type == 'workflow_period':
                rows[-1]['source_type'] = 'workflow_period'
            if len(rows) >= limit:
                break
        return rows

    def act(self, object_id, body, actor, *, guard=None, record_check=None, actor_identity=None):
        def operation(db):
            row = self.store.get(object_id, db)
            if row['kind'] != self.kind:
                raise Missing('这条提醒不存在，请刷新列表。')
            if record_check is not None:record_check(row)
            # Reject stale actions after reconciling source in this same transaction.
            self._scan(db)
            row = self.store.get(object_id, db)
            if record_check is not None:record_check(row)
            if row['version'] != body.version:
                raise Conflict('事项已发生变化，请刷新提醒后再处理。')
            data = deepcopy(row['data'])
            if data['status'] == 'source_missing':
                raise Conflict('原办理记录暂不可用，请核对数据恢复情况，不要把提醒当作办结。')
            if data['status'] in {'closed', 'suspended'}:
                raise Conflict('这条提醒已关闭或暂停，请到办理记录查看当前进度。')
            if body.action == 'read':
                if data['status'] != 'open':
                    raise Conflict('这条提醒尚未到提醒时间，请查看办理记录。')
                data['unread'] = False
            elif body.action == 'followup':
                data['unread'] = False
            elif body.action == 'snooze':
                if not self.today() < body.until <= self.today() + timedelta(days=365):
                    raise ValueError('提醒日期须在明天至一年内，请重新选择。')
                data.update(status='snoozed', snoozed_until=body.until.isoformat(), unread=False)
            elif body.action == 'resume':
                if data['status'] != 'snoozed':
                    raise Conflict('这条提醒没有延期，无需恢复。')
                data.update(snoozed_until=None, delivered_key=None)
            details = {'note': body.note, 'until': body.until.isoformat() if body.until else None}
            if actor_identity is not None:details['actor_identity'] = deepcopy(actor_identity)
            self.history(data, body.action, actor, **details)
            self.workflow._replace(db, row, data, 'reminder.' + body.action)
            if body.action == 'resume':
                self._scan(db)
            return self.store.get(object_id, db)
        with self._lock():
            return self.store.command(body.key, ['reminder', object_id, body.model_dump(mode='json'), actor], operation, guard=guard)


class ReminderRunner:
    """One scanner per app lifespan; database transactions also dedupe two workers."""
    def __init__(self, workflows, interval=30, native=None, additional=None):
        if not 0.05 <= interval <= 3600:
            raise ValueError('invalid reminder interval')
        self.domains = {name: Reminders(engine) for name, engine in workflows.items()}
        self.native = {name: Reminders(engine) for name, engine in (native or {}).items()}
        self.additional = [(engine.domain, Reminders(engine)) for engine in (additional or [])]
        self.interval = interval
        self.last_scan = None
        self.failures = []
        self.running = False
        # (name, callable) run on every scan, e.g. applying due HR movements.
        self.hooks = []

    def tick(self):
        failures = []
        for name, hook in self.hooks:
            try:
                hook()
            except Exception:
                failures.append(name)
        for name, service in [*self.domains.items(), *self.native.items(), *self.additional]:
            try:
                if hasattr(service.workflow, 'advance'):
                    service.workflow.advance()
                service.scan()
            except Exception:
                # A failed domain must not close its reminders or prevent others scanning.
                failures.append(name)
        self.failures = sorted(set(failures))
        self.last_scan = datetime.now(timezone.utc).isoformat()

    def status(self):
        return {'running': self.running, 'last_scan': self.last_scan, 'failed_domains': list(self.failures),
                'interval_seconds': self.interval, 'timezone': 'Asia/Shanghai', 'channel': 'in-app'}

    def attention(self, domain, limit=100):
        """Return the bounded, already-materialized attention queue for a domain.

        This is deliberately read-only: unlike ``tick`` or ``refresh`` it does
        not scan sources and cannot create a notification.  The agent read
        boundary and the web endpoint share this projection so they cannot
        drift into different trigger semantics.
        """
        if domain not in self.domains:
            raise Missing('没有找到该职能，请重新选择。')
        if not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError('提醒队列大小须在 1 到 200 之间。')
        rows = self.domains[domain].attention(limit)
        engines = ([self.native[domain]] if domain in self.native else []) + [
            engine for name, engine in self.additional if name == domain]
        for engine in engines:
            if len(rows) >= limit:
                break
            rows.extend(engine.attention(limit - len(rows)))
        return rows[:limit]

    async def run(self, stopped):
        self.running = True
        try:
            while not stopped.is_set():
                await asyncio.to_thread(self.tick)
                try:
                    await asyncio.wait_for(stopped.wait(), timeout=self.interval)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.running = False

    def router(self, auth):
        router = APIRouter(prefix='/api/reminders', dependencies=[Depends(auth.read)])

        def native_services(domain):
            return ([self.native[domain]] if domain in self.native else []) + [engine for name,engine in self.additional if name==domain]

        def service(domain: str, source: Literal['workflow', 'workflow_period', 'employee', 'recruitment', 'time_request', 'leave_balance', 'payroll', 'asset', 'stock', 'seal', 'meeting', 'renewal', 'document', 'service_request', 'purchase', 'labor_contract', 'legal_resolution', 'obligation', 'reimbursement', 'handover', 'contract'] = 'workflow'):
            if domain in self.domains:
                if source=='workflow':return self.domains[domain]
                for engine in native_services(domain):
                    if engine.source_type==source:return engine
            raise Missing('没有找到该职能，请重新选择。')

        def combined(domain):
            return self.domains[domain].list() + [row for engine in native_services(domain) for row in engine.list()]

        @router.get('/status')
        def status():
            return self.status()

        @router.get('/{domain}/attention')
        def attention(domain: str, limit: int = Query(default=100, ge=1, le=200)):
            # Scanning stays explicit: this endpoint never creates notifications.
            rows = self.attention(domain, limit)
            return {'items': rows[:limit], 'channel': 'in-app',
                    'source': 'domain-local-rules', 'requires_human_confirmation': True}

        @router.get('/{domain}')
        def records(domain: str, engine=Depends(service)):
            return combined(domain)

        @router.post('/{domain}/refresh', dependencies=[Depends(auth.write)])
        def refresh(domain: str, engine=Depends(service)):
            self.domains[domain].scan()
            for native_engine in native_services(domain):
                if hasattr(native_engine.workflow,'advance'):native_engine.workflow.advance()
                native_engine.scan()
            return combined(domain)

        @router.post('/{domain}/{object_id}/action')
        def act(object_id: str, body: ReminderAction, engine=Depends(service), identity=Depends(auth.write)):
            return engine.act(object_id, body, identity['username'])

        return router
