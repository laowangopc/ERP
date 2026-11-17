"""Bounded native invoice correction evidence for existing finance collectors."""
from hashlib import sha256
from pathlib import PurePosixPath

from finance_operations.archive import FinanceArchive as LegacyFinanceArchive
from core.archive_bundle import ArchiveBundle, MAX_ARCHIVE_RECORDS, safe_id, suffix
from core.store import Conflict, encoded

MAX_CORRECTION_NATIVE_VERSIONS = 2000
MAX_CORRECTION_NATIVE_HISTORY_BYTES = 15 * 1024 * 1024


class FinanceArchive(LegacyFinanceArchive):
    def receipt(self, identifier):
        identifier = safe_id(identifier)
        if ('receipt', identifier) in self.seen:
            return
        with self.sources.finance() as db:
            graph = self.sources.receipt_corrections(identifier, db)
            if graph is None:
                return super().receipt(identifier)
            sidecar = 'receipts/corrections/' + sha256(encoded(graph).encode('utf-8')).hexdigest() + '.json'
            self.bundle.json(sidecar, graph, 'receipt-corrections', schema='receipt-corrections/1')
            for node in graph['receipts']:
                ref = node['id']
                token = ('receipt', ref)
                if token in self.seen:
                    continue
                if len(self.seen) >= MAX_ARCHIVE_RECORDS:
                    raise Conflict('关联记录过多，请保留原件并联系维护人员分包归档。')
                row = db.execute('SELECT * FROM receipts WHERE id=?', (ref,)).fetchone()
                bounds = db.execute('''SELECT count(*) AS count,
                    COALESCE(max(length(fields_json)),0) AS largest,
                    COALESCE(sum(COALESCE(length(CAST(fields_json AS BLOB)),0)+COALESCE(length(CAST(id AS BLOB)),0)+
                        COALESCE(length(CAST(receipt_id AS BLOB)),0)+COALESCE(length(CAST(decision AS BLOB)),0)+
                        COALESCE(length(CAST(reviewed_at AS BLOB)),0)+COALESCE(length(CAST(reviewer_id AS BLOB)),0)),0) AS bytes
                    FROM review_versions WHERE receipt_id=?''', (ref,)).fetchone()
                if (not 0 < bounds['count'] <= MAX_CORRECTION_NATIVE_VERSIONS
                        or bounds['largest'] > 100000 or bounds['bytes'] > MAX_CORRECTION_NATIVE_HISTORY_BYTES):
                    raise Conflict('更正票据确认历史超过单包核对范围，请保留原件并联系维护人员分包归档。')
                reviews = [dict(r) for r in db.execute(
                    'SELECT * FROM review_versions WHERE receipt_id=? ORDER BY revision', (ref,))]
                snapshot = {'receipt': dict(row), 'reviews': reviews, 'corrections_file': sidecar}
                path = self.sources.finance_root.joinpath(*PurePosixPath(node['evidence_path']).parts)
                self.sources.original(row)
                with path.open('rb') as stream:
                    raw = stream.read(32*1024*1024+1)
                if len(raw) != node['byte_size'] or sha256(raw).hexdigest() != node['sha256']:
                    raise Conflict('更正原件在归档时发生变化，请重新核对后下载。')
                prefix = 'receipts/' + ref
                self.bundle.json(prefix + '/record.json', snapshot, 'receipt-record')
                self.bundle.add(prefix + '/original' + suffix(node['evidence_path']), raw,
                    'receipt-original', receipt_id=ref)
                self.seen.add(token)
                def reread_receipt(receipt_id=ref, pointer=sidecar):
                    with self.sources.finance() as connection:
                        current = connection.execute('SELECT * FROM receipts WHERE id=?', (receipt_id,)).fetchone()
                        self.sources.original(current)
                        history = [dict(r) for r in connection.execute(
                            'SELECT * FROM review_versions WHERE receipt_id=? ORDER BY revision', (receipt_id,))]
                        return {'receipt': dict(current), 'reviews': history, 'corrections_file': pointer}
                self.bundle.guard(reread_receipt, snapshot)
        def reread_graph():
            with self.sources.finance() as connection:
                return self.sources.receipt_corrections(identifier, connection)
        self.bundle.guard(reread_graph, graph)


def archive_reimbursement(finance, row, expected):
    """Use the existing direct-evidence graph after correction-aware reclosure.

    Legacy unadjusted reimbursements retain their old archive format; callers
    select this path only when a directly referenced invoice has corrections.
    """
    bundle = ArchiveBundle()
    collector = FinanceArchive(finance, bundle)
    binding = {'domain': 'finance', 'kind': 'reimbursement', 'id': row['id'], 'version': row['version']}
    collector.subject(binding)
    def recheck():
        with finance.store.connect() as connection:
            fresh = finance.reimbursements.row(row['id'], connection)
            return finance.reimbursements.detail(fresh, connection)
    bundle.guard(recheck, expected)
    bundle.add('README.md', ('# 发票更正后的报销归档包\n\n'
        '保留本人重新批准、办结、原票及更正票原件、原更正关系和历次具名重核依据。'
        '金额未自动调整；不替代税务判断、专业审核或线下批准。'
        '请使用可信工作台源码交付的 Verify-Archive.py，只读检查清单和关联依据。\n').encode('utf-8'), 'instructions')
    from core.archive_verify import source
    bundle.add('Verify-Archive.py', source(), 'verification-tool')
    return bundle.finish(format='function-finance-subject-archive/1', domain='finance',
        business={'id': row['id'], 'kind': 'reimbursement', 'version': row['version'],
                  'fingerprint': expected['fingerprint']},
        scope='linked-finance-and-direct-source-evidence', closed_at_export=True,
        professional_approval_verified=False, source_authenticity_verified=False)
