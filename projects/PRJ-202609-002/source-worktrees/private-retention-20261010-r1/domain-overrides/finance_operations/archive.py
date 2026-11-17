"""Collect a finance subject's evidence graph, not an unrestricted domain dump.

Current and released settlements, old bindings/sources and refund parents remain
traceable. Bank evidence includes the unchanged source CSV (possibly other rows)
but does not traverse unrelated cash entries, claims or the company's whole store.
"""
from hashlib import sha256
from pathlib import PurePosixPath
from core.archive_bundle import safe_id, suffix, without_bytes, MAX_ARCHIVE_RECORDS
from core.document_intake import parse_document, DocumentInput, RealDocumentInput
from core.store import Conflict, Missing, encoded


def sources_in(value):
    if isinstance(value, dict):
        if value.get('kind') in {'receipt', 'contract', 'purchase'} and value.get('id') and value.get('fingerprint'):
            yield value
        for child in value.values():
            yield from sources_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from sources_in(child)


def values_for(value, key):
    if isinstance(value, dict):
        if key in value:
            yield value[key]
        for child in value.values():
            yield from values_for(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from values_for(child, key)


class FinanceArchive:
    def __init__(self, finance, bundle):
        self.finance, self.bundle = finance, bundle
        self.sources = finance.purchases.sources
        self.seen = set()

    def record(self, store, row, db, prefix):
        identifier = safe_id(row['id']); token = (str(store.path), identifier)
        if token in self.seen:
            return False
        if len(self.seen) >= MAX_ARCHIVE_RECORDS:
            raise Conflict('关联记录过多，请联系维护人员核对分包归档安排。')
        self.seen.add(token)
        events = [dict(r) for r in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (identifier,))]
        self.bundle.json(prefix + '/record.json', without_bytes(row), row['kind'] + '-record')
        self.bundle.json(prefix + '/events.json', events, row['kind'] + '-events')
        def reread():
            with store.connect() as connection:
                return [store.get(identifier, connection), [dict(e) for e in connection.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (identifier,))]]
        self.bundle.guard(reread, [row, events])
        return True

    def originals(self, row, files, db, prefix):
        # Include replaced/historical owner files as well as the current list.
        owned = [r['id'] for r in db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.owner_id')=?", (files.kind, row['id']))]
        refs = set(row['data'].get('originals', [])) | set(owned)
        for ids in values_for(row['data'], 'evidence_ids'):
            refs.update(ids)
        for identifier in sorted(refs):
            meta, raw = files.read(row['id'], identifier, db)
            original = files.store.get(identifier, db)
            stem = prefix + '/originals/' + safe_id(identifier)
            self.record(files.store, original, db, stem)
            self.bundle.add(stem + suffix(meta['filename']), raw, row['kind'] + '-original',
                            filename=meta['filename'], owner_id=row['id'], original_id=identifier)

    def subject(self, binding, relation='current-binding'):
        is_current = relation == 'current-binding'
        with self.finance.store.connect() as db:
            row = self.finance.store.get(binding['id'], db)
            if row['kind'] not in {'reimbursement', 'obligation'} or binding.get('domain') != 'finance':
                raise Conflict('关联财务记录类型不符，请重新核对流程。')
            prefix = 'finance/' + row['kind'] + '/' + safe_id(row['id'])
            self.bundle.sources.append({'kind': row['kind'], 'id': row['id'], 'version': row['version'], 'relation': relation})
            if not self.record(self.finance.store, row, db, prefix):
                return
            engine = self.finance.reimbursements if row['kind'] == 'reimbursement' else self.finance.obligations
            check = engine.detail(row, db)
            self.bundle.json(prefix + '/check.json', check, row['kind'] + '-check')
            self.originals(row, engine.files, db, prefix)
            if row['kind']=='reimbursement':
                from .expense_sources import graph as expense_graph
                graph,originals=expense_graph(engine,row,db,check,prefix+'/')
                if graph:
                    self.bundle.json(prefix+'/expense-sources.json',graph,'reimbursement-expense-sources')
                    for name,raw,meta in originals:
                        self.bundle.add(name,raw,'reimbursement-expense-original',owner_id=meta['owner_id'],original_id=meta['id'])
                    def reread_expenses(owner_id=row['id'],stem=prefix+'/'):
                        with self.finance.store.connect() as connection:
                            fresh=engine.row(owner_id,connection)
                            return expense_graph(engine,fresh,connection,engine.detail(fresh,connection),stem)[0]
                    self.bundle.guard(reread_expenses,graph)
            for allocation in check['settlements']:
                alloc_prefix = 'finance/settlements/' + safe_id(allocation['id'])
                self.record(self.finance.store, allocation, db, alloc_prefix)
                self.cash(allocation['data']['entry_id'], db)
                ref = allocation['data'].get('purchase_allocation_id')
                if ref:
                    linked = self.finance.store.get(ref, db)
                    if linked['kind'] != 'cash_allocation':
                        raise Conflict('采购资金依据不完整，请先核对原资金分配。')
                    self.record(self.finance.store, linked, db, 'finance/purchase-allocations/' + safe_id(ref))
        # Release finance's attached-admin read transaction before opening the
        # admin store itself. Retain the shared domain lock and final row guards.
        current = list(sources_in(row['data'].get('sources', row['data'].get('basis', {}))))
        current_keys = {(s['kind'], s['id'], s['fingerprint']) for s in current}
        for source in sources_in(row['data']):
            relation = 'current-source' if is_current and (source['kind'], source['id'], source['fingerprint']) in current_keys else 'historical-source'
            self.reference(source, relation)

    def cash(self, identifier, db):
        row = self.finance.entry(identifier, db); prefix = 'finance/cash_entry/' + safe_id(identifier)
        if not self.record(self.finance.store, row, db, prefix):
            return
        self.originals(row, self.finance.files, db, prefix)
        for parent in set(values_for(row['data'], 'parent_id')) - {None}:
            self.cash(parent, db)
        bank = self.finance.bank
        origin = row['data'].get('bank_origin')
        if origin:
            source = bank.row(origin['row_id'], db)
            if source['data']['import_id'] != origin['import_id']:
                raise Conflict('收付款的导入来源不一致，请核对原流水。')
            self.bank_row(source, db)
        for source in self.finance.all(db, 'bank_row'):
            if identifier in set(values_for(source['data'], 'entry_id')) or identifier in bank.drafts(source['data']):
                self.bank_row(source, db)

    def bank_row(self, row, db):
        prefix = 'finance/bank_row/' + safe_id(row['id'])
        if not self.record(self.finance.store, row, db, prefix):
            return
        self.finance.bank.source(row, db)
        batch = self.finance.bank.batch(row['data']['import_id'], db)
        prefix = 'finance/bank_import/' + safe_id(batch['id'])
        if self.record(self.finance.store, batch, db, prefix):
            self.originals(batch, self.finance.bank.files, db, prefix)

    def reference(self, source, relation):
        item = {k: source[k] for k in ('kind', 'id', 'version', 'fingerprint') if k in source}
        item['relation'] = relation
        if item not in self.bundle.sources:
            self.bundle.sources.append(item)
        if source['kind'] == 'receipt':
            self.receipt(source['id'])
        elif source['kind'] == 'contract':
            self.contract(source['id'])
        elif source['kind'] == 'purchase':
            self.purchase(source['id'], current=relation == 'current-source')

    def receipt(self, identifier):
        identifier = safe_id(identifier); token = ('receipt', identifier)
        if token in self.seen:
            return
        if len(self.seen) >= MAX_ARCHIVE_RECORDS:
            raise Conflict('关联记录过多，请联系维护人员核对分包归档安排。')
        self.seen.add(token)
        def read():
            with self.sources.finance() as db:
                row = db.execute('SELECT * FROM receipts WHERE id=?', (identifier,)).fetchone()
                if row is None:
                    raise Conflict('关联发票无法读取，请先核对原票。')
                self.sources.original(row)
                path = self.sources.finance_root.joinpath(*PurePosixPath(row['evidence_path']).parts)
                with path.open('rb') as stream:
                    raw = stream.read(32 * 1024 * 1024 + 1)
                if len(raw) != row['byte_size'] or sha256(raw).hexdigest() != row['sha256']:
                    raise Conflict('发票原件在归档时发生变化，请重新核对后下载。')
                reviews = [dict(r) for r in db.execute('SELECT * FROM review_versions WHERE receipt_id=? ORDER BY revision', (identifier,))]
                return {'receipt': dict(row), 'reviews': reviews}, raw
        snapshot, raw = read(); prefix = 'receipts/' + identifier
        self.bundle.json(prefix + '/record.json', snapshot, 'receipt-record')
        self.bundle.add(prefix + '/original' + suffix(snapshot['receipt']['evidence_path']), raw, 'receipt-original', receipt_id=identifier)
        self.bundle.guard(lambda: read()[0], snapshot)

    def contract(self, identifier):
        store = self.sources.legal
        with store.connect() as db:
            row = store.get(identifier, db); prefix = 'legal/contract/' + safe_id(identifier)
            if row['kind'] != 'contract':
                raise Conflict('关联合同记录类型不符，请核对。')
            if not self.record(store, row, db, prefix):
                return
            d = row['data']; raw = d['source'].encode('utf-8')
            if sha256(raw).hexdigest() != d['source_sha256']:
                raise Conflict('关联合同原文不完整，请先检查原记录。')
            document = d.get('source_document')
            if document:
                model = DocumentInput if store.mode == 'synthetic-only' else RealDocumentInput
                raw, parsed = parse_document(model(filename=document['filename'], content_base64=document['content_base64'],
                    synthetic=store.mode == 'synthetic-only'), mode=store.mode)
                if any(parsed[k] != document[k] for k in ('sha256', 'text_sha256', 'size')) or parsed['text_sha256'] != d['source_sha256']:
                    raise Conflict('关联合同原件与正文不一致，请先核对。')
                self.bundle.add(prefix + '/original' + suffix(document['filename']), raw, 'contract-original', filename=document['filename'])
            else:
                self.bundle.add(prefix + '/pasted-text.txt', raw, 'contract-pasted-text',
                                note='由粘贴文本建档；不是已签署文件或扫描原件。')
        if d.get('previous_id'):
            self.contract(d['previous_id'])

    def purchase(self, identifier, *, current):
        store = self.finance.people.admin
        with store.connect() as db:
            row = store.get(identifier, db); prefix = 'admin/purchase/' + safe_id(identifier)
            if row['kind'] != 'purchase' or not row['data'].get('procurement'):
                raise Conflict('关联采购依据不完整，请核对原采购。')
            if not self.record(store, row, db, prefix):
                return
            self.originals(row, self.finance.purchases.files, db, prefix)
            references = row['data']['procurement'].get('references', [])
        for link in references:
            if current and link['status'] == 'active' and self.sources.read(link['source']['kind'], link['source']['id'])['fingerprint'] != link['source']['fingerprint']:
                raise Conflict('采购关联依据已变化，请先到采购页重新核对。')
            self.reference(link['source'], 'purchase-source' if current and link['status'] == 'active' else 'historical-purchase-source')
