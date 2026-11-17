"""Trusted standard-library correction graph checks; never execute ZIP code."""
from datetime import date as _rc_date, datetime as _rc_datetime, timezone as _rc_timezone
from hashlib import sha256 as _rc_sha256
import json as _rc_json
from pathlib import PurePosixPath as _rc_Path
from uuid import UUID as _rc_UUID
if __package__:
    from .reimbursement_expense_verify import verify_reimbursement_expense_scope


def _rc_require(value, message):
    if not value:
        raise ValueError('Invoice correction evidence: ' + message)


def _rc_encoded(value):
    return _rc_json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _rc_digest(value):
    return _rc_sha256(_rc_encoded(value).encode('utf-8')).hexdigest()


def _rc_object(pairs):
    result = {}
    for key, value in pairs:
        _rc_require(key not in result, 'duplicate JSON property')
        result[key] = value
    return result


def _rc_load(raw):
    def invalid(value):
        raise ValueError('Nonfinite correction evidence')
    return _rc_json.loads(raw.decode('utf-8'), object_pairs_hook=_rc_object, parse_constant=invalid)


def _rc_uuid(value):
    _rc_require(isinstance(value, str) and len(value) == 36 and str(_rc_UUID(value)) == value, 'noncanonical identity')
    return value


def _rc_text(value, limit):
    _rc_require(isinstance(value, str) and value and value == value.strip() and len(value) <= limit
        and not any(ord(c) < 32 or ord(c) == 127 for c in value), 'invalid recorded text')


def _rc_time(value):
    _rc_require(isinstance(value, str) and len(value) <= 32
        and _rc_datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(_rc_timezone.utc)
            .isoformat(timespec='microseconds').replace('+00:00','Z') == value, 'invalid recorded timestamp')


def _rc_fields(value):
    _rc_require(isinstance(value, dict) and len(_rc_encoded(value)) <= 100000
        and value.get('schema_version') == 'receipt-fields/v1' and value.get('currency') == 'CNY'
        and value.get('document_kind') in {'ordinary_invoice', 'special_invoice_candidate'}
        and all(type(value.get(k)) is int and 0 <= value[k] <= 99999999999999
                for k in ('subtotal_fen', 'tax_fen', 'total_fen'))
        and value['subtotal_fen'] + value['tax_fen'] == value['total_fen'], 'invalid confirmed invoice fields')
    # Match the native confirmed fields and source adapter. They bound the
    # complete JSON at 100k, not issuer/invoice text at an invented 200 chars.
    for key in ('invoice_number', 'issuer_name', 'issue_date'):
        _rc_require(isinstance(value.get(key),str) and value[key].strip(), 'missing confirmed invoice text')
    _rc_require(_rc_date.fromisoformat(value['issue_date']).isoformat() == value['issue_date'], 'invalid invoice date')


def _rc_record(package, manifest, identifier, allowed):
    _rc_uuid(identifier)
    prefix = 'receipts/' + identifier
    path = prefix + '/record.json'
    _rc_require(manifest['files'][path]['role'] == 'receipt-record'
        and package.getinfo(path).file_size <= 16*1024*1024, 'missing or oversized invoice history')
    record = _rc_load(package.read(path))
    allowed.add(path)
    _rc_require(set(record) in ({'receipt', 'reviews'}, {'receipt', 'reviews', 'corrections_file'}), 'unexpected invoice record fields')
    row, reviews = record['receipt'], record['reviews']
    _rc_require(row['id'] == identifier and type(row['row_version']) is int and row['row_version'] > 0
        and isinstance(reviews, list) and 0 < len(reviews) <= 2000
        and all(r['receipt_id'] == identifier and type(r['revision']) is int and r['revision'] > 0 for r in reviews)
        and len({r['id'] for r in reviews}) == len(reviews)
        and len({r['revision'] for r in reviews}) == len(reviews), 'invoice history is missing or unrelated')
    _rc_require(type(row['byte_size']) is int and 0 < row['byte_size'] <= 32*1024*1024, 'original exceeds limit')
    paths = [name for name in manifest['files'] if name.startswith(prefix+'/original.')]
    _rc_require(len(paths) == 1, 'missing or repeated original')
    original = paths[0]
    meta = manifest['files'][original]
    _rc_require(meta['role'] == 'receipt-original' and meta['receipt_id'] == identifier
        and meta['size'] == row['byte_size'] and meta['sha256'] == row['sha256'], 'original does not match invoice')
    allowed.add(original)
    return record


