"""Human-confirmed contract obligations. No payment or legal decision executor."""
import base64
from copy import deepcopy
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import Field, model_validator
from core.archive_bundle import ArchiveBundle, without_bytes, suffix
from core.contracts import Input, Command, Completion
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded


class Obligation(Input):
    title: str = Field(min_length=2, max_length=200)
    kind: Literal['delivery', 'milestone', 'payable', 'receivable', 'renewal', 'other']
    responsible: str = Field(min_length=2, max_length=100)
    due: date
    notice_days: int = Field(default=7, ge=0, le=90)
    source_reference: str = Field(min_length=2, max_length=1000)
    amount: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)

    @model_validator(mode='after')
    def money(self):
        if (self.kind in {'payable', 'receivable'}) != (self.amount is not None):
            raise ValueError('收付款事项请填写人民币金额，其他事项无需填写金额。')
        if self.due.year < 1900:
            raise ValueError('请核对约定日期。')
        return self


class Plan(Command):
    items: list[Obligation] = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class ItemChange(Command):
    item: Obligation
    reason: str = Field(min_length=2, max_length=1000)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    confirmed: Literal[True]


class ItemAction(Command):
    action: Literal['complete', 'waive', 'not_renew', 'reopen', 'reschedule']
    note: str = Field(min_length=2, max_length=1000)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    occurred_on: date | None = None
    reminder_due: date | None = None
    financial_fingerprint: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')
    renewal_fingerprint: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')
    confirmed: Literal[True]

    @model_validator(mode='after')
    def details(self):
        if self.action in {'complete', 'waive', 'not_renew'} and (not self.evidence or self.occurred_on is None):
            raise ValueError('请填写实际办理日期，并选择本次结果的原件依据。')
        if (self.action == 'reschedule') != (self.reminder_due is not None):
            raise ValueError('仅调整提醒时填写新的提醒日期。')
        if self.action not in {'complete', 'waive', 'not_renew'} and (self.occurred_on is not None or self.evidence):
            raise ValueError('此次操作只需填写原因，不填写完成日期或结果原件。')
        return self


