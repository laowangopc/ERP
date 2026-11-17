"""Manual, evidence-backed opening funds and read-only rolling cash planning.

No bank balance lookup, accounting balance, payment instruction or model call.
Missing/unapproved plans and unverifiable cash evidence never become zero funds.
"""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from core.contracts import Command, Input
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing, encoded
from finance_operations.planning import period_ok
from finance_operations.service import money


class OpeningInput(Input):
    key: str = Field(min_length=8, max_length=128)
    version: int = Field(ge=0)
    balance: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    currency: Literal['CNY'] = 'CNY'
    coverage: Literal['all_recorded_cash_accounts']
    basis_reference: str = Field(min_length=2, max_length=300)
    note: str = Field(min_length=8, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False


class OpeningConfirm(Command):
    evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    note: str = Field(min_length=8, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False


class OpeningReopen(Command):
    note: str = Field(min_length=8, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool = False


def fingerprint(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def periods(start, months):
    period_ok(start)
    if type(months) is not int or not 1 <= months <= 12:
        raise ValueError('请查看 1 至 12 个月的资金计划。')
    year, month = map(int, start.split('-'))
    index = year * 12 + month - 1
    if index + months - 1 > 2099 * 12 + 11:
        raise ValueError('预测月份不能超过 2099 年 12 月。')
    return [f'{(index+i)//12:04d}-{(index+i)%12+1:02d}' for i in range(months)]


class FinanceForecast:
    def __init__(self, finance, auth):
        self.finance, self.store, self.lock = finance, finance.store, finance.lock
        self.files = RecordEvidence(self.store, 'cash_opening', self.lock,
                                    upload_guard=self.upload_guard)
        self.router = APIRouter(prefix='/api/finance-operations/forecast',
                                dependencies=[Depends(auth.read)])
        originals = APIRouter(prefix='/openings')
        self.files.routes(originals, auth)
        self.router.include_router(originals)

        @self.router.get('/opening/{period}')
        def opening_detail(period: str, request: Request):
            with auth.lock:
                auth.read(request)
                with self.lock, self.store.connect() as db:
                    result = self.opening_detail(period, db)
                    auth.read(request)
                return result

        @self.router.post('/opening/{period}')
        def save_opening(period: str, body: OpeningInput, request: Request):
            with auth.lock:
                actor = auth.write(request)['username']
                return self.save_opening(period, body, actor, guard=lambda: auth.write(request))

        @self.router.post('/openings/{identifier}/confirm')
        def confirm_opening(identifier: str, body: OpeningConfirm, request: Request):
            with auth.lock:
                actor = auth.write(request)['username']
                return self.confirm(identifier, body, actor, guard=lambda: auth.write(request))

        @self.router.post('/openings/{identifier}/reopen')
        def reopen_opening(identifier: str, body: OpeningReopen, request: Request):
            with auth.lock:
                actor = auth.write(request)['username']
                return self.reopen(identifier, body, actor, guard=lambda: auth.write(request))

        @self.router.get('/projection')
        def projection(request: Request, start_period: str, months: int = Query(ge=1, le=12, default=6)):
            with auth.lock:
                auth.read(request)
                with self.lock, self.store.connect() as db:
                    result = self.project(start_period, months, db)
                    auth.read(request)
                return result

    def check_mode(self, body):
        if body.synthetic != (self.store.mode == 'synthetic-only'):
            raise ValueError('请按当前工作区的数据模式登记期初资金。')

    @staticmethod
    def upload_guard(row, db):
        if row['data']['status'] != 'draft':
            raise Conflict('期初资金已经确认，请先重新打开核对再补充原件。')

    def opening(self, period, db):
        period_ok(period)
        row = db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',
                         ('cash_opening', 'cash-opening:' + period)).fetchone()
        return self.store.row(row) if row else None

    def basis(self, row, db, evidence_ids):
        selected = self.files.check(row['id'], evidence_ids, db)
        originals = [self.files.read(row['id'], ref, db)[0]
                     for ref in row['data'].get('originals', [])]
        if not set(selected).issubset({item['id'] for item in originals}):
            raise Conflict('所选依据不在当前期初资金记录中，请重新核对。')
        return fingerprint([row['data']['facts'], selected,
                            [[item['id'], item['size'], item['sha256']] for item in originals]])

    def current(self, row, db):
        if not row:
            return False, '尚未登记本月月初资金；不会用零代替缺失余额。'
        data = row['data']
        if data['status'] != 'confirmed' or not data.get('confirmation'):
            return False, '月初资金尚未完成原件核对和本人确认。'
        confirmation = data['confirmation']
        try:
            if confirmation['record_version'] != row['version']:
                raise Conflict('月初资金记录已变化，请重新核对。')
            if self.basis(row, db, confirmation['evidence_ids']) != confirmation['basis_fingerprint']:
                raise Conflict('月初资金依据已变化，请重新核对后再预测。')
        except (Conflict, Missing, ValueError, KeyError, TypeError) as error:
            return False, str(error) if isinstance(error, (Conflict, Missing)) else '月初资金确认依据需要重新核对。'
        return True, ''

    def opening_detail(self, period, db):
        row = self.opening(period, db)
        current, problem = self.current(row, db)
        return {'opening': row, 'current': current, 'problem': problem,
                'originals': self.files.metadata(row, db) if row else [],
                'data_boundary': '这是本人登记的人民币月初资金，不是系统连接银行取得的实时余额。'
                                 '范围须与工作台的全部已登记收付款账户一致；原件哈希只验证文件完整性，不证明银行真实性。'}

    def save_opening(self, period, body, actor, *, guard=None):
        period_ok(period)
        self.check_mode(body)
        payload = body.model_dump(mode='json')
        def operation(db):
            prior = self.opening(period, db)
            if (prior['version'] if prior else 0) != body.version:
                raise Conflict('期初资金已被更新，请刷新后重新核对。')
            facts = {key: payload[key] for key in ('currency', 'coverage', 'basis_reference', 'note')}
            facts.update(period=period, as_of=period + '-01', balance=money(body.balance))
            data = {'facts': facts, 'status': 'draft', 'originals': [], 'confirmation': None,
                    'history': [], 'actor': actor, 'at': datetime.now(timezone.utc).isoformat()}
            if prior:
                data['originals'] = deepcopy(prior['data']['originals'])
                data['history'] = self.history(prior, 'revise', actor, body.note)
                self.finance.replace(db, prior, data, 'cash_opening.revise')
                return self.store.get(prior['id'], db)
            identifier = str(uuid4())
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (identifier, 'cash_opening', 1, encoded(data), 'cash-opening:' + period))
            self.store.event(db, identifier, 'created', 1)
            return self.store.get(identifier, db)
        with self.lock:
            return self.store.command(body.key, ['cash_opening.save', period, payload, actor], operation, guard=guard)

    @staticmethod
    def history(row, action, actor, note):
        result = deepcopy(row['data'].get('history', []))
        if len(result) >= 2000:
            raise Conflict('期初资金核对历史已达上限，请保留记录并联系维护人员。')
        result.append({'action': action, 'actor': actor, 'note': note,
                       'at': datetime.now(timezone.utc).isoformat(), 'version': row['version'],
                       'facts': deepcopy(row['data']['facts']), 'status': row['data']['status'],
                       'confirmation': deepcopy(row['data'].get('confirmation'))})
        return result

    def confirm(self, identifier, body, actor, *, guard=None):
        self.check_mode(body)
        def change(row, db):
            self.files.owner(identifier, db)
            if row['data']['status'] != 'draft':
                raise Conflict('本期初资金不是待确认状态，请刷新后核对。')
            if date.fromisoformat(row['data']['facts']['as_of']) > self.finance.today():
                raise ValueError('未来月初尚未发生，不能把预计资金确认为实际期初余额。')
            refs = [str(ref) for ref in body.evidence_ids]
            source = self.basis(row, db, refs)
            data = deepcopy(row['data'])
            data['history'] = self.history(row, 'confirm', actor, body.note)
            data['status'] = 'confirmed'
            data['confirmation'] = {'record_version': row['version'] + 1, 'basis_fingerprint': source,
                'evidence_ids': refs, 'actor': actor, 'note': body.note,
                'at': datetime.now(timezone.utc).isoformat()}
            return data
        with self.lock:
            return self.store.change(identifier, body.version, 'cash_opening.confirm', body.key,
                                     [body.model_dump(mode='json'), actor], change, guard=guard)

    def reopen(self, identifier, body, actor, *, guard=None):
        self.check_mode(body)
        def change(row, db):
            self.files.owner(identifier, db)
            if row['data']['status'] != 'confirmed':
                raise Conflict('本期初资金尚未确认，无需重新打开。')
            data = deepcopy(row['data'])
            data['history'] = self.history(row, 'reopen', actor, body.note)
            data.update(status='draft', confirmation=None)
            return data
        with self.lock:
            return self.store.change(identifier, body.version, 'cash_opening.reopen', body.key,
                                     [body.model_dump(mode='json'), actor], change, guard=guard)

    def project(self, start, months, db):
        sequence = periods(start, months)
        opening = self.opening_detail(start, db)
        today = self.finance.today().isoformat()
        balance = Decimal(opening['opening']['data']['facts']['balance']) if opening['current'] else None
        initial = balance
        cash_rows = self.finance.all(db, 'cash_entry')
        rows, source_rows = [], []
        for period in sequence:
            plan = self.finance.planning.plan(period, db)
            approved = bool(plan and plan['data'].get('approval', {}).get('status') == 'approved')
            actual_only = period < today[:7]
            issues, entries = [], []
            totals = {name: Decimal(0) for name in ('payment', 'refund_in', 'receipt', 'refund_out')}
            for cash in sorted(cash_rows, key=lambda item: item['id']):
                data, facts = cash['data'], cash['data']['facts']
                if facts['occurred_on'][:7] != period or data['status'] != 'confirmed':
                    continue
                try:
                    source = self.finance.source(cash, db)
                    totals[facts['direction']] += Decimal(facts['amount'])
                    entries.append({'id': cash['id'], 'version': cash['version'], 'direction': facts['direction'],
                                    'amount': facts['amount'], 'reference': facts['reference'], 'current': True})
                except (Conflict, Missing, ValueError, KeyError, TypeError) as error:
                    source = None
                    message = str(error) if isinstance(error, (Conflict, Missing)) else '收付款依据需要重新核对。'
                    issues.append({'kind': 'cash_source_changed', 'entry_id': cash['id'], 'message': message})
                    entries.append({'id': cash['id'], 'version': cash['version'], 'reference': facts['reference'],
                                    'amount': facts['amount'], 'current': False})
                source_rows.append([cash['id'], cash['version'], data, source])
            inflow, outflow = totals['receipt'] - totals['refund_out'], totals['payment'] - totals['refund_in']
            if not actual_only and not approved:
                issues.append({'kind': 'approved_plan_missing', 'message': '本月计划未建立或未批准；预计收支和余额待补齐，不按零计算。'})
            future_known = actual_only or approved
            remaining_in = Decimal(0) if actual_only else max(Decimal(plan['data']['planned_inflow']) - inflow, Decimal(0)) if approved else None
            remaining_out = Decimal(0) if actual_only else max(Decimal(plan['data']['planned_outflow']) - outflow, Decimal(0)) if approved else None
            projected_in = inflow + remaining_in if future_known and not any(x['kind'] == 'cash_source_changed' for x in issues) else None
            projected_out = outflow + remaining_out if projected_in is not None else None
            begin = balance
            balance = begin + projected_in - projected_out if begin is not None and projected_in is not None else None
            rows.append({'period': period, 'status': 'blocked' if issues else 'actual_only' if actual_only else 'projected',
                'plan': {'id': plan['id'], 'version': plan['version'], 'status': plan['data']['approval']['status'],
                         'planned_inflow': plan['data']['planned_inflow'], 'planned_outflow': plan['data']['planned_outflow']} if plan else None,
                'actual': {'net_inflow': money(inflow), 'net_outflow': money(outflow), 'net_cashflow': money(inflow-outflow)},
                'remaining': {'net_inflow': money(remaining_in) if remaining_in is not None else None,
                              'net_outflow': money(remaining_out) if remaining_out is not None else None},
                'projected': {'net_inflow': money(projected_in) if projected_in is not None else None,
                              'net_outflow': money(projected_out) if projected_out is not None else None},
                'opening_balance': money(begin) if begin is not None else None,
                'ending_balance': money(balance) if balance is not None else None,
                'funding_gap': money(-balance) if balance is not None and balance < 0 else '0.00' if balance is not None else None,
                'issues': issues, 'entries': entries})
        source = {'start_period': start, 'months': months, 'today': today, 'opening': opening,
                  'plans': [self.finance.planning.plan(period, db) for period in sequence], 'cash': source_rows}
        return {'start_period': start, 'months': months, 'as_of': today, 'currency': 'CNY',
            'opening': opening, 'initial_balance': money(initial) if initial is not None else None,
            'complete': all(row['ending_balance'] is not None for row in rows), 'rows': rows,
            'fingerprint': fingerprint(source),
            'data_boundary': '月初资金由本人登记并核对原件，不是实时银行余额。已结束月份只算已登记实际收支；'
                '本月和以后月份只使用当前已批准计划，按“剩余净收支目标＝计划减已发生，最低为零”推算。'
                '实际收付款不再重复相加；待付款占用也不额外加算，请在对应月度计划核对覆盖情况。'
                '缺失或变化的依据会中断余额推算，后续月份不能按零接续。这不是会计报表、付款批准或资金到账保证。'}
