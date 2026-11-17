"""Procurement SOP and bounded direct evidence; never dump the company stores."""
from copy import deepcopy
from pathlib import Path

from core.archive_bundle import ArchiveBundle, safe_id, suffix
from core.purchase_workflow_actions import CODE
from core.record_evidence import RecordEvidence
from core.store import Conflict, Missing


README = '''# 采购全过程核对材料包

保存本流程的八阶段核对、改选/退回/重办历史，当前与曾关联采购目前仍留存的直接原件、需求版本、报价、批准、订单、收退货和取消余量。资产/耗材只附本采购入库及退货、更正的直接来源记录，不是资产全生命周期、库存全账或员工档案。
财务附这几笔采购的实际付款/退款、当前及已解除分配、历次核对/重开、直接合同和发票依据。退款的原付款及关联银行原CSV可能含同文件其他流水；不附其他采购的资金分配、全公司账户或全部审计链。曾关联采购不代表当前有效批准或结案。
只读校验请使用可信工作台源码交付的 Verify-Purchase.py：python -I Verify-Purchase.py 材料包.zip。程序只读，不解压、不执行包内程序、不联网。PASS核对文件清单、字节、八阶段回执及直接来源关系，不证明原件真伪、批准权限、合同法律效力、银行实际发生、税务资格或全部专业规则。未知包内程序不能自证可信。
该限定包不支持独立导入；恢复仍使用完整本地备份。资料变化后旧下载仍会保留，交接前须返回工作台重新核对并下载。请只交给有权接收的人。
'''


def intake_projection(row, purchase_id):
    """Stable procurement provenance; exclude later custody and stock issue facts."""
    data = row['data']
    if row['kind'] == 'asset':
        sources = [data.get('purchase_source', {})] + data.get('source_history', [])
        value = {'id': row['id'], 'kind': 'asset', 'code': data['code'],
            'sources': [deepcopy(source) for source in sources if source.get('purchase_id') == purchase_id],
            'history': [deepcopy(event) for event in data.get('asset_history', [])
                if event.get('purchase_id') == purchase_id and event['action'] in
                {'fulfill', 'receipt_reentered', 'supplier_return', 'receipt_corrected'}]}
    elif row['kind'] == 'stock_item':
        owner = {'type': 'purchase', 'id': purchase_id}
        value = {'id': row['id'], 'kind': 'stock_item', 'code': data['code'],
            'lots': [{key: deepcopy(lot[key]) for key in
                ('id', 'initial', 'source', 'receipt_id', 'line_id', 'reference', 'evidence_ids')}
                for lot in data['lots'] if lot['source'] == owner],
            'history': [deepcopy(event) for event in data['history']
                if event.get('evidence_owner') == owner and event['action'] in
                {'purchase_receive', 'supplier_return', 'receipt_correction'}]}
    else:
        raise Conflict('采购入库来源类型不符，请检查资产或耗材台账。')
    return value


def collect_purchase(actions, collector, binding, relationship):
    service, store = actions.service, actions.service.admin
    identifier = safe_id(binding['id'])
    with store.connect() as db:
        row = actions.purchases.files.owner(identifier, db)
        actions.binding(row)
        prefix = 'admin/purchase/' + identifier
        collector.record(store, row, db, prefix)
        collector.originals(row, actions.purchases.files, db, prefix)
        data = row['data']['procurement']
        assets = {asset for receipt in data['receipts'] for line in receipt['lines'] for asset in line['asset_ids']}
        stocks = {posting['stock_id'] for posting in data.get('stock_postings', [])}
        for kind, identifiers in (('assets', assets), ('stock', stocks)):
            for original_id in sorted(identifiers):
                native = service.assets.asset(original_id, db) if kind == 'assets' else service.stock.files.owner(original_id, db)
                projection = intake_projection(native, identifier)
                collector.bundle.json(prefix + '/intake/' + kind + '/' + safe_id(original_id) + '.json',
                    projection, 'direct-procurement-intake-source', owner_id=identifier, source_id=original_id)
                collector.bundle.guard(lambda ref=original_id, owner=identifier: intake_projection(store.get(ref), owner), projection)
        links = deepcopy(data.get('references', []))
    # Release the admin transaction before entering finance or referenced contracts.
    finance = actions.purchases.finance
    if finance is None:
        raise Conflict('采购财务资料暂不可用，请先检查本地工作台。')
    with finance.store.connect() as db:
        allocations = finance.allocations(db, purchase=identifier)
        index = {'purchase_id': identifier, 'allocations': [allocation['id'] for allocation in allocations],
                 'purchase_reconciliation': [], 'purchase_amendment': []}
        for allocation in allocations:
            collector.record(finance.store, allocation, db, 'finance/purchase-allocations/' + safe_id(allocation['id']))
            collector.cash(allocation['data']['entry_id'], db)
        for kind in ('purchase_reconciliation', 'purchase_amendment'):
            for result in finance.all(db, kind):
                if result['data']['purchase_id'] == identifier:
                    index[kind].append(result['id'])
                    collector.record(finance.store, result, db, 'finance/' + kind + '/' + safe_id(result['id']))
        collector.bundle.json(prefix + '/finance-index.json', index, 'selected-procurement-finance-index')
    def financial_index():
        with finance.store.connect() as connection:
            return {'purchase_id': identifier,
                'allocations': [allocation['id'] for allocation in finance.allocations(connection, purchase=identifier)],
                **{kind: [result['id'] for result in finance.all(connection, kind)
                    if result['data']['purchase_id'] == identifier]
                   for kind in ('purchase_reconciliation', 'purchase_amendment')}}
    collector.bundle.guard(financial_index, index)
    for link in links:
        collector.reference(link['source'], 'current-purchase-source' if relationship == 'current-binding'
                            and link['status'] == 'active' else 'historical-purchase-source')
    collector.bundle.sources.append({'domain': 'admin', 'kind': 'purchase', 'id': row['id'],
        'version': row['version'], 'relationship': relationship})
    return row