class Milestones:
    domain = 'legal'
    reminder_kind = 'contract_reminder'
    reminder_source_type = 'contract'

    def __init__(self, legal, auth):
        self.legal = legal
        self.store, self.today = legal.store, legal.today
        self.lock = self.store.lock
        self.financial = None
        self.renewal = None
        self.execution = None
        self.seals = None
        self.evidence = RecordEvidence(self.store, 'contract', self.lock, self.upload_guard)
        self.router = APIRouter(prefix='/api/legal/records', dependencies=[Depends(auth.read)])
        self.evidence.routes(self.router, auth)

        @self.router.get('/{object_id}/milestones')
        def detail(object_id: str):
            with self.store.connect() as db:
                row = self.contract(object_id, db)
                return {'record':row, 'originals':self.evidence.metadata(row, db),
                        'problems':self.problems(row, db),
                        'financial_checks':{i['id']:self.financial.status(row,i,db) for i in row['data'].get('obligations',[])
                            if self.financial and i['terms']['kind'] in {'payable','receivable'}},
                        'renewal_checks':{i['id']:self.renewal.status(row,i,db) for i in row['data'].get('obligations',[])
                            if self.renewal and i['terms']['kind']=='renewal'}}

        @self.router.get('/{object_id}/milestones/summary')
        def summary(object_id: str):
            """Return a bounded owner-facing contract obligation summary.

            This endpoint only reads the already confirmed local contract and
            its obligation graph. It deliberately reports facts and review
            flags, not legal conclusions, statutory deadlines, or a proposed
            action.
            """
            with self.store.connect() as db:
                return self.summary_for(self.contract(object_id, db), db)

        @self.router.post('/{object_id}/plan')
        def start(object_id: str, body: Plan, actor=Depends(auth.write)):
            def change(row, db):
                if 'obligations' in row['data']:
                    raise Conflict('履约清单已经建立，请逐项新增或变更，不要覆盖旧记录。')
                data = deepcopy(row['data'])
                data['obligations'] = [self.new_item(item, actor['username']) for item in body.items]
                data['obligation_history'] = [self.history('plan', actor['username'], note=body.reason)]
                return data
            return self.write(object_id, body, 'obligation.plan', actor, change)

        @self.router.post('/{object_id}/obligations')
        def add(object_id: str, body: ItemChange, actor=Depends(auth.write)):
            def change(row, db):
                data = self.plan(row)
                if len(data['obligations']) >= 100:
                    raise Conflict('履约清单已达一百项，请核对是否应登记为补充合同。')
                refs = self.evidence.check(object_id, body.evidence, db)
                item = self.new_item(body.item, actor['username'])
                item['history'].append(self.history('added', actor['username'], note=body.reason, evidence=refs))
                data['obligations'].append(item)
                return data
            return self.write(object_id, body, 'obligation.add', actor, change)

        @self.router.post('/{object_id}/obligations/{item_id}/amend')
        def amend(object_id: str, item_id: str, body: ItemChange, actor=Depends(auth.write)):
            def change(row, db):
                data = self.plan(row); item = self.find(data, item_id)
                if item['status'] != 'pending':
                    raise Conflict('请先重开该项，再登记变更，原办理结果会保留。')
                if item.get('financial_binding'):
                    raise Conflict('请先解除本项财务关联，再登记约定变更；历史关联与资金记录不会删除。')
                if item.get('renewal_binding'):
                    raise Conflict('请先解除本项续约关联，再登记约定变更；旧关联记录会保留。')
                refs = self.evidence.check(object_id, body.evidence, db)
                before = item['terms']
                item['terms'] = body.item.model_dump(mode='json')
                item['reminder_due'] = None
                item['history'].append(self.history('amended', actor['username'], before=before,
                    after=item['terms'], note=body.reason, evidence=refs))
                return data
            return self.write(object_id, body, 'obligation.amend:'+item_id, actor, change)

        @self.router.post('/{object_id}/obligations/{item_id}/action')
        def act(object_id: str, item_id: str, body: ItemAction, actor=Depends(auth.write)):
            def change(row, db):
                data = self.plan(row); item = self.find(data, item_id)
                entry = self.history(body.action, actor['username'], note=body.note)
                if body.action in {'complete', 'waive', 'not_renew'}:
                    if item['status'] != 'pending':
                        raise Conflict('该项已有结果，请先重开后更正。')
                    if body.action=='not_renew' and item['terms']['kind']!='renewal':
                        raise Conflict('只有续约事项可以登记不续约结果。')
                    if body.action=='waive' and item['terms']['kind']=='renewal':
                        raise Conflict('续约事项请明确登记续约或不续约结果。')
                    if body.occurred_on > self.today():
                        raise ValueError('实际办理日期不能晚于今天，请核对后保存。')
                    refs = self.evidence.check(object_id, body.evidence, db)
                    entry.update(evidence=refs, occurred_on=body.occurred_on.isoformat())
                    if item['terms']['kind'] in {'payable','receivable'}:
                        if body.action=='complete':
                            if self.financial is None:raise Conflict('财务记录暂不可核对，请先检查工作台。')
                            check=self.financial.completion(row,item,db,body.occurred_on)
                            if body.financial_fingerprint!=check['fingerprint']:
                                raise Conflict('实际收付款已变化或尚未核对，请刷新履约清单后重新确认本项完成。')
                            entry['financial_check']=check
                        elif item.get('financial_binding'):
                            raise Conflict('解除收付款义务前，请先核对往来处理并解除本项关联；不得把已收付款当作义务解除。')
                    if item['terms']['kind']=='renewal':
                        if body.action=='complete':
                            if self.renewal is None:raise Conflict('续约资料暂不可核对，请先检查工作台。')
                            check=self.renewal.completion(row,item,db,body.occurred_on)
                            if body.renewal_fingerprint!=check['fingerprint']:
                                raise Conflict('续约合同或签署依据已变化，请刷新后重新确认本项完成。')
                            entry['renewal_check']=check
                        elif item.get('renewal_binding'):
                            raise Conflict('登记不续约前，请先解除新合同关联；旧记录会保留。')
                    if self.execution and row['data'].get('execution_history'):
                        signing = self.execution.require_current(row,db)
                        entry['execution_check'] = {'fingerprint':signing['fingerprint'],
                            'event':self.execution.marker(signing['record'])}
                    item.update(status='completed' if body.action=='complete' else 'waived', result=entry)
                elif body.action == 'reopen':
                    if item['status'] == 'pending':
                        raise Conflict('这项尚未办结，无需重开。')
                    item.update(status='pending', result=None, reminder_due=None)
                else:
                    if item['status'] != 'pending':
                        raise Conflict('已办结事项无需调整提醒，请先核对是否需要重开。')
                    item['reminder_due'] = body.reminder_due.isoformat()
                    entry['reminder_due'] = item['reminder_due']
                item['history'].append(entry)
                return data
            return self.write(object_id, body, 'obligation.'+body.action+':'+item_id, actor, change)

        @self.router.post('/{object_id}/reopen')
        def reopen(object_id: str, body: Completion, actor=Depends(auth.write)):
            def change(row, db):
                self.contract(object_id, db)
                data = self.plan(row)
                if data['status'] not in {'completed','archived'}:
                    raise Conflict('只有已办结或已归档的履约清单需要重开。')
                data['obligation_history'].append(self.history('contract_reopened', actor['username'],
                    note=body.note, previous_status=data['status'], previous_result=data.get('result'),
                    previous_archive_note=data.get('archive_note')))
                data.update(status='active', result=None, archive_note=None)
                return data
            with self.lock:
                return self.store.change(object_id, body.version, 'obligation.reopen_contract', body.key,
                    [body.model_dump(mode='json'),actor['username']], change)

        @self.router.get('/{object_id}/archive-package')
        def archive(object_id: str):
            with self.lock:
                with self.store.connect() as db:
                    row = self.contract(object_id, db)
                    if row['data']['status'] not in {'completed','archived'} or 'obligations' not in row['data']:
                        raise Conflict('请先核对履约清单并办结，再下载合同归档包。')
                    self.validate_closed(row, db)
                    bundle = ArchiveBundle()
                    from core.legal_resolution_recheck import collect_resolution_ledger
                    marker = collect_resolution_ledger(self.legal, row, db, bundle)
                    archived_row = without_bytes(row)
                    archived_row['resolution_ledger'] = marker
                    bundle.json('contract/record.json', archived_row, 'contract-history')
                    bundle.add('contract/source.txt', row['data']['source'].encode('utf-8'), 'source-text')
                    doc = row['data'].get('source_document')
                    if doc:
                        bundle.add('contract/original'+suffix(doc['filename']), base64.b64decode(doc['content_base64'],validate=True), 'contract-original')
                    for ref in row['data'].get('originals',[]):
                        meta, raw = self.evidence.read(object_id, ref, db)
                        bundle.add('originals/'+ref+suffix(meta['filename']), raw, 'obligation-original', filename=meta['filename'])
                # Release the legal SQLite transaction but retain the shared
                # business lock before the financial graph reads legal sources.
                if self.financial:self.financial.collect(bundle,row)
                if self.renewal:self.renewal.collect(bundle,row)
                seal_id=(row['data'].get('execution') or {}).get('seal_id')
                if seal_id:
                    if not self.seals:raise Conflict('用印台账暂不可核对，请稍后重试。')
                    self.seals.collect(bundle,seal_id)
                from core import archive_verify
                from pathlib import Path
                bundle.add('verify.py', Path(archive_verify.__file__).read_bytes(), 'offline-verifier')
                raw = bundle.finish(format='contract-obligations/2', contract_id=object_id,
                                    version=row['version'], closed_at_export=True)
            return Response(raw, media_type='application/zip', headers={'Cache-Control':'no-store',
                'Content-Disposition':f'attachment; filename="contract-{object_id}.zip"'})

    @staticmethod
    def history(action, actor, **extra):
        return {'action':action, 'actor':actor, 'at':datetime.now(timezone.utc).isoformat(), **deepcopy(extra)}

    def new_item(self, item, actor):
        terms = item.model_dump(mode='json')
        return {'id':str(uuid4()), 'terms':terms, 'status':'pending', 'reminder_due':None, 'result':None,
                'history':[self.history('confirmed', actor, terms=terms)]}

    def contract(self, object_id, db):
        return self.evidence.owner(object_id, db)

    @staticmethod
    def _money(value: Decimal) -> str:
        return format(value.quantize(Decimal('0.01')), 'f')

    def summary_for(self, row, db):
        """Build one contract summary without exposing record identifiers."""
        data = row['data']
        obligations = data.get('obligations') or []
        today = self.today()
        status_counts = Counter()
        kind_counts = Counter()
        due_buckets = Counter(overdue=0, due_within_7_days=0,
                              due_within_30_days=0, due_later=0)
        amounts = {'payable': Decimal('0.00'), 'receivable': Decimal('0.00')}
        items = []
        for item in obligations:
            terms = item.get('terms') or {}
            status = str(item.get('status') or 'unknown')
            kind = str(terms.get('kind') or 'other')
            status_counts[status] += 1
            kind_counts[kind] += 1
            amount = terms.get('amount')
            if kind in amounts and amount is not None:
                try:
                    amounts[kind] += Decimal(str(amount))
                except (ArithmeticError, TypeError, ValueError):
                    pass
            due = item.get('reminder_due') or terms.get('due')
            delta = None
            if status == 'pending' and due:
                try:
                    delta = (date.fromisoformat(due) - today).days
                except (TypeError, ValueError):
                    delta = None
                if delta is not None:
                    if delta < 0:
                        due_buckets['overdue'] += 1
                    elif delta <= 7:
                        due_buckets['due_within_7_days'] += 1
                    elif delta <= 30:
                        due_buckets['due_within_30_days'] += 1
                    else:
                        due_buckets['due_later'] += 1
            items.append({
                'title': str(terms.get('title') or '未命名事项')[:200],
                'kind': kind,
                'responsible': str(terms.get('responsible') or '')[:100],
                'status': status,
                'due': str(due or '')[:32],
                'amount': (str(amount) if amount is not None else None),
                'days_from_today': delta,
            })
        try:
            problems = self.problems(row, db)
        except (Conflict, Missing, ValueError):
            problems = ['履约资料暂不可完整核对，请打开合同原文和履约清单。']
        return {
            'available': True,
            'mode': 'deterministic-read-only',
            'mutated': False,
            'requires_human_confirmation': True,
            'contract_status': data.get('status'),
            'title': str((data.get('fields') or {}).get('title') or '待核对合同')[:120],
            'obligation_count': len(obligations),
            'status_counts': dict(status_counts),
            'kind_counts': dict(kind_counts),
            'due_buckets': dict(due_buckets),
            'amounts': {key: self._money(value) for key, value in amounts.items()},
            'problem_count': len(problems),
            'problems': [str(problem)[:240] for problem in problems[:30]],
            'items': items[:100],
            'truncated': len(items) > 100,
            'coverage': '只读取本合同已登记的履约事项、约定日期、办理状态和可核对问题；不判断法律效力、法定期限、违约责任或是否应当付款。',
            'data_boundary': '金额只代表合同履约事项中已登记的约定金额，不是会计确认、银行余额、税务结论或法律意见；日期提醒不等于法定期限。',
        }

    def agent_summary(self):
        """Return a bounded identifier-free cross-contract projection."""
        with self.store.connect() as db:
            rows = [self.store.row(raw) for raw in db.execute(
                "SELECT * FROM records WHERE kind='contract' ORDER BY rowid DESC LIMIT 200")]
            contract_status = Counter()
            status_counts = Counter()
            due_buckets = Counter(overdue=0, due_within_7_days=0,
                                  due_within_30_days=0, due_later=0)
            kind_counts = Counter()
            amounts = {'payable': Decimal('0.00'), 'receivable': Decimal('0.00')}
            problem_count = 0
            obligation_count = 0
            for row in rows:
                contract_status[str(row['data'].get('status') or 'unknown')] += 1
                summary = self.summary_for(row, db)
                obligation_count += summary['obligation_count']
                status_counts.update(summary['status_counts'])
                kind_counts.update(summary['kind_counts'])
                due_buckets.update(summary['due_buckets'])
                problem_count += summary['problem_count']
                for key in amounts:
                    amounts[key] += Decimal(summary['amounts'][key])
            items = [
                {'kind': '合同履约', 'bucket': '逾期待办', 'count': due_buckets['overdue']},
                {'kind': '合同履约', 'bucket': '7日内到期', 'count': due_buckets['due_within_7_days']},
                {'kind': '合同履约', 'bucket': '30日内到期', 'count': due_buckets['due_within_30_days']},
                {'kind': '合同履约', 'bucket': '已登记问题', 'count': problem_count},
            ]
            return {
                'tool': 'legal.obligation_summary',
                'domain': 'legal',
                'available': True,
                'mode': 'deterministic-read-only',
                'mutated': False,
                'requires_human_confirmation': True,
                'contract_count': len(rows),
                'truncated': len(rows) >= 200,
                'obligation_count': obligation_count,
                'contract_status_counts': dict(contract_status),
                'status_counts': dict(status_counts),
                'kind_counts': dict(kind_counts),
                'due_buckets': dict(due_buckets),
                'amounts': {key: self._money(value) for key, value in amounts.items()},
                'problem_count': problem_count,
                'items': items,
                'coverage': '只读取本机已登记合同履约清单的数量、状态、到期分层和问题数量；不提供法律意见、法定期限判断、付款授权或自动催办。',
                'data_boundary': '汇总不代表合同真实有效、义务已履行或应当付款；请打开对应合同原文、签署依据和履约原件人工核对。',
            }

    def upload_guard(self, row, db):
        if row['data']['status'] != 'active':
            raise Conflict('请先确认或重开当前合同，再补充履约依据；被替代版本不能更改。')
        self.source(row)

    @staticmethod
    def plan(row):
        if 'obligations' not in row['data']:
            raise Conflict('请先建立履约清单，再逐项办理。')
        return deepcopy(row['data'])

    @staticmethod
    def find(data, item_id):
        item = next((i for i in data['obligations'] if i['id']==item_id),None)
        if item is None:
            raise Missing('未找到本合同的履约事项，请刷新后再试。')
        return item

    def source(self, row):
        data = row['data']
        if sha256(data['source'].encode('utf-8')).hexdigest() != data['source_sha256']:
            raise Conflict('合同原文校验未通过，请保留记录并检查备份。')
        doc = data.get('source_document')
        if doc:
            try:
                raw = base64.b64decode(doc['content_base64'],validate=True)
                if len(raw)!=doc['size'] or sha256(raw).hexdigest()!=doc['sha256'] or doc['text_sha256']!=data['source_sha256']:
                    raise ValueError()
            except (ValueError,TypeError,KeyError):
                raise Conflict('合同原件校验未通过，请保留记录并检查备份。') from None

    def write(self, object_id, body, action, actor, change):
        def guarded(row, db):
            self.contract(object_id, db)
            if row['data']['status'] != 'active':
                raise Conflict('请先确认合同；已办结或归档的合同须先重开，被替代版本不能继续办理。')
            self.source(row)
            return change(row, db)
        with self.lock:
            return self.store.change(object_id, body.version, action, body.key,
                [body.model_dump(mode='json'),actor['username']], guarded)

    def item_problems(self, row, item, db):
        problems=[]
        if item['status']=='pending':
            problems.append(item['terms']['title']+'：尚未登记完成或解除结果。')
        elif item['status'] not in {'completed','waived'}:
            problems.append(item['terms']['title']+'：办理状态需要核对。')
        else:
            try:
                self.evidence.check(row['id'], (item.get('result') or {}).get('evidence',[]),db)
            except (Conflict,Missing,ValueError):
                problems.append(item['terms']['title']+'：结果依据缺失或损坏，请重开后补充。')
            if self.execution and row['data'].get('execution_history'):
                signing = self.execution.status(row,db)
                current = ({'fingerprint':signing['fingerprint'],
                    'event':self.execution.marker(signing['record'])} if signing['current'] else None)
                if (item.get('result') or {}).get('execution_check') != current:
                    problems.append(item['terms']['title']+'：签署结果曾改变，请重开并重新核对本项办理结果。')
        if self.financial:problems.extend(self.financial.problems(row,item,db))
        elif item['terms']['kind'] in {'payable','receivable'} and item['status']=='completed':
            problems.append('财务记录暂不可核对，不能确认收付款履约结果。')
        if self.renewal:problems.extend(self.renewal.problems(row,item,db))
        elif item['terms']['kind']=='renewal' and item['status']=='completed':
            problems.append('续约资料暂不可核对，不能确认续约结果。')
        return problems

    def problems(self, row, db):
        problems=[]
        if self.execution and row['data'].get('execution_history') and not self.execution.status(row,db)['current']:
            problems.append('已登记的签署结果失效或被撤回，请对照签署原件重新登记后再办结。')
        if 'obligations' not in row['data']:
            return problems
        try:self.source(row)
        except Conflict as error:problems.append(str(error))
        for item in row['data']['obligations']:
            problems.extend(self.item_problems(row,item,db))
        for ref in row['data'].get('originals',[]):
            try:self.evidence.read(row['id'],ref,db)
            except (Conflict,Missing):problems.append('有原件缺失或损坏，请核对备份；历史原件也须保留。')
        return problems

    def validate_closed(self, row, db):
        problems=self.problems(row,db)
        if problems:raise Conflict('履约清单尚不能办结：'+problems[0])

    def _insert(self, db, kind, data):
        identifier=str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(identifier,kind,1,encoded(data)))
        self.store.event(db,identifier,'created',1)
        return self.store.get(identifier,db)

    def _replace(self, db, row, data, action):
        db.execute('UPDATE records SET version=?,data=? WHERE id=?',(row['version']+1,encoded(data),row['id']))
        self.store.event(db,row['id'],action,row['version']+1)
        return self.store.get(row['id'],db)

    def reminder_sources(self, db):
        cases=[]
        for r in db.execute("SELECT * FROM records WHERE kind='contract'"):
            row=self.store.row(r);data=row['data']
            if 'obligations' not in data:continue
            steps={};definitions=[]
            source_problem=False
            try:self.source(row)
            except Conflict:source_problem=True
            if any('error' in meta for meta in self.evidence.metadata(row,db)):
                source_problem=True
            if self.execution and data.get('execution_history') and not self.execution.status(row,db)['current']:
                source_problem=True
            for item in data['obligations']:
                t=item['terms'];key=item['id']
                invalid=bool(self.item_problems(row,item,db)) or source_problem
                due=item.get('reminder_due') or t['due']
                notify=due if item.get('reminder_due') else (date.fromisoformat(due)-timedelta(days=t['notice_days'])).isoformat()
                if invalid and (item['status'] != 'pending' or source_problem):
                    notify=min(notify,self.today().isoformat())
                steps[key]={'status':'pending' if invalid else 'completed', 'due':due,
                            'notify_on':notify, 'history':item['history'], 'cycle':invalid}
                definitions.append({'key':key,'title':t['title']+' · '+t['responsible']})
            cases.append({'id':row['id'],'data':{'title':data['fields']['title'],
                'status':'cancelled' if data['status']=='superseded' else 'active',
                'history':data['obligation_history'], 'definition':{'steps':definitions}, 'steps':steps}})
        return cases
