"""Trusted-source, standard-library-only procurement ZIP verifier. Never extracts."""
import argparse
from copy import deepcopy
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from uuid import UUID
from zipfile import ZipFile, BadZipFile

# BEGIN TRUSTED ORDER TERMS IMPORT
if __package__:
    from .purchase_order_terms import (applied_changes, order_totals,
        recorded_change_context, validate_order_changes)
else:
    # Direct -I execution reads only its trusted adjacent source, never ZIP code.
    import importlib.util
    _terms_path = Path(__file__).with_name('purchase_order_terms.py')
    _terms_spec = importlib.util.spec_from_file_location('trusted_order_terms', _terms_path)
    _terms_module = importlib.util.module_from_spec(_terms_spec)
    _terms_spec.loader.exec_module(_terms_module)
    applied_changes = _terms_module.applied_changes
    order_totals = _terms_module.order_totals
    recorded_change_context = _terms_module.recorded_change_context
    validate_order_changes = _terms_module.validate_order_changes
# END TRUSTED ORDER TERMS IMPORT

# BEGIN TRUSTED RECEIPT CORRECTION IMPORT
if __package__:
    from .receipt_correction_verify import verify_receipt_corrections
else:
    import importlib.util
    _corrections_path = Path(__file__).with_name('receipt_correction_verify.py')
    _corrections_spec = importlib.util.spec_from_file_location('trusted_receipt_corrections', _corrections_path)
    _corrections_module = importlib.util.module_from_spec(_corrections_spec)
    _corrections_spec.loader.exec_module(_corrections_module)
    verify_receipt_corrections = _corrections_module.verify_receipt_corrections
# END TRUSTED RECEIPT CORRECTION IMPORT

MAX_BYTES, MAX_FILES = 256 * 1024 * 1024, 5001
KEYS = ('record', 'selection', 'approval', 'order', 'delivery', 'posting', 'financial', 'archive')


def require(value, message):
    if not value:
        raise ValueError(message)


def identity(value):
    require(isinstance(value, str) and str(UUID(value)) == value, 'Invalid recorded identity.')
    return value


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'Duplicate JSON property.')
        result[key] = value
    return result


def loads(raw):
    def nonfinite(value):
        raise ValueError('Nonfinite JSON value.')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=nonfinite)


