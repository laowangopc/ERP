"""Operator-confirmed HR policy/material mappings, read in the SOP transaction.

No policy interpretation or employee decision is made here. A mapping preserves
the exact source reviewed by the operator and never silently adopts a new policy.
"""
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from core.attached_store import AttachedStore
from core.contracts import Command, Input
from core.record_evidence import unpack_original
from core.store import Conflict, Missing, encoded
from core.workflows import timestamp


class PolicyLink(Input):
    policy_id: UUID
    policy_version: int = Field(ge=1)
    clause: int = Field(ge=1, le=20)
    step: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    material_map: dict[str, str] = Field(default_factory=dict, max_length=12)


class PolicyLinksUpdate(Command):
    links: list[PolicyLink] = Field(max_length=20)
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]

    @model_validator(mode='after')
    def distinct(self):
        identities = [(link.policy_id, link.clause, link.step) for link in self.links]
        if len(set(identities)) != len(identities):
            raise ValueError('同一步骤无需重复关联同一条制度内容。')
        return self


class PolicyWorkflowContext:
    def __init__(self, policies):
        self.policies, self.lock = policies, policies.lock

    def policy(self, participant, policy_id):
        row = participant.get(policy_id)
        if row['kind'] != self.policies.kind:
            raise Missing('没有找到关联的制度，请重新选择制度版本。')
        return row

    def bind(self, engine, object_id, body, actor):
        def change(row, db):
            if row['kind'] != 'workflow_case' or row['data']['status'] != 'active':
                raise Conflict('请先恢复办理，再核对制度关联。')
            data = deepcopy(row['data'])
            participant = AttachedStore(db, self.policies.store)
            fields = {field['key']: field for field in data['definition']['materials']}
            steps = {step['key']: step for step in data['definition']['steps']}
            links = []
            for item in body.links:
                policy = self.policy(participant, str(item.policy_id))
                if policy['version'] != item.policy_version or not self.policies.is_current(policy):
                    raise Conflict('所选制度已变化或不在有效期，请刷新后选择当前版本。')
                check = self.policies.source_check(policy, reader=participant.get)
                if not check['ready']:
                    raise Conflict(check['problems'][0])
                citation = self.policies.citation(policy, item.clause)
                if item.step not in steps:
                    raise Missing('所选步骤不存在，请重新选择办理步骤。')
                if (set(item.material_map) != set(citation['materials'])
                        or len(set(item.material_map.values())) != len(item.material_map)
                        or any(key not in fields or key not in steps[item.step]['materials']
                               for key in item.material_map.values())):
                    raise ValueError('请为制度列出的每项材料选择本步骤中的不同材料项目；不合适时先改版流程。')
                links.append({**item.model_dump(mode='json'), 'citation': citation,
                              'actor': actor, 'at': timestamp(), 'reason': body.reason})
            # A changed source/mapping invalidates all recorded assumptions, but
            # cannot roll back an irreversible employee/asset business action.
            engine._invalidate(data, set(data['steps']), actor, body.reason)
            data['history'].append({'action': 'policies.updated', 'actor': actor, 'at': timestamp(),
                                    'reason': body.reason, 'previous': data.get('policy_links', [])})
            data['policy_links'] = links
            return data
        with self.lock:
            return engine.store.change(object_id, body.version, 'case.policies', body.key,
                                       [body.model_dump(mode='json'), actor], change)

    def inspect(self, engine, object_id, data, db):
        links = data.get('policy_links', [])
        if not links:
            return None
        participant = AttachedStore(db, self.policies.store)
        fields = {field['key']: field for field in data['definition']['materials']}
        steps = {step['key']: step for step in data['definition']['steps']}
        sources, requirements, problems, fingerprints, stale = [], [], [], [], []
        for link in links:
            active = engine.applicability(data, steps[link['step']]) != 'inactive'
            errors, current = [], None
            try:
                policy = self.policy(participant, link['policy_id'])
                check = self.policies.source_check(policy, reader=participant.get)
                current = {'version': policy['version'], 'status': policy['data']['status'],
                           'current': self.policies.is_current(policy), 'source_ready': check['ready']}
                if policy['version'] != link['policy_version'] or not current['current']:
                    errors.append('关联制度已换版、停用或过期，请重新核对制度关联。')
                if not check['ready']:
                    errors.extend(check['problems'])
                if not errors and self.policies.citation(policy, link['clause']) != link['citation']:
                    errors.append('关联制度内容或原件核对记录已变化，请重新核对制度关联。')
            except (Conflict, Missing, KeyError, ValueError, TypeError):
                errors.append('关联制度资料暂不可用，请保留记录并重新核对制度关联。')
            sources.append({'step': link['step'], 'citation': link['citation'], 'applicable': active,
                            'current': current, 'problems': errors})
            fingerprints.append([link['policy_id'], link['clause'], link['step'], active, current, errors])
            if active and errors:
                problems.extend(errors)
                if data['steps'][link['step']]['status'] != 'pending':
                    stale.append(link['step'])
            for name, key in link['material_map'].items():
                if not active:
                    continue
                status, error = 'provided', None
                if not data['materials'].get(key):
                    status = 'missing'
                elif fields[key]['kind'] == 'file':
                    try:
                        meta, _ = engine.attachment(object_id, data['materials'][key], db)
                        if meta['material_key'] != key:
                            raise Conflict('原件与材料项目不一致，请重新上传。')
                    except (Conflict, Missing) as failure:
                        status, error = 'unreadable', str(failure)
                requirements.append({'step': link['step'], 'key': key, 'label': fields[key]['label'],
                                     'policy_material': name, 'status': status, 'error': error,
                                     'citation': link['citation']})
        return {'sources': sources, 'requirements': requirements,
                'problems': list(dict.fromkeys(problems)), 'stale_steps': list(dict.fromkeys(stale)),
                'fingerprint': sha256(encoded(fingerprints).encode()).hexdigest(),
                'requires_human_confirmation': True, 'mutated': False}

    @staticmethod
    def blockers(check, step=None):
        if not check:
            return []
        problems = list(check['problems'])
        for item in check['requirements']:
            if step is not None and item['step'] != step:
                continue
            if item['status'] == 'missing':
                problems.append('请先补充制度要求的材料：' + item['label'])
            elif item['status'] == 'unreadable':
                problems.append(item['error'])
        return list(dict.fromkeys(problems))

    def guard(self, check, body):
        if not check or body.action not in {'complete_step', 'skip_step', 'close'}:
            return
        problems = self.blockers(check, body.step if body.action != 'close' else None)
        if problems:
            raise Conflict(problems[0])
        if body.policy_fingerprint != check['fingerprint']:
            raise Conflict('制度依据已变化，请重新打开办理记录核对后再确认。')

    def export(self, data, db):
        participant = AttachedStore(db, self.policies.store)
        policies, originals = {}, {}
        references = self.references(data)
        for link in references:
            policy = self.policy(participant, link['policy_id'])
            policies[policy['id']] = policy
            ref = link['citation']['source']['original']
            original = participant.get(ref['id'])
            meta, _ = unpack_original(original, policy['id'], self.policies.files.kind)
            if any(meta[key] != value for key, value in ref.items()):
                raise Conflict('关联制度原件已变化，不能导出为此前核对的依据。')
            originals[original['id']] = original
        return {'policies': list(policies.values()), 'originals': list(originals.values()),
                'links': data.get('policy_links', []), 'references': references}

    @staticmethod
    def references(data):
        return [*data.get('policy_links', []), *(link for event in data.get('history', [])
            if event['action'] == 'policies.updated' for link in event.get('previous', []))]


__all__ = ['PolicyWorkflowContext', 'PolicyLinksUpdate']