def _rc_node(node, record, *, current):
    _rc_require(set(node) == {'id','row_version','sha256','byte_size','evidence_path',
        'review_id','review_revision','reviewed_at','reviewer_id','fields'}, 'invalid invoice basis structure')
    row, reviews = record['receipt'], record['reviews']
    _rc_uuid(node['id']); _rc_uuid(node['review_id']); _rc_time(node['reviewed_at'])
    _rc_text(node['reviewer_id'], 64); _rc_fields(node['fields'])
    _rc_require(type(node['row_version']) is int and 0 < node['row_version'] <= row['row_version']
        and type(node['review_revision']) is int and node['review_revision'] > 0
        and all(node[k] == row[k] for k in ('id','sha256','byte_size','evidence_path')), 'invoice original basis differs')
    selected = [r for r in reviews if r['id'] == node['review_id']]
    _rc_require(len(selected) == 1, 'native confirmed review is missing')
    review = selected[0]
    fields = _rc_load(review['fields_json'].encode('utf-8'))
    _rc_require(review['decision'] == 'CONFIRMED' and review['revision'] == node['review_revision']
        and fields == node['fields'] and review['reviewed_at'] == node['reviewed_at']
        and review['reviewer_id'] == node['reviewer_id'], 're-review has no native confirmed basis')
    if current:
        _rc_require(row['state'] == 'CONFIRMED' and node['row_version'] == row['row_version']
            and review == max(reviews,key=lambda r:r['revision']), 'current invoice is stale')