def archive_purchase_case(workflows, identifier):
    from core.workflow_archive import stable_export
    from core.receipt_correction_archive import FinanceArchive
    class PurchaseArchive(FinanceArchive):
        """Retain only originals used to establish the linked agreement terms."""
        def contract(self, contract_id):
            super().contract(contract_id)
            store = self.sources.legal
            with store.connect() as db:
                row = store.get(contract_id, db)
                prefix = 'legal/contract/' + safe_id(contract_id)
                agreement = self.sources.contract_agreement(row, db)
                self.bundle.json(prefix + '/agreement.json', agreement, 'recorded-contract-agreement')
                files = RecordEvidence(store, 'contract', None)
                for original_id in sorted({proof['id'] for item in agreement['items']
                        for change in item['agreement_changes'] for proof in change['originals']}):
                    meta, raw = files.read(contract_id, original_id, db)
                    stem = prefix + '/originals/' + safe_id(original_id)
                    self.record(store, store.get(original_id, db), db, stem)
                    self.bundle.add(stem + suffix(meta['filename']), raw, 'contract-agreement-original',
                        filename=meta['filename'], owner_id=contract_id, original_id=original_id)
    actions = workflows.business.purchase_workflows
    with workflows._lock():
        try:
            envelope = workflows.export_case(identifier)
            row, data = envelope['payload']['case'], envelope['payload']['case']['data']
            if (data['definition']['code'] != CODE or data['status'] != 'completed'
                    or not row.get('business_check', {}).get('closed_current')):
                raise Conflict('采购核对流程尚未有效结案，请逐阶段核对实际台账和原件后再下载。')
            bundle = ArchiveBundle()
            bundle.json('workflow/record.json', envelope, 'workflow-record')
            collector = PurchaseArchive(actions.purchases.finance, bundle)
            current = collect_purchase(actions, collector, data['binding'], 'current-binding')
            previous = {event['previous']['id']: event['previous'] for event in data['history']
                if event['action'] == 'binding.updated' and isinstance(event.get('previous'), dict)
                and event['previous'].get('kind') == 'purchase' and event['previous']['id'] != current['id']}
            for binding in previous.values():
                collect_purchase(actions, collector, binding, 'previous-binding-currently-retained-not-approval')
            bundle.add('README.md', README.encode('utf-8'), 'instructions')
            from core.purchase_archive_verify import source as trusted_verification_source
            bundle.add('Verify-Purchase.py', trusted_verification_source(),
                       'trusted-source-readonly-verification-tool')
            bundle.guard(lambda: stable_export(workflows.export_case(identifier)), stable_export(envelope))
            return bundle.finish(format='function-admin-purchase-workflow-archive/1', domain='admin', mode=workflows.mode,
                workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
                business={'id': current['id'], 'kind': 'purchase', 'version': current['version'],
                    'workflow_binding': data['binding'], 'fingerprint': row['business_check']['fingerprint']},
                scope='linked-procurement-and-direct-source-evidence', closed_at_export=True,
                professional_approval_verified=False, source_authenticity_verified=False)
        except (Missing, KeyError, TypeError, ValueError, ArithmeticError, OSError) as exc:
            if isinstance(exc, Conflict):
                raise
            raise Conflict('当前或曾关联采购的材料暂不能核对，请保留历史并检查原件后重试。') from None
