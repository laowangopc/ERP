"""Bounded, read-only checks over native administrative stock facts.

No stock, reminder or purchase is created. Original bytes are checked only by
the native stock evidence reader and never returned in an assistant result.
"""
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3
from core.store import is_postgres_store, open_readonly
import stat
from uuid import UUID

MAX_STOCK_ROWS = 200
MAX_ITEMS = 50
MAX_RECORD_BYTES = 1024 * 1024
MAX_STOCK_BYTES = 4 * 1024 * 1024
MAX_PROOF_BYTES = 64 * 1024 * 1024
MAX_REFERENCES = 2000
UNKNOWN = '耗材待办暂不能完整核对，请打开耗材库存检查；不能据此认定没有事项。'


def status_item(message=UNKNOWN):
    return {'id': None, 'kind': 'stock_status', 'source': 'stock', 'step': 'review',
            'due': None, 'message': message}


def unavailable():
    return {'available': False, 'coverage_complete': False, 'items': [status_item()],
            'checked_records': 0, 'omitted_records': None, 'message': UNKNOWN}


def identifier(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('noncanonical native stock reference')
    return value


def label(value, maximum):
    if not isinstance(value, str) or not 1 <= len(value) <= maximum:
        raise ValueError('unreadable stock display field')
    # Native Input already trims edges, but accepts internal whitespace.
    # Normalize display only; do not misclassify a valid entered title or
    # modify the original facts because it contains a line break.
    return ' '.join(''.join(' ' if ord(c) < 32 or ord(c) == 127 else c for c in value).split()) or '待核对'


def number(value):
    if not isinstance(value, str) or len(value) > 32:
        raise ValueError('unreadable native quantity')
    result = Decimal(value)
    if not result.is_finite() or result < 0 or result > Decimal('999999999.999'):
        raise ValueError('invalid native quantity')
    return result


def reject_constant(value):
    raise ValueError('nonfinite JSON constant')


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('ambiguous duplicate source field')
        result[key] = value
    return result


def source_day(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 10 or date.fromisoformat(value).isoformat() != value:
        raise ValueError('unreadable native follow-up date')
    return value


def plain_database(path, mode):
    path = Path(path).absolute()
    if path.name != ('records.sqlite3' if mode == 'production' else 'test.sqlite3'):
        raise ValueError('unexpected stock database path')
    if is_postgres_store(path):
        return path
    for part in (path, *path.parents):
        meta = part.lstat()
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, 'st_file_attributes', 0) & 0x400:
            raise ValueError('linked stock source')
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('stock source unavailable')
    return path


def _project(service, db, today):
    stock = service.stock
    expected = 'admin' + (':production' if service.admin.mode == 'production' else '')
    if [row[0] for row in db.execute('SELECT domain FROM identity')] != [expected]:
        raise ValueError('admin identity mismatch')
    total = db.execute("SELECT COUNT(*) FROM records WHERE kind='stock_item'").fetchone()[0]
    if total > MAX_STOCK_ROWS:
        return {**unavailable(), 'omitted_records': total}
    size = db.execute("SELECT COALESCE(SUM(LENGTH(CAST(data AS BLOB))),0) FROM records WHERE kind='stock_item'").fetchone()[0]
    if size > MAX_STOCK_BYTES:
        return {**unavailable(), 'omitted_records': total}
    records = db.execute("SELECT id,kind,version,data FROM records WHERE kind='stock_item' ORDER BY rowid DESC").fetchall()
    proof_bytes = 0
    seen = set()

    def budget(ref, kind):
        nonlocal proof_bytes
        identifier(ref)
        if (ref, kind) in seen:
            return
        raw = db.execute('SELECT kind,LENGTH(CAST(data AS BLOB)) FROM records WHERE id=?', (ref,)).fetchone()
        if raw is None or raw[0] != kind or not 0 < raw[1] <= MAX_PROOF_BYTES:
            raise ValueError('missing or wrong-kind source evidence')
        proof_bytes += raw[1]
        if proof_bytes > MAX_PROOF_BYTES:
            raise ValueError('stock proof read budget exhausted')
        source = db.execute('SELECT data FROM records WHERE id=?', (ref,)).fetchone()[0]
        json.loads(source, parse_constant=reject_constant, object_pairs_hook=unique_pairs)
        seen.add((ref, kind))

    def refs(values, owner, kind):
        if (not isinstance(values, list) or not 1 <= len(values) <= 160
                or len(set(values)) != len(values)):
            raise ValueError('unreadable native proof list')
        budget(owner, kind)
        for ref in values:
            budget(ref, kind + '_original')

    items = []
    unreadable = 0
    for raw in records:
        ref = None
        try:
            ref = identifier(raw['id'])
            if (type(raw['version']) is not int or raw['version'] < 1 or not isinstance(raw['data'], str)
                    or len(raw['data'].encode('utf-8')) > MAX_RECORD_BYTES):
                raise ValueError('unreadable stock record')
            data = json.loads(raw['data'], parse_constant=reject_constant, object_pairs_hook=unique_pairs)
            if not isinstance(data, dict) or data.get('status') != 'active':
                raise ValueError('unreadable stock category or status')
            title, unit = label(data['title'], 120), label(data['unit'], 20)
            label(data['code'], 40)
            minimum, target = number(data['minimum']), number(data['target'])
            if target < minimum or not isinstance(data['lots'], list) or len(data['lots']) > MAX_REFERENCES:
                raise ValueError('unreadable stock settings')
            for lot in data['lots']:
                identifier(lot['id'])
                if number(lot['remaining']) > number(lot['initial']):
                    # Approved stocktake gains may legitimately exceed the opening quantity.
                    if not data.get('count_history') and (data.get('count') or {}).get('status') != 'resolved':
                        raise ValueError('unreviewed native stock quantity')
                owner = lot['source']
                if owner.get('type') not in {'stock', 'purchase'} or owner['type'] == 'stock' and owner.get('id') != ref:
                    raise ValueError('foreign stock evidence owner')
                kind = 'stock_item' if owner['type'] == 'stock' else 'purchase'
                refs(lot['evidence_ids'], owner['id'], kind)
                stock.proof_check(owner, lot['evidence_ids'], db)
            originals = data.get('originals', [])
            if not isinstance(originals, list) or len(originals) > 160:
                raise ValueError('unreadable stock originals')
            for original in originals:
                budget(original, 'stock_item_original')
            row = {'id': ref, 'kind': 'stock_item', 'version': raw['version'], 'data': data}
            if any(item.get('error') for item in stock.files.metadata(row, db)):
                raise ValueError('stock original no longer readable')
            quantity = stock.total(data)
            low = number(quantity) < minimum
            count = data.get('count')
            messages = []
            step = 'low_stock'
            due = None
            if count:
                if not isinstance(count, dict) or count.get('status') not in {'pending', 'resolved', 'cancelled'}:
                    raise ValueError('unreadable stocktake status')
                if count['status'] == 'pending':
                    refs(count['evidence_ids'], ref, 'stock_item')
                    stock.files.check(ref, count['evidence_ids'], db)
                    messages.append('盘点结果待核准，请核对实物与依据后决定调整或撤销')
                    step = 'count'
                    due = source_day(count.get('occurred_on'))
            task = data.get('replenishment')
            purchases = []
            if task:
                if not isinstance(task, dict) or task.get('status') not in {'open', 'closed'}:
                    raise ValueError('unreadable replenishment state')
                if task['status'] == 'open' and not low:
                    raise ValueError('replenishment facts disagree with native balance')
                purchases = task.get('purchase_ids', [])
                if not isinstance(purchases, list) or len(purchases) > 50 or len(set(purchases)) != len(purchases):
                    raise ValueError('unreadable replenishment references')
            pending = False
            purchase_dates = []
            for purchase_id in purchases:
                budget(purchase_id, 'purchase')
                purchase = service.admin.get(purchase_id, db)
                if (purchase['kind'] != 'purchase' or not purchase['data'].get('procurement')
                        or ref not in purchase['data']['procurement'].get('stock_bindings', {}).values()):
                    raise ValueError('replenishment record is not linked to this stock')
                if purchase['data']['status'] not in {'requested', 'approved', 'ordered', 'receiving', 'received', 'archived', 'cancelled', 'rejected'}:
                    raise ValueError('unreadable replenishment purchase status')
                if purchase['data']['status'] not in {'received', 'archived', 'cancelled', 'rejected'}:
                    pending = True
                    purchase_due = source_day(purchase['data'].get('due'))
                    if purchase_due:
                        purchase_dates.append(purchase_due)
            if low:
                messages.append(('库存不足，已有补货采购在办，请继续核对到货入库' if pending else
                                 '库存不足，请核对补货需求') + f'（现有 {quantity} {unit}，最低 {data["minimum"]} {unit}）')
                if step != 'count' and task and task['status'] == 'open':
                    due = source_day(task.get('due'))
            elif pending:
                messages.append('库存已达到当前最低要求，但原补货采购仍在办，请核对是否继续或取消')
                if step != 'count':
                    step = 'replenishment'
                    due = min(purchase_dates) if purchase_dates else None
            if messages:
                items.append({'id': ref, 'version': raw['version'], 'kind': 'stock', 'source': 'stock',
                              'step': step, 'due': due, 'message': title + '：' + '；'.join(messages)})
        except (ValueError, KeyError, TypeError, IndexError, InvalidOperation, RecursionError):
            unreadable += 1
            items.append({'id': ref, 'kind': 'stock' if ref else 'stock_status', 'source': 'stock',
                          'step': 'review', 'due': None,
                          'message': '这条耗材的数量或依据暂不能核对，请打开原记录检查，不能按已办完处理。'})
    omitted = max(0, len(items) - MAX_ITEMS)
    if omitted:
        omitted = len(items) - (MAX_ITEMS - 1)
        items = [status_item('耗材待办较多，本次只显示部分，请打开耗材库存逐项核对。')] + items[:MAX_ITEMS-1]
    return {'available': True, 'coverage_complete': unreadable == 0 and omitted == 0,
            'items': items, 'checked_records': total, 'omitted_records': omitted,
            'unreadable_records': unreadable, 'message': UNKNOWN if unreadable or omitted else ''}


def admin_stock_checks(service):
    stock = getattr(service, 'stock', None)
    store = getattr(service, 'admin', None)
    if (stock is None or getattr(store, 'domain', None) != 'admin' or getattr(stock, 'store', None) is not store
            or getattr(stock, 'service', None) is not service or getattr(store, 'mode', None) not in {'synthetic-only', 'production'}):
        return unavailable()
    try:
        with service.lock:
            today = service.today()
            if type(today) is not date:
                raise ValueError('invalid stock check date')
            path = plain_database(store.path, store.mode)
            db = open_readonly(path, timeout=10)
            try:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                return _project(service, db, today)
            finally:
                db.close()
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, RecursionError):
        return unavailable()