def values_for(value, key):
    if isinstance(value, dict):
        if key in value:
            yield value[key]
        for child in value.values():
            yield from values_for(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from values_for(child, key)


def number(value):
    require(isinstance(value, str), 'Quantity or amount must be recorded explicitly.')
    result = Decimal(value)
    require(result.is_finite() and result >= 0, 'Invalid quantity or amount.')
    return result


def money(value):
    return format(Decimal(value).quantize(Decimal('.01'), rounding=ROUND_HALF_UP), '.2f')


class EvidenceGraph:
    """Derive the permitted files from direct owners, not arbitrary manifest roles."""
    def __init__(self, package, manifest):
        self.package, self.manifest = package, manifest
        self.allowed = {'workflow/record.json', 'README.md', 'Verify-Purchase.py'}
        self.cash, self.cash_originals, self.allocations, self.contracts = {}, {}, {}, {}
        self.purchases, self.originals, self.intakes, self.sources = {}, {}, {}, []

    def read(self, path, role=None):
        meta = self.manifest['files'][path]
        require(role is None or meta['role'] == role, 'File role does not match its direct owner.')
        self.allowed.add(path)
        return loads(self.package.read(path))

    def record(self, prefix, kind, identifier):
        identity(identifier)
        row = self.read(prefix + '/record.json', kind + '-record')
        require(row['id'] == identifier and row['kind'] == kind and type(row['version']) is int
            and row['version'] > 0 and isinstance(row['data'], dict)
            and not list(values_for(row, 'content_base64')), 'Invalid typed source record.')
        events = self.read(prefix + '/events.json', kind + '-events')
        require(events and len({e['seq'] for e in events}) == len(events)
            and all(e['object_id'] == identifier and type(e['version']) is int
                and 0 < e['version'] <= row['version'] and type(e['seq']) is int and e['seq'] > 0 for e in events)
            and max(e['version'] for e in events) == row['version'], 'Selected record event history is missing or unrelated.')
        return row

    def originals_for(self, row, prefix, role=None):
        originals = {}
        for path in self.manifest['files']:
            if not path.startswith(prefix + '/originals/') or not path.endswith('/record.json'):
                continue
            identifier = identity(PurePosixPath(path).parent.name)
            stem = prefix + '/originals/' + identifier
            require(path == stem + '/record.json', 'Invalid original path.')
            original = self.record(stem, row['kind'] + '_original', identifier)
            data = original['data']
            require(data['owner_id'] == row['id'] and type(data['size']) is int and data['size'] > 0, 'Original has another owner or invalid size.')
            candidates = [name for name in self.manifest['files'] if name.startswith(stem + '.')]
            require(len(candidates) == 1, 'Original bytes are missing or repeated.')
            path = candidates[0]; meta = self.manifest['files'][path]
            ext = PurePosixPath(data['filename']).suffix.lower()
            ext = ext if ext in {'.txt', '.csv', '.pdf', '.docx', '.png', '.jpg', '.jpeg', '.webp'} else '.bin'
            require(path == stem + ext and meta['role'] == (role or row['kind'] + '-original')
                and meta['owner_id'] == row['id'] and meta['original_id'] == identifier
                and meta['size'] == data['size'] and meta['sha256'] == data['sha256'], 'Original metadata differs from retained bytes.')
            self.allowed.add(path)
            originals[identifier] = {'id': identifier, **data}
        required = set(row['data'].get('originals', []))
        for refs in values_for(row['data'], 'evidence_ids'):
            require(isinstance(refs, list) and len(set(refs)) == len(refs), 'Invalid original reference list.')
            required.update(refs)
        require(required <= set(originals), 'Current or historical direct original is missing.')
        return originals

    def cash_entry(self, identifier):
        if identifier in self.cash:
            return self.cash[identifier]
        prefix = 'finance/cash_entry/' + identity(identifier)
        row = self.record(prefix, 'cash_entry', identifier)
        self.cash[identifier] = row
        self.cash_originals[identifier] = self.originals_for(row, prefix)
        for parent in set(values_for(row['data'], 'parent_id')) - {None}:
            self.cash_entry(parent)
        return row

    def procurement(self, identifier, relation):
        prefix = 'admin/purchase/' + identity(identifier)
        row = self.record(prefix, 'purchase', identifier); data = row['data']['procurement']
        require(data, 'Native procurement details are missing.')
        self.purchases[identifier] = row
        self.originals[identifier] = self.originals_for(row, prefix)
        changes = applied_changes(data)
        if changes:
            validate_order_changes(data)
            previous_results = set()
            for change in changes:
                prepared = {self.originals[identifier][ref]['sha256']
                    for name in ('proposal','approval') for ref in change[name]['evidence_ids']}
                results = {self.originals[identifier][ref]['sha256'] for ref in change['result']['evidence_ids']}
                require(results and not results.intersection(prepared | previous_results),
                    'Supplier result reuses preparation, approval or a prior actual result.')
                previous_results.update(results)
        expected = {'assets': {ref for receipt in data['receipts'] for line in receipt['lines'] for ref in line['asset_ids']},
                    'stock': {posting['stock_id'] for posting in data.get('stock_postings', [])}}
        intake = {'assets': {}, 'stock': {}}; receipt_ids = {item['id'] for item in data['receipts']}
        for kind, refs in expected.items():
            for ref in refs:
                path = prefix + '/intake/' + kind + '/' + identity(ref) + '.json'
                source = self.read(path, 'direct-procurement-intake-source'); meta = self.manifest['files'][path]
                fields = {'id', 'kind', 'code', 'history', 'sources' if kind == 'assets' else 'lots'}
                require(set(source) == fields and source['id'] == ref and source['code']
                    and source['kind'] == ('asset' if kind == 'assets' else 'stock_item')
                    and meta['owner_id'] == identifier and meta['source_id'] == ref, 'Intake projection has unrelated private fields or another owner.')
                if kind == 'assets':
                    require(source['sources'] and all(s['purchase_id'] == identifier and s['receipt_id'] in receipt_ids for s in source['sources'])
                        and all(e['purchase_id'] == identifier and e['action'] in {'fulfill', 'receipt_reentered', 'supplier_return', 'receipt_corrected'}
                            for e in source['history']), 'Asset projection includes another procurement or custody action.')
                else:
                    owner = {'type': 'purchase', 'id': identifier}
                    require(all(set(lot) == {'id', 'initial', 'source', 'receipt_id', 'line_id', 'reference', 'evidence_ids'}
                            and lot['source'] == owner and lot['receipt_id'] in receipt_ids for lot in source['lots'])
                        and all(e['evidence_owner'] == owner and e['action'] in {'purchase_receive', 'supplier_return', 'receipt_correction'}
                            for e in source['history']), 'Stock projection includes another lot or inventory issue.')
                for proof in values_for(source, 'evidence_ids'):
                    require(set(proof) <= set(self.originals[identifier]), 'Intake original has another owner.')
                intake[kind][ref] = source
        self.intakes[identifier] = intake
        index = self.read(prefix + '/finance-index.json', 'selected-procurement-finance-index')
        require(set(index) == {'purchase_id', 'allocations', 'purchase_reconciliation', 'purchase_amendment'}
            and index['purchase_id'] == identifier, 'Financial index owner or structure does not match.')
        reconciliations = {}
        for kind, key in [('cash_allocation', 'allocations'), ('purchase_reconciliation', 'purchase_reconciliation'), ('purchase_amendment', 'purchase_amendment')]:
            require(len(set(index[key])) == len(index[key]), 'Repeated selected financial identity.')
            for ref in index[key]:
                segment = 'purchase-allocations' if kind == 'cash_allocation' else kind
                result = self.record('finance/' + segment + '/' + identity(ref), kind, ref)
                require(result['data']['purchase_id'] == identifier, 'Financial record has another procurement owner.')
                if kind == 'cash_allocation':
                    self.allocations[ref] = result
                    cash = self.cash_entry(result['data']['entry_id'])
                    for proofs in values_for(result['data'], 'evidence_ids'):
                        require(set(proofs) <= set(self.cash_originals[cash['id']]), 'Allocation original has another cash owner.')
                else:
                    for proofs in values_for(result['data'], 'evidence_ids'):
                        require(set(proofs) <= set(self.originals[identifier]), 'Financial recheck original has another owner.')
                    if kind == 'purchase_reconciliation':
                        reconciliations[ref] = result['data']
        historical = data.get('reconciliation_history', []) + ([data['reconciliation']] if data.get('reconciliation') else [])
        require({item['id'] for item in historical} == set(reconciliations)
            and all(reconciliations[item['id']] == item for item in historical), 'Current or reopened settlement history is missing or inconsistent.')
        for link in data.get('references', []):
            source = link['source']
            require(source['kind'] in {'receipt', 'contract'}, 'Unsupported direct procurement source.')
            current = relation == 'current-binding' and link['status'] == 'active'
            self.source(source, 'current-purchase-source' if current else 'historical-purchase-source', current)
        self.sources.append({'domain': 'admin', 'kind': 'purchase', 'id': identifier,
                             'version': row['version'], 'relationship': relation})
        return row

    def contract(self, identifier):
        if identifier in self.contracts:
            return self.contracts[identifier]
        prefix = 'legal/contract/' + identity(identifier)
        row = self.record(prefix, 'contract', identifier); data = row['data']
        self.contracts[identifier] = row
        require(isinstance(data['source'], str) and sha256(data['source'].encode('utf-8')).hexdigest() == data['source_sha256'], 'Contract body digest does not match.')
        document = data.get('source_document')
        if document:
            paths = [path for path in self.manifest['files'] if path.startswith(prefix + '/original.')]
            require(len(paths) == 1, 'Contract source document is missing or repeated.')
            path = paths[0]; meta = self.manifest['files'][path]
            require(meta['role'] == 'contract-original' and meta['size'] == document['size']
                and meta['sha256'] == document['sha256'] and document['text_sha256'] == data['source_sha256'], 'Contract document metadata differs from retained original.')
            self.allowed.add(path)
        else:
            path = prefix + '/pasted-text.txt'; meta = self.manifest['files'][path]
            require(meta['role'] == 'contract-pasted-text' and self.package.read(path) == data['source'].encode('utf-8'), 'Pasted contract text is missing or inconsistent.')
            self.allowed.add(path)
        originals = self.originals_for({'id': identifier, 'kind': 'contract', 'version': row['version'], 'data': {}}, prefix, 'contract-agreement-original')
        review = data['review']
        require(review['method'] == 'human-confirmed' and review['source_sha256'] == data['source_sha256'], 'Recorded contract review differs from its source.')
        items = []; agreement_original_ids = set()
        for item in data.get('obligations', []):
            changes = []; last_result = None
            for event in item['history']:
                action = event['action']
                if action in {'confirmed', 'added', 'amended', 'waive'} or action == 'reopen' and last_result == 'waive':
                    proofs = []
                    if action in {'added', 'amended', 'waive'}:
                        require(event['evidence'], 'Contract agreement change original is missing.')
                        agreement_original_ids.update(event['evidence'])
                        proofs = [{key: originals[ref][key] for key in ('id', 'sha256', 'size')} for ref in event['evidence']]
                    changes.append({'event': event, 'originals': proofs})
                if action in {'complete', 'waive', 'reopen'}:
                    last_result = action
            items.append({'id': item['id'], 'terms': item['terms'], 'agreement_changes': changes})
        require(set(originals) == agreement_original_ids, 'Contract package includes originals outside the referenced agreement changes.')
        agreement = {'schema': 'contract-agreement/2', 'source_sha256': data['source_sha256'],
            'document': {key: document[key] for key in ('sha256', 'size', 'text_sha256')} if document else None,
            'fields': data['fields'], 'review': review, 'previous_id': data.get('previous_id'),
            'has_plan': 'obligations' in data, 'items': items}
        require(self.read(prefix + '/agreement.json', 'recorded-contract-agreement') == agreement, 'Agreement projection differs from contract terms and originals.')
        if data.get('previous_id'):
            self.contract(data['previous_id'])
        row['agreement'] = agreement
        return row

    def source(self, source, relation, current):
        item = {key: source[key] for key in ('kind', 'id', 'version', 'fingerprint')}; item['relation'] = relation
        if item not in self.sources:
            self.sources.append(item)
        identifier = identity(source['id'])
        if source['kind'] == 'contract':
            row = self.contract(identifier); data = row['data']; fields = data['fields']
            facts = {'kind': 'contract', 'id': identifier, 'label': fields['title'], 'party': fields['party'], 'currency': 'CNY', 'total': money(number(fields['amount']))}
            fingerprint = digest([facts, row['agreement']])
            if current:
                require(data['status'] in {'active', 'completed', 'archived'}, 'Current contract is no longer agreed.')
        else:
            prefix = 'receipts/' + identifier; record = self.read(prefix + '/record.json', 'receipt-record')
            row = record['receipt']; reviews = record['reviews']
            require(row['id'] == identifier and reviews and all(r['receipt_id'] == identifier for r in reviews)
                and len({r['revision'] for r in reviews}) == len(reviews), 'Receipt or its review history is missing or unrelated.')
            paths = [path for path in self.manifest['files'] if path.startswith(prefix + '/original.')]
            require(len(paths) == 1, 'Receipt original is missing or repeated.')
            path = paths[0]; meta = self.manifest['files'][path]
            require(meta['role'] == 'receipt-original' and meta['receipt_id'] == identifier and meta['size'] == row['byte_size'] and meta['sha256'] == row['sha256'], 'Receipt original metadata does not match.')
            self.allowed.add(path)
            review = max(reviews, key=lambda value: value['revision']); fields = loads(review['fields_json'].encode('utf-8'))
            require(fields['schema_version'] == 'receipt-fields/v1' and fields['currency'] == 'CNY'
                and fields['document_kind'] in {'ordinary_invoice', 'special_invoice_candidate'}
                and all(type(fields[key]) is int and fields[key] >= 0 for key in ('subtotal_fen', 'tax_fen', 'total_fen'))
                and fields['subtotal_fen'] + fields['tax_fen'] == fields['total_fen'], 'Receipt arithmetic or kind is inconsistent.')
            date.fromisoformat(fields['issue_date'])
            facts = {'kind': 'receipt', 'id': identifier, 'version': row['row_version'], 'label': fields['invoice_number'], 'party': fields['issuer_name'], 'currency': 'CNY', 'total': money(Decimal(fields['total_fen']) / 100)}
            basis = [row['sha256'], row['byte_size'], row['evidence_path'], review['id'], review['revision'], fields]
            corrections = verify_receipt_corrections(self.package,self.manifest,identifier,self.allowed)
            if corrections is not None:
                basis.append(corrections)
            fingerprint = digest([facts, basis])
            if current:
                require(row['state'] == review['decision'] == 'CONFIRMED', 'Current invoice is not manually confirmed.')
        if current:
            require(fingerprint == source['fingerprint'] and all(source[key] == value for key, value in facts.items() if key != 'version'), 'Current reference differs from retained agreed facts.')

    def banks(self):
        batches = set(); linked_rows = set()
        for name in self.manifest['files']:
            if name.startswith('finance/bank_row/') and name.endswith('/record.json') and '/originals/' not in name:
                identifier = PurePosixPath(name).parent.name
                row = self.record('finance/bank_row/' + identifier, 'bank_row', identifier); data = row['data']
                linked = set(values_for(data, 'entry_id')) | set(data.get('draft_entry_ids', [])) | ({data['draft_entry_id']} if data.get('draft_entry_id') else set())
                require(linked & set(self.cash), 'Bank row is unrelated to selected payments or refunds.')
                batches.add(identity(data['import_id'])); linked_rows.add(identifier)
        for row in self.cash.values():
            origin = row['data'].get('bank_origin')
            if origin:
                require(origin['row_id'] in linked_rows, 'Direct bank origin is missing.')
                record = self.read('finance/bank_row/' + identity(origin['row_id']) + '/record.json')
                require(record['data']['import_id'] == origin['import_id'], 'Bank origin batch differs from direct row.')
        for identifier in batches:
            prefix = 'finance/bank_import/' + identifier
            row = self.record(prefix, 'bank_import', identifier)
            self.originals_for(row, prefix)

    def financial(self, native, supplied):
        p = native['data']['procurement']; paid = Decimal(0); refunded = Decimal(0); entries = []
        payment_by_entry = {}; refund_by_parent = {}; used = {}
        for allocation in self.allocations.values():
            value = allocation['data']
            if value['purchase_id'] != native['id'] or value['status'] != 'active':
                continue
            entry = self.cash[value['entry_id']]; data = entry['data']; facts = data['facts']; amount = number(value['amount'])
            require(amount > 0 and data['status'] == 'confirmed' and data['confirmation']['actor']
                and data['confirmation']['evidence_ids'] and value['evidence_ids'] and value['actor']
                and facts['currency'] == 'CNY' and value['purchase_revision'] == p['revision']
                and digest([facts, data['status'], data['confirmation'], data.get('originals', [])]) == value['source_fingerprint'], 'Active allocation differs from confirmed money facts or demand version.')
            require(date.fromisoformat(p['reconciliation']['occurred_on']) >= max(date.fromisoformat(day) for day in
                [facts['occurred_on'], value['occurred_on'], *[e['occurred_on'] for e in data['history']]]), 'Settlement precedes actual recorded cash facts.')
            used[entry['id']] = used.get(entry['id'], Decimal(0)) + amount
            require(used[entry['id']] <= number(facts['amount']), 'Selected allocations exceed the actual cash entry.')
            if facts['direction'] == 'payment':
                require(facts['parent_id'] is None, 'Payment must not be a refund child.')
                paid += amount; payment_by_entry[entry['id']] = payment_by_entry.get(entry['id'], Decimal(0)) + amount
            else:
                require(facts['direction'] == 'refund_in', 'Procurement allocation has another cash direction.')
                parent = self.cash[identity(facts['parent_id'])]
                require(parent['data']['status'] == 'confirmed' and parent['data']['facts']['direction'] == 'payment'
                    and number(facts['amount']) <= number(parent['data']['facts']['amount']), 'Refund parent or amount does not match.')
                refunded += amount; refund_by_parent[parent['id']] = refund_by_parent.get(parent['id'], Decimal(0)) + amount
            entries.append({'allocation_id': allocation['id'], 'allocation_version': allocation['version'],
                'entry_id': entry['id'], 'entry_version': entry['version'], 'direction': facts['direction'],
                'reference': facts['reference'], 'party': facts['party'], 'amount': value['amount'], 'problem': ''})
        require(all(amount <= payment_by_entry.get(ref, Decimal(0)) for ref, amount in refund_by_parent.items()), 'Refund has no sufficient payment allocation to this procurement.')
        expected = number(native_totals(p)['accepted_value']); net = paid - refunded
        active = [ref for ref in p.get('references', []) if ref['status'] == 'active']
        amounts = {kind: sum((number(ref['allocated_amount']) for ref in active if ref['source']['kind'] == kind), Decimal(0)) for kind in ('receipt', 'contract')}
        require(net == expected and all(ref['revision'] == p['revision'] for ref in active), 'Money or active source revision does not match actual receipt.')
        result = {'purchase_id': native['id'], 'expected': money(expected), 'paid': money(paid), 'refunded': money(refunded),
            'net_paid': money(net), 'difference': '0.00', 'invoice_amount': money(amounts['receipt']), 'contract_amount': money(amounts['contract']),
            'needs_invoice_exception': amounts['receipt'] != expected, 'needs_contract_exception': amounts['contract'] < expected,
            'problems': [], 'allocations': entries, 'reference_checks': [{'id': ref['id'], 'current': True, 'reason': ''} for ref in active]}
        basis = [p['revision'], p.get('order'), p.get('delivery_result'), p.get('references', []), result]
        context = recorded_change_context(p, self.originals[native['id']])
        if context:basis.append(context)
        fingerprint = digest(basis)
        summary = {key: value for key, value in result.items() if key not in {'purchase_id', 'problems'}}
        summary['fingerprint'] = fingerprint
        require(supplied == {'reconciliation': p['reconciliation'], 'summary': summary}
            and p['reconciliation']['fingerprint'] == fingerprint
            and p['reconciliation']['totals'] == {key: summary[key] for key in ('expected', 'paid', 'refunded', 'net_paid', 'invoice_amount', 'contract_amount')}, 'Stage financial totals or receipt differ from retained allocation and source records.')
        return supplied

    def finish(self, workflow_data):
        self.banks()
        declared = self.manifest['sources']
        require(len({digest(source) for source in declared}) == len(declared)
            and {digest(source) for source in declared} == {digest(source) for source in self.sources}, 'Manifest sources include an unrelated owner or omit a direct source.')
        for identifier in values_for(workflow_data, 'allocation_id'):
            require(identifier in self.allocations, 'Historical workflow money allocation is missing.')
        require(self.allowed == set(self.manifest['files']), 'Archive includes unrelated or unverified files.')


def native_totals(p):
    require(not any(change['status'] in {'proposed','approved'} for change in p.get('order_changes', [])),
        'Unfinished order change cannot be treated as completed procurement.')
    result = order_totals(p, _original_native_totals)
    require(all(number(line['remaining']) == 0 for line in result['lines'].values()),
        'Unfinished delivery quantity.')
    return result


def _original_native_totals(p):
    result = {line['line_id']: {'ordered': number(line['quantity']), 'accepted': Decimal(0),
        'returned': Decimal(0), 'corrected': Decimal(0), 'waived': Decimal(0)} for line in p['lines']}
    require(len(result) == len(p['lines']) and result, 'Missing or repeated purchase lines.')
    for collection, field, source in [('receipts', 'accepted', 'accepted'), ('returns', 'returned', 'quantity'),
        ('receipt_corrections', 'corrected', 'quantity'), ('waivers', 'waived', 'quantity')]:
        for row in p.get(collection, []):
            for line in row['lines']:
                result[line['line_id']][field] += number(line[source])
    total = Decimal(0)
    for key, line in result.items():
        line['net'] = line['accepted'] - line['returned'] - line['corrected']
        line['remaining'] = line['ordered'] - line['net'] - line['waived']
        require(line['net'] >= 0 and line['remaining'] == 0, 'Unfinished or negative delivery quantity.')
        line['value'] = money(line['net'] * number(p['order']['prices'][key]))
        total += Decimal(line['value'])
    return {'lines': {key: {name: format(value.normalize(), 'f') if name != 'value' else value
        for name, value in line.items()} for key, line in result.items()}, 'accepted_value': money(total)}


def computed_stages(native, originals, intake, financial):
    data, p = native['data'], native['data']['procurement']
    def fact(value):
        refs = value['evidence_ids']
        require(value['actor'] and refs and len(set(refs)) == len(refs), 'Missing actor or direct originals.')
        return {'fact': deepcopy(value), 'originals': [deepcopy(originals[ref]) for ref in refs]}
    plan = p['plans'][-1]
    require(p['currency'] == 'CNY' and plan['revision'] == p['revision'] and plan['lines'] == p['lines']
        and plan['purpose'] == p['purpose'] and plan['budget'] == p['budget'], 'Demand version does not match.')
    estimate = money(sum(Decimal(money(number(line['quantity']) * number(line['estimated_unit_price']))) for line in p['lines']))
    require(estimate == plan['estimated_total'], 'Demand amount does not match line quantities.')
    number(p['budget'])
    basis = {'purchase_id': native['id'], 'record': {key: data[key] for key in ('code', 'title')},
             'currency': p['currency'], 'plan': fact(plan)}
    result = {'record': deepcopy(basis)}
    selection, approval, order = p['selection'], p['approval'], p['order']
    quote = next(row for row in p['quotes'] if row['id'] == selection['quote_id'])
    require(selection['reason'] and quote['revision'] == p['revision']
        and set(quote['prices']) == {line['line_id'] for line in p['lines']}, 'Quotation selection does not match.')
    total = money(sum(Decimal(money(number(line['quantity']) * number(quote['prices'][line['line_id']]))) for line in p['lines']))
    require(total == quote['total'] and date.fromisoformat(quote['valid_until']) >= date.fromisoformat(order['occurred_on']), 'Quotation amount or historical validity does not match.')
    basis['selection'] = {'quote': fact(quote), 'selection': fact(selection)}
    result['selection'] = deepcopy(basis)
    require(approval['reference'] and approval['revision'] == p['revision'] and approval['quote_id'] == quote['id']
        and approval['amount'] == quote['total'] and (number(total) <= number(p['budget'])
        or len(approval['budget_exception'].strip()) >= 2), 'Approval does not match the selected demand and quotation.')
    basis['approval'] = {'approval': fact(approval)}
    result['approval'] = deepcopy(basis)
    require(order['reference'] and order['quote_id'] == quote['id'] and order['supplier'] == quote['supplier']
        and order['prices'] == quote['prices'] and order['total'] == total
        and date.fromisoformat(order['due']) >= date.fromisoformat(order['occurred_on']), 'Actual order does not match.')
    basis['order'] = {'order': fact(order)}
    context = recorded_change_context(p, originals)
    if context:basis['order'].update(context)
    result['order'] = deepcopy(basis)
    totals = native_totals(p)
    require(data['status'] == 'archived' and p['delivery_result']['totals'] == totals, 'Archived delivery does not match quantities.')
    basis['delivery'] = {'result': fact(p['delivery_result']), 'totals': totals,
        'receipts': [fact(row) for row in p['receipts']], 'returns': [fact(row) for row in p['returns']],
        'corrections': [fact(row) for row in p.get('receipt_corrections', [])], 'waivers': [fact(row) for row in p['waivers']]}
    result['delivery'] = deepcopy(basis)
    entries = []
    for receipt in p['receipts']:
        for line in receipt['lines']:
            source = next(item for item in p['lines'] if item['line_id'] == line['line_id'])
            entry = {'receipt_id': receipt['id'], 'line_id': line['line_id'], 'category': source['category'], 'accepted': line['accepted']}
            accepted = number(line['accepted'])
            if source['category'] == 'asset':
                require(accepted == int(accepted) and len(set(line['asset_ids'])) == accepted, 'Asset intake quantity does not match.')
                assets = []
                for identifier in line['asset_ids']:
                    asset = intake['assets'][identifier]
                    expected = {'purchase_id': native['id'], 'line_id': line['line_id'], 'receipt_id': receipt['id']}
                    require(any(all(value.get(key) == ref for key, ref in expected.items()) for value in asset['sources']), 'Asset receipt source is missing.')
                    histories = [event for event in asset['history'] if event['action'] in {'fulfill', 'receipt_reentered'}
                        and event['purchase_id'] == native['id'] and event['receipt_id'] == receipt['id']]
                    require(len(histories) == 1 and histories[0]['after']['status'] == 'available', 'Asset intake event is missing.')
                    if line.get('order_change_id'):
                        require(histories[0].get('intake_amount') == line['unit_price']
                            and histories[0].get('order_change_id') == line['order_change_id']
                            and any(all(value.get(key) == ref for key, ref in expected.items())
                                and value.get('unit_price') == line['unit_price']
                                and value.get('order_change_id') == line['order_change_id'] for value in asset['sources']),
                            'Asset intake amount differs from its receipt-era order terms.')
                    assets.append({'id': identifier, 'intake': histories[0]})
                entry['assets'] = assets
            elif source['category'] == 'consumable' and accepted:
                postings = [row for row in p['stock_postings'] if row['receipt_id'] == receipt['id'] and row['line_id'] == line['line_id']]
                require(len(postings) == 1, 'Stock intake source is missing or repeated.')
                posting = postings[0]; stock = intake['stock'][posting['stock_id']]
                lots = [lot for lot in stock['lots'] if lot['id'] == posting['lot_id']]
                movements = [event for event in stock['history'] if event['action'] == 'purchase_receive'
                    and event['lot_id'] == posting['lot_id'] and event['receipt_id'] == receipt['id'] and event['line_id'] == line['line_id']]
                require(len(lots) == len(movements) == 1 and lots[0]['initial'] == posting['quantity']
                    and lots[0]['source'] == {'type': 'purchase', 'id': native['id']}
                    and lots[0]['receipt_id'] == receipt['id'] and lots[0]['line_id'] == line['line_id']
                    and 0 < number(posting['quantity']) <= accepted and movements[0]['quantity'] == posting['quantity'], 'Stock lot or intake event does not match.')
                entry.update(posting=posting, lot=lots[0], intake=movements[0])
            else:
                require(source['category'] in {'consumable', 'service'}, 'Unsupported receipt category.')
                require(not line['asset_ids'], 'Service or stock receipt must not fake asset intake.')
            entries.append(entry)
    reversals, seen = [], set()
    for records, action, target in [(p['returns'], 'supplier_return', 'returned_to_supplier'),
        (p.get('receipt_corrections', []), 'receipt_corrected', 'receipt_corrected')]:
        for reversal in records:
            receipt = next(row for row in p['receipts'] if row['id'] == reversal['receipt_id'])
            for line in reversal['lines']:
                source = next(item for item in p['lines'] if item['line_id'] == line['line_id'])
                original = next(item for item in receipt['lines'] if item['line_id'] == line['line_id'])
                amount = number(line['quantity'])
                require(0 < amount <= number(original['accepted']), 'Reversal exceeds actual receipt.')
                entry = {'id': reversal['id'], 'receipt_id': receipt['id'], 'line_id': line['line_id'],
                         'action': action, 'quantity': line['quantity'], 'category': source['category']}
                if source['category'] == 'asset':
                    require(amount == int(amount) and len(set(line['asset_ids'])) == amount and set(line['asset_ids']) <= set(original['asset_ids']), 'Reversal asset identities do not match.')
                    assets = []
                    for identifier in line['asset_ids']:
                        token = (receipt['id'], identifier); require(token not in seen, 'Repeated asset reversal.'); seen.add(token)
                        events = [event for event in intake['assets'][identifier]['history'] if event['action'] == action and event['return_id'] == reversal['id']]
                        require(len(events) == 1 and events[0]['before']['status'] == 'available'
                            and events[0]['after']['status'] == target and events[0]['actor'] == reversal['actor']
                            and events[0]['occurred_on'] == reversal['occurred_on'], 'Asset reversal event does not match.')
                        assets.append({'id': identifier, 'event': events[0]})
                    entry['assets'] = assets
                elif source['category'] == 'consumable':
                    posting = next(row for row in p['stock_postings'] if row['receipt_id'] == receipt['id'] and row['line_id'] == line['line_id'])
                    events = [event for event in intake['stock'][posting['stock_id']]['history']
                        if event['action'] == ('receipt_correction' if action == 'receipt_corrected' else 'supplier_return')
                        and event['lot_id'] == posting['lot_id'] and event['receipt_id'] == receipt['id'] and event['reference'] == reversal['reference']]
                    require(len(events) == 1 and number(events[0]['quantity']) == amount
                        and events[0]['actor'] == reversal['actor'] and events[0]['occurred_on'] == reversal['occurred_on'], 'Stock reversal event does not match.')
                    entry.update(stock_id=posting['stock_id'], lot_id=posting['lot_id'], event=events[0])
                else:
                    require(source['category'] == 'service', 'Unsupported reversal category.')
                reversals.append(entry)
    basis['posting'] = {'entries': entries, 'reversals': reversals}
    result['posting'] = deepcopy(basis)
    reconcile, summary = p['reconciliation'], financial['summary']
    require(p['financial_status'] == 'settled' and reconcile['status'] == 'confirmed'
        and summary['expected'] == summary['net_paid'] == totals['accepted_value'] and summary['difference'] == '0.00'
        and number(summary['paid']) - number(summary['refunded']) == number(summary['net_paid'])
        and reconcile['fingerprint'] == summary['fingerprint']
        and (not summary['needs_invoice_exception'] or len(reconcile['invoice_exception'].strip()) >= 2)
        and (not summary['needs_contract_exception'] or len(reconcile['contract_exception'].strip()) >= 2), 'Financial settlement does not match actual receipt.')
    fact(reconcile)
    basis['financial'] = {'reconciliation': reconcile, 'summary': summary}
    result['financial'] = deepcopy(basis)
    require(date.fromisoformat(p['archive']['occurred_on']) >= date.fromisoformat(reconcile['occurred_on']), 'Archive precedes settlement.')
    basis['archive'] = fact(p['archive'])
    result['archive'] = deepcopy(basis)
    return result


def _verify(path):
    require(Path(path).stat().st_size <= MAX_BYTES + 10 * 1024 * 1024, 'Archive size limit exceeded.')
    with ZipFile(path) as package:
        entries = package.infolist(); names = [entry.filename for entry in entries]
        require(len(entries) <= MAX_FILES and len(set(name.casefold() for name in names)) == len(names), 'Repeated or excessive archive entries.')
        require(sum(entry.file_size for entry in entries) <= MAX_BYTES + 2 * 1024 * 1024, 'Expanded archive size limit exceeded.')
        for entry in entries:
            name = entry.filename
            require(name and not PurePosixPath(name).is_absolute() and not any(part in {'', '.', '..'} for part in name.split('/'))
                and '\\' not in name and ':' not in name and not entry.flag_bits & 1
                and (entry.external_attr >> 16) & 0o170000 != 0o120000, 'Unsafe archive path or file type.')
        require('manifest.json' in names and package.getinfo('manifest.json').file_size <= 2 * 1024 * 1024, 'Missing or excessive manifest.')
        manifest = loads(package.read('manifest.json'))
        require(manifest['format'] == 'function-admin-purchase-workflow-archive/1' and manifest['domain'] == 'admin'
            and manifest['scope'] == 'linked-procurement-and-direct-source-evidence' and manifest['closed_at_export'] is True
            and manifest['professional_approval_verified'] is False and manifest['source_authenticity_verified'] is False, 'Unsupported archive or approval claim.')
        require(set(manifest['files']) == set(names) - {'manifest.json'}, 'Missing or undeclared archive files.')
        for name, meta in manifest['files'].items():
            require(type(meta['size']) is int and meta['size'] == package.getinfo(name).file_size, 'File size mismatch.')
            value = sha256()
            with package.open(name) as stream:
                while chunk := stream.read(1024 * 1024):
                    value.update(chunk)
            require(value.hexdigest() == meta['sha256'], 'File digest mismatch.')
        read = lambda name: loads(package.read(name))
        envelope = read('workflow/record.json'); payload = envelope['payload']; row = payload['case']; data = row['data']; check = row['business_check']
        binding, business = data['binding'], manifest['business']; identifier = identity(binding['id'])
        require(data['status'] == 'completed' and data['definition']['code'] == 'B-10-LINKED' and not data['definition']['materials']
            and payload['domain'] == 'admin' and binding['domain'] == 'admin' and binding['kind'] == 'purchase'
            and business['id'] == identifier and business['kind'] == 'purchase' and business['workflow_binding'] == binding
            and manifest['workflow'] == {'id': row['id'], 'version': row['version'], 'status': data['status']}
            and check['closed_current'] is True and not check['stale_steps'] and not check['problems']
            and business['fingerprint'] == check['fingerprint'], 'Workflow binding or valid closure does not match.')
        previous = {event['previous']['id'] for event in data['history'] if event['action'] == 'binding.updated'
            and isinstance(event.get('previous'), dict) and event['previous'].get('kind') == 'purchase'} - {identifier}
        require(envelope['sha256'] == digest(payload), 'Workflow export digest does not match payload.')
        graph = EvidenceGraph(package, manifest)
        native = graph.procurement(identifier, 'current-binding')
        for purchase_id in sorted(previous):
            graph.procurement(purchase_id, 'previous-binding-currently-retained-not-approval')
        graph.finish(data)
        require(native['version'] == business['version'] and payload['business_snapshot']['kind'] == 'purchase'
            and payload['business_snapshot']['snapshot']['purchase'] == native, 'Exported source differs from retained procurement.')
        definitions = data['definition']['steps']
        require([step['key'] for step in definitions] == list(KEYS) and set(data['steps']) == set(KEYS)
            and set(check['stages']) == set(KEYS), 'Missing or reordered purchase stage.')
        financial = graph.financial(native, check['stages']['financial']['snapshot']['financial'])
        computed = computed_stages(native, graph.originals[identifier], graph.intakes[identifier], financial)
        for index, definition in enumerate(definitions):
            key = definition['key']; stage = check['stages'][key]; receipt = data['steps'][key]['result']['business']
            require(definition['action'] == 'admin.purchase_' + key and definition['optional'] is False
                and definition['when'] is None and not definition['materials'] and definition['action_input'] is None
                and definition['depends_on'] == ([KEYS[index - 1]] if index else []) and data['steps'][key]['status'] == 'done'
                and not stage['problems'] and stage['snapshot'] == computed[key] and stage['fingerprint'] == digest(computed[key])
                and receipt['snapshot'] == computed[key] and receipt['fingerprint'] == stage['fingerprint']
                and receipt['observational'] is True and receipt['domain'] == 'admin' and receipt['id'] == identifier
                and receipt['action'] == definition['action'], 'Stage receipt differs from retained native facts.')
        return {'result': 'PASS', 'archive_id': manifest['archive_id'], 'files': len(manifest['files']),
            'workflow_id': row['id'], 'purchase_id': identifier, 'professional_approval_verified': False,
            'warning': 'Integrity and recorded direct relationships only; not authenticity, authority, banking, tax or all professional rules.'}


def verify(path):
    try:
        return _verify(path)
    except (BadZipFile, KeyError, TypeError, AttributeError, ArithmeticError, UnicodeError, OSError,
            StopIteration, RecursionError, RuntimeError, NotImplementedError) as exc:
        raise ValueError('Missing or invalid bounded procurement evidence.') from exc


def source():
    """Generate one standalone verifier from three owned trusted source files."""
    own = Path(__file__).read_text(encoding='utf-8')
    shared = Path(__file__).with_name('purchase_order_terms.py').read_text(encoding='utf-8')
    begin = '# BEGIN TRUSTED ORDER TERMS IMPORT'
    end = '# END TRUSTED ORDER TERMS IMPORT'
    if own.count(begin) != 2 or own.count(end) != 2:
        raise ValueError('Trusted source assembly boundaries changed.')
    first, last = own.index(begin), own.index(end) + len(end)
    own = own[:first] + shared + own[last:]
    begin = '# BEGIN TRUSTED RECEIPT CORRECTION IMPORT'
    end = '# END TRUSTED RECEIPT CORRECTION IMPORT'
    if own.count(begin) != 2 or own.count(end) != 2:
        raise ValueError('Trusted receipt source assembly boundaries changed.')
    first,last = own.index(begin),own.index(end)+len(end)
    shared = Path(__file__).with_name('receipt_correction_verify.py').read_text(encoding='utf-8')
    return (own[:first] + shared + own[last:]).encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description='Read-only procurement workflow ZIP verification.')
    parser.add_argument('archive')
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.archive), ensure_ascii=False))
    except ValueError as exc:
        print(json.dumps({'result': 'FAIL', 'reason': str(exc)}, ensure_ascii=False))
        raise SystemExit(2)


if __name__ == '__main__':
    main()
