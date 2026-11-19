"""Identifier- and amount-free H10 progress over native payroll source checks.

The native inspector remains authoritative for source freshness, original
integrity and independent-statement differences. Only fixed counters leave
this local projection; neither its private rows nor errors reach a model.
"""
from collections import Counter
from datetime import date
from pathlib import Path
import sqlite3
from core.store import is_postgres_store, open_readonly

MAX_BATCHES = 50
MAX_SOURCE_ROWS = 1200
STAGES = ('draft', 'prepared', 'reconciled', 'archived', 'cancelled')
BASE = {
    'tool': 'people.payroll_summary', 'domain': 'people',
    'mode': 'deterministic-read-only', 'mutated': False, 'requires_human_confirmation': True,
    'payment_verified': False, 'professional_approval_verified': False,
    'coverage': '核对已登记工资资料的准备、结算表核对、归档和重新核对数量；不填写金额、不确认结果、不执行发薪。',
    'data_boundary': '资料已归档不代表工资已发，也不证明工资规则、个税、社保或专业审批正确。这里只反映已登记批次；员工资料、金额和原件不发送模型。',
}


def unavailable():
    return {**BASE, 'available': False, 'as_of': None, 'summary': None, 'items': [],
        'message': '工资资料摘要暂不可读取；不代表没有待办或已经完成。请打开工资资料逐批核对。'}


def _database(store):
    path = Path(store.path).absolute()
    if is_postgres_store(path):
        return path, ('postgresql', str(path))
    if path.parent != Path(store.root).absolute() or str(path).startswith('\\\\'):
        raise ValueError('payroll database path mismatch')
    for item in (path, *path.parents):
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise ValueError('linked payroll database')
    info = path.stat()
    if not path.is_file() or info.st_nlink != 1:
        raise ValueError('payroll database is not a single regular file')
    return path, (info.st_dev, info.st_ino)


def _counts(service, db):
    store, payroll = service.people, service.payroll
    expected = 'people' + (':production' if store.mode == 'production' else '')
    if [row[0] for row in db.execute('SELECT domain FROM identity')] != [expected]:
        raise ValueError('people identity mismatch')
    total = db.execute("SELECT COUNT(*) FROM records WHERE kind='payroll_preparation'").fetchone()[0]
    source_rows = db.execute("SELECT COUNT(*) FROM records WHERE kind IN ('employee','time_request')").fetchone()[0]
    selected = [] if source_rows > MAX_SOURCE_ROWS else db.execute(
        "SELECT id FROM records WHERE kind='payroll_preparation' ORDER BY rowid DESC LIMIT ?",
        (MAX_BATCHES,)).fetchall()
    stages, ready, findings = Counter(), Counter(), Counter()
    unreadable = archived_recheck = 0
    for identifier in selected:
        try:
            row = payroll.get(identifier['id'], db)
            status = row['data']['status']
            if status not in STAGES:
                raise ValueError('unknown payroll stage')
            if status == 'cancelled':
                stages[status] += 1
                continue
            check = payroll.inspect(row, db)
            flags = ('source_stale', 'can_prepare', 'can_reconcile', 'can_archive', 'needs_recheck')
            if (any(type(check[key]) is not bool for key in flags)
                    or not all(isinstance(check[key], list) for key in ('problems', 'differences'))):
                raise ValueError('unreadable payroll check')
            # All potentially failing native reads precede counter updates.
            # A record is either checked or unreadable, never both.
            stages[status] += 1
            for action in ('prepare', 'reconcile', 'archive'):
                ready[action] += int(check['can_' + action])
            findings['source_changed_batches'] += int(check['source_stale'])
            findings['problem_batches'] += int(bool(check['problems']))
            findings['difference_batches'] += int(bool(check['differences']))
            findings['needs_recheck_batches'] += int(check['needs_recheck'])
            archived_recheck += int(status == 'archived' and check['needs_recheck'])
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError):
            unreadable += 1
    checked = sum(stages.values())
    omitted = total - len(selected)
    return {
        'registered_batches': total, 'checked_batches': checked,
        'unreadable_batches': unreadable, 'omitted_batches': omitted,
        'stages': {key: stages[key] for key in STAGES},
        'ready': {key: ready[key] for key in ('prepare', 'reconcile', 'archive')},
        **{key: findings[key] for key in ('source_changed_batches', 'problem_batches',
                                         'difference_batches', 'needs_recheck_batches')},
        'pending_batches': sum(stages[key] for key in ('draft', 'prepared', 'reconciled')) + archived_recheck,
        'coverage_complete': unreadable == omitted == 0,
    }


def payroll_summary(service):
    native = getattr(service, 'payroll', None)
    store = getattr(service, 'people', None)
    if (getattr(store, 'domain', None) != 'people'
            or getattr(native, 'store', None) is not store
            or not all(callable(getattr(native, name, None)) for name in ('get', 'inspect'))):
        return unavailable()
    try:
        with service.lock:
            today = service.today()
            if type(today) is not date:
                raise ValueError('invalid payroll summary date')
            path, identity = _database(store)
            # No Store.connect(): a missing source must never be recreated.
            db = open_readonly(path, timeout=10)
            try:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                summary = _counts(service, db)
                if _database(store) != (path, identity):
                    raise ValueError('payroll database changed during read')
            finally:
                db.close()
    except (sqlite3.Error, ValueError, OSError):
        return unavailable()
    labels = (('registered_batches', '已登记工资资料'), ('pending_batches', '待继续办理'),
              ('needs_recheck_batches', '原资料待重新核对'),
              ('unreadable_batches', '暂不可核对'), ('omitted_batches', '本次未核对'))
    items = [{'label': f'{label}：{summary[key]} 批', 'count': summary[key]} for key, label in labels]
    return {**BASE, 'available': True, 'as_of': today.isoformat(), 'summary': summary, 'items': items}