def verify_receipt_corrections(package, manifest, identifier, allowed):
    """Return exact correction identity (or None for the legacy invoice).

    Only files derived from the selected connected graph are admitted. Every
    counterpart original, initial confirmation and historical re-review is
    checked; manifest rehash alone cannot replace this semantic evidence.
    """
    record = _rc_record(package, manifest, identifier, allowed)
    pointer = record.get('corrections_file')
    if pointer is None:
        return None
    _rc_require(isinstance(pointer,str) and pointer.startswith('receipts/corrections/')
        and len(pointer.removeprefix('receipts/corrections/')) == 69 and pointer.endswith('.json')
        and all(c in '0123456789abcdef' for c in _rc_Path(pointer).stem), 'invalid graph pointer')
    _rc_require(manifest['files'][pointer]['role'] == 'receipt-corrections'
        and manifest['files'][pointer]['schema'] == 'receipt-corrections/1'
        and package.getinfo(pointer).file_size <= 64*1024*1024, 'missing or oversized graph')
    graph = _rc_load(package.read(pointer)); allowed.add(pointer)
    _rc_require(set(graph) == {'schema','relations','receipts'} and graph['schema'] == 'receipt-corrections/1'
        and isinstance(graph['relations'],list) and 0 < len(graph['relations']) <= 100
        and isinstance(graph['receipts'],list) and 1 < len(graph['receipts']) <= 101
        and _rc_digest(graph) == _rc_Path(pointer).stem, 'graph identity does not match')
    _rc_require([n['id'] for n in graph['receipts']] == sorted({n['id'] for n in graph['receipts']})
        and [r['id'] for r in graph['relations']] == sorted({r['id'] for r in graph['relations']}), 'duplicate or unordered graph')
    nodes = {n['id']:n for n in graph['receipts']}
    _rc_require(identifier in nodes and sum(n['byte_size'] for n in nodes.values()) <= 64*1024*1024, 'graph root or budget differs')
    records = {}
    for ref,node in nodes.items():
        records[ref] = _rc_record(package,manifest,ref,allowed)
        _rc_require(records[ref].get('corrections_file') == pointer, 'counterpart points to another graph')
        _rc_node(node,records[ref],current=True)
    edges, neighbors, pairs, review_bytes = {}, {}, set(), 0
    relation_keys = {'id','original_receipt_id','adjustment_receipt_id','relation_type','reason','effective_on',
        'original_revision','adjustment_revision','original_fields','adjustment_fields','created_at','actor_id','correlation_id'}
    for relation in graph['relations']:
        _rc_require(set(relation) == relation_keys|{'review_history'}, 'invalid relation structure')
        immutable = {k:relation[k] for k in relation_keys}
        for field in ('id','original_receipt_id','adjustment_receipt_id','correlation_id'):
            _rc_uuid(relation[field])
        _rc_text(relation['reason'],500); _rc_text(relation['actor_id'],64); _rc_time(relation['created_at'])
        _rc_require(_rc_date.fromisoformat(relation['effective_on']).isoformat() == relation['effective_on'], 'invalid correction date')
        source,target = relation['original_receipt_id'],relation['adjustment_receipt_id']
        pair = (source,target,relation['relation_type'])
        _rc_require(source in nodes and target in nodes and source != target
            and relation['relation_type'] in {'RED_LETTER','VOID'} and pair not in pairs, 'invalid correction edge')
        pairs.add(pair); edges.setdefault(source,set()).add(target)
        neighbors.setdefault(source,set()).add(target); neighbors.setdefault(target,set()).add(source)
        _rc_require(nodes[source]['fields']['issuer_name'].strip().casefold() ==
            nodes[target]['fields']['issuer_name'].strip().casefold(), 'counterpart issuer differs')
        initial_current = True
        for label,ref in (('original',source),('adjustment',target)):
            revision,fields = relation[label+'_revision'],relation[label+'_fields']
            _rc_require(type(revision) is int and revision > 0, 'invalid initial revision'); _rc_fields(fields)
            initial = [r for r in records[ref]['reviews'] if r['revision'] == revision]
            _rc_require(len(initial) == 1 and initial[0]['decision'] == 'CONFIRMED'
                and _rc_load(initial[0]['fields_json'].encode('utf-8')) == fields, 'initial relation lacks confirmed basis')
            initial_current &= nodes[ref]['review_revision'] == revision and nodes[ref]['fields'] == fields
        history = relation['review_history']
        _rc_require(isinstance(history,list) and len(history) <= 100, 'history exceeds limit')
        review_bytes += len(_rc_encoded(history).encode('utf-8'))
        _rc_require(review_bytes <= 8*1024*1024, 'history exceeds byte budget')
        previous,requests = None,set()
        basis = {'schema':'receipt-correction-review-basis/1','relation':immutable,
                 'receipts':[nodes[ref] for ref in sorted((source,target))]}
        for sequence,review in enumerate(history,1):
            _rc_require(set(review) == {'id','sequence','previous_id','request_id','request_sha256',
                'basis_fingerprint','snapshot','created_at','actor_id','note'}
                and type(review['sequence']) is int and review['sequence'] == sequence
                and review['previous_id'] == previous, 're-review chain is broken')
            _rc_uuid(review['id']); _rc_uuid(review['request_id']); _rc_time(review['created_at'])
            _rc_text(review['actor_id'],64); _rc_text(review['note'],1000)
            _rc_require(len(review['note']) >= 8 and review['request_id'] not in requests, 'review request is duplicated or incomplete')
            requests.add(review['request_id'])
            snapshot = review['snapshot']
            _rc_require(isinstance(snapshot,dict) and set(snapshot) == {'schema','relation','receipts'}
                and snapshot['schema'] == basis['schema'] and snapshot['relation'] == immutable
                and isinstance(snapshot['receipts'],list) and len(snapshot['receipts']) == 2
                and [n['id'] for n in snapshot['receipts']] == sorted((source,target))
                and len(_rc_encoded(snapshot)) <= 500000, 'review refers to another relation')
            for node in snapshot['receipts']:
                _rc_node(node,records[node['id']],current=False)
            request = {'relation_id':relation['id'],'request_id':review['request_id'],
                'expected_sequence':sequence-1,'basis_fingerprint':review['basis_fingerprint'],
                'actor_id':review['actor_id'],'note':review['note']}
            _rc_require(_rc_digest(snapshot) == review['basis_fingerprint'] and _rc_digest(request) == review['request_sha256'], 'review digest differs')
            previous = review['id']
        _rc_require(history[-1]['snapshot'] == basis if history else initial_current, 'current correction basis is stale')
    reached,pending = set(),[identifier]
    while pending:
        ref = pending.pop()
        if ref not in reached:
            reached.add(ref); pending.extend(neighbors.get(ref,()))
    _rc_require(reached == set(nodes), 'graph contains unrelated invoices')
    active,complete = set(),set()
    def visit(ref):
        _rc_require(ref not in active, 'cycle in correction relationships')
        if ref in complete:return
        active.add(ref)
        for child in edges.get(ref,()):visit(child)
        active.remove(ref);complete.add(ref)
    for ref in nodes:visit(ref)
    return graph


