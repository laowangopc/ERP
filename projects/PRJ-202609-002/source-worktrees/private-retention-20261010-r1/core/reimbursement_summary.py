"""Bounded read-only reimbursement balances; native evidence checks stay authoritative."""
from collections import Counter
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import re
import sqlite3
from core.store import is_postgres_store, open_readonly
from uuid import UUID

from core.store import Conflict, Missing, Store

MAX_CLAIMS = 50
MAX_SOURCE_ROWS = 1200
MAX_ITEMS = 20
STAGES = ('draft', 'submitted', 'returned', 'approved', 'closed', 'cancelled')
DATE = re.compile(r'(?<!\d)(\d{4})[-/年](\d{1,2})月?(?!\d)')
BARE = re.compile(r'(?<!\d)(\d{1,2})月(?!\d)')
BASE = dict(tool='finance.reimbursement_summary', domain='finance', mode='deterministic-read-only',
    mutated=False, requires_human_confirmation=True,
    coverage='按报销提交月份核对已登记报销及当前批准、付款和退款依据；不批准报销、不分配付款、不办理结案。',
    data_boundary='金额来自本系统当前有效依据，不是银行实时余额或会计结论。待批准、已取消或依据失效的单据不计入已核对待付金额；原件和人员资料不发送模型。')


def _period(year, month):
    try:
        return date(year, month, 1).strftime('%Y-%m')
    except ValueError:
        raise ValueError('请填写有效的报销月份，例如“2026年9月”。') from None


def reimbursement_period(question, today):
    if not isinstance(question, str) or not 2 <= len(question.strip()) <= 2000 or type(today) is not date:
        raise ValueError('请写明要核对的报销月份，或查询全部记录。')
    text = re.sub(r'\s+', '', question)
    if re.search(r'去年|前年|今年|明年|全年|季度|半年|近[^，。；]*个?月|未来|下个?月', text):
        raise ValueError('目前可核对一个报销月份或全部记录，请写明例如“2026年9月报销进度”。')
    periods = []
    for match in DATE.finditer(text):
        periods.append(_period(int(match[1]), int(match[2])))
    remaining = DATE.sub('', text)
    for match in BARE.finditer(remaining):
        periods.append(_period(today.year, int(match[1])))
    for token in re.findall(r'本月|这个月|当月|上个月|上月', text):
        value = (today.replace(day=1)-timedelta(days=1)) if token in ('上月', '上个月') else today
        periods.append(value.strftime('%Y-%m'))
    if len(set(periods)) > 1 or (periods and re.search(r'(?:全部|所有)(?:记录|月份)?(?:和|以及|、)', text)):
        raise ValueError('问题里有多个月份范围，请先选一个报销月份，或单独查询全部记录。')
    return periods[0] if periods else None


def unavailable():
    return {**BASE, 'available': False, 'period': None, 'summary': None, 'items': [],
        'message': '报销摘要暂不可读取，不能据此判断没有待付款。请打开报销申请核对当前记录。'}


def _database(store):
    path = Path(store.path).absolute()
    if is_postgres_store(path):
        return path, ('postgresql', str(path))
    if path.parent != Path(store.root).absolute() or str(path).startswith('\\\\'):
        raise ValueError('finance database path mismatch')
    for item in (path, *path.parents):
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise ValueError('linked finance database')
    info = path.stat()
    if not path.is_file() or info.st_nlink != 1:
        raise ValueError('finance database is not a single regular file')
    return path, (info.st_dev, info.st_ino)


def _amount(value, *, signed=False):
    if not isinstance(value, str) or not re.fullmatch(r'-?\d{1,12}\.\d{2}' if signed else r'\d{1,12}\.\d{2}', value):
        raise ValueError('invalid native amount')
    return Decimal(value)


@contextmanager
def _snapshot(store, expected):
    path, identity = _database(store)
    database = open_readonly(path, timeout=10)
    try:
        database.row_factory = sqlite3.Row
        database.execute('PRAGMA query_only=ON')
        database.execute('BEGIN')
        if [row[0] for row in database.execute('SELECT domain FROM identity')] != [expected]:
            raise ValueError('source identity mismatch')
        yield database
        if _database(store) != (path, identity):
            raise ValueError('source database changed during read')
    finally:
        database.close()


