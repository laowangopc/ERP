"""Bounded originals owned by a typed domain record, stored with its audit history."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import quote, unquote
from uuid import uuid4
from fastapi import Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from core.contracts import Command
from core.store import Conflict, Missing, encoded
from core.workflow_files import validate_file, MAX_FILE_BYTES, MAX_CASE_BYTES


class EvidenceUpload(Command):
    filename: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=2, max_length=1000)


def unpack_original(row, owner_id, kind):
    """Verify bytes independently of a store, including an attached transaction."""
    if row['kind'] != kind or row['data'].get('owner_id') != owner_id:
        raise Missing('原件不属于本记录，请重新核对。')
    data = row['data']
    try:
        if len(data['content_base64']) > 4 * ((MAX_FILE_BYTES + 2) // 3):
            raise ValueError()
        raw = base64.b64decode(data['content_base64'], validate=True)
        if not 0 < len(raw) <= MAX_FILE_BYTES or len(raw) != data['size'] or sha256(raw).hexdigest() != data['sha256']:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise Conflict('原件完整性检查未通过，请保留记录并重新上传。') from None
    return {'id': row['id'], **{k: v for k, v in data.items() if k != 'content_base64'}}, raw


class RecordEvidence:
    def __init__(self, store, owner_kind, lock, upload_guard=None, *, validator=None):
        self.store, self.owner_kind, self.lock = store, owner_kind, lock
        self.upload_guard = upload_guard
        self.validator = validator or validate_file
        self.kind = owner_kind + '_original'

    def owner(self, object_id, db):
        row = self.store.get(object_id, db)
        if row['kind'] != self.owner_kind:
            raise Missing('未找到对应记录，请刷新后重新打开。')
        return row

    def read(self, object_id, original_id, db):
        self.owner(object_id, db)
        row = self.store.get(original_id, db)
        return unpack_original(row, object_id, self.kind)

    def check(self, object_id, refs, db):
        if not refs or len(set(refs)) != len(refs):
            raise ValueError('请至少选择一件依据，同一原件无需重复选择。')
        return [self.read(object_id, str(ref), db)[0]['id'] for ref in refs]

    def metadata(self, row, db):
        result = []
        for ref in row['data'].get('originals', []):
            try:
                result.append(self.read(row['id'], ref, db)[0])
            except (Missing, Conflict) as error:
                result.append({'id': ref, 'error': str(error)})
        return result

    def upload(self, object_id, body, raw, actor, *, guard=None):
        metadata = self.validator(body.filename, raw)
        def change(row, db):
            self.owner(object_id, db)
            if self.upload_guard:
                self.upload_guard(row, db)
            originals = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.owner_id')=?", (self.kind, object_id))]
            if len(originals) >= 160 or sum(r['data']['size'] for r in originals) + len(raw) > MAX_CASE_BYTES:
                raise Conflict('原件已达容量上限，请先核对归档方案。')
            ref = str(uuid4())
            value = {**metadata, 'owner_id': object_id, 'content_base64': base64.b64encode(raw).decode('ascii'),
                     'actor': actor, 'at': datetime.now(timezone.utc).isoformat(), 'reason': body.reason}
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (ref, self.kind, 1, encoded(value)))
            self.store.event(db, ref, 'created', 1)
            data = deepcopy(row['data'])
            data.setdefault('originals', []).append(ref)
            return data
        with self.lock:
            return self.store.change(object_id, body.version, 'original.upload', body.key,
                [body.model_dump(mode='json'), metadata, actor], change, guard=guard)

    def routes(self, router, auth):
        def upload_authorized(object_id, body, raw, request):
            # Revoke/rotate cannot interleave with a business transaction. Expiry
            # is still checked after BEGIN, cached-result decode and before commit.
            with auth.lock:
                identity = auth.write(request)
                return self.upload(object_id, body, raw, identity['username'],
                    guard=lambda: auth.write(request))

        def download_authorized(object_id, original_id, request):
            with auth.lock:
                auth.read(request)
                with self.lock, self.store.connect() as db:
                    auth.read(request)
                    meta, raw = self.read(object_id, original_id, db)
                    auth.read(request)
                auth.read(request)
                return Response(raw, media_type=meta['mime'], headers={'Cache-Control': 'no-store',
                    'X-Content-Type-Options': 'nosniff', 'Content-Disposition': "attachment; filename*=UTF-8''" + quote(meta['filename'], safe='')})

        @router.post('/{object_id}/originals')
        async def upload(object_id: str, request: Request, x_command_key: str = Header(),
                         x_record_version: int = Header(), x_file_name: str = Header(),
                         x_change_reason: str = Header(), identity=Depends(auth.write)):
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请从原件入口选择文件并上传。')
            try:
                body = EvidenceUpload(key=x_command_key, version=x_record_version,
                    filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'))
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对文件名和上传说明。') from None
            return await run_in_threadpool(upload_authorized, object_id, body, await request.body(), request)

        @router.get('/{object_id}/originals/{original_id}')
        async def download(object_id: str, original_id: str, request: Request):
            return await run_in_threadpool(download_authorized, object_id, original_id, request)
