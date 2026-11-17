"""Owner-only step proposals using the one orchestrator and native executor.

Model reasons and immutable owner facts stay in the selected domain's existing
conversation store. The shared audit stores only exact references and hashes.
An attachment alone is never approval; only the orchestrator grants that state.
"""
from copy import deepcopy
from hashlib import sha256
from threading import RLock
from typing import Literal

from fastapi import APIRouter, Depends, Request, Query
from pydantic import Field, field_validator

from agent.orchestrator import ApprovalRequired, WORKFLOW_STEP_INTENTS
from agents.harness_sessions import UUID_PATTERN
from agents.harness_step_candidate import parse_candidate, current_candidate
from core.contracts import Input
from core.store import Missing, Conflict, encoded
from core.workflow_models import CaseAction, Evidence


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


class Draft(Input):
    version: int = Field(ge=1, strict=True)
    turn: int = Field(ge=0, lt=30, strict=True)
    confirmed: Literal[True]
    synthetic: bool = Field(strict=True)

    @field_validator('confirmed', mode='before')
    @classmethod
    def explicit_confirmation(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError('请由本人明确确认。')
        return value


class Decision(Input):
    version: int = Field(ge=1, strict=True)
    confirmed: Literal[True]
    synthetic: bool = Field(strict=True)

    @field_validator('confirmed', mode='before')
    @classmethod
    def explicit_confirmation(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError('请由本人明确确认。')
        return value


class Approval(Decision):
    note: str = Field(min_length=2, max_length=1000)
    evidence: list[Evidence] = Field(min_length=1, max_length=10)


class HarnessStepProposals:
    def __init__(self, sessions, orchestrator, auth):
        self.sessions, self.orchestrator, self.auth = sessions, orchestrator, auth
        self.lock = RLock()
        self.router = APIRouter()

        @self.router.post('/api/agents/{domain}/harness-conversations/{conversation_id}/step-proposals')
        def draft(domain: str, conversation_id: str, body: Draft, request: Request, identity=Depends(auth.write)):
            sessions._check(request, domain, body.synthetic)
            with self.lock, orchestrator._lock:
                row = sessions._stored(domain, conversation_id)
                if body.turn >= len(row['data']['turns']):
                    raise Conflict('没有这轮答复，请刷新对话后重新核对。')
                turn = row['data']['turns'][body.turn]
                candidate = parse_candidate(turn, domain, row['data']['case_id'])
                payload = {k: candidate[k] for k in ('case_id', 'case_version', 'source_token', 'step')}
                payload.update(conversation_id=conversation_id, turn=body.turn, turn_digest=digest(turn))
                key = f'harness-step-{conversation_id}-{body.turn}'
                prior = orchestrator.find_request(key)
                if prior:
                    if prior['domain'] != domain or prior['payload'] != payload:
                        raise Conflict('这轮建议已变化，请重新核对对话。')
                    return self.present(prior)
                with sessions.lock:
                    binding = sessions._owned(conversation_id, domain, request.state.sid)
                    if binding['busy'] or row['version'] != body.version or body.turn != len(row['data']['turns']) - 1:
                        raise Conflict('请等待当前答复结束，并核对最新一轮建议。')
                    engine = self.engine(domain)
                    with engine._lock():
                        current_candidate(candidate, engine.case(payload['case_id']), domain)
                        proposal = orchestrator.propose(domain, domain + '.workflow.complete_step', payload,
                            request_key=key, actor=identity['username'])
                return self.present(proposal)

        @self.router.get('/api/agents/{domain}/harness-step-proposals', dependencies=[Depends(auth.read)])
        def history(domain: str, request: Request, case_id: str = Query(pattern=UUID_PATTERN)):
            if set(request.query_params) != {'case_id'} or len(request.query_params.getlist('case_id')) != 1:
                raise ValueError('请只选择一条办理事项。')
            self.engine(domain).case(case_id)
            return [self.present(p) for p in orchestrator.proposals() if p['domain'] == domain
                and p['intent'] in WORKFLOW_STEP_INTENTS and p['payload']['case_id'] == case_id]

        @self.router.get('/api/agents/{domain}/harness-step-proposals/{proposal_id}', dependencies=[Depends(auth.read)])
        def get(domain: str, proposal_id: str, request: Request):
            sessions._check(request, domain)
            return self.present(self.proposal(domain, proposal_id))

        @self.router.post('/api/agents/{domain}/harness-step-proposals/{proposal_id}/approve')
        def approve(domain: str, proposal_id: str, body: Approval, request: Request, identity=Depends(auth.write)):
            sessions._check(request, domain, body.synthetic)
            with self.lock, orchestrator._lock, self.engine(domain)._lock():
                proposal = self.proposal(domain, proposal_id)
                if proposal['status'] in {'approved', 'executed'}:
                    saved = self.approval(proposal)
                    if (body.version != saved['proposal_version'] - 1 or body.note != saved['body']['note']
                            or [e.model_dump() for e in body.evidence] != saved['body']['evidence']):
                        raise Conflict('这条建议已经批准；核对内容不同，请刷新办理记录。')
                    return self.present(proposal)
                if proposal['status'] != 'pending_approval' or proposal['version'] != body.version:
                    raise Conflict('建议已处理，请刷新后核对。')
                candidate = self.candidate(proposal)
                current = self.engine(domain).case(candidate['case_id'])
                current_candidate(candidate, current, domain)
                action = CaseAction(version=current['version'], key='harness-step-' + proposal_id,
                    action='complete_step', step=candidate['step'], confirmed=True, note=body.note, evidence=body.evidence,
                    source_fingerprint=(current.get('business_check') or {}).get('fingerprint'),
                    policy_fingerprint=(current.get('policy_check') or {}).get('fingerprint'))
                saved = {'proposal_id': proposal_id, 'proposal_version': body.version + 1,
                    'actor': identity['username'], 'source_token': candidate['source_token'], 'body': action.model_dump()}
                attachment = sessions._store(domain).create('harness_step_approval', saved, 'harness-step-approval-' + proposal_id)
                proposal = orchestrator.approve(proposal_id, approver=identity['username'], version=body.version,
                    approval_ref={'id': attachment['id'], 'sha256': digest(saved)})
                return self.present(proposal)

        @self.router.post('/api/agents/{domain}/harness-step-proposals/{proposal_id}/execute')
        def execute(domain: str, proposal_id: str, body: Decision, request: Request, identity=Depends(auth.write)):
            sessions._check(request, domain, body.synthetic)
            with self.lock, orchestrator._lock, self.engine(domain)._lock():
                self.proposal(domain, proposal_id)
                orchestrator.execute(proposal_id, executor=identity['username'], business_executor=self._execute, version=body.version)
                return self.present(self.proposal(domain, proposal_id))

        @self.router.post('/api/agents/{domain}/harness-step-proposals/{proposal_id}/cancel')
        def cancel(domain: str, proposal_id: str, body: Decision, request: Request, identity=Depends(auth.write)):
            sessions._check(request, domain, body.synthetic)
            with self.lock, orchestrator._lock, self.engine(domain)._lock():
                proposal = self.proposal(domain, proposal_id)
                if self.has_business_command(proposal):
                    raise Conflict('办理结果已保存，不能通过撤销建议撤回；请继续核对原建议。')
                return self.present(orchestrator.cancel(proposal_id, actor=identity['username'], version=body.version))

    def engine(self, domain):
        return self.sessions.tools._domain(domain)

    def proposal(self, domain, identifier):
        self.engine(domain)
        proposal = self.orchestrator.get_proposal(identifier)
        if proposal['domain'] != domain or proposal['intent'] not in WORKFLOW_STEP_INTENTS:
            raise Missing('没有找到本职能的步骤建议，请重新选择。')
        return proposal

    def candidate(self, proposal):
        payload = proposal['payload']
        row = self.sessions._stored(proposal['domain'], payload['conversation_id'])
        if row['data']['case_id'] != payload['case_id'] or payload['turn'] >= len(row['data']['turns']):
            raise Conflict('建议对应的答复已变化，请重新核对。')
        turn = row['data']['turns'][payload['turn']]
        if digest(turn) != payload['turn_digest']:
            raise Conflict('建议对应的答复已变化，请重新核对。')
        candidate = parse_candidate(turn, proposal['domain'], payload['case_id'])
        if any(candidate[k] != payload[k] for k in ('case_id', 'case_version', 'source_token', 'step')):
            raise Conflict('建议对应的事项已变化，请重新核对。')
        return candidate

    def approval(self, proposal):
        reference = proposal.get('approval_ref')
        if not reference:
            raise ApprovalRequired('请先填写实际核对依据并批准。')
        attachment = self.sessions._store(proposal['domain']).get(reference['id'])
        saved = attachment['data']
        expected_version = proposal['version'] - 1 if proposal['status'] == 'executed' else proposal['version']
        if (attachment['kind'] != 'harness_step_approval' or attachment['version'] != 1 or digest(saved) != reference['sha256']
                or saved.get('proposal_id') != proposal['id'] or saved.get('proposal_version') != expected_version
                or saved.get('actor') != proposal['approved_by'] or saved.get('source_token') != proposal['payload']['source_token']):
            raise Conflict('批准依据未通过核对，请保留原建议并检查办理记录。')
        action = CaseAction.model_validate(saved['body'])
        if (action.action != 'complete_step' or action.key != 'harness-step-' + proposal['id']
                or action.step != proposal['payload']['step'] or action.version != proposal['payload']['case_version']
                or not action.evidence):
            raise Conflict('批准内容与步骤建议不一致，请核对办理记录。')
        return deepcopy(saved)

    def has_business_command(self, proposal):
        with self.engine(proposal['domain']).store.connect() as db:
            return db.execute('SELECT key FROM commands WHERE key=?', ('harness-step-' + proposal['id'],)).fetchone() is not None

    def _execute(self, proposal, actor):
        candidate = self.candidate(proposal)
        approved = self.approval(proposal)
        if actor != approved['actor']:
            raise ApprovalRequired('请由批准这条建议的本人核对结果。')
        engine = self.engine(proposal['domain'])
        if not self.has_business_command(proposal):
            current_candidate(candidate, engine.case(candidate['case_id']), proposal['domain'])
        # Replay still passes exact action/actor to Store.command; it is not a
        # current-state check bypass for any new or changed business command.
        action = CaseAction.model_validate(approved['body'])
        row = engine.act_case(candidate['case_id'], action, actor)
        result = row['data']['steps'][action.step]['result']
        if (row['id'] != candidate['case_id'] or row['data']['steps'][action.step]['status'] != 'done'
                or result['actor'] != actor or result['note'] != action.note):
            raise Conflict('办理结果未通过核对，请保留原建议并检查事项记录。')
        return {'case_id': row['id'], 'case_version': row['version'], 'step': action.step,
                'actor': actor, 'confirmed_at': result['at'], 'approval_sha256': proposal['approval_ref']['sha256']}

    def present(self, proposal):
        candidate = self.candidate(proposal)
        case = self.engine(proposal['domain']).case(candidate['case_id'])
        definition = next((s for s in case['data']['definition']['steps'] if s['key'] == candidate['step']), None)
        if not definition:
            raise Conflict('办理步骤已变化，请到事项页核对。')
        current = True
        try:
            current_candidate(candidate, case, proposal['domain'])
        except Conflict:
            current = False
        committed = self.has_business_command(proposal)
        approved = self.approval(proposal) if proposal['status'] in {'approved', 'executed'} else None
        return {**proposal, 'case_title': case['data']['title'], 'step_title': definition['title'],
                'instructions': definition['instructions'], 'model_reason': candidate['reason'],
                'needs_recheck': not current, 'can_approve': proposal['status'] == 'pending_approval' and current,
                'can_execute': proposal['status'] == 'approved' and (current or committed),
                'can_cancel': proposal['status'] in {'pending_approval', 'approved'} and not committed,
                'owner_facts': {'note': approved['body']['note'], 'evidence': approved['body']['evidence']} if approved else None,
                'result': self.orchestrator.saved_result(proposal['id'])}