def _counts(cashbook, database, period, admin_db, people_db):
    expected = 'finance' + (':production' if cashbook.store.mode == 'production' else '') + ':cashbook'
    if [row[0] for row in database.execute('SELECT domain FROM identity')] != [expected]:
        raise ValueError('finance identity mismatch')
    total = database.execute("SELECT COUNT(*) FROM records WHERE kind='reimbursement'").fetchone()[0]
    source_rows = sum(connection.execute('SELECT COUNT(*) FROM records').fetchone()[0]
                      for connection in (database, admin_db, people_db))
    selected = [] if source_rows > MAX_SOURCE_ROWS else database.execute(
        "SELECT * FROM records WHERE kind='reimbursement' ORDER BY rowid DESC LIMIT ?", (MAX_CLAIMS,)).fetchall()
    counts, stages, items = Counter(), Counter(), []
    pending_amount = Decimal(0)
    for raw in selected:
        try:
            row = Store.row(raw)
            facts = row['data']['facts']
            submitted = date.fromisoformat(facts['submitted_on'])
            if submitted.isoformat() != facts['submitted_on']:
                raise ValueError('invalid submission date')
            if period is not None and submitted.strftime('%Y-%m') != period:
                counts['outside_period_claims'] += 1
                continue
            status = row['data']['status']
            identifier, code = row['id'], facts['code']
            if (status not in STAGES or str(UUID(identifier)) != identifier or not isinstance(code, str)
                    or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{1,79}', code)):
                raise ValueError('invalid claim structure')
            category, item, amount, partial = None, None, Decimal(0), False
            if status == 'cancelled':
                category = 'cancelled_claims'
            elif status in ('draft', 'submitted', 'returned'):
                category = 'not_approved_claims'
            else:
                employee = (Store.row(people_db.execute('SELECT * FROM records WHERE id=?',
                            (facts['employee_id'],)).fetchone()) if facts.get('employee_id') else None)
                check = cashbook.reimbursements.detail(row, database, employee=employee, admin_db=admin_db)
                if not isinstance(check['problems'], list) or type(check['closed_current']) is not bool:
                    raise ValueError('invalid native check')
                if check['problems'] or (status == 'closed' and not check['closed_current']):
                    category = 'needs_review_claims'
                    item = dict(kind='reimbursement', id=identifier, status='needs_review',
                        label=code+'：当前依据需要重新核对，未计入待付金额')
                else:
                    approved = _amount(check['approved'])
                    paid, refunded = _amount(check['paid']), _amount(check['refunded'])
                    net, remaining = _amount(check['net'], signed=True), _amount(check['remaining'], signed=True)
                    if paid-refunded != net or approved-net != remaining:
                        raise ValueError('inconsistent native balance')
                    if remaining > 0:
                        category, amount, partial = 'pending_claims', remaining, net > 0
                        item = dict(kind='reimbursement', id=identifier, status='pending',
                            remaining=f'{remaining:.2f}', partial=partial,
                            label=code+('：部分付款，尚待付 ' if partial else '：尚待付 ')+f'{remaining:.2f} 元')
                    elif remaining < 0:
                        category = 'overpaid_claims'
                        item = dict(kind='reimbursement', id=identifier, status='overpaid',
                            label=code+'：付款净额超过当前批准金额，请重新核对退款归属')
                    else:
                        category = 'settled_claims'
            # Counter and amount changes happen only after all native checks.
            counts[category] += 1
            counts['partially_paid_claims'] += int(partial)
            stages[status] += 1
            pending_amount += amount
            if item is not None:
                items.append(item)
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, Conflict, Missing, OSError):
            counts['unreadable_claims'] += 1
    checked = sum(stages.values())
    summary = dict(registered_claims=total, checked_claims=checked,
        outside_period_claims=counts['outside_period_claims'], unreadable_claims=counts['unreadable_claims'],
        omitted_claims=total-len(selected), pending_amount=f'{pending_amount:.2f}',
        stages={key: stages[key] for key in STAGES},
        **{key: counts[key] for key in ('pending_claims', 'partially_paid_claims', 'not_approved_claims',
            'cancelled_claims', 'settled_claims', 'needs_review_claims', 'overpaid_claims')})
    assert checked+summary['outside_period_claims']+summary['unreadable_claims']+summary['omitted_claims'] == total
    summary['coverage_complete'] = summary['unreadable_claims'] == summary['omitted_claims'] == 0
    summary['omitted_items'] = max(0, len(items)-MAX_ITEMS)
    return summary, items[:MAX_ITEMS]


def reimbursement_summary(cashbook, period=None):
    store = getattr(cashbook, 'store', None)
    native = getattr(cashbook, 'reimbursements', None)
    if (getattr(store, 'domain', None) != 'finance' or getattr(native, 'store', None) is not store
            or not callable(getattr(native, 'detail', None))):
        return unavailable()
    try:
        if period is not None:
            if not isinstance(period, str) or not re.fullmatch(r'\d{4}-\d{2}', period):
                raise ValueError('invalid period')
            date.fromisoformat(period+'-01')
        with cashbook.lock:
            today = cashbook.today()
            if type(today) is not date:
                raise ValueError('invalid source business date')
            suffix = ':production' if store.mode == 'production' else ''
            admin, people = cashbook.people.admin, cashbook.people.people
            if admin.mode != store.mode or people.mode != store.mode:
                raise ValueError('mixed source modes')
            # Do not use Store.connect(): it creates missing files and reserves
            # a writer. Pass verified read participants into the native check.
            with _snapshot(store, 'finance'+suffix+':cashbook') as database, \
                    _snapshot(admin, 'admin'+suffix) as admin_db, \
                    _snapshot(people, 'people'+suffix) as people_db:
                summary, items = _counts(cashbook, database, period, admin_db, people_db)
    except (sqlite3.Error, ValueError, OSError, AttributeError, TypeError):
        return unavailable()
    return {**BASE, 'available': True, 'period': period,
        'as_of': today.isoformat(), 'summary': summary, 'items': items,
        'scope_note': '按报销提交月份 '+period+' 核对（不是付款发生月份）。' if period else '按全部已登记报销核对。'}
