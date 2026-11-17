"""Explicit policy/material evidence for native time requests, in one HR DB.

This records the operator's source selection and comparison. It does not select
an applicable policy, verify approval authority, or decide employee eligibility.
"""
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import Depends
from pydantic import Field, model_validator

from core.contracts import Command, Input
from core.record_evidence import unpack_original
from core.store import Conflict, Missing, encoded


class PolicyAcknowledgement(Command):
    policy_fingerprint: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class TimePolicyLink(Input):
    policy_id: UUID
    policy_version: int = Field(ge=1)
    clause: int = Field(ge=1, le=20)
    stage: Literal['decision', 'actual']


class TimePolicyLinks(Command):
    links: list[TimePolicyLink] = Field(max_length=20)
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]

    @model_validator(mode='after')
    def distinct(self):
        identities = [(item.policy_id, item.clause, item.stage) for item in self.links]
        if len(set(identities)) != len(identities):
            raise ValueError('同一办理阶段无需重复关联同一条制度内容。')
        return self


class TimeMaterial(Command):
    policy_id: UUID
    clause: int = Field(ge=1, le=20)
    stage: Literal['decision', 'actual']
    material: str = Field(min_length=2, max_length=80)
    original_id: UUID | None
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class TimePolicyReview(PolicyAcknowledgement):
    policy_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class TimePolicyEvidence:
    def __init__(self, requests, policies):
        self.requests, self.policies = requests, policies
        self.store, self.lock, self.files = requests.store, requests.lock, requests.files
        if self.store.path != policies.store.path:
            raise ValueError('Time request and policy evidence must share the HR store')

    @staticmethod
    def identity(link):
        return (str(link['policy_id']), link['clause'], link['stage'])

    @staticmethod
    def retained_links(data):
        links = data.get('policy_links', [])
        try:
            if not isinstance(links, list) or len(links) > 20:
                raise ValueError()
            identities = []
            for item in links:
                if not isinstance(item, dict):
                    raise ValueError()
                TimePolicyLink.model_validate({key: item[key] for key in
                    ('policy_id', 'policy_version', 'clause', 'stage')})
                citation, refs = item['citation'], item['material_refs']
                if (not isinstance(citation, dict) or not isinstance(refs, dict)
                        or not isinstance(citation['materials'], list)
                        or not all(isinstance(name, str) for name in citation['materials'])
                        or len(set(citation['materials'])) != len(citation['materials'])
                        or set(refs) - set(citation['materials'])
                        or not isinstance(citation['source']['original'], dict)):
                    raise ValueError()
                identities.append(TimePolicyEvidence.identity(item))
            if len(set(identities)) != len(identities):
                raise ValueError()
        except (KeyError, TypeError, ValueError) as error:
            raise Conflict('原制度关联记录不完整，请保留历史并联系维护人员核对。') from error
        return links

    @staticmethod
    def retained_reviews(data):
        reviews = data.get('policy_reviews', {})
        if not isinstance(reviews, dict):
            raise Conflict('原核对记录不完整，请保留历史并联系维护人员核对。')
        return reviews

    def routes(self, router, auth):
        @router.get('/{request_id}/materials')
        def materials(request_id: str):
            with self.lock, self.store.connect() as db:
                row = self.requests.get(request_id, db)
                return {'record': row, 'originals': self.files.metadata(row, db),
                        'policy_check': self.inspect(row, db)}

        @router.post('/{request_id}/policies', dependencies=[Depends(auth.write)])
        def bind(request_id: str, body: TimePolicyLinks, identity=Depends(auth.write)):
            def change(row, db):
                data = self.requests._editable(row, 'requested', 'approved', 'recorded')
                previous = self.retained_links(data)
                self.retained_reviews(data)
                if data['status'] != 'requested' and data.get('policy_links') and not body.links:
                    raise Conflict('已审核的制度关联不能全部清空，请保留依据并重新核对。')
                links = []
                for item in body.links:
                    policy = self.policies.get(str(item.policy_id), db)
                    if policy['version'] != item.policy_version or not self.policies.is_current(policy):
                        raise Conflict('所选制度已变化或不在有效期，请刷新后选择当前版本。')
                    check = self.policies.source_check(policy, db)
                    if not check['ready']:
                        raise Conflict(check['problems'][0])
                    citation = self.policies.citation(policy, item.clause)
                    link = {**item.model_dump(mode='json'), 'citation': citation, 'material_refs': {}}
                    same = next((old for old in previous if self.identity(old) == self.identity(link)
                                 and old.get('citation') == citation), None)
                    if same:
                        link['material_refs'] = deepcopy(same.get('material_refs', {}))
                    links.append(link)
                changed_stages = {stage for stage in ('decision', 'actual')
                    if [link for link in previous if link['stage'] == stage]
                    != [link for link in links if link['stage'] == stage]}
                self.invalidate(data, changed_stages)
                data['policy_links'] = links
                data['history'].append(self.requests._event('policies.updated', identity['username'],
                    self.requests.today(), body.reason, previous=previous, current=deepcopy(links)))
                return data
            return self.requests._change(request_id, body, 'time-request.policies', change)

        @router.post('/{request_id}/materials', dependencies=[Depends(auth.write)])
        def assign(request_id: str, body: TimeMaterial, identity=Depends(auth.write)):
            def change(row, db):
                data = self.requests._editable(row, 'requested', 'approved', 'recorded')
                links = self.retained_links(data)
                self.retained_reviews(data)
                target = next((link for link in links
                    if self.identity(link) == (str(body.policy_id), body.clause, body.stage)), None)
                if target is None or body.material not in target['citation']['materials']:
                    raise Missing('没有找到这项制度材料，请刷新办理记录后重新选择。')
                proof = None
                if body.original_id is not None:
                    if str(body.original_id) not in data.get('originals', []):
                        raise Missing('所选原件不属于本事项，请上传本事项的实际材料。')
                    meta, _ = self.files.read(row['id'], str(body.original_id), db)
                    proof = {'original': self.reference(meta), 'actor': identity['username'],
                             'on': self.requests.today().isoformat(), 'note': body.reason}
                old = target['material_refs'].get(body.material)
                if old != proof:
                    self.invalidate(data, {body.stage})
                target['material_refs'][body.material] = proof
                data['history'].append(self.requests._event('material.compared', identity['username'],
                    self.requests.today(), body.reason, policy_id=str(body.policy_id), clause=body.clause,
                    stage=body.stage, material=body.material, previous=old, current=proof))
                return data
            return self.requests._change(request_id, body, 'time-request.material', change)

        @router.post('/{request_id}/review', dependencies=[Depends(auth.write)])
        def review(request_id: str, body: TimePolicyReview, identity=Depends(auth.write)):
            def change(row, db):
                data = self.requests._editable(row, 'approved', 'recorded')
                self.retained_reviews(data)
                check = self.inspect(row, db)
                if not check:
                    raise Conflict('本事项尚未关联制度，无需登记制度重新核对。')
                stage = 'actual' if data['status'] == 'recorded' else 'decision'
                self.guard(check, body, stage, require_previous=False)
                review = self.confirmation(check, identity['username'], body.note)
                for current_stage in ('decision', 'actual') if stage == 'actual' else ('decision',):
                    data.setdefault('policy_reviews', {})[current_stage] = {
                        **review, 'fingerprint': check['stage_fingerprints'][current_stage]}
                data['history'].append(self.requests._event('policy.reviewed', identity['username'],
                    self.requests.today(), body.note, policy_review=review))
                self.guard(self.inspect({**row, 'data': data}, db), body, stage, require_previous=False)
                return data
            return self.requests._change(request_id, body, 'time-request.policy-reviewed', change)

    @staticmethod
    def reference(meta):
        return {key: meta[key] for key in ('id', 'filename', 'mime', 'size', 'sha256')}

    @staticmethod
    def invalidate(data, stages):
        if not stages:
            return
        reviews = TimePolicyEvidence.retained_reviews(data)
        for stage in stages | ({'actual'} if 'decision' in stages else set()):
            reviews.pop(stage, None)
        data['policy_reviews'] = reviews

    def inspect(self, row, db):
        malformed = False
        try:
            links = self.retained_links(row['data'])
        except Conflict:
            links, malformed = [], True
        if links == [] and not malformed:
            return None
        sources, requirements, problems = [], [], []
        if not isinstance(row['data'].get('policy_reviews', {}), dict):
            problems.append('原核对记录不完整，请保留历史并联系维护人员核对。')
        for link in links if not malformed else []:
            try:
                if link['stage'] not in {'decision', 'actual'} or not isinstance(link['material_refs'], dict):
                    raise ValueError()
                citation = link['citation']
                if set(link['material_refs']) - set(citation['materials']):
                    raise ValueError()
                policy = self.policies.get(link['policy_id'], db)
                check = self.policies.source_check(policy, db)
                current = {'version': policy['version'], 'current': self.policies.is_current(policy),
                           'status': policy['data']['status'], 'source_ready': check['ready']}
                errors = []
                if policy['version'] != link['policy_version'] or not current['current']:
                    errors.append('关联制度已换版、停用或过期，请重新核对本事项的依据。')
                if not check['ready']:
                    errors.extend(check['problems'])
                if not errors and self.policies.citation(policy, link['clause']) != citation:
                    errors.append('制度摘录或原件核对已变化，请重新选择并核对本事项的依据。')
                sources.append({'stage': link['stage'], 'citation': citation,
                                'current': current, 'problems': errors})
                for name in citation['materials']:
                    proof = link['material_refs'].get(name)
                    status, error = 'missing', None
                    if proof is not None:
                        try:
                            ref = proof['original']
                            if ref['id'] not in row['data'].get('originals', []):
                                raise Missing('制度材料原件不属于本事项，请重新上传和核对。')
                            meta, _ = self.files.read(row['id'], ref['id'], db)
                            if self.reference(meta) != ref:
                                raise Conflict('材料原件已变化，请重新上传并逐项核对。')
                            status = 'provided'
                        except (Conflict, Missing, KeyError, TypeError, ValueError) as failure:
                            status = 'unreadable'
                            error = str(failure) if isinstance(failure, (Conflict, Missing)) else '材料核对记录不完整，请重新核对。'
                    requirements.append({'policy_id': link['policy_id'], 'clause': link['clause'],
                        'stage': link['stage'], 'material': name, 'status': status, 'error': error,
                        'proof': proof, 'citation': citation})
            except (Conflict, Missing, KeyError, TypeError, ValueError):
                malformed = True
        if malformed:
            problems.append('关联制度资料暂不可用，请保留历史并重新核对制度关联。')
        stages = {}
        for stage in ('decision', 'actual'):
            stages[stage] = sha256(encoded([problems,
                [item for item in sources if item['stage'] == stage],
                [item for item in requirements if item['stage'] == stage]]).encode()).hexdigest()
        check = {'sources': sources, 'requirements': requirements, 'problems': problems,
                 'stage_fingerprints': stages, 'fingerprint': sha256(encoded(stages).encode()).hexdigest(),
                 'stale_stages': [], 'mutated': False, 'requires_human_confirmation': True}
        reviews = row['data'].get('policy_reviews', {})
        expected = ('decision', 'actual') if row['data']['status'] == 'recorded' else (
            ('decision',) if row['data']['status'] == 'approved' else ())
        for stage in expected:
            old = reviews.get(stage) if isinstance(reviews, dict) else None
            if not isinstance(old, dict) or old.get('fingerprint') != stages[stage]:
                check['stale_stages'].append(stage)
        check['needs_recheck'] = bool(check['stale_stages'])
        check['can_decide'] = not self.blockers(check, 'decision')
        check['can_record_actual'] = not self.blockers(check, 'actual') and not check['stale_stages']
        return check

    @staticmethod
    def blockers(check, stage):
        if not check:
            return []
        selected = {'decision', 'actual'} if stage == 'actual' else {'decision'}
        problems = list(check['problems'])
        for source in check['sources']:
            if source['stage'] in selected:
                problems.extend(source['problems'])
        for item in check['requirements']:
            if item['stage'] in selected and item['status'] != 'provided':
                problems.append(item['error'] or '请先补充并核对制度材料：' + item['material'])
        return list(dict.fromkeys(problems))

    def guard(self, check, body, stage, *, require_previous=True):
        if not check:
            return
        problems = self.blockers(check, stage)
        if problems:
            raise Conflict(problems[0])
        if body.policy_fingerprint != check['fingerprint']:
            raise Conflict('制度或材料已变化，请重新打开办理记录核对后再确认。')
        if require_previous and stage == 'actual' and 'decision' in check['stale_stages']:
            raise Conflict('此前登记的审核依据需要重新核对，请先保存重新核对记录。')

    def confirmation(self, check, actor, note):
        return {'fingerprint': check['fingerprint'], 'actor': actor,
                'on': self.requests.today().isoformat(), 'note': note,
                'sources': deepcopy(check['sources']), 'requirements': deepcopy(check['requirements'])}

    @staticmethod
    def references(data):
        references = list(TimePolicyEvidence.retained_links(data))
        for event in data.get('history', []):
            if event['action'] == 'policies.updated':
                references.extend(TimePolicyEvidence.retained_links({'policy_links': event.get('previous', [])}))
        return references

    def snapshot(self, row, db):
        policies, originals = {}, {}
        references = self.references(row['data'])
        for link in references:
            policy = self.policies.get(link['policy_id'], db)
            policies[policy['id']] = policy
            ref = link['citation']['source']['original']
            original = self.store.get(ref['id'], db)
            meta, _ = unpack_original(original, policy['id'], self.policies.files.kind)
            if self.reference(meta) != ref:
                raise Conflict('历史制度原件已变化，不能冒充此前依据导出。')
            originals[original['id']] = original
        return {'policies': list(policies.values()), 'originals': list(originals.values()),
                'links': row['data'].get('policy_links', []), 'references': references}


__all__ = ['PolicyAcknowledgement', 'TimePolicyEvidence']
