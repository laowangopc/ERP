"""Bounded recorded decision graphs for B06; trusted stdlib offline checks.

Historical-only graphs retain facts, including unfinished ones, without claiming
current closure. This is integrity/provenance matching, never a legal signature.
Runtime imports are local to runtime functions; the verifier needs only stdlib.
"""
from copy import deepcopy
from hashlib import sha256
import json
import sqlite3
from uuid import UUID

LWR_SCHEMA = 'function-legal-workflow-resolution-ledger/1'
LWR_INDEX = 'legal-resolutions/index.json'
LWR_MAX_RECORDS = 2000
LWR_MAX_JSON = 16 * 1024 * 1024
LWR_MAX_ORIGINALS = 15 * 1024 * 1024


def lwr_id(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Invalid legal ledger identity.')
    return value


def lwr_refs(row):
    data = row['data']; owner = data['contract_id']
    result = {(owner, lwr_id(ref)) for ref in [*data.get('evidence', []), *(data.get('external_review') or {}).get('evidence', [])]}
    # A superseding event uses the replacement contract's evidence, not the
    # obsolete owner's evidence. Older close/review evidence must also survive.
    for event in data['history']:
        target = event.get('target_contract_id', owner) if event.get('action') == 'superseded' else owner
        result.update((lwr_id(target), lwr_id(ref)) for ref in event.get('evidence', []))
    return result


def lwr_validate(ledger, current=False):
    rows, contracts, originals = ledger['records'], ledger['contracts'], ledger['originals']
    anchor = lwr_id(ledger['contract_id'])
    if (ledger.get('schema') != LWR_SCHEMA or ledger.get('scope') not in {'current-required', 'historical-only'}
            or ledger.get('professional_approval_verified') is not False
            or ledger.get('source_authenticity_verified') is not False
            or not isinstance(rows, list) or len(rows) > LWR_MAX_RECORDS
            or not isinstance(contracts, list) or not 1 <= len(contracts) <= 100
            or not isinstance(originals, list) or len(originals) > 4000):
        raise ValueError('Unsupported or unbounded B06 decision scope.')
    owners = {lwr_id(row['id']): row for row in contracts}
    by_id = {lwr_id(row['id']): row for row in rows}
    if len(owners) != len(contracts) or len(by_id) != len(rows) or anchor not in owners:
        raise ValueError('Duplicate or missing B06 ledger owner.')
    for owner in contracts:
        data = owner['data']
        if (owner['kind'] != 'contract' or type(owner['version']) is not int or owner['version'] < 1
                or not isinstance(data['source'], str)
                or sha256(data['source'].encode('utf-8')).hexdigest() != data['source_sha256']):
            raise ValueError('Invalid B06 contract source snapshot.')
        previous, replacement = data.get('previous_id'), data.get('replaced_by')
        if previous and (previous not in owners or owners[previous]['data'].get('replaced_by') != owner['id']
                         or owners[previous]['data'].get('status') != 'superseded'):
            raise ValueError('Broken B06 previous contract relation.')
        if replacement and (replacement not in owners or data.get('status') != 'superseded'
                            or owners[replacement]['data'].get('previous_id') != owner['id']):
            raise ValueError('Broken B06 successor contract relation.')
        seen, item = set(), owner
        while item['data'].get('previous_id'):
            if item['id'] in seen:
                raise ValueError('Cyclic B06 contract relation.')
            seen.add(item['id']); item = owners[item['data']['previous_id']]
    tips=[owner for owner in contracts if not owner['data'].get('replaced_by')]
    if len(tips)!=1:
        raise ValueError('B06 owner graph must have one genuine contract lineage.')
    connected=set();item=tips[0]
    while item:
        connected.add(item['id']);previous=item['data'].get('previous_id')
        item=owners[previous] if previous else None
    if connected!=set(owners) or current and tips[0]['id']!=anchor:
        raise ValueError('B06 ledger contains an unrelated or noncurrent contract.')
    referenced = set()
    for row in rows:
        data = row['data']; review = data.get('external_review') or {}
        if (row['kind'] != 'legal-resolution' or type(row['version']) is not int or row['version'] < 1
                or data.get('schema') != 'legal-resolution/1' or data.get('contract_id') not in owners
                or type(data.get('contract_version')) is not int or data['contract_version'] < 1
                or data.get('status') not in {'open', 'closed', 'superseded'}
                or not isinstance(data.get('history'), list) or not data['history']
                or len(data['history']) > 2000 or type(review.get('required')) is not bool):
            raise ValueError('Invalid or unbounded B06 decision facts.')
        refs = lwr_refs(row)
        if any(owner not in owners or ref not in owners[owner]['data'].get('originals', []) for owner, ref in refs):
            raise ValueError('B06 decision has foreign or missing original references.')
        referenced.update(refs)
        prior = data.get('supersedes')
        if prior:
            previous = by_id.get(prior.get('resolution_id'))
            if not previous or (previous['data'].get('replaced_by') or {}).get('resolution_id') != row['id']:
                raise ValueError('B06 successor is missing its retained predecessor.')
        current_row, seen = row, set()
        while current_row['data'].get('status') == 'superseded':
            if current_row['id'] in seen:
                raise ValueError('Cyclic B06 decision replacement.')
            seen.add(current_row['id'])
            old = current_row['data']; link = old.get('replaced_by') or {}
            successor = by_id.get(link.get('resolution_id'))
            previous = (successor['data'].get('supersedes') or {}) if successor else {}
            new_review = (successor['data'].get('external_review') or {}) if successor else {}
            if (not successor or link.get('contract_id') != successor['data']['contract_id']
                    or link.get('contract_version') != successor['data']['contract_version']
                    or previous.get('resolution_id') != current_row['id']
                    or previous.get('contract_id') != old['contract_id']
                    or previous.get('resolution_version') != current_row['version'] - 1
                    or previous.get('contract_version') != old['contract_version']
                    or previous.get('contract_source_sha256') != old.get('contract_source_sha256')
                    or old['history'][-1].get('action') != 'superseded'
                    or old['history'][-1].get('replacement_id') != successor['id']
                    or type(new_review.get('required')) is not bool
                    or old['external_review']['required'] and not new_review['required']):
                raise ValueError('B06 decision relation or inherited professional requirement is broken.')
            current_row = successor
        terminal = current_row['data']; final_review = terminal.get('external_review') or {}
        if terminal['status'] == 'closed':
            fact = terminal.get('closed')
            if (not isinstance(fact, dict) or not all(fact.get(key) for key in ('by', 'at', 'note'))
                    or not terminal.get('evidence') or terminal['history'][-1].get('action') != 'closed'
                    or final_review['required'] and (final_review.get('status') != 'completed'
                       or not final_review.get('evidence')
                       or not all(final_review.get(key) for key in ('reviewer', 'reference', 'outcome', 'reviewed_on')))):
                raise ValueError('B06 closing fact or required professional review is unfinished.')
        if current:
            owner = owners[anchor]
            expected = owner['version'] - (1 if owner['data'].get('status') == 'archived' else 0)
            if (terminal['status'] != 'closed' or terminal['contract_id'] != anchor
                    or terminal['contract_version'] != expected
                    or terminal.get('contract_source_sha256') != owner['data']['source_sha256']):
                raise ValueError('B06 current decision is unfinished or requires owner recheck.')
    supplied, total = set(), 0
    prefix = 'contracts/' + anchor + '/resolutions/'
    for original in originals:
        pair = (lwr_id(original['contract_id']), lwr_id(original['id']))
        if (pair in supplied or pair not in referenced
                or original['path'] != prefix + 'originals/' + pair[0] + '/' + pair[1] + '.bin'
                or type(original['bytes']) is not int or not 0 < original['bytes'] <= LWR_MAX_ORIGINALS
                or not isinstance(original['sha256'], str) or len(original['sha256']) != 64):
            raise ValueError('Unexpected or invalid B06 decision original.')
        total += original['bytes']; supplied.add(pair)
    if supplied != referenced or total > LWR_MAX_ORIGINALS:
        raise ValueError('Incomplete or oversized B06 decision originals.')
    return ledger


def resolution_snapshot(legal, contract, db):
    """One native DB snapshot, including genuine forward/backward owner lineage."""
    from core.archive_bundle import without_bytes
    from core.legal_resolution_recheck import contract_lineage
    from core.store import Conflict, Missing
    try:
        tip, seen = contract, set()
        while tip['data'].get('replaced_by'):
            if tip['id'] in seen or len(seen) >= 100:
                raise ValueError('Contract replacement cycle or bound exceeded.')
            seen.add(tip['id'])
            newer = legal.store.get(tip['data']['replaced_by'], db)
            if tip['data'].get('status') != 'superseded' or newer['data'].get('previous_id') != tip['id']:
                raise ValueError('Contract successor is not reciprocal.')
            tip = newer
        contracts = contract_lineage(legal.store, tip, db)
        owners = {row['id']: row for row in contracts}
        placeholders = ','.join('?' for _ in owners)
        query = "SELECT id,kind,version,CASE WHEN length(CAST(data AS BLOB))<=524288 THEN data ELSE NULL END AS data FROM records WHERE kind=? AND json_extract(data,'$.contract_id') IN (" + placeholders + ") ORDER BY rowid LIMIT 2001"
        rows, total = [], 0
        for raw in db.execute(query, ('legal-resolution', *owners)):
            if raw['data'] is None or len(rows) >= LWR_MAX_RECORDS:
                raise ValueError('Decision record or count bound exceeded.')
            total += len(raw['data'].encode('utf-8'))
            if total > LWR_MAX_JSON:
                raise ValueError('Decision JSON scope exceeds limit.')
            rows.append(legal.store.row(raw))
        originals, seen, total = [], set(), 0
        for row in rows:
            for owner, ref in sorted(lwr_refs(row)):
                if (owner, ref) in seen:
                    continue
                seen.add((owner, ref))
                if len(seen) > 4000 or owner not in owners or ref not in owners[owner]['data'].get('originals', []):
                    raise ValueError('Missing/foreign or excessive decision originals.')
                # Check cumulative declared bytes before materializing another
                # native original, then independently verify the real bytes.
                sizes = db.execute("SELECT json_extract(data,'$.size') AS size FROM records WHERE id=? AND kind='contract_original' AND json_extract(data,'$.owner_id')=?", (ref, owner)).fetchone()
                if sizes is None or type(sizes['size']) is not int or not 0 < sizes['size'] <= LWR_MAX_ORIGINALS - total:
                    raise ValueError('Decision original size budget exceeded.')
                meta, raw = legal.milestones.evidence.read(owner, ref, db)
                total += len(raw)
                if total > LWR_MAX_ORIGINALS:
                    raise ValueError('Decision original bytes budget exceeded.')
                path = 'contracts/' + contract['id'] + '/resolutions/originals/' + owner + '/' + ref + '.bin'
                originals.append(dict(contract_id=owner, id=ref, path=path, filename=meta['filename'], bytes=len(raw), sha256=sha256(raw).hexdigest()))
        ledger = dict(schema=LWR_SCHEMA, contract_id=contract['id'], scope='historical-only',
            records=[without_bytes(row) for row in rows], contracts=[without_bytes(row) for row in contracts], originals=originals,
            professional_approval_verified=False, source_authenticity_verified=False)
        # Structural validation is unconditional. Only current closure is
        # optional, so an old open record is retainable, not auto-approved.
        lwr_validate(ledger)
        problems = []
        try:
            lwr_validate(ledger, current=True)
        except ValueError as error:
            problems.append(str(error))
        return ledger, problems
    except (Missing, Conflict, ValueError, TypeError, KeyError, AttributeError, sqlite3.DatabaseError) as error:
        raise Conflict('法务决定链或原件暂不可核对，请保留记录并人工检查：' + str(error)) from None


def collect_workflow_resolutions(legal, contract, db, bundle, current=False):
    ledger, problems = resolution_snapshot(legal, contract, db)
    if current and problems:
        from core.store import Conflict
        raise Conflict('法务决定尚未按当前合同重核或完成专业复核，不能作为流程结案依据。')
    ledger['scope'] = 'current-required' if current else 'historical-only'
    lwr_validate(ledger, current=current)
    prefix = 'contracts/' + contract['id'] + '/resolutions/'
    for original in ledger['originals']:
        meta, raw = legal.milestones.evidence.read(original['contract_id'], original['id'], db)
        if len(raw) != original['bytes'] or sha256(raw).hexdigest() != original['sha256']:
            from core.store import Conflict
            raise Conflict('法务决定原件在同次归档读取时发生变化。')
        bundle.add(original['path'], raw, 'legal-workflow-resolution-original', contract_id=original['contract_id'], original_id=original['id'])
    path=prefix+'ledger.json'
    if path in bundle.files:
        existing=json.loads(bundle.files[path].decode('utf-8'))
        comparable=deepcopy(existing);comparable['scope']=ledger['scope']
        if comparable!=ledger or current and existing['scope']!='current-required':
            from core.store import Conflict
            raise Conflict('同一合同的决定图在重复采集时发生变化，请刷新核对。')
        # The current binding was collected first. A later historic occurrence
        # of that exact same graph may retain it, never demote or replace it.
        ledger=existing
    else:
        bundle.json(path, ledger, 'legal-workflow-resolution-ledger', contract_id=contract['id'], scope=ledger['scope'])
    return dict(schema=LWR_SCHEMA, path=prefix + 'ledger.json', scope=ledger['scope'], record_ids=[row['id'] for row in ledger['records']], count=len(ledger['records']))


def verify_legal_workflow_resolutions(package, manifest, payload, names):
    """Trusted outer check; no import/execution of content from the ZIP."""
    row = payload['case']; binding = row['data']['binding']; anchor = binding['id']
    if (manifest['format'] != 'function-legal-workflow-archive/2' or manifest['domain'] != 'legal'
            or manifest['scope'] != 'linked-contract-decisions-and-historical-evidence'
            or manifest.get('professional_approval_verified') is not False
            or manifest.get('source_authenticity_verified') is not False
            or LWR_INDEX not in names or manifest['files'][LWR_INDEX].get('role') != 'legal-workflow-resolution-index'):
        raise ValueError('Missing or invalid B06 decision scope index.')
    index = json.loads(package.read(LWR_INDEX).decode('utf-8'))
    if index.get('schema') != 'function-legal-workflow-resolution-index/1' or index.get('current_contract_id') != anchor:
        raise ValueError('B06 decision scope does not match current binding.')
    expected, pending = {anchor}, [anchor]
    expected.update(event['previous']['id'] for event in row['data']['history']
                    if event.get('action') == 'binding.updated' and isinstance(event.get('previous'), dict)
                    and event['previous'].get('kind') == 'contract')
    pending = list(expected)
    while pending:
        identifier = lwr_id(pending.pop())
        path = 'contracts/' + identifier + '/record.json'
        if path not in names or len(expected) > 500:
            raise ValueError('Missing or excessive B06 historical contracts.')
        contract = json.loads(package.read(path).decode('utf-8'))
        if contract.get('id') != identifier or contract.get('kind') != 'contract':
            raise ValueError('B06 contract record identity mismatch.')
        previous = contract['data'].get('previous_id')
        if previous and previous not in expected:
            expected.add(previous); pending.append(previous)
    actual = {name.split('/')[1] for name in names if name.startswith('contracts/') and name.endswith('/record.json')}
    entries = index.get('ledgers')
    if (not isinstance(entries, list) or len(entries) != len(expected)
            or {entry.get('contract_id') for entry in entries} != expected or actual != expected):
        raise ValueError('B06 decision index omits or adds a historical binding.')
    ledger_paths, original_paths = set(), set()
    current_ledger = None
    for entry in entries:
        identifier = lwr_id(entry['contract_id']); current = identifier == anchor
        path = 'contracts/' + identifier + '/resolutions/ledger.json'
        if entry.get('path') != path or path not in names:
            raise ValueError('B06 ledger member is missing.')
        ledger = json.loads(package.read(path).decode('utf-8'))
        expected_scope = 'current-required' if current else 'historical-only'
        if ledger['contract_id'] != identifier or ledger['scope'] != expected_scope or entry.get('scope') != expected_scope:
            raise ValueError('Historical B06 decisions were promoted to current approval.')
        lwr_validate(ledger, current=current)
        native = json.loads(package.read('contracts/' + identifier + '/record.json').decode('utf-8'))
        if next(owner for owner in ledger['contracts'] if owner['id'] == identifier) != native:
            raise ValueError('B06 ledger and actual contract snapshot differ.')
        if (entry.get('record_ids') != [record['id'] for record in ledger['records']]
                or entry.get('count') != len(ledger['records'])
                or manifest['files'][path].get('role') != 'legal-workflow-resolution-ledger'
                or manifest['files'][path].get('contract_id') != identifier
                or manifest['files'][path].get('scope') != expected_scope):
            raise ValueError('B06 decision identities or member roles differ.')
        ledger_paths.add(path)
        if current:
            current_ledger = ledger
        for original in ledger['originals']:
            member = original['path']; original_paths.add(member)
            meta = manifest['files'].get(member, {})
            if (member not in names or meta.get('role') != 'legal-workflow-resolution-original'
                    or meta.get('contract_id') != original['contract_id'] or meta.get('original_id') != original['id']
                    or meta.get('size') != original['bytes'] or meta.get('sha256') != original['sha256']):
                raise ValueError('B06 decision original is missing or does not match.')
    actual_paths = {name for name in names if name.startswith('contracts/') and '/resolutions/' in name}
    if actual_paths != ledger_paths | original_paths:
        raise ValueError('Unexpected or incomplete B06 decision sidecar tree.')
    check = payload['business_snapshot']['snapshot']
    expected_graph = deepcopy(current_ledger); expected_graph['scope'] = 'historical-only'
    if check.get('resolution_graph') != expected_graph or check.get('resolution_problems'):
        raise ValueError('B06 current source confirmation differs from archived decision facts.')
    return len(entries)
