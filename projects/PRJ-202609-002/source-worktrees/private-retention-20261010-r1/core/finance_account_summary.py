"""Identifier-free projection over one read-only finance snapshot.

Native bank checks retain all original, cash allocation and closing guards.
Their private records/errors never escape this projection. No new database,
bank connection, account migration or business command is introduced here.
"""
from decimal import InvalidOperation
import json
from pathlib import Path
import sqlite3
from core.store import open_readonly
from uuid import UUID


MAX_BATCHES = 50
MAX_ROWS = 2000

BASE = {
    'tool': 'finance.account_summary', 'domain': 'finance',
    'mode': 'deterministic-read-only', 'mutated': False,
    'requires_human_confirmation': True,
    'coverage': '核对已登记账户数量、使用状态和银行流水核对进度；不登记账户、不导入流水、不匹配收付款、不办理结案。',
    'data_boundary': '只反映本系统已登记资料，不是实时银行余额、会计或税务结论。预览未导入的流水不计入；旧账户别名不自动合并。结案按当前原件和收付款重新核对，数量缺失不代表没有事项。',
}


def unavailable():
    return {**BASE, 'available': False, 'summary': None, 'items': [],
            'message': '账户与对账摘要暂不可读取；不代表没有账户或已全部核对。请打开财务账户及银行流水页核对。'}


def _counts(cashbook, db):
    expected = 'finance' + (':production' if cashbook.store.mode == 'production' else '') + ':cashbook'
    identities = [row[0] for row in db.execute('SELECT domain FROM identity')]
    if identities != [expected]: raise ValueError('finance identity mismatch')
    states = list(db.execute("SELECT json_extract(data,'$.status'),COUNT(*) FROM records "
                            "WHERE kind='finance_account' GROUP BY json_extract(data,'$.status')"))
    total = sum(row[1] for row in states)
    active = sum(row[1] for row in states if row[0] == 'active')
    paused = sum(row[1] for row in states if row[0] == 'paused')
    batches = db.execute("SELECT COUNT(*) FROM records WHERE kind='bank_import'").fetchone()[0]
    rows = db.execute("SELECT COUNT(*) FROM records WHERE kind='bank_row'").fetchone()[0]
    summary = {'registered_accounts': total, 'active_accounts': active, 'paused_accounts': paused,
               'unknown_account_status': total-active-paused, 'statement_batches': batches,
               'statement_rows': rows, 'checked_batches': 0, 'closed_current_batches': 0,
               'needs_review_batches': 0, 'unreadable_batches': 0, 'omitted_batches': batches}
    # Native detail calls usage(), which reads *all* bank rows. Bounding only
    # the selected batch would not bound that scan. Refuse it above the global
    # row budget while still reporting exact registered/imported counts.
    if rows <= MAX_ROWS:
        selected = db.execute("SELECT id,data FROM records WHERE kind='bank_import' "
                              "ORDER BY rowid DESC LIMIT ?", (MAX_BATCHES,)).fetchall()
        for batch in selected:
            try:
                data = json.loads(batch['data'])
                identifiers = data['row_ids']
                if (not isinstance(identifiers, list) or not identifiers or len(identifiers) > MAX_ROWS
                        or any(not isinstance(identifier, str) or str(UUID(identifier)) != identifier
                               for identifier in identifiers)
                        or len(set(identifiers)) != len(identifiers)):
                    raise ValueError('invalid statement row structure')
                native = cashbook.bank.detail(batch['id'], db)
                if type(native['closed_current']) is not bool: raise ValueError('invalid closing check')
            except (ValueError, KeyError, TypeError, IndexError, InvalidOperation):
                summary['unreadable_batches'] += 1
            else:
                summary['checked_batches'] += 1
                summary['closed_current_batches' if native['closed_current'] else 'needs_review_batches'] += 1
            summary['omitted_batches'] -= 1
    summary['coverage_complete'] = (summary['omitted_batches'] == 0 and summary['unreadable_batches'] == 0
                                    and summary['unknown_account_status'] == 0)
    return summary


def finance_account_summary(cashbook):
    if (cashbook is None or getattr(cashbook, 'accounts', None) is None
            or not callable(getattr(getattr(cashbook, 'bank', None), 'detail', None))
            or getattr(getattr(cashbook, 'store', None), 'domain', None) != 'finance'):
        return unavailable()
    try:
        with cashbook.lock:
            # mode=ro prevents creating a missing database; query_only also
            # rejects writes from a mistakenly writing native read helper.
            db = open_readonly(Path(cashbook.store.path).absolute(), timeout=10)
            try:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                summary = _counts(cashbook, db)
            finally:
                db.close()
    except (sqlite3.Error, ValueError, OSError):
        return unavailable()
    labels = [('registered_accounts', '已登记账户'), ('active_accounts', '使用中账户'),
              ('paused_accounts', '暂停账户'), ('statement_batches', '已导入流水批次'),
              ('closed_current_batches', '当前依据仍有效的结案批次'),
              ('needs_review_batches', '需继续核对批次'), ('unreadable_batches', '暂不可读取批次'),
              ('omitted_batches', '本次未核对批次')]
    return {**BASE, 'available': True, 'summary': summary,
            'items': [{'label': f'{label}：{summary[key]}', 'count': summary[key]} for key, label in labels]}
