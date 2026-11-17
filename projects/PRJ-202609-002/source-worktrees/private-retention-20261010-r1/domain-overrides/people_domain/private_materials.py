"""Employee-scoped private originals; local application control, not disk encryption."""
import base64
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import math
import secrets
import time
from typing import Literal
from urllib.parse import quote, unquote
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool
from core.contracts import Command, Input
from core.store import Conflict, Missing, encoded
from core.workflow_files import MAX_CASE_BYTES, MAX_FILE_BYTES, validate_file
from core.private_retention import RetentionDetails, recorded, state as retention_state, check_date, register, require_use, ensure_usable

KIND = 'employee_private_material'
ACCESS_KIND = 'employee_private_access'
ACCESS_SECONDS = 300


def now():
    return datetime.now(timezone.utc).isoformat()


class Unlock(Input):
    password: str = Field(min_length=1, max_length=256)
    purpose: Literal['review', 'upload', 'export']
    confirmed: Literal[True]


class Empty(Input):
    pass


class AccessCommand(Input):
    key: str = Field(min_length=8, max_length=128)


class PrivateUpload(Command):
    filename: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=2, max_length=1000)
    category: Literal['identity', 'payroll', 'health', 'contact', 'other']
    confirmed: Literal[True]
    retention: RetentionDetails
    replace_id: UUID | None = None
    replace_version: int | None = Field(default=None, ge=1)

    @model_validator(mode='after')
    def replacement(self):
        if (self.replace_id is None) != (self.replace_version is None):
            raise ValueError('请同时核对要替换的原件和当前版本。')
        return self


