"""Explicit owner recheck and retained decision lineage; no legal conclusions."""
from copy import deepcopy
from hashlib import sha256
from uuid import UUID

from fastapi import Depends, Request
from pydantic import Field

from core.archive_bundle import without_bytes
from core.legal_resolution import KIND, SCHEMA, ResolutionCreate, _now
from core.store import Conflict


class ResolutionRecheck(ResolutionCreate):
    target_contract_id: UUID
    contract_version: int = Field(ge=1)


def contract_lineage(store, contract, db):
    rows, seen = [], set()
    current = contract
    while current:
        if current['kind'] != 'contract' or current['id'] in seen or len(rows) >= 100:
            raise Conflict('合同版本链缺失、循环或超过核对上限，请人工检查原记录。')
        seen.add(current['id'])
        rows.append(current)
        previous = current['data'].get('previous_id')
        if not previous:
            break
        prior = store.get(previous, db)
        if prior['data'].get('replaced_by') != current['id'] or prior['data'].get('status') != 'superseded':
            raise Conflict('合同版本替代关系不一致，请核对原记录。')
        current = prior
    return rows


def current_target(service, owner, db):
    current, seen = owner, set()
    for _ in range(100):
        if current['id'] in seen:
            raise Conflict('合同版本链循环，请人工检查。')
        seen.add(current['id'])
        if current['data'].get('status') != 'superseded':
            service._writable_contract(current)
            return current
        target_id = current['data'].get('replaced_by')
        if not target_id:
            raise Conflict('被替代合同缺少新版本引用。')
        newer = service._contract(target_id, db)
        if newer['data'].get('previous_id') != current['id']:
            raise Conflict('新旧合同版本关系不一致。')
        current = newer
    raise Conflict('合同版本超过核对上限，请人工检查。')


def recheck_context(service, owner, db):
    try:
        target = current_target(service, owner, db)
        return dict(id=target['id'], version=target['version'],
                    title=(target['data'].get('fields') or {}).get('title'),
                    status=target['data']['status'], originals=service.evidence.metadata(target, db))
    except (Conflict, ValueError):
        return None


def install_recheck(service, auth, router):
    @router.post('/{contract_id}/resolutions/{resolution_id}/recheck')
    def recheck(contract_id: str, resolution_id: str, body: ResolutionRecheck,
                request: Request, actor=Depends(auth.write)):
        def operation(db):
            owner = service._contract(contract_id, db)
            previous = service._resolution(resolution_id, contract_id, db)
            if previous['version'] != body.version:
                raise Conflict('旧决定已变化，请刷新后重新核对。')
            if previous['data'].get('status') not in {'open', 'closed'}:
                raise Conflict('旧决定已经被替代，请查看新的决定。')
            if not service._stale(previous['data'], owner):
                raise Conflict('该决定仍对应当前合同；请按原办理流程处理。')
            target = current_target(service, owner, db)
            if str(body.target_contract_id) != target['id'] or body.contract_version != target['version']:
                raise Conflict('目标合同版本已变化或不属于原合同，请刷新重核。')
            if body.kind != previous['data']['kind']:
                raise Conflict('替代重核须保留原决定类型，新的事项请单独登记。')
            if body.occurred_on > service.today():
                raise ValueError('发生日期不能晚于今天。')
            if body.follow_up_due and body.follow_up_due < body.occurred_on:
                raise ValueError('跟进日期不能早于发生日期。')
            original_review = previous['data'].get('external_review') or {}
            required = bool(original_review.get('required')) or body.requires_external_review
            responsible = previous['data'].get('responsible') or {}
            party = body.responsible_party or responsible.get('party')
            due = body.responsible_due.isoformat() if body.responsible_due else responsible.get('due')
            if due and due < body.occurred_on.isoformat():
                raise ValueError('责任期限不能早于发生日期。')
            if required and not due:
                raise ValueError('需外部专业复核的决定必须保留责任期限。')
            refs = service._evidence_refs(target['id'], body.evidence, db)
            if not refs:
                raise Conflict('替代重核至少选择一件目标合同的已核对原件。')
            at = _now()
            data = dict(schema=SCHEMA, contract_id=target['id'], contract_version=target['version'],
                contract_source_sha256=target['data'].get('source_sha256'), kind=body.kind,
                decision=body.decision, reason=body.reason, impact=body.impact,
                occurred_on=body.occurred_on.isoformat(),
                follow_up_due=body.follow_up_due.isoformat() if body.follow_up_due else None,
                responsible=dict(party=party, due=due),
                external_review=dict(required=required, status='pending' if required else 'not_required',
                    reviewer=None, reference=None, outcome=None, reviewed_on=None, evidence=[], recorded_by=None, recorded_at=None),
                status='open', evidence=refs, evidence_status='verified',
                created_by=actor['username'], created_at=at, closed=None,
                supersedes=dict(resolution_id=previous['id'], contract_id=contract_id,
                    resolution_version=previous['version'], contract_version=previous['data']['contract_version'],
                    contract_source_sha256=previous['data'].get('contract_source_sha256')),
                history=[dict(action='created_from_recheck', actor=actor['username'], at=at,
                              note=body.reason, evidence=refs, previous_resolution_id=previous['id'])])
            fresh = service._insert(db, data)
            retained = deepcopy(previous['data'])
            retained.update(status='superseded', superseded_on=service.today().isoformat(),
                replaced_by=dict(resolution_id=fresh['id'], contract_id=target['id'],
                                 contract_version=target['version']))
            retained['history'].append(dict(action='superseded', actor=actor['username'], at=at,
                note=body.reason, evidence=refs, target_contract_id=target['id'], replacement_id=fresh['id']))
            service._replace(db, previous, retained, 'resolution.superseded')
            return fresh
        return service.store.command(body.key,
            ['resolution.recheck', contract_id, resolution_id, body.model_dump(mode='json')],
            operation, guard=lambda: auth.write(request))


