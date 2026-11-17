"""Human document finalization and signed-original correspondence, not legal effect."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import Field

from core.contracts import Command, Completion
from core.legal_clause_diff import project_reviews
from core.legal_contract_links import base_identifier, source_valid, validate_confirmation, valid_fields
from core.legal_document_facts import SCHEMA, append_event, digest, empty_ledger, validate_ledger
from core.legal_document_archive_verify import risk_review_facts
from core.legal_revision_diff import build_diff
from core.store import Conflict, Missing


class Finalize(Completion):
    full_document_checked: Literal[True]
    source_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    review_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')


class ConfirmSigned(Completion):
    pages_checked: Literal[True]
    finalization_id: UUID
    signing_event_id: str = Field(min_length=1, max_length=128)
    signed_originals: list[str] = Field(min_length=1, max_length=20)


class LegalDocumentVersions:
    def __init__(self, legal, auth):
        self.legal, self.store = legal, legal.store
        self.milestones, self.execution = legal.milestones, legal.execution
        self.evidence = self.milestones.evidence
        self.router = APIRouter(prefix='/api/legal/records', dependencies=[Depends(auth.read)])

        @self.router.get('/{object_id}/document-versions')
        def read(object_id: str):
            with self.milestones.lock, self.store.connect() as db:
                return self.state(self.milestones.contract(object_id, db), db)

        @self.router.get('/{object_id}/document-versions/package')
        def package(object_id: str):
            from core.legal_document_archive import archive_documents
            return Response(archive_documents(self, object_id), media_type='application/zip',
                headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                    'Content-Disposition': 'attachment; filename="contract-documents.zip"'})

        @self.router.post('/{object_id}/document-versions/finalize')
        def finalize(object_id: str, body: Finalize, actor=Depends(auth.write)):
            def change(row, db):
                ledger = self.ledger(row)
                facts = self.facts(row, db)
                fingerprint = digest(facts)
                if body.source_sha256 != facts['source_sha256'] or body.review_fingerprint != fingerprint:
                    raise Conflict('合同内容或审阅意见已变化，请刷新并重新核对完整原件。')
                if ledger['finalization'] and ledger['finalization']['fingerprint'] == fingerprint:
                    raise Conflict('这份文稿已经定稿；若要调整，请先撤回定稿并保留原记录。')
                ledger = append_event(ledger, row, 'finalize', actor['username'], self.stamp(), body.note,
                    full_document_checked=True, source_sha256=facts['source_sha256'],
                    facts=facts, fingerprint=fingerprint)
                return {**row['data'], 'document_versions': ledger}
            return self.milestones.write(object_id, body, 'legal.document_finalized', actor, change)

        @self.router.post('/{object_id}/document-versions/withdraw-final')
        def withdraw(object_id: str, body: Completion, actor=Depends(auth.write)):
            def change(row, db):
                ledger = self.ledger(row)
                if not ledger['finalization']:
                    raise Conflict('此稿没有当前定稿记录，无需撤回。')
                ledger = append_event(ledger, row, 'withdraw_final', actor['username'], self.stamp(), body.note,
                                      previous_finalization_id=ledger['finalization']['id'])
                return {**row['data'], 'document_versions': ledger}
            return self.milestones.write(object_id, body, 'legal.document_final_withdrawn', actor, change)

        @self.router.post('/{object_id}/document-versions/confirm-signed')
        def signed(object_id: str, body: ConfirmSigned, actor=Depends(auth.write)):
            def change(row, db):
                ledger = self.ledger(row)
                facts = self.facts(row, db)
                final = ledger['finalization']
                if not final or final['fingerprint'] != digest(facts):
                    raise Conflict('请先核对完整文稿并确认当前定稿，再核对已签文件。')
                if str(body.finalization_id) != final['id']:
                    raise Conflict('选择的定稿已变化，请刷新后重新打开当前文稿。')
                signing = self.execution.require_current(row, db)
                if body.signing_event_id != self.execution.marker(signing['record']):
                    raise Conflict('签署登记已变化，请先核对当前签署记录和原件。')
                binding = self.binding(row, final, signing, body.signed_originals, db)
                if ledger['signed'] and ledger['signed']['fingerprint'] == digest(binding):
                    raise Conflict('已保存本次签署文件核对，无需重复登记。')
                ledger = append_event(ledger, row, 'confirm_signed', actor['username'], self.stamp(), body.note,
                    pages_checked=True, finalization_id=final['id'], signing_event_id=body.signing_event_id,
                    signed_originals=list(body.signed_originals), binding=binding, fingerprint=digest(binding))
                return {**row['data'], 'document_versions': ledger}
            return self.milestones.write(object_id, body, 'legal.document_signed_confirmed', actor, change)

    @staticmethod
    def stamp():
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def ledger(row):
        try:
            value = row['data']['document_versions'] if 'document_versions' in row['data'] else empty_ledger()
            return validate_ledger(value, row['id'], row['version'])
        except (ValueError, TypeError, KeyError, AttributeError):
            raise Conflict('文稿历史资料需要核对，请保留原件并检查记录；暂不继续定稿。') from None

    def facts(self, row, db):
        data = row['data']
        self.milestones.source(row)
        source = data.get('source')
        if not isinstance(source, str) or not 15 <= len(source) <= 100000:
            raise Conflict('合同正文缺失或不完整，请先核对原件。')
        review = data.get('review')
        if (not valid_fields(data.get('fields')) or not isinstance(review, dict)
                or review.get('method') != 'human-confirmed' or review.get('source_sha256') != data['source_sha256']):
            raise Conflict('请先对照原件核对合同信息，再确认文稿。')
        validate_confirmation(self.store, data, db)
        try:
            risk = risk_review_facts(source, data['source_sha256'], data.get('risk_review'),
                                     present='risk_review' in data, context=row)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise Conflict('条款审阅尚未完整核对，请先在合同中处理所有审阅线索并保存，再确认定稿。') from None
        previous, revision = None, None
        previous_id = data.get('previous_id')
        if previous_id:
            prior = self.milestones.contract(previous_id, db)
            self.milestones.source(prior)
            comparison = build_diff(prior, row)
            clauses = project_reviews(comparison.get('clause_comparison') or {}, data.get('clause_revision_review')) if comparison.get('clause_comparison') else None
            if (not comparison.get('available') or comparison.get('truncated') or not clauses or not clauses.get('available')
                    or any(location and location.get('truncated') for change in clauses['changes']
                           for location in (change.get('previous'), change.get('current')))):
                raise Conflict('版本比较没有完整展示全部变更，请先完整核对两份原件；暂不能按节选定稿。')
            overall = data.get('revision_review')
            if (not clauses.get('all_accepted') or not isinstance(overall, dict)
                    or overall.get('comparison_fingerprint') != comparison['comparison_fingerprint']
                    or overall.get('clause_decision_fingerprint') != clauses['decision_fingerprint']
                    or overall.get('status') != 'reviewed' or not isinstance(overall.get('reviewed'), dict)
                    or overall['reviewed'].get('disposition') != 'accepted'
                    or not overall['reviewed'].get('by') or not overall['reviewed'].get('at')):
                raise Conflict('请先逐项接受本版变更并保存总体接受意见，再确认定稿。')
            previous = {'id': prior['id'], 'source_sha256': prior['data']['source_sha256']}
            revision = {'comparison_fingerprint': comparison['comparison_fingerprint'],
                        'clause_comparison_fingerprint': clauses['comparison_fingerprint'],
                        'decision_fingerprint': clauses['decision_fingerprint'],
                        'clause_review': deepcopy(data.get('clause_revision_review')),
                        'overall_review': deepcopy(overall)}
        doc = data.get('source_document')
        return {'contract_id': row['id'], 'source_sha256': data['source_sha256'],
                'fields': deepcopy(data['fields']), 'review': deepcopy(review), 'risk_review': deepcopy(risk),
                'source_document': {k: doc[k] for k in ('filename', 'size', 'sha256', 'text_sha256')} if doc else None,
                'previous': previous, 'revision': revision,
                'base_contract_id': base_identifier(data),
                'base_contract_snapshot': deepcopy(data.get('base_contract_snapshot')),
                'base_contract_history': deepcopy(data.get('base_contract_history'))}

    def binding(self, row, final, signing, refs, db):
        if (not refs or len(set(refs)) != len(refs)
                or not set(refs).issubset(set(signing['record']['evidence']))):
            raise Conflict('请选择当前签署登记使用的本合同原件，不要选择其他履约资料。')
        selected = self.evidence.check(row['id'], refs, db)
        source_hashes = {row['data']['source_sha256']}
        if row['data'].get('source_document'):
            source_hashes.add(row['data']['source_document']['sha256'])
        originals = []
        for ref in selected:
            meta, raw = self.evidence.read(row['id'], ref, db)
            if meta['sha256'] in source_hashes:
                raise Conflict('所选文件与未签文稿完全相同，请上传实际已签文件并逐页核对。')
            if sha256(raw).hexdigest() != meta['sha256']:
                raise Conflict('签署原件无法完整读取，请保留记录并核对备份。')
            originals.append({k: meta[k] for k in ('id', 'owner_id', 'sha256', 'size', 'filename')})
        return {'contract_id': row['id'], 'finalization_id': final['id'],
                'finalization_fingerprint': final['fingerprint'],
                'signing_event_id': self.execution.marker(signing['record']),
                'signing_fingerprint': signing['fingerprint'], 'originals': originals}

    def state(self, row, db):
        problems = []
        ledger = None
        facts = None
        material_valid = False
        try:
            ledger = self.ledger(row)
            source_valid(row)
            self.milestones.source(row)
            material_valid = True
            facts = self.facts(row, db)
        except (Conflict, Missing, ValueError, TypeError, KeyError, AttributeError) as error:
            problems.append(str(error) if isinstance(error, (Conflict, Missing)) else '文稿资料需要核对，请保留原件并检查记录。')
        final = ledger['finalization'] if ledger else None
        signed = ledger['signed'] if ledger else None
        confirmed = row['data'].get('status') in {'active', 'completed', 'archived'}
        final_current = bool(confirmed and final and facts and final['fingerprint'] == digest(facts))
        final_problems = list(problems)
        if final and not final_current and not final_problems:
            final_problems.append('文稿、审阅意见或原合同关联已变化，请重新核对并确认定稿。')
        signing = self.execution.status(row, db)
        signed_current, signed_problems = False, []
        if signed:
            try:
                if not final_current or signed['finalization_id'] != final['id'] or not signing['current']:
                    raise Conflict('定稿或签署登记已变化，请重新核对当前签署文件；旧记录仍保留。')
                binding = self.binding(row, final, signing, signed['signed_originals'], db)
                if signed['fingerprint'] != digest(binding):
                    raise Conflict('已签文件与当前登记不一致，请重新逐页核对。')
                signed_current = True
            except (Conflict, Missing, ValueError, TypeError, KeyError) as error:
                signed_problems.append(str(error) if isinstance(error, (Conflict, Missing)) else '已签文件资料需要核对，请保留原件。')
        editable = row['data'].get('status') == 'active'
        if not material_valid or ledger is None or final and not final_current or signed and not signed_current and final:
            stage = 'needs_review'
        else:
            stage = 'signed' if signed_current else 'finalized' if final_current else 'draft' if row['data'].get('status') == 'draft' else 'reviewed'
        candidates = []
        if signing['current']:
            for ref in signing['record']['evidence']:
                try:
                    meta, _ = self.evidence.read(row['id'], ref, db)
                    candidates.append(meta)
                except (Conflict, Missing):
                    pass
        return {'schema': SCHEMA, 'stage': stage, 'editable': editable,
                'proposal': {'ready': bool(editable and facts and ledger is not None),
                    'source_sha256': row['data'].get('source_sha256'),
                    'review_fingerprint': digest(facts) if facts else None, 'problems': problems},
                'finalization': {'current': final_current, 'record': final, 'problems': final_problems},
                'signed': {'current': signed_current, 'record': signed, 'problems': signed_problems},
                'execution': signing, 'signed_candidates': candidates,
                'history': ledger['history'] if ledger else [], 'history_valid': ledger is not None,
                'package_available': bool(final_current and signed_current and ledger is not None),
                'boundary': '本人核对只保存文稿与签署文件的对应记录，不验证签名、授权或法律效力；履约结果另行办理。'}
