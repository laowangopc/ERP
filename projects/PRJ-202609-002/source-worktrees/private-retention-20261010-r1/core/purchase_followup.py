"""Native-purchase follow-up over existing facts, not business execution.

Observes the existing eight-stage facts, independent of activating a SOP.
Only the earliest unavailable business stage is actionable. Later stages are
blocked, not declared completed. Follow-up writes only purchase_reminder rows.
"""
from datetime import date, timedelta
from core.purchase_workflow_actions import PurchaseWorkflowActions, ACTIONS, digest
from core.store import Conflict, Missing


TITLES = {
    'record': '核对采购需求与原件',
    'selection': '准备报价并核对选用理由',
    'approval': '登记本人采购批准',
    'order': '登记实际订单',
    'delivery': '跟进到货、退货或验收更正',
    'posting': '核对资产或耗材实际入库',
    'financial': '核对付款退款及合同票据',
    'archive': '完成采购资料归档',
}


class PurchaseFollowup:
    reminder_source_type = 'purchase'
    reminder_kind = 'purchase_reminder'
    domain = 'admin'

    def __init__(self, service):
        self.service, self.store = service, service.admin
        self.lock = service.lock
        # Delegation methods only insert/replace reminders in the caller's txn.
        self._insert = service.assets._insert
        self._replace = service.assets._replace
        self.observer = PurchaseWorkflowActions(service)

    def today(self):
        return self.service.today()

    def _lock(self):
        return self.lock

    def progress(self, key, p, row, db):
        if key == 'record':
            return p['plans'][-1]
        if key == 'selection':
            return [p['quotes'], p.get('selection')]
        if key == 'approval':
            return [p.get('approval'), p.get('approval_history', [])]
        if key == 'order':
            return [p.get('order'),p.get('order_changes',[])] if p.get('order_changes') else p.get('order')
        if key in {'delivery', 'posting'}:
            return [p['receipts'], p['returns'], p.get('receipt_corrections', []),
                    p['waivers'], p.get('stock_postings', []), p.get('delivery_history', [])]
        if key == 'financial':
            if self.service.purchases.finance is None:
                raise Conflict('财务台账暂不可读取，请保留已有提醒并检查配置。')
            try:
                summary = self.service.purchases.finance.summary(row, db)
                current = summary['fingerprint']
            except (Conflict, Missing) as exc:
                # A missing typed cash source is itself actionable attention.
                # I/O, SQLite and malformed-restore errors still abort the scan.
                current = {'needs_source_review': self.observer.problem(exc)}
            return [current, p.get('reconciliation'),
                    p.get('reconciliation_history', [])]
        return p.get('archive')

    def reminder_sources(self, db, *, purchase_rows=None):
        result = []
        rows = db.execute("SELECT * FROM records WHERE kind='purchase' ORDER BY rowid") if purchase_rows is None else purchase_rows
        for raw in rows:
            row = self.store.row(raw)
            d = row['data']
            p = d.get('procurement')
            if not p:
                continue  # A legacy generic admin record is not native procurement.
            if not p.get('plans'):
                raise Conflict('采购明细暂不可核对，请保留已有提醒并检查原记录。')
            cancelled = d['status'] in {'cancelled', 'rejected'}
            pending_change = next((change for change in p.get('order_changes', [])
                if change['status'] in {'proposed','approved'}), None)
            stages, first_missing, previous = {}, None, None
            for key, action in ACTIONS.items():
                due = d['due']
                if key in {'delivery', 'posting'} and p.get('order'):
                    due = p['order']['due']
                    current = self.service.purchases.current_order(p)
                    if current:due = current['due']
                elif key == 'financial' and p.get('delivery_result'):
                    due = p['delivery_result']['occurred_on']
                elif key == 'archive' and p.get('reconciliation'):
                    due = p['reconciliation']['occurred_on']
                # Invalid/missing dates must fail the domain scan, not close records.
                date.fromisoformat(due)
                state = 'cancelled' if cancelled else 'blocked'
                cycle, reason = '', ''
                if not cancelled and first_missing is None:
                    try:
                        snapshot = self.observer.stage(action, row, db)
                        state, previous = 'done', snapshot
                        cycle = digest(snapshot)
                    except (Conflict, Missing) as exc:
                        first_missing, state = key, 'pending'
                        reason = str(exc)
                        cycle = digest([p['revision'], previous, reason,
                                        self.progress(key, p, row, db)])
                stages[key] = {'status': state, 'due': due, 'history': [],
                               'cycle': cycle}
                if state == 'pending' and key == 'delivery':
                    stages[key]['notify_on'] = (date.fromisoformat(due) - timedelta(days=3)).isoformat()
                if reason:
                    stages[key]['reason'] = reason
            result.append({'id': row['id'], 'data': {
                'title': d['title'],
                'status': 'cancelled' if cancelled else 'active' if first_missing else 'completed',
                'definition': {'steps': [{'key': key, 'title':
                    ('核准订单变更' if pending_change['status']=='proposed' else '登记供应商变更结果')
                    if key=='order' and pending_change else TITLES[key]} for key in ACTIONS]},
                'steps': stages, 'history': [],
            }})
        return result
