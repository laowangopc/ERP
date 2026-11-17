"""Candidate-owned ordinary business evidence; never resumes or sensitive HR files."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from typing import Literal
from urllib.parse import quote, unquote
from uuid import UUID
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from core.contracts import Command
from core.store import Conflict, Missing, encoded
from core import people_authority as office_access
from core.workflow_files import validate_file, MAX_FILE_BYTES, MAX_CASE_BYTES

Purpose = Literal['interview_result', 'offer_approval', 'offer_response']


class OriginalUpload(Command):
    filename: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=2, max_length=1000)
    purpose: Purpose
    ordinary_confirmed: Literal[True]


class EvidenceReconfirmation(Command):
    expected_basis_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    interview_evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    approval_evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    acceptance_evidence_ids: list[UUID] = Field(min_length=1, max_length=10)
    note: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


VERIFY_SOURCE = '''"""Check recruitment archive members and candidate-owned evidence, without extraction."""
import json, sys
from hashlib import sha256
from pathlib import PurePosixPath
from zipfile import ZipFile
if not __debug__:
    raise SystemExit('Run this verifier without Python optimization flags')
def verify(path):
    with ZipFile(path) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        assert len(names) == len(set(names)), 'duplicate members'
        assert sum(info.file_size for info in infos) <= 140 * 1024 * 1024, 'oversized archive'
        for name in names:
            p = PurePosixPath(name)
            assert not p.is_absolute() and '..' not in p.parts and ':' not in name and chr(92) not in name
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['format'] == 'function-recruitment-archive/1'
        assert set(names) == set(manifest['files']) | {'manifest.json'}
        for name, pin in manifest['files'].items():
            raw = archive.read(name)
            assert len(raw) == pin['bytes'] and sha256(raw).hexdigest() == pin['sha256'], name
        row = json.loads(archive.read('candidate.json'))
        metadata = json.loads(archive.read('originals.json'))
        assert row['kind'] == 'recruitment_candidate' and row['id'] == manifest['candidate_id']
        assert row['version'] == manifest['candidate_version']
        assert row['data'].get('evidence_mode', 'reference_only') == manifest['evidence_mode']
        by_id = {item['id']: item for item in metadata}
        assert len(by_id) == len(metadata)
        ids = row['data'].get('originals', [])
        assert len(ids) == len(set(ids)) and set(by_id) == set(ids)
        mode = manifest['evidence_mode']
        assert mode in ('originals_required', 'reference_only')
        entry_ids = [item['id'] for item in manifest['originals']]
        assert len(entry_ids) == len(set(entry_ids)) and set(entry_ids) == set(by_id)
        expected_files = {'candidate.json', 'originals.json', 'Verify-Recruitment-Archive.py'}
        expected_files.update('originals/' + original_id + '.bin' for original_id in by_id)
        assert set(manifest['files']) == expected_files
        for item in manifest['originals']:
            original = by_id[item['id']]
            assert original['candidate_id'] == row['id'] and original['ordinary_confirmed'] is True
            assert item['path'] == 'originals/' + item['id'] + '.bin'
            raw = archive.read(item['path'])
            assert len(raw) == original['size'] == item['size']
            assert sha256(raw).hexdigest() == original['sha256'] == item['sha256']
        basis = manifest.get('handoff_basis')
        if row['data']['status'] in ('accepted', 'handed_off'):
            assert basis, 'accepted record needs decision evidence'
        if basis:
            assert basis['candidate_id'] == row['id']
            assert basis['evidence_mode'] == manifest['evidence_mode']
            purposes = {'interview_result', 'offer_approval', 'offer_response'}
            assert set(basis['proofs']) == purposes
            for purpose, proofs in basis['proofs'].items():
                assert isinstance(proofs, list) and len(proofs) <= 10
                assert len(proofs) == len({proof['id'] for proof in proofs})
                if manifest['evidence_mode'] == 'originals_required':
                    assert proofs, 'required evidence absent'
                for proof in proofs:
                    assert proof == by_id[proof['id']] and proof['purpose'] == purpose
            event = next(e for e in reversed(row['data']['history']) if e['action'] in ('offer_accepted', 'evidence_reconfirmed'))
            event_hash = sha256(json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            assert basis['source_event_sha256'] == event_hash
            if event['action'] == 'evidence_reconfirmed':
                decision_proofs = event['proofs']
            else:
                interview = next(e for e in reversed(row['data']['history']) if e['action'] == 'interview_passed')
                decision_proofs = {'interview_result': interview.get('proofs', []),
                    'offer_approval': event.get('approval_proofs', []), 'offer_response': event.get('acceptance_proofs', [])}
            assert basis['proofs'] == decision_proofs, 'originals differ from recorded decision'
        receipt = manifest.get('handoff_receipt')
        if row['data']['status'] == 'handed_off':
            handoffs = [e for e in row['data']['history'] if e['action'] == 'onboarding_handoff']
            assert len(handoffs) == 1
            if 'basis' in handoffs[0]:
                assert receipt == handoffs[0] and receipt['basis'] == basis
                assert receipt['employee_id'] == row['data']['employee_id']
                assert basis['candidate_version'] == row['version'] - 1
            else:
                assert mode == 'reference_only' and receipt is None
                assert manifest['handoff_snapshot_status'] == 'not_recorded_legacy'
        else:
            assert receipt is None
            if basis:
                assert basis['candidate_version'] == row['version']
    return True
if __name__ == '__main__':
    verify(sys.argv[1])
    print('PASS: recruitment record and original evidence verified; not professional acceptance')
'''


class RecruitmentEvidence:
    def __init__(self, recruitment, auth):
        self.recruitment, self.store = recruitment, recruitment.store
        router = self.router = APIRouter()

        @router.get('/{candidate_id}/evidence')
        def detail(candidate_id: str):
            with self.store.connect() as db:
                row = self.recruitment.get(candidate_id, db)
                originals = []
                for original_id in self.original_ids(row):
                    try:
                        originals.append(self.original(row, original_id, db)[0])
                    except (Missing, Conflict) as error:
                        originals.append({'id': original_id, 'error': str(error)})
                calculated_basis = None
                try:
                    calculated_basis = self.basis(row, db)
                    basis = {'ready': True, **calculated_basis}
                except (Missing, Conflict) as error:
                    basis = {'ready': False, 'message': str(error)}
                    try:
                        basis['source_event_sha256'] = sha256(encoded(self.source_event(row)).encode()).hexdigest()
                    except Conflict:
                        pass
                try:
                    if any('error' in item for item in originals):
                        raise Conflict('招聘原件无法完整核对，请保留旧记录并联系维护人员。')
                    needs_basis = row['data']['status'] in {'accepted', 'handed_off'}
                    if needs_basis and calculated_basis is None:
                        raise Conflict(basis['message'])
                    self.snapshot(row, calculated_basis if needs_basis else None)
                    archive_status = {'ready': True}
                except (Missing, Conflict) as error:
                    archive_status = {'ready': False, 'message': str(error)}
                return {'candidate': row, 'originals': originals, 'basis': basis, 'archive': archive_status}

        @router.post('/{candidate_id}/originals')
        async def upload(candidate_id: str, request: Request, x_command_key: str = Header(),
                         x_record_version: int = Header(), x_file_name: str = Header(),
                         x_change_reason: str = Header(), x_evidence_purpose: str = Header(),
                         x_confirm_ordinary_evidence: str = Header(), identity=Depends(auth.write)):
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请从招聘原件入口选择文件上传。')
            if x_confirm_ordinary_evidence != 'true':
                raise HTTPException(422, '请先确认文件只是普通办理依据，不含简历、身份证件、薪酬或健康资料。')
            try:
                body = OriginalUpload(key=x_command_key, version=x_record_version,
                    filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'),
                    purpose=x_evidence_purpose, ordinary_confirmed=True)
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对原件用途、文件名和上传说明。') from None
            length = request.headers.get('content-length')
            if length is not None and (not length.isdecimal() or int(length) > MAX_FILE_BYTES):
                raise HTTPException(413, '请选择不超过 8 MB 的办理原件。')
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_FILE_BYTES:
                    raise HTTPException(413, '请选择不超过 8 MB 的办理原件。')
                raw.extend(chunk)
            return await run_in_threadpool(self.upload, candidate_id, body, bytes(raw), identity['username'])

        @router.get('/{candidate_id}/originals/{original_id}')
        def download(candidate_id: str, original_id: str):
            with self.store.connect() as db:
                row = self.recruitment.get(candidate_id, db)
                metadata, raw = self.original(row, original_id, db)
            return Response(raw, media_type=metadata['mime'], headers={
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(metadata['filename'], safe=''),
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

        @router.post('/{candidate_id}/evidence/reconfirm')
        def reconfirm(candidate_id: str, body: EvidenceReconfirmation, identity=Depends(auth.write)):
            def change(row, db):
                data = self.recruitment._editable(row, 'accepted')
                self.mode(row)
                previous = self.source_event(row)
                if sha256(encoded(previous).encode()).hexdigest() != body.expected_basis_sha256:
                    raise Conflict('办理依据已经变化，请刷新后重新核对原决定。')
                proofs = {
                    'interview_result': self.bind(row, body.interview_evidence_ids, 'interview_result', db, required=True),
                    'offer_approval': self.bind(row, body.approval_evidence_ids, 'offer_approval', db, required=True),
                    'offer_response': self.bind(row, body.acceptance_evidence_ids, 'offer_response', db, required=True),
                }
                self.recruitment._history(data, 'evidence_reconfirmed', identity['username'], self.recruitment.today(),
                    body.note, previous_basis_sha256=body.expected_basis_sha256, proofs=proofs)
                return data
            return self.recruitment._change(candidate_id, body, 'recruitment.evidence-reconfirmed', change)

        @router.get('/{candidate_id}/archive-package')
        def archive(candidate_id: str):
            return self.archive(candidate_id)

    @staticmethod
    def original_ids(row):
        ids = row['data'].get('originals', [])
        if (not isinstance(ids, list) or len(ids) > 160
                or any(not isinstance(item, str) for item in ids) or len(ids) != len(set(ids))):
            raise Conflict('招聘原件清单无法完整核对，请保留记录并联系维护人员。')
        try:
            if any(str(UUID(item)) != item for item in ids):
                raise ValueError()
        except ValueError:
            raise Conflict('招聘原件清单无法完整核对，请保留记录并联系维护人员。') from None
        return ids

    def original(self, row, original_id, db):
        ids = self.original_ids(row)
        if original_id not in ids:
            raise Missing('原件不属于这位候选人，请重新选择。')
        record = self.store.get(original_id, db)
        data = record['data']
        if record['kind'] != 'recruitment_original' or data.get('candidate_id') != row['id']:
            raise Missing('原件不属于这位候选人，请重新选择。')
        try:
            content = data['content_base64']
            if not isinstance(content, str) or len(content) > 4 * ((MAX_FILE_BYTES + 2) // 3):
                raise ValueError()
            raw = base64.b64decode(content, validate=True)
            metadata = validate_file(data['filename'], raw)
            if (any(data[k] != v for k, v in metadata.items()) or data['ordinary_confirmed'] is not True
                    or data['purpose'] not in ('interview_result', 'offer_approval', 'offer_response')):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict('招聘原件无法完整核对，请保留旧记录并重新上传正确依据。') from None
        return {'id': record['id'], **{k: v for k, v in data.items() if k != 'content_base64'}}, raw

    def upload(self, candidate_id, body, raw, actor):
        metadata = validate_file(body.filename, raw)
        def change(row, db):
            data = self.recruitment._editable(row, 'applied', 'interviewing', 'offer_pending', 'accepted')
            self.original_ids(row)
            existing = [self.store.row(r) for r in db.execute(
                "SELECT * FROM records WHERE kind='recruitment_original' AND json_extract(data,'$.candidate_id')=?", (candidate_id,))]
            if len(existing) >= 160 or sum(item['data']['size'] for item in existing) + len(raw) > MAX_CASE_BYTES:
                raise Conflict('该候选人的办理原件已达容量上限，请先核对完整归档方案。')
            original = self.recruitment._insert(db, 'recruitment_original', {
                **metadata, 'candidate_id': candidate_id, 'purpose': body.purpose, 'ordinary_confirmed': True,
                'actor': actor, 'at': datetime.now(timezone.utc).isoformat(), 'reason': body.reason,
                'content_base64': base64.b64encode(raw).decode('ascii'),
            })
            data.setdefault('originals', []).append(original['id'])
            return data
        with self.recruitment.lock:
            return self.store.change(candidate_id, body.version, 'recruitment.original', body.key,
                [body.model_dump(mode='json'), metadata, actor], office_access.wrap_change(change,'recruitment.original'),guard=office_access.guard())

    def bind(self, row, ids, purpose, db, *, required=False):
        if required and not ids:
            raise Conflict('请先上传并选择本次办理对应的原件，再保存结果。')
        if len(set(str(item) for item in ids)) != len(ids):
            raise ValueError('同一原件无需重复选择，请重新核对。')
        proofs = []
        for original_id in ids:
            metadata, _ = self.original(row, str(original_id), db)
            if metadata['purpose'] != purpose:
                raise Conflict('所选原件用途与本次办理不符，请重新选择。')
            proofs.append(metadata)
        return proofs

    @staticmethod
    def source_event(row):
        history = row['data'].get('history')
        if not isinstance(history, list) or any(not isinstance(event, dict) or 'action' not in event for event in history):
            raise Conflict('招聘办理经过无法完整核对，请保留记录并联系维护人员。')
        event = next((event for event in reversed(history)
                      if event['action'] in {'offer_accepted', 'evidence_reconfirmed'}), None)
        if event is None:
            raise Conflict('请先核对并登记接受录用结果，再建立入职清单。')
        return event

    @staticmethod
    def mode(row):
        mode = row['data'].get('evidence_mode', 'reference_only')
        if mode not in {'reference_only', 'originals_required'}:
            raise Conflict('招聘核对方式无法确认，请保留记录并联系维护人员。')
        return mode

    def basis(self, row, db):
        mode = self.mode(row)
        source = self.source_event(row)
        if source['action'] == 'evidence_reconfirmed':
            proofs = deepcopy(source.get('proofs'))
        else:
            interview = next((event for event in reversed(row['data']['history']) if event['action'] == 'interview_passed'), None)
            if interview is None:
                raise Conflict('面试办理依据不完整，请保留记录并重新核对。')
            proofs = {'interview_result': deepcopy(interview.get('proofs', [])),
                      'offer_approval': deepcopy(source.get('approval_proofs', [])),
                      'offer_response': deepcopy(source.get('acceptance_proofs', []))}
        if not isinstance(proofs, dict) or set(proofs) != {'interview_result', 'offer_approval', 'offer_response'}:
            raise Conflict('办理依据缺少必要的核对记录，请保留原决定并重新核对。')
        required = mode == 'originals_required'
        for purpose, selected in proofs.items():
            if (not isinstance(selected, list) or len(selected) > 10
                    or any(not isinstance(pin, dict) or not isinstance(pin.get('id'), str) for pin in selected)
                    or len(selected) != len({pin['id'] for pin in selected})):
                raise Conflict('办理依据无法完整核对，请保留原决定并重新核对。')
            if required and not selected:
                raise Conflict('办理原件尚未核对齐全，请查看招聘原件并重新核对结果。')
            for pin in selected:
                try:
                    current, _ = self.original(row, pin['id'], db)
                    if current != pin or current['purpose'] != purpose:
                        raise ValueError()
                except (Missing, Conflict, KeyError, ValueError):
                    raise Conflict('当时核对的招聘原件已无法核验，请保留原决定并重新核对办理依据。') from None
        return {'candidate_id': row['id'], 'candidate_version': row['version'],
                'evidence_mode': mode,
                'source_event_sha256': sha256(encoded(source).encode()).hexdigest(), 'proofs': proofs}

    def snapshot(self, row, basis):
        mode = self.mode(row)
        receipt, snapshot_status = None, 'not_handed_off'
        if row['data']['status'] == 'handed_off':
            handoffs = [event for event in row['data']['history'] if event['action'] == 'onboarding_handoff']
            if len(handoffs) != 1:
                raise Conflict('原入职交接记录无法完整核对，请保留原件并联系维护人员。')
            receipt = deepcopy(handoffs[0])
            if 'basis' not in receipt:
                if mode != 'reference_only':
                    raise Conflict('原入职交接依据缺失，请保留记录并联系维护人员。')
                receipt, snapshot_status = None, 'not_recorded_legacy'
            else:
                frozen = {**basis, 'candidate_version': row['version'] - 1}
                if receipt['basis'] != frozen or receipt.get('employee_id') != row['data'].get('employee_id'):
                    raise Conflict('原入职交接依据已无法核对，请保留记录并联系维护人员。')
                basis, snapshot_status = deepcopy(receipt['basis']), 'recorded_at_handoff'
        return basis, receipt, snapshot_status

    def archive(self, candidate_id):
        with self.store.connect() as db:
            row = self.recruitment.get(candidate_id, db)
            mode = self.mode(row)
            originals = [self.original(row, original_id, db) for original_id in self.original_ids(row)]
            basis = self.basis(row, db) if row['data']['status'] in {'accepted', 'handed_off'} else None
            basis, receipt, snapshot_status = self.snapshot(row, basis)
            files = {'candidate.json': encoded(row).encode('utf-8'),
                     'originals.json': encoded([metadata for metadata, _ in originals]).encode('utf-8'),
                     'Verify-Recruitment-Archive.py': VERIFY_SOURCE.encode('utf-8')}
            entries = []
            for metadata, raw in originals:
                path = 'originals/' + str(UUID(metadata['id'])) + '.bin'
                files[path] = raw
                entries.append({'id': metadata['id'], 'path': path, 'size': len(raw), 'sha256': metadata['sha256']})
            manifest = {'format': 'function-recruitment-archive/1', 'candidate_id': row['id'],
                        'candidate_version': row['version'], 'evidence_mode': mode,
                        'handoff_basis': basis, 'handoff_receipt': receipt,
                        'handoff_snapshot_status': snapshot_status, 'originals': entries,
                        'scope': 'candidate-record-and-ordinary-business-evidence-not-professional-acceptance',
                        'files': {name: {'bytes': len(raw), 'sha256': sha256(raw).hexdigest()} for name, raw in files.items()}}
        output = io.BytesIO()
        with ZipFile(output, 'w', ZIP_DEFLATED) as package:
            for name, raw in files.items():
                package.writestr(name, raw)
            package.writestr('manifest.json', encoded(manifest).encode('utf-8'))
        raw = output.getvalue()
        return Response(raw, media_type='application/zip', headers={
            'Content-Disposition': 'attachment; filename="recruitment-' + str(UUID(candidate_id)) + '.zip"',
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'X-Content-SHA256': sha256(raw).hexdigest()})