def resolution_ledger(legal, contract, db):
    contracts = contract_lineage(legal.store, contract, db)
    owners = {row['id']: row for row in contracts}
    rows = []
    placeholders = ','.join('?' for _ in owners)
    query = "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.contract_id') IN (" + placeholders + ") ORDER BY rowid LIMIT 2001"
    for raw in db.execute(query, (KIND, *owners)):
        row = legal.store.row(raw)
        if row['data'].get('contract_id') in owners:
            rows.append(row)
            if len(rows) > 2000:
                raise Conflict('法务决定超过归档核对上限，请保留现场人工处理。')
    by_id = {row['id']: row for row in rows}
    for row in rows:
        data = row['data']
        if data.get('schema') != SCHEMA or data.get('status') not in {'closed', 'superseded'}:
            raise Conflict('存在未结解除、争议或例外决定，请重核并关闭后再归档。')
        current, seen = row, set()
        while current['data'].get('status') == 'superseded':
            if current['id'] in seen:
                raise Conflict('法务决定替代链循环。')
            seen.add(current['id'])
            replacement = current['data'].get('replaced_by') or {}
            successor = by_id.get(replacement.get('resolution_id'))
            if not successor or successor['data'].get('contract_id') != replacement.get('contract_id'):
                raise Conflict('法务决定替代链缺件。')
            prior = successor['data'].get('supersedes') or {}
            old_review = current['data'].get('external_review') or {}
            new_review = successor['data'].get('external_review') or {}
            if (prior.get('resolution_id') != current['id'] or prior.get('contract_id') != current['data']['contract_id']
                    or prior.get('resolution_version') != current['version'] - 1
                    or prior.get('contract_version') != current['data'].get('contract_version')
                    or prior.get('contract_source_sha256') != current['data'].get('contract_source_sha256')):
                raise Conflict('法务决定前后引用不一致。')
            if (type(old_review.get('required')) is not bool or type(new_review.get('required')) is not bool
                    or old_review['required'] and not new_review['required']):
                raise Conflict('法务决定替代链不得取消既有专业复核要求。')
            current = successor
        final = current['data']
        review = final.get('external_review') or {}
        expected_version = contract['version'] - (1 if contract['data'].get('status') == 'archived' else 0)
        if (final.get('contract_id') != contract['id'] or final.get('contract_version') != expected_version
                or final.get('contract_source_sha256') != contract['data'].get('source_sha256')):
            raise Conflict('已关闭决定仍对应旧合同上下文，请明确替代重核后再归档。')
        if (final.get('status') != 'closed' or not final.get('closed') or not final.get('evidence')
                or type(review.get('required')) is not bool
                or review.get('required') and (review.get('status') != 'completed' or not review.get('evidence'))):
            raise Conflict('法务决定或外部复核尚未核验关闭。')
        refs = list(dict.fromkeys([*data.get('evidence', []), *(data.get('external_review') or {}).get('evidence', [])]))
        if refs:
            legal.milestones.evidence.check(data['contract_id'], refs, db)
    return contracts, rows


def collect_resolution_ledger(legal, contract, db, bundle):
    contracts, rows = resolution_ledger(legal, contract, db)
    originals, seen, total = [], set(), 0
    for row in rows:
        data = row['data']
        for ref in [*data.get('evidence', []), *(data.get('external_review') or {}).get('evidence', [])]:
            owner = data['contract_id']
            if (owner, ref) in seen:
                continue
            seen.add((owner, ref))
            meta, raw = legal.milestones.evidence.read(owner, ref, db)
            total += len(raw)
            if total > 15 * 1024 * 1024:
                raise Conflict('法务决定原件超出受控归档上限，请保留原记录人工处理。')
            path = 'resolutions/originals/' + owner + '/' + ref + '.bin'
            bundle.add(path, raw, 'legal-resolution-original', contract_id=owner, original_id=ref)
            originals.append(dict(contract_id=owner, id=ref, path=path, filename=meta['filename'],
                                  bytes=len(raw), sha256=sha256(raw).hexdigest()))
    ledger = dict(schema='function-legal-resolution-ledger/1', contract_id=contract['id'],
        records=[without_bytes(row) for row in rows], contracts=[without_bytes(row) for row in contracts], originals=originals,
        professional_approval_verified=False, source_authenticity_verified=False)
    bundle.json('resolutions/ledger.json', ledger, 'closed-legal-resolution-ledger')
    return dict(schema=ledger['schema'], record_ids=[row['id'] for row in rows], count=len(rows))
