"""Read-only closed-batch evidence graph; no bank or money operations."""
from hashlib import sha256
from fastapi import APIRouter, Depends
from fastapi.responses import Response
from core.archive_bundle import ArchiveBundle, safe_id, without_bytes
from core.bank_reconciliation_verify import verify_bytes
from core.store import Conflict, Missing
from finance_operations.archive import FinanceArchive, values_for


class BankReconciliationArchive:
    def __init__(self, finance, auth):
        self.finance = finance
        self.router = APIRouter(prefix='/api/finance-operations/bank/imports', dependencies=[Depends(auth.read)])

        @self.router.get('/{identifier}/archive')
        def archive(identifier: str):
            raw = self.build(identifier)
            return Response(raw, media_type='application/zip', headers={
                'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff',
                'X-Content-SHA256':sha256(raw).hexdigest(),
                'Content-Disposition':'attachment; filename="bank-reconciliation-'+safe_id(identifier)+'.zip"'})

    def build(self, identifier):
        bundle = ArchiveBundle(); collector = FinanceArchive(self.finance, bundle)
        with self.finance.lock:
            with self.finance.store.connect() as db:
                current = self.finance.bank.detail(identifier, db)
                if not current['closed_current'] or current['problems']:
                    raise Conflict('本批流水尚未结案或此前依据已变化，请逐笔重新核对后下载。')
                batch = current['batch']; identifier = safe_id(batch['id'])
                prefix = 'finance/bank_import/'+identifier
                collector.record(self.finance.store, batch, db, prefix)
                collector.originals(batch, self.finance.bank.files, db, prefix)
                bundle.json(prefix+'/check.json', without_bytes(current), 'bank-reconciliation-check')
                for row in current['rows']:
                    collector.bank_row(self.finance.bank.row(row['id'], db), db)
                    # Current and released matches/drafts remain traceable. A
                    # historical void record is evidence, not a current payment.
                    cash_ids = set(values_for(row['data'], 'entry_id'))
                    cash_ids.update(values_for(row['data'], 'draft_entry_id'))
                    for ids in values_for(row['data'], 'draft_entry_ids'):
                        if ids is None: continue  # Older before-snapshots explicitly used null.
                        if not isinstance(ids, list): raise Conflict('历史收付款引用无法核对，请检查本笔办理记录。')
                        cash_ids.update(ids)
                    for cash_id in sorted(cash_ids-{None}): collector.cash(cash_id, db)
            def reread():
                with self.finance.store.connect() as db:
                    return without_bytes(self.finance.bank.detail(identifier, db))
            bundle.guard(reread, without_bytes(current))
            bundle.sources.append({'kind':'bank_import','id':identifier,'version':batch['version'],'relation':'current-batch'})
            raw = bundle.finish(format='function-bank-reconciliation-archive/1', closed_at_export=True,
                bank_import={'id':identifier,'version':batch['version']}, check_fingerprint=current['fingerprint'])
            try: verify_bytes(raw)
            except (ValueError, OSError):
                raise Conflict('归档资料的关系或金额无法核对，请保留原记录并联系维护人员检查。') from None
            return raw