def _rc_sources(value):
    if isinstance(value,dict):
        if value.get('kind') in {'receipt','contract','purchase'} and value.get('id') and value.get('fingerprint'):
            yield value
        for child in value.values():yield from _rc_sources(child)
    elif isinstance(value,list):
        for child in value:yield from _rc_sources(child)


def _rc_values(value,key):
    if isinstance(value,dict):
        if key in value:yield value[key]
        for child in value.values():yield from _rc_values(child,key)
    elif isinstance(value,list):
        for child in value:yield from _rc_values(child,key)


def verify_finance_correction_scope(package,manifest,payload=None):
    """Follow only retained direct finance owners, not arbitrary manifest roles."""
    from decimal import Decimal as _rc_Decimal
    files = manifest['files']; allowed = {'README.md','Verify-Archive.py'}
    if payload is not None:
        allowed.add('workflow/record.json')
        for attachment in payload.get('attachments',[]):
            ref = attachment['id']
            names = [n for n in files if n.startswith('workflow/originals/'+ref+'.')]
            _rc_require(len(names) == 1 and files[names[0]]['role'] == 'workflow-original'
                and files[names[0]]['size'] == attachment['data']['size']
                and files[names[0]]['sha256'] == attachment['data']['sha256'], 'workflow original differs')
            allowed.add(names[0])
    seen,cash_ids,receipt_refs = set(),set(),[]
    purchase_rows,purchase_modes = {},set()
    def read(path,role):
        _rc_require(files[path]['role'] == role and package.getinfo(path).file_size <= 32*1024*1024, 'typed evidence role differs')
        allowed.add(path); return _rc_load(package.read(path))
    def owner(prefix,kind,identifier):
        _rc_uuid(identifier)
        token = (kind,identifier)
        if token in seen:return None
        _rc_require(len(seen) < 500, 'too many selected records');seen.add(token)
        row = read(prefix+'/record.json',kind+'-record')
        _rc_require(row['id'] == identifier and row['kind'] == kind and type(row['version']) is int and row['version'] > 0, 'record belongs to another source')
        events = read(prefix+'/events.json',kind+'-events')
        _rc_require(events and all(e['object_id'] == identifier and 0 < e['version'] <= row['version'] for e in events)
            and max(e['version'] for e in events) == row['version'], 'record event history differs')
        for path in files:
            if not path.startswith(prefix+'/originals/') or not path.endswith('/record.json'):continue
            original_id = _rc_Path(path).parent.name
            original_kind = files[path]['role'].removesuffix('-record')
            original = owner(str(_rc_Path(path).parent),original_kind,original_id)
            _rc_require(original is not None and original['data']['owner_id'] == identifier, 'original belongs to another record')
            matches = [n for n in files if n.startswith(str(_rc_Path(path).parent)+'.')]
            _rc_require(len(matches) == 1, 'missing or duplicated direct original')
            meta = files[matches[0]]
            _rc_require(meta['role'] == kind+'-original' and meta['owner_id'] == identifier
                and meta['original_id'] == original_id and meta['size'] == original['data']['size']
                and meta['sha256'] == original['data']['sha256'], 'direct original metadata differs')
            allowed.add(matches[0])
        return row
    def refs(value,current=False):
        for source in _rc_sources(value):
            identifier = source['id']; _rc_uuid(identifier)
            if source['kind'] == 'receipt':receipt_refs.append((source,current))
            elif source['kind'] == 'purchase':purchase(identifier,current)
            else:contract(identifier)
    def contract(identifier):
        prefix = 'legal/contract/'+identifier
        row = owner(prefix,'contract',identifier)
        if row is None:return
        data = row['data'];document = data.get('source_document')
        paths = [n for n in files if n.startswith(prefix+'/original.')]
        if document:
            _rc_require(len(paths) == 1 and files[paths[0]]['role'] == 'contract-original'
                and files[paths[0]]['sha256'] == document['sha256'] and files[paths[0]]['size'] == document['size'], 'contract original differs')
            allowed.add(paths[0])
        else:
            path = prefix+'/pasted-text.txt'
            _rc_require(files[path]['role'] == 'contract-pasted-text'
                and _rc_sha256(package.read(path)).hexdigest() == data['source_sha256'], 'pasted contract differs')
            allowed.add(path)
        if data.get('previous_id'):contract(data['previous_id'])
    def purchase(identifier,current):
        mode=(identifier,current)
        if mode in purchase_modes:return
        purchase_modes.add(mode)
        if identifier not in purchase_rows:
            purchase_rows[identifier]=owner('admin/purchase/'+identifier,'purchase',identifier)
        row=purchase_rows[identifier]
        if row is None:return
        for link in row['data']['procurement']['references']:
            refs(link['source'],current=current and link['status'] == 'active')
    def cash(identifier):
        row = owner('finance/cash_entry/'+identifier,'cash_entry',identifier)
        if row is None:return
        cash_ids.add(identifier)
        for parent in set(_rc_values(row['data'],'parent_id'))-{None}:
            cash(parent)
    def subject(binding,current):
        kind,identifier = binding['kind'],binding['id']
        _rc_require(kind in {'reimbursement','obligation'}, 'unsupported finance subject')
        prefix = 'finance/'+kind+'/'+identifier
        row = owner(prefix,kind,identifier)
        if row is None:return
        check = read(prefix+'/check.json',kind+'-check')
        _rc_require(check[kind] == row, 'finance check refers to another version')
        if current:
            _rc_require(row['version'] == manifest['business']['version'], 'finance subject version differs from manifest')
            _rc_require(check['closed_current'] is True and not check['problems']
                and check['fingerprint'] == manifest['business']['fingerprint'] if payload is None
                else check['closed_current'] is True and not check['problems'], 'finance subject is not currently closed')
            if kind == 'reimbursement':
                data = row['data']
                active = [a for a in check['settlements'] if a['data']['status'] == 'active']
                fingerprint = _rc_digest([data['facts'],data['sources'],data.get('approval'),data.get('originals'),
                    [(a['id'],a['version']) for a in active],[]])
                _rc_require(data['status'] == 'closed' and data.get('approval') and data.get('closing')
                    and check['sources'] == data['sources'] and check['fingerprint'] == fingerprint
                    and data['closing']['fingerprint'] == fingerprint, 'native reapproval or closing basis differs')
                approved = sum((_rc_Decimal(a['amount']) for a in data['approval']['amounts']),_rc_Decimal(0))
                paid = sum((_rc_Decimal(a['data']['amount']) for a in active if a['data']['direction'] == 'payment'),_rc_Decimal(0))
                refunded = sum((_rc_Decimal(a['data']['amount']) for a in active if a['data']['direction'] == 'refund_in'),_rc_Decimal(0))
                _rc_require(all(value.is_finite() and value >= 0 for value in (approved,paid,refunded))
                    and paid-refunded == approved and check['remaining'] == '0.00'
                    and _rc_Decimal(check['net']) == approved and _rc_Decimal(check['approved']) == approved,
                    'closed reimbursement amount differs from retained settlement')
        refs(row['data']); refs(row['data'].get('sources',row['data'].get('basis',{})),current=current)
        for allocation in check['settlements']:
            ref = allocation['id'];kind_allocation = allocation['kind']
            retained = owner('finance/settlements/'+ref,kind_allocation,ref)
            _rc_require(retained == allocation and allocation['data'].get('claim_id',allocation['data'].get('obligation_id')) == identifier, 'settlement belongs to another subject')
            cash(allocation['data']['entry_id'])
            linked = allocation['data'].get('purchase_allocation_id')
            if linked:owner('finance/purchase-allocations/'+linked,'cash_allocation',linked)
    if payload is None:
        subject(manifest['business'],True)
    else:
        subject(payload['case']['data']['binding'],True)
        for event in payload['case']['data']['history']:
            if event['action'] == 'binding.updated' and event.get('previous'):
                subject(event['previous'],False)
    def linked_cash(value):
        if isinstance(value,dict):
            result = {value['entry_id']} if value.get('entry_id') else set()
            for child in value.values():result |= linked_cash(child)
            if value.get('draft_entry_id'):result.add(value['draft_entry_id'])
            result.update(value.get('draft_entry_ids',[]));return result
        if isinstance(value,list):
            result=set()
            for child in value:result |= linked_cash(child)
            return result
        return set()
    for path in files:
        if path.startswith('finance/bank_row/') and path.endswith('/record.json') and '/originals/' not in path:
            ref = _rc_Path(path).parent.name
            row = owner('finance/bank_row/'+ref,'bank_row',ref)
            _rc_require(row is not None and linked_cash(row['data']) & cash_ids, 'bank row is unrelated to payments')
            batch = row['data']['import_id'];owner('finance/bank_import/'+batch,'bank_import',batch)
    for source,current in receipt_refs:
        graph = verify_receipt_corrections(package,manifest,source['id'],allowed)
        if current:
            record = _rc_record(package,manifest,source['id'],allowed)
            row = record['receipt'];review = max(record['reviews'],key=lambda r:r['revision'])
            fields = _rc_load(review['fields_json'].encode('utf-8')); _rc_fields(fields)
            facts = {'kind':'receipt','id':source['id'],'version':row['row_version'],
                'label':fields['invoice_number'],'party':fields['issuer_name'],'currency':'CNY',
                'total':format(_rc_Decimal(fields['total_fen'])/100,'.2f')}
            basis = [row['sha256'],row['byte_size'],row['evidence_path'],review['id'],review['revision'],fields]
            if graph is not None:basis.append(graph)
            _rc_require(row['state'] == review['decision'] == 'CONFIRMED'
                and source['fingerprint'] == _rc_digest([facts,basis])
                and all(source.get(k) == v for k,v in facts.items()), 'current receipt source differs from new confirmed basis')
    allowed.update(verify_reimbursement_expense_scope(package,manifest,payload))
    _rc_require(allowed == set(files), 'unexpected file outside selected finance evidence')
    return allowed
