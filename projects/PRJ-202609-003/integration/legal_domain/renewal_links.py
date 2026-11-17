"""A renewal links a prior obligation to a separately signed successor contract."""
import base64
from copy import deepcopy
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field

from core.archive_bundle import safe_id, suffix
from core.contracts import Input, Completion
from core.store import Conflict, Missing, encoded


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def normalize(value):
    return ''.join(value.split()).casefold()


class Selection(Input):
    successor_id: UUID


class Link(Completion, Selection):
    source_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')
    evidence: list[str] = Field(min_length=1, max_length=20)


class Unlink(Completion):
    evidence: list[str] = Field(min_length=1, max_length=20)


class RenewalLinks:
    def __init__(self, legal, auth):
        self.legal, self.milestones, self.execution = legal, legal.milestones, legal.execution
        self.store = legal.store
        self.router = APIRouter(prefix='/api/legal/records', dependencies=[Depends(auth.read)])

        @self.router.get('/{object_id}/renewal-parents')
        def parents(object_id: str):
            with self.store.connect() as db:
                self.milestones.contract(object_id, db)
                result = []
                for raw in db.execute("SELECT * FROM records WHERE kind='contract'"):
                    old = self.store.row(raw)
                    for item in old['data'].get('obligations', []):
                        if (item.get('renewal_binding') or {}).get('successor_id') != object_id:
                            continue
                        check = self.status(old, item, db)
                        result.append({'id': old['id'], 'title': old['data']['fields']['title'],
                            'status': old['data']['status'], 'item_title': item['terms']['title'],
                            'item_status': item['status'], 'current': check['current'],
                            'problems': check['problems']})
                return {'items': result}

        @self.router.get('/{object_id}/obligations/{item_id}/renewal-options')
        def options(object_id: str, item_id: str):
            with self.store.connect() as db:
                row = self.milestones.contract(object_id, db)
                item = self.milestones.find(self.milestones.plan(row), item_id)
                self.renewal_item(item)
                candidates = []
                for raw in db.execute("SELECT * FROM records WHERE kind='contract' ORDER BY rowid DESC"):
                    other = self.store.row(raw)
                    if other['id'] == object_id or other['data'].get('fields') is None:
                        continue
                    if normalize(other['data']['fields']['party']) != normalize(row['data']['fields']['party']):
                        continue
                    check = self.inspect(row, item, other['id'], db)
                    candidates.append({'id': other['id'], 'title': other['data']['fields']['title'],
                        'signed_on': check.get('signed_on'), 'problems': check['problems'],
                        'fingerprint': check['fingerprint']})
                return {'items': candidates[:200], 'notice': '最多显示200份合同，请先核对合同清单。' if len(candidates) > 200 else ''}

        @self.router.post('/{object_id}/obligations/{item_id}/renewal-preview', dependencies=[Depends(auth.write)])
        def preview(object_id: str, item_id: str, body: Selection):
            with self.store.connect() as db:
                row = self.milestones.contract(object_id, db)
                item = self.milestones.find(self.milestones.plan(row), item_id)
                return self.inspect(row, item, str(body.successor_id), db)

        @self.router.post('/{object_id}/obligations/{item_id}/renewal-link')
        def link(object_id: str, item_id: str, body: Link, actor=Depends(auth.write)):
            def change(row, db):
                data = self.milestones.plan(row)
                item = self.milestones.find(data, item_id)
                self.renewal_item(item)
                if item['status'] != 'pending' or item.get('renewal_binding'):
                    raise Conflict('请先重开本项并解除旧续约关联，再重新核对。')
                check = self.inspect(row, item, str(body.successor_id), db)
                if check['problems']:
                    raise Conflict(check['problems'][0])
                if check['fingerprint'] != body.source_fingerprint:
                    raise Conflict('新合同或签署依据已变化，请重新核对后关联。')
                proof = self.milestones.evidence.check(object_id, body.evidence, db)
                binding = self.milestones.history('renewal_link', actor['username'],
                    successor_id=str(body.successor_id), source=check, evidence=proof, note=body.note)
                item['renewal_binding'] = binding
                item['history'].append(deepcopy(binding))
                return data
            return self.milestones.write(object_id, body, 'obligation.renewal_link:' + item_id, actor, change)

        @self.router.post('/{object_id}/obligations/{item_id}/renewal-unlink')
        def unlink(object_id: str, item_id: str, body: Unlink, actor=Depends(auth.write)):
            def change(row, db):
                data = self.milestones.plan(row)
                item = self.milestones.find(data, item_id)
                self.renewal_item(item)
                if item['status'] != 'pending' or not item.get('renewal_binding'):
                    raise Conflict('请先重开续约事项，再解除关联。')
                proof = self.milestones.evidence.check(object_id, body.evidence, db)
                item['history'].append(self.milestones.history('renewal_unlink', actor['username'],
                    previous_binding=item.pop('renewal_binding'), evidence=proof, note=body.note))
                return data
            return self.milestones.write(object_id, body, 'obligation.renewal_unlink:' + item_id, actor, change)

    @staticmethod
    def renewal_item(item):
        if item['terms']['kind'] != 'renewal':
            raise Conflict('只有续约事项可以关联新合同。')

    def claimed(self, row, item, successor_id, db):
        for raw in db.execute("SELECT * FROM records WHERE kind='contract'"):
            other = self.store.row(raw)
            if other['data']['status'] == 'superseded':
                continue
            for obligation in other['data'].get('obligations', []):
                if other['id'] == row['id'] and obligation['id'] == item['id']:
                    continue
                if (obligation.get('renewal_binding') or {}).get('successor_id') == successor_id:
                    return True
        return False

    def inspect(self, row, item, successor_id, db):
        self.renewal_item(item)
        issues = []
        target = None
        if successor_id == row['id']:
            issues.append('不能把本合同当作自己的续约合同。')
        else:
            try:
                target = self.milestones.contract(successor_id, db)
            except Missing:
                issues.append('续约合同不存在，请核对所选合同。')
        if target:
            data = target['data']
            fields = data.get('fields') if isinstance(data.get('fields'), dict) else {}
            if data['status'] not in {'active', 'completed', 'archived'}:
                issues.append('续约合同尚未确认或已被新版本替代。')
            if data.get('previous_id'):
                issues.append('版本修订不能作为独立续约合同，请选择新合同。')
            if not fields.get('party') or normalize(fields['party']) != normalize(row['data']['fields']['party']):
                issues.append('新旧合同的对方主体不一致，请人工核对后另行处理。')
            if self.claimed(row, item, successor_id, db):
                issues.append('这份新合同已关联其他续约事项，不能重复计作续约结果。')
            signed = self.execution.status(target, db)
            if not signed['current']:
                issues.append('新合同的签署结果或原件尚未核对有效。')
            value = {'successor_id': target['id'], 'title': fields.get('title'),
                'party': fields.get('party'), 'signed_on': (signed['record'] or {}).get('signed_on'),
                'source_sha256': data['source_sha256'], 'signing_fingerprint': signed['fingerprint']}
        else:
            value = {'successor_id': successor_id, 'title': None, 'party': None,
                'signed_on': None, 'source_sha256': None, 'signing_fingerprint': None}
        result = {**value, 'problems': issues}
        result['fingerprint'] = digest(result)
        return result

    def status(self, row, item, db):
        self.renewal_item(item)
        binding = item.get('renewal_binding')
        if not binding:
            return {'current': False, 'fingerprint': None,
                'problems': ['尚未关联已签署的新合同，请核对续约结果。']}
        try:
            self.milestones.evidence.check(row['id'], binding['evidence'], db)
            check = self.inspect(row, item, binding['successor_id'], db)
            issues = check['problems'][:]
            if check['fingerprint'] != binding['source']['fingerprint']:
                issues.append('新合同签署依据已变化，请重新核对续约关联。')
            return {**check, 'current': not issues, 'problems': issues}
        except (Conflict, Missing, ValueError, KeyError, TypeError):
            return {'current': False, 'fingerprint': None,
                'problems': ['续约关联依据缺失或损坏，请核对后重新关联。']}

    def completion(self, row, item, db, occurred_on):
        check = self.status(row, item, db)
        if not check['current']:
            raise Conflict(check['problems'][0])
        if occurred_on.isoformat() < check['signed_on']:
            raise Conflict('续约事项的完成日期不能早于新合同签署日期。')
        return check

    def problems(self, row, item, db):
        if item['terms']['kind'] != 'renewal' or item['status'] == 'waived':
            return []
        check = self.status(row, item, db)
        issues = check['problems'][:]
        if item['status'] == 'completed':
            previous = (item.get('result') or {}).get('renewal_check')
            if not previous or previous['fingerprint'] != check['fingerprint'] or not check['current']:
                issues.append('续约结果已变化，请重开本项后重新核对。')
        return [item['terms']['title'] + '：' + problem for problem in dict.fromkeys(issues)]

    def archive_snapshot(self, row_id, item_id):
        with self.store.connect() as db:
            row = self.milestones.contract(row_id, db)
            item = self.milestones.find(self.milestones.plan(row), item_id)
            check = self.status(row, item, db)
            if not check['current']:
                raise Conflict(check['problems'][0])
            return check

    def collect(self, bundle, row):
        with self.store.connect() as db:
            for item in row['data'].get('obligations', []):
                if item['terms']['kind'] != 'renewal' or not item.get('renewal_binding') or item['status'] == 'waived':
                    continue
                check = self.status(row, item, db)
                if not check['current']:
                    raise Conflict(check['problems'][0])
                target = self.milestones.contract(check['successor_id'], db)
                data = target['data']
                proof = data['execution']
                prefix = 'renewals/' + safe_id(target['id']) + '/'
                bundle.json(prefix + 'signing.json', {'contract_id': target['id'], 'fields': data['fields'],
                    'review': data['review'], 'source_sha256': data['source_sha256'],
                    'execution': proof, 'renewed_from': row['id'], 'item_id': item['id']}, 'renewal-signing')
                bundle.add(prefix + 'source.txt', data['source'].encode('utf-8'), 'renewal-source')
                if data.get('source_document'):
                    doc = data['source_document']
                    bundle.add(prefix + 'original' + suffix(doc['filename']),
                        base64.b64decode(doc['content_base64'], validate=True), 'renewal-contract-original')
                for ref in proof['evidence']:
                    meta, raw = self.milestones.evidence.read(target['id'], ref, db)
                    bundle.add(prefix + 'originals/' + safe_id(ref) + suffix(meta['filename']), raw,
                        'renewal-signing-original', filename=meta['filename'])
                bundle.sources.append({'domain': 'legal', 'kind': 'renewal-contract', 'id': target['id'],
                    'version': target['version'], 'relationship': 'signed-successor'})
                bundle.guard(lambda r=row['id'], i=item['id']: self.archive_snapshot(r, i), check)
