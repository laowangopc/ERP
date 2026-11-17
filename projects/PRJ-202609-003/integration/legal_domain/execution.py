"""Human recorded offline signature evidence; no signature verification service."""
from copy import deepcopy
from datetime import date, datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field

from core.contracts import Command
from core.store import Conflict, Missing, encoded


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


class Sign(Command):
    confirmed: Literal[True]
    signed_on: date
    method: Literal['paper', 'electronic']
    our_signer: str = Field(min_length=2, max_length=120)
    counterparty_signer: str = Field(min_length=2, max_length=120)
    evidence: list[str] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)
    seal_id: UUID | None = None


class Revoke(Command):
    confirmed: Literal[True]
    evidence: list[str] = Field(min_length=1, max_length=20)
    note: str = Field(min_length=2, max_length=1000)


class ContractExecution:
    def __init__(self, legal, auth):
        self.legal, self.store, self.milestones = legal, legal.store, legal.milestones
        self.today = legal.today
        self.seals = None
        self.router = APIRouter(prefix='/api/legal/records', dependencies=[Depends(auth.read)])

        @self.router.get('/{object_id}/execution')
        def status(object_id: str):
            with self.store.connect() as db:
                row = self.milestones.contract(object_id, db)
                return self.status(row, db)

        @self.router.post('/{object_id}/execution/sign')
        def sign(object_id: str, body: Sign, actor=Depends(auth.write)):
            if body.signed_on > self.today():
                raise ValueError('签署日期不能晚于今天，请核对线下原件。')

            def change(row, db):
                data = deepcopy(row['data'])
                if data.get('execution'):
                    raise Conflict('本版已有签署结果；如登记错误，请先撤回并保留旧记录。')
                refs = self.milestones.evidence.check(object_id, body.evidence, db)
                fields = body.model_dump(mode='json', exclude={'key', 'version', 'confirmed', 'evidence'})
                if body.seal_id:
                    if not self.seals:
                        raise Conflict('用印台账暂不可核对，请稍后重试。')
                    seal = self.seals.require_contract(str(body.seal_id), object_id, row)
                    fields['seal_check'] = {'fingerprint': seal['fingerprint'],
                                            'result_event': seal['result_event']}
                entry = {'action': 'sign', 'event_id': str(uuid4()), 'actor': actor['username'],
                         'at': datetime.now(timezone.utc).isoformat(), **fields, 'evidence': refs}
                entry['fingerprint'] = digest(self.snapshot(row, entry, db))
                data['execution'] = deepcopy(entry)
                data.setdefault('execution_history', []).append(deepcopy(entry))
                return data

            return self.milestones.write(object_id, body, 'contract.sign', actor, change)

        @self.router.post('/{object_id}/execution/revoke')
        def revoke(object_id: str, body: Revoke, actor=Depends(auth.write)):
            def change(row, db):
                data = deepcopy(row['data'])
                previous = data.get('execution')
                if not previous:
                    raise Conflict('本版尚无签署结果，无需撤回。')
                refs = self.milestones.evidence.check(object_id, body.evidence, db)
                data['execution'] = None
                data.setdefault('execution_history', []).append({
                    'action': 'revoke', 'actor': actor['username'],
                    'at': datetime.now(timezone.utc).isoformat(), 'note': body.note,
                    'evidence': refs, 'previous': deepcopy(previous)})
                return data

            return self.milestones.write(object_id, body, 'contract.sign_revoke', actor, change)

    def snapshot(self, row, record, db):
        data = row['data']
        self.milestones.source(row)
        refs = self.milestones.evidence.check(row['id'], record['evidence'], db)
        evidence = []
        for ref in refs:
            meta, _ = self.milestones.evidence.read(row['id'], ref, db)
            evidence.append({key: meta[key] for key in ('id', 'owner_id', 'sha256', 'size', 'filename')})
        doc = data.get('source_document')
        seal_check = None
        if record.get('seal_id'):
            if not self.seals:
                raise Conflict('用印台账暂不可核对，请稍后重试。')
            seal = self.seals.require_contract(record['seal_id'], row['id'], row)
            seal_check = {'fingerprint': seal['fingerprint'], 'result_event': seal['result_event']}
            if record.get('seal_check') != seal_check:
                raise Conflict('关联合同的用印结果已变化，请重新核对签署记录。')
        elif record.get('seal_check'):
            raise Conflict('签署记录的用印关联不完整，请核对历史。')
        return {'contract_id': row['id'], 'source_sha256': data['source_sha256'],
                'fields': data['fields'], 'review': data['review'],
                'document_sha256': doc['sha256'] if doc else None,
                'signed_on': record['signed_on'], 'method': record['method'],
                'our_signer': record['our_signer'],
                'counterparty_signer': record['counterparty_signer'],
                'evidence': evidence, 'seal_id': record.get('seal_id'), 'seal_check': seal_check}

    def status(self, row, db):
        record = row['data'].get('execution')
        if not record:
            return {'current': False, 'record': None, 'fingerprint': None,
                    'problems': ['尚未登记线下签署结果和原件。']}
        problems = []
        if not self.marker(record):
            problems.append('签署操作记录不完整，请核对历史并重新登记。')
        try:
            fingerprint = digest(self.snapshot(row, record, db))
            if fingerprint != record['fingerprint']:
                problems.append('签署依据与当前合同原文或核对字段不一致，请检查历史。')
        except (Conflict, Missing, ValueError, KeyError, TypeError):
            fingerprint = None
            problems.append('签署原件或合同资料缺失、损坏，请核对后重新登记。')
        if row['data']['status'] not in {'active', 'completed', 'archived'}:
            problems.append('当前版本尚未确认或已被新版本替代。')
        return {'current': not problems, 'record': record,
                'fingerprint': fingerprint if not problems else None,
                'problems': problems}

    @staticmethod
    def marker(record):
        return record.get('event_id') or record.get('at')

    def require_current(self, row, db):
        value = self.status(row, db)
        if not value['current']:
            raise Conflict(value['problems'][0])
        return value