class PrivateMaterials:
    kind = KIND
    access_kind = ACCESS_KIND
    subject_key = 'employee_id'
    subject_label = '员工'
    api_prefix = '/api/people/private-materials'
    package_format = 'employee-private-materials/1'
    package_title = '私密人事材料'
    upload_model = PrivateUpload

    def owner(self, identifier, db=None):
        return self.service.employment.employee(identifier, db)

    def check_upload_owner(self, row):
        """The employee contract is unchanged; subclasses may narrow uploads."""

    def check_replacement(self, employee_id, original_id, db):
        """Account adapters can narrow replacement without changing native history."""

    def check_capacity(self, employee_id, raw, db):
        rows = self.rows(employee_id, db)
        verified = [self.original(employee_id, row['id'], db)[0] for row in rows]
        if len(rows) >= 160 or sum(row['size'] for row in verified)+len(raw) > MAX_CASE_BYTES:
            raise Conflict('私密材料已达容量上限，请先核对保管方案。')

    def __init__(self, service, auth):
        self.service, self.store, self.auth = service, service.people, auth
        self.clock = time.monotonic
        self.grants, self.failures = {}, {}
        router = self.router = APIRouter(prefix=self.api_prefix, dependencies=[Depends(auth.read)])

        @router.get('/{employee_id}/status')
        def status(employee_id: UUID, request: Request):
            employee_id = str(employee_id)
            with auth.lock:
                auth.read(request)
                with self.store.connect() as db:
                    self.owner(employee_id, db)
                    count = db.execute("SELECT COUNT(*) FROM records WHERE kind=? AND json_extract(data,?)=?", (self.kind, '$.'+self.subject_key, employee_id)).fetchone()[0]
                auth.read(request)
                remaining = self.remaining(request.state.sid, employee_id)
                return {'unlocked':remaining > 0, 'count':count, 'expires_in':remaining}

        @router.post('/{employee_id}/unlock')
        def unlock(employee_id: UUID, body: Unlock, request: Request, identity=Depends(auth.write)):
            employee_id = str(employee_id)
            with auth.lock:
                identity = auth.write(request)
                self.owner(employee_id)
                sid, address = request.state.sid, request.client.host if request.client else 'local'
                stamp = self.clock()
                attempts = [entry for entry in self.failures.get(address, []) if stamp-entry < 60]
                if len(attempts) >= 5:
                    raise HTTPException(429, '尝试次数较多，请一分钟后再核对密码。')
                if not secrets.compare_digest(auth.hash(body.password, auth.config['salt']), auth.config['password_hash']):
                    self.grants.pop((sid, employee_id), None)
                    self.failures[address] = [*attempts, stamp]
                    raise HTTPException(403, '密码核对未通过，请重新输入本人账户密码。')
                self.failures.pop(address, None)
                self.purge()
                if len(self.grants) >= 1000 and (sid, employee_id) not in self.grants:
                    raise HTTPException(429, '打开的资料较多，请先锁定不用的资料再试。')
                self.audit(employee_id, 'unlock', identity['username'], purpose=body.purpose,
                    guard=lambda:auth.write(request))
                self.grants[(sid, employee_id)] = (self.clock(), secrets.token_urlsafe(32))
            return {'unlocked':True, 'expires_in':ACCESS_SECONDS}

        @router.post('/{employee_id}/lock')
        def lock(employee_id: UUID, body: Empty, request: Request, identity=Depends(auth.write)):
            employee_id = str(employee_id)
            with auth.lock:
                identity = auth.write(request)
                self.owner(employee_id)
                self.grants.pop((request.state.sid, employee_id), None)
                self.audit(employee_id, 'lock', identity['username'], guard=lambda:auth.write(request))
            return {'unlocked':False, 'expires_in':0}

        @router.get('/{employee_id}')
        def detail(employee_id: UUID, request: Request, identity=Depends(auth.write)):
            employee_id = str(employee_id)
            with auth.lock:
                lease = self.require(request, employee_id)
                with self.store.connect() as db:
                    self.require(request, employee_id, lease)
                    self.owner(employee_id, db)
                    result = {'originals':[self.original(employee_id, row['id'], db)[0] for row in self.rows(employee_id, db)]}
                    self.require(request, employee_id, lease)
                return result

        @router.get('/{employee_id}/audit')
        def audit(employee_id: UUID, request: Request, identity=Depends(auth.write)):
            employee_id = str(employee_id)
            with auth.lock:
                lease = self.require(request, employee_id)
                with self.store.connect() as db:
                    self.require(request, employee_id, lease)
                    self.owner(employee_id, db)
                    result = [self.store.row(row)['data'] for row in db.execute(
                        "SELECT * FROM records WHERE kind=? AND json_extract(data,?)=? ORDER BY rowid", (self.access_kind, '$.'+self.subject_key, employee_id))]
                    self.require(request, employee_id, lease)
                return result

        @router.post('/{employee_id}/originals')
        async def upload(employee_id: UUID, request: Request, x_command_key: str = Header(),
                x_record_version: int = Header(), x_file_name: str = Header(), x_change_reason: str = Header(),
                x_private_category: str = Header(), x_private_confirmed: str = Header(),
                x_private_purpose: str = Header(), x_private_basis: str = Header(),
                x_private_basis_reference: str = Header(), x_private_retain_until: str = Header(),
                x_private_consent_confirmed: Literal['true', 'false'] = Header(),
                x_replace_original: str | None = Header(default=None), x_replace_version: int | None = Header(default=None),
                identity=Depends(auth.write)):
            employee_id = str(employee_id)
            lease = self.require(request, employee_id)
            if request.headers.get('content-type') != 'application/octet-stream':
                raise HTTPException(415, '请从私密资料上传入口选择文件后提交。')
            try:
                body = self.upload_model(key=x_command_key, version=x_record_version,
                    filename=unquote(x_file_name, errors='strict'), reason=unquote(x_change_reason, errors='strict'),
                    category=x_private_category, confirmed=x_private_confirmed == 'true',
                    replace_id=x_replace_original, replace_version=x_replace_version,
                    retention=RetentionDetails(purpose=unquote(x_private_purpose, errors='strict'),
                        basis=x_private_basis, basis_reference=unquote(x_private_basis_reference, errors='strict'),
                        retain_until=x_private_retain_until, consent_confirmed=x_private_consent_confirmed=='true',
                        confirmed=x_private_confirmed=='true'))
            except (ValidationError, UnicodeError):
                raise HTTPException(422, '请核对原件、分类、使用用途、保管依据、同意材料及期限。') from None
            return await run_in_threadpool(self.upload, employee_id, body, await request.body(), identity['username'],
                request=request, lease=lease)

        @router.post('/{employee_id}/originals/{original_id}/download')
        def download(employee_id: UUID, original_id: UUID, body: AccessCommand, request: Request, identity=Depends(auth.write)):
            employee_id, original_id = str(employee_id), str(original_id)
            with auth.lock:
                lease = self.require(request, employee_id)
                with self.store.connect() as db:
                    self.require(request, employee_id, lease)
                    self.owner(employee_id, db)
                    require_use(self, employee_id, original_id, db)
                    metadata, raw = self.original(employee_id, original_id, db)
                response = self.response(raw, metadata['mime'], metadata['filename'])
                self.audit(employee_id, 'download', identity['username'], key=body.key,
                    original_id=original_id, sha256=metadata['sha256'],
                    guard=lambda:(self.require(request, employee_id, lease), ensure_usable(metadata, self.service.today())))
                self.require(request, employee_id, lease)
                require_use(self, employee_id, original_id)
                return response

        @router.post('/{employee_id}/package')
        def package(employee_id: UUID, body: AccessCommand, request: Request, identity=Depends(auth.write)):
            employee_id = str(employee_id)
            with auth.lock:
                lease = self.require(request, employee_id)
                contents = BytesIO()
                manifest = {'format':self.package_format, self.subject_key:employee_id,
                    'boundary':'local retention only; not source authentication or professional approval', 'originals':[]}
                with self.store.connect() as db:
                    self.require(request, employee_id, lease)
                    self.owner(employee_id, db)
                    originals = self.rows(employee_id, db)
                    if not originals:
                        raise Conflict('尚未上传私密资料，请先核对所需原件。')
                    for row in originals:
                        require_use(self, employee_id, row['id'], db)
                    with ZipFile(contents, 'w', ZIP_DEFLATED) as archive:
                        for row in originals:
                            metadata, raw = self.original(employee_id, row['id'], db)
                            path = 'originals/' + row['id'] + '/' + metadata['filename']
                            self.zip_member(archive, path, raw)
                            manifest['originals'].append({**metadata, 'path':path})
                        self.zip_member(archive, 'manifest.json', encoded(manifest).encode('utf-8'))
                raw = contents.getvalue()
                response = self.response(raw, 'application/zip', self.package_title + '-' + employee_id + '.zip')
                self.audit(employee_id, 'package', identity['username'], key=body.key, sha256=sha256(raw).hexdigest(),
                    guard=lambda:(self.require(request, employee_id, lease),
                        [ensure_usable(item, self.service.today()) for item in manifest['originals']]))
                self.require(request, employee_id, lease)
                self.require_package_use(employee_id)
                return response

        register(self)

    def require_package_use(self, employee_id):
        with self.store.connect() as db:
            self.owner(employee_id, db)
            for row in self.rows(employee_id, db):
                require_use(self, employee_id, row['id'], db)

    @staticmethod
    def zip_member(archive, path, raw):
        info = ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type, info.external_attr = ZIP_DEFLATED, 0o100644 << 16
        archive.writestr(info, raw)

    def purge(self):
        stamp = self.clock()
        for grant, (started, generation) in list(self.grants.items()):
            if grant[0] not in self.auth.sessions or not 0 <= stamp-started < ACCESS_SECONDS:
                self.grants.pop(grant, None)

    def remaining(self, sid, employee_id):
        with self.auth.lock:
            self.purge()
            grant = self.grants.get((sid, employee_id))
            return 0 if grant is None else max(0, math.ceil(ACCESS_SECONDS-(self.clock()-grant[0])))

    def require(self, request, employee_id, lease=None):
        with self.auth.lock:
            self.auth.write(request)
            self.purge()
            grant = self.grants.get((request.state.sid, employee_id))
            current = None if grant is None else (request.state.sid, employee_id, grant[1])
            if current is None or (lease is not None and current != lease):
                raise HTTPException(403, '私密资料已锁定，请先核对本人密码后再打开。')
            return current

    def rows(self, employee_id, db):
        return [self.store.row(row) for row in db.execute(
            "SELECT * FROM records WHERE kind=? AND json_extract(data,?)=? ORDER BY rowid", (self.kind, '$.'+self.subject_key, employee_id))]

    def _insert(self, db, kind, data):
        object_id = str(uuid4())
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (object_id, kind, 1, encoded(data)))
        self.store.event(db, object_id, 'created', 1)
        return self.store.get(object_id, db)

    def audit(self, employee_id, action, actor, *, key=None, guard=None, **facts):
        # No password, session/token, file name, category, content or free-text purpose.
        data = {self.subject_key:employee_id, 'action':action, 'actor':actor, **facts}
        def operation(db):
            self.owner(employee_id, db)
            return self._insert(db, self.access_kind, {**data, 'at':now()})['id']
        return self.store.command(key or secrets.token_hex(16), ['private-access', data], operation, guard=guard)

    def original(self, employee_id, original_id, db):
        row = self.store.get(original_id, db)
        if row['kind'] != self.kind or row['data'].get(self.subject_key) != employee_id:
            raise Missing(f'私密原件不属于这位{self.subject_label}，请重新打开对应资料。')
        data = row['data']
        try:
            content = data['content_base64']
            if (not isinstance(content, str) or len(content) > 4*((MAX_FILE_BYTES+2)//3)
                    or type(data['size']) is not int or data['status'] not in {'retained','superseded'}):
                raise ValueError()
            raw = base64.b64decode(content, validate=True)
            metadata = validate_file(data['filename'], raw)
            if any(metadata[name] != data[name] for name in ('filename','mime','size','sha256')):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict('私密原件核对未通过，请保留记录并重新上传正确原件。') from None
        return {'id':row['id'], 'version':row['version'], **{k:v for k,v in data.items() if k!='content_base64'},
            'retention_state':retention_state(data, self.service.today())}, raw

    def upload(self, employee_id, body, raw, actor, *, request, lease):
        def operation(db):
            employee = self.owner(employee_id, db)
            self.check_upload_owner(employee)
            check_date(body.retention, self.service.today())
            if employee['version'] != body.version:
                raise Conflict(f'{self.subject_label}记录已更新，请重新打开后核对本次上传。')
            self.check_capacity(employee_id, raw, db)
            prior = None
            if body.replace_id is not None:
                self.check_replacement(employee_id, str(body.replace_id), db)
                prior = self.store.get(str(body.replace_id), db)
                previous, _ = self.original(employee_id, prior['id'], db)
                if (prior['version'] != body.replace_version or previous['status'] != 'retained'
                        or previous['category'] != body.category):
                    raise Conflict('要替换的资料已变化，请重新核对当前原件、版本和分类。')
            original = self._insert(db, self.kind, {**metadata, self.subject_key:employee_id,
                'content_base64':base64.b64encode(raw).decode('ascii'), 'category':body.category,
                'status':'retained', 'previous_id':prior['id'] if prior else None,
                'actor':actor, 'at':now(), 'reason':body.reason})
            # Retention metadata remains in this private original, never on the ordinary subject record.
            data={**original['data'], 'retention':recorded(body.retention, actor)}
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), original['id']))
            if prior:
                data = {**prior['data'], 'status':'superseded', 'replaced_by':original['id']}
                db.execute('UPDATE records SET version=?,data=? WHERE id=?', (prior['version']+1, encoded(data), prior['id']))
                self.store.event(db, prior['id'], 'private.original.superseded', prior['version']+1)
            self._insert(db, self.access_kind, {self.subject_key:employee_id, 'action':'upload', 'actor':actor,
                'at':now(), 'original_id':original['id'], 'sha256':metadata['sha256']})
            return self.original(employee_id, original['id'], db)[0]
        with self.auth.lock:
            self.require(request, employee_id, lease)
            metadata = validate_file(body.filename, raw)
            with self.service.lock:
                return self.store.command(body.key, ['private-original', employee_id, body.model_dump(mode='json'), metadata, actor],
                    operation, guard=lambda:self.require(request, employee_id, lease))

    @staticmethod
    def response(raw, mime, filename):
        return Response(raw, media_type=mime, headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename, safe=''),
            'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff', 'Content-Security-Policy':"sandbox; default-src 'none'"})
